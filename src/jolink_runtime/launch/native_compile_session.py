"""Shared warm reuse and private publication for a build tool's native compiler."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import time
import uuid

from . import compile_observation as observation
from .contracts import BuildOperationSpec
from .build_log import redacted_build_log_tail
from .gradle_module_world import LANGUAGE_SUFFIXES
from .source_selection import selected_files as _producer_files
from .jdt_compile_session import JdtCompileError, JdtCompileResult
from .process_supervisor import AttemptToken, ProcessSupervisor
from .configuration_inputs import generated_java_roots, is_generated_java, preparation_stamps




class NativeCompileSession:
    rebuild_on_probe = True
    rewrite_marker = None
    progress = None
    source_suffixes = LANGUAGE_SUFFIXES
    module_metadata = {}

    def __init__(self, root, modules, target_module, build_java_home):
        self.root = Path(root)
        self.home = Path(build_java_home)
        target = next(m for m in modules if Path(m["module_root"]) == target_module)
        self.directory = Path(target["native_compile"]["build_root"])
        self.tasks = tuple(dict.fromkeys(t for m in modules for t in m["native_compile"].get("tasks", ())))
        self.main_task = target["native_compile"].get("main_task")
        self.source_roots = tuple(dict.fromkeys(Path(p) for m in modules for p in m["source_roots"]))
        self.test_source_roots = tuple(Path(p) for p in target["test_source_roots"])
        self.resources = tuple(dict.fromkeys(Path(p) for m in modules for p in m["native_compile"]["resource_inputs"]))
        outputs = dict.fromkeys(p for m in modules for p in m["native_compile"]["outputs"])
        self.archives = {Path(p) for m in modules for p in m["native_compile"].get("archives", ())}
        self._outputs = {Path(p): self.root / "workspace" / str(i) for i, p in enumerate(outputs)}
        # Track original inputs, not the class/resource/intermediate directories
        # these same tasks will rewrite. Test and application have separate baselines.
        produced = {Path(p) for m in modules for p in m["native_compile"].get("extraGeneratedPaths", ())}
        self.generated_outputs = set(self._outputs) | produced
        self.named_preparation_outputs = {str(p) for m in modules for p in m.get("preparation_named_outputs", ())}
        self.generated_java_roots = generated_java_roots(modules)
        self.product_files = {p for m in modules for p in m.get("post_test_products", ())}
        self.artifact_products = {p for m in modules for p in m.get("artifact_products", ())
                                  if not any(Path(p).is_relative_to(out) for out in self._outputs)}
        self.producer_inputs = []
        for m in modules:
            plan = m["native_compile"]
            # A producer can own only a child of a registered output root.
            # Watch its static siblings, never its generated destination.
            for p in plan.get("extraUnownedDirs", ()):
                self.producer_inputs.append((Path(p), {}, produced))
            self.producer_inputs.extend(self._producer_specs(plan))
        self.output_directory = self._outputs[Path(target["output_directory"])]
        self.test_output_directory = self._outputs.get(Path(target["test_output_directory"]), self.root / "unused-test")
        self.index = self.root / "native-state.json"
        self.compile_log = self.root / (self.strategy.split("_")[0] + "-compile.log")
        self.supervisor = ProcessSupervisor()
        self.ready = False
        self.last_close_clean = False
        self.working_compile_state = "unknown"
        self.main_only = False
        self.tests_pending = False
        self.stamps = {}
        self.failed_inputs = None
        self.digests = {}
        self.pending = {}
        self._index_dirty = False

    def runtime_classpath(self, entries):
        return tuple(dict.fromkeys(self._outputs[p] / p.name if p in self.archives else self._outputs.get(p, p)
                                   for p in map(Path, entries)))

    def workspace_source_roots(self):
        return (*self.source_roots, *self.test_source_roots)

    @property
    def generation_pending(self):
        # A failed test compile must not be reported as a main compile failure.
        return self.working_compile_state == "failed" if self.main_only else self.tests_pending

    def _producer_specs(self, plan):
        for spec in [*plan.get("extraInputTrees", ()), *({"directory": p} for p in plan.get("extraInputFiles", ()))]:
            path = Path(spec["directory"])
            if not any(path.is_relative_to(out) for out in self.generated_outputs):
                yield path, spec, self.generated_outputs

    @staticmethod
    def _producer_stamps(specs):
        for root, spec, excluded in specs:
            for path in _producer_files(root, spec, excluded):
                stat = path.stat()
                yield str(path), [stat.st_mtime_ns, stat.st_size]

    def _inputs(self):
        result = {}
        generated = set()
        for roots, sources in ((self.workspace_source_roots(), True), (self.resources, False)):
            for root in roots:
                for path in (root.rglob("*") if root.is_dir() else (root,)):
                    if (not sources or path.suffix in LANGUAGE_SUFFIXES) and path.is_file():
                        if sources and is_generated_java(path, self.generated_java_roots):
                            generated.add(str(path))
                        stat = path.stat()
                        result[str(path)] = [stat.st_mtime_ns, stat.st_size]
        result.update(self._producer_stamps(self.producer_inputs))
        self._stamp_named(result, generated)
        self._refresh_products(result)
        return result

    def _stamp_named(self, result, generated=()):
        # Launch and tests can prepare the same resource. Compare contents
        # consistently both after compilation and on subsequent input scans.
        named = self.named_preparation_outputs & result.keys()
        named.update(generated)
        if named:
            result.update(preparation_stamps(named, named_outputs=named, baseline=self.stamps))

    def _refresh_products(self, result):
        # Some tests read named build products directly from the project.
        if self.artifact_products:
            result.update(preparation_stamps(self.artifact_products, named_outputs=self.artifact_products,
                                             baseline=self.stamps))
        for name in self.product_files:
            path = Path(name)
            if path.is_file():
                st = path.stat()
                result[name] = [st.st_mtime_ns, st.st_size]
            else:
                result.pop(name, None)

    def _build_outputs(self):
        """Additional outputs of the tasks that actually ran in this invocation."""
        return set()

    def workspace_source_changes(self):
        now = self._inputs()
        # Reverting a failed edit can equal the last successful inputs, but the
        # native compiler's working outputs may still be partial. Rebuild then.
        failed = self.failed_inputs if self.failed_inputs is not None else self.stamps
        changed = (Path(p) for p in self.stamps.keys() | now.keys() | failed.keys()
                   if self.stamps.get(p) != now.get(p) or failed.get(p) != now.get(p))
        return tuple(p for p in changed if not self.main_only or not any(
            p.is_relative_to(root) for root in self.test_source_roots))

    def _refresh_intermediates(self, result):
        # A task output can also be an input to a later task (e.g. a
        # generator jar). Refresh only the intersection with watched inputs.
        outputs = self._build_outputs()
        if not outputs:
            return

        def owned(path):
            return path in outputs or not outputs.isdisjoint(path.parents)

        parents = {parent for output in outputs for parent in output.parents}
        specs = [*self.producer_inputs, *((root, {}, ()) for root in self.resources)]
        affected = [spec for spec in specs if spec[0] in parents or owned(spec[0])]
        if not affected:
            return

        def intermediate(name):
            path = Path(name)
            if not owned(path):
                return False
            # A broad producer declaration must not swallow edits to real sources.
            return path.suffix not in LANGUAGE_SUFFIXES or not any(
                path.is_relative_to(root) for root in self.workspace_source_roots())

        for name in tuple(result):
            if intermediate(name):
                del result[name]
        refreshed = {name: stamp for name, stamp in self._producer_stamps(affected) if intermediate(name)}
        self._stamp_named(refreshed)
        result.update(refreshed)

    def _committed_inputs(self, before):
        # Generators create/change Java files during compilation. Record those
        # owned outputs after the build, keeping the pre-build snapshot of other
        # inputs so concurrent edits remain pending. Do not stop watching a
        # source directory merely because a generator declares it as an output.
        roots = self.generated_java_roots
        result = dict(before)
        self._refresh_intermediates(result)
        self._refresh_products(result)
        if not roots:
            return result
        # A single directory can also be a resource root. Replace only the
        # source entries, not the products/resources we just recorded.
        for name in tuple(result):
            path = Path(name)
            if path.suffix in LANGUAGE_SUFFIXES and (path in roots or not roots.isdisjoint(path.parents)):
                del result[name]
        generated = (path for root in roots for path in (root.rglob("*") if root.is_dir() else (root,))
                     if path.suffix in LANGUAGE_SUFFIXES and path.is_file())
        result.update(preparation_stamps(generated, baseline=before, generated_roots=roots))
        return result

    def start(self, *, reuse_workspace=False, run_operation=None, probe_refreshed=False):
        self.root.mkdir(parents=True, exist_ok=True)
        if reuse_workspace and self.index.is_file():
            saved = json.loads(self.index.read_text(encoding="utf-8"))
            self.stamps, self.digests = saved["inputs"], saved["outputs"]
            self.tests_pending = saved.get("tests_pending", False)
            self.ready = True
            self.working_compile_state = "valid"
            if not self.generation_pending and not (probe_refreshed and self.rebuild_on_probe) and not self.workspace_source_changes():
                return self._result(None, 0)
        return self._build(run_operation)

    def compile(self, source_files):
        if not source_files and not self.generation_pending and self.working_compile_state == "valid":
            return self._result(None, 0)
        return self._build()

    def _build(self, run_operation=None):
        before = self._inputs()
        started = time.monotonic()
        log = self.compile_log
        log.unlink(missing_ok=True)
        spec = BuildOperationSpec(
            argv=self._command(before), cwd=self.directory,
            environment={"JAVA_HOME": str(self.home), "PATH": str(self.home / "bin") + os.pathsep + os.environ.get("PATH", "")},
            output_capture=log, operation_name=self.operation_name, timeout_seconds=900,
            max_output_bytes=16 * 1024 * 1024,
        )
        def execute(operation):
            if run_operation:
                return run_operation(operation)
            return self.supervisor.run(operation, owner=AttemptToken(uuid.uuid4().hex, 1))

        with observation.measure("native_compile"):
            result = self.progress.run(spec, execute) if self.progress else execute(spec)
        if not result.succeeded:
            self.failed_inputs = before
            self.working_compile_state = "failed"
            rewrite = self.rewrite_marker and self.rewrite_marker.is_file()
            message = (self.rewrite_marker.read_text(encoding="utf-8") if rewrite
                       else f"{self.strategy.split('_')[0].title()} compilation did not complete.")
            self.last_compile_diagnostics = ({"message": message if rewrite else "\n".join(redacted_build_log_tail(log))},)
            self.last_compile_error_count = len(self.last_compile_diagnostics)
            raise JdtCompileError(self.strategy.upper() + "_COMPILE_FAILED", message,
                                  context={"diagnostics": list(self.last_compile_diagnostics), "compile_backend": self.strategy,
                                           **(self.progress.failure() if self.progress else {}),
                                           **({"source_rewrite": "Error Prone IN_PLACE"} if rewrite else {}),
                                           "compile_log": str(log), "return_code": result.return_code})
        # The build tool owns its caches. Test and Runtime read separate, stable
        # directories and only receive changed bytes after their own build.
        digests = {}
        for original, private in self._outputs.items():
            private.mkdir(parents=True, exist_ok=True)
            archive = original in self.archives
            for path in ((original,) if archive else original.rglob("*")):
                if not path.is_file():
                    continue
                rel = Path(path.name) if archive else path.relative_to(original)
                dest = private / rel
                key = private.name + "/" + rel.as_posix()
                # Output tasks (including cache restores) may preserve a file's
                # timestamp. Compare bytes after a real build; no warm scan.
                data = path.read_bytes()
                digest = hashlib.sha256(data).hexdigest()
                digests[key] = digest
                if self.digests.get(key) != digest or not dest.is_file():
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    temp = dest.with_name("." + dest.name + ".tmp")
                    temp.write_bytes(data)
                    temp.replace(dest)
                    self.pending[key] = False
        for key in self.digests.keys() - digests.keys():
            private = self.root / "workspace"
            stale = private / key
            if not stale.resolve().is_relative_to(private.resolve()):
                raise JdtCompileError("GRADLE_OUTPUT_INDEX_INVALID", "Invalid path in the private Gradle output index.")
            stale.unlink(missing_ok=True)
            self.pending[key] = True
        self.stamps, self.digests = self._committed_inputs(before), digests
        self.tests_pending = self.main_only
        self.failed_inputs = None
        self.working_compile_state = "valid"
        self.last_compile_diagnostics = ()
        self.last_compile_error_count = 0
        self.ready = True
        self._index_dirty = True
        self.save_source_index()
        return self._result(self.strategy.upper(), (time.monotonic() - started) * 1000)

    def _result(self, kind, elapsed):
        def paths(deleted, classes):
            # RedefineClasses accepts loadable classes, not module descriptors
            # or versioned archive entries. The native delta already compares
            # bytes, so real metadata edits require a restart.
            return tuple(sorted(p for p, d in self.pending.items() if d == deleted and
                                (p.endswith(".class") and not p.endswith("/module-info.class")
                                 and not p.partition("/")[2].startswith("META-INF/")) == classes))
        # Gradle does not report an exact count of compiled source units.
        return JdtCompileResult(compile_ok=True, actual_build_kind=kind, compiled_source_count=None if kind else 0,
            compiled_source_units=(), changed_classes=(), deleted_classes=(), changed_resources=(), deleted_resources=(),
            error_count=0, warning_count=0, diagnostics=(), diagnostics_truncated=False, elapsed_ms=elapsed,
            source_changes_pending=False, output_directory=self.output_directory,
            runtime_changed_classes=paths(False, True), runtime_deleted_classes=paths(True, True),
            runtime_changed_resources=paths(False, False), runtime_deleted_resources=paths(True, False),
            test_output_directory=self.test_output_directory)

    def class_file(self, key):
        return key.split("/", 1)[1], self.root / "workspace" / key

    def mark_published(self):
        self.pending.clear()

    accept_baseline = mark_published

    def reset_publication_baseline(self, _):
        self.mark_published()

    def save_source_index(self):
        if not self._index_dirty:
            return
        temp = self.index.with_suffix(".tmp")
        temp.write_text(json.dumps({"inputs": self.stamps, "outputs": self.digests,
                                    "tests_pending": self.tests_pending}), encoding="utf-8")
        temp.replace(self.index)
        self._index_dirty = False

    def interrupt(self, reason):
        return self.close()

    def close(self):
        self.ready = False
        self.last_close_clean = self.supervisor.close(deadline=time.monotonic() + 5).settled
        return self.last_close_clean
