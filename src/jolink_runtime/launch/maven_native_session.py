"""Maven owns compiler/plugin ordering for scopes that cannot use JDT outputs."""
from pathlib import Path
from functools import lru_cache
import hashlib
import os
import re
import shutil
from stat import S_ISREG
from tempfile import TemporaryDirectory
from urllib.parse import quote, unquote
from xml.etree import ElementTree as ET

from .native_compile_session import NativeCompileSession
from .maven_probe import ProductMavenProbe, REQUESTED_TEST_PROPERTIES
from .maven_reactor_plugins import add_local_fallback, repository_arguments
from .jdt_compile_session import JdtCompileError
from .lombok_capabilities import native_lombok_reason
from .compiler_backend import JDT_FAILED, remember_backend
from .jdt_modules import compilation_modules


def _deletion_refresh(modules, previous, current, config_roots=()):
    removed = [Path(p) for p in previous.keys() - current.keys() if p.endswith(".java")]
    scopes = {}
    processor_outputs = set()
    for m in modules:
        output = m["output_directory"]
        processors = set(m.get("processor_entries", ()))
        processor_outputs.update(processors)
        resources = [r["directory"] for r in m.get("preparation_resource_sets", ())]
        scopes[output] = ([*m["source_roots"], *resources], set(m["classpath"]) | processors)
        if "test_compiler" in m:
            processors = set(m["test_compiler"].get("processor_entries", ()))
            processor_outputs.update(processors)
            scopes[m["test_output_directory"]] = (m["test_source_roots"],
                {output, *m["classpath"], *m["test_classpath"], *m["test_compiler"].get("classpath", ()), *processors})
    # javac's incremental source check does not watch annotationProcessorPaths.
    # Reuse Maven's input refresh for producers and consumers when processor
    # implementation, helper classes or resources change, without touching sources.
    producers = processor_outputs & scopes.keys()
    while True:
        upstream = {dependency for out in producers for dependency in scopes[out][1] if dependency in scopes}
        if upstream <= producers:
            break
        producers.update(upstream)
    changed = [Path(p) for p in previous.keys() | current.keys() if previous.get(p) != current.get(p)]
    owners = {out for out, (roots, _) in scopes.items() if any(p.is_relative_to(r) for r in roots for p in removed)}
    affected = owners | {out for out, (roots, _) in scopes.items() if config_roots and any(Path(r) in config_roots for r in roots)}
    affected.update(out for out in producers if any(p.is_relative_to(r) for r in scopes[out][0] for p in changed))
    while True:
        dependents = {out for out, (_, deps) in scopes.items() if deps & affected}
        if dependents <= affected:
            break
        affected.update(dependents)
    current_java = [Path(p) for p in current if p.endswith(".java")]
    return {out: (out in owners, any(p.is_relative_to(r) for r in scopes[out][0] for p in current_java))
            for out in affected}


@lru_cache(maxsize=256)
def _lombok_imports(path, stamp):
    # Only collect invalidation inputs. Lombok itself reads the untouched
    # configuration and decides all values, precedence and list semantics.
    return re.findall(r"^[ \t]*import[ \t]+(.+?)[ \t\r]*$",
                      path.read_text(encoding="utf-8", errors="replace"), re.MULTILINE)


def _config_inputs(directories):
    pending = {a / "lombok.config" for directory in directories for a in (directory, *directory.parents)}
    inputs = {}
    while pending:
        path = pending.pop()
        if str(path) in inputs:
            continue
        try:
            st = path.stat()
        except (FileNotFoundError, NotADirectoryError):
            inputs[str(path)] = None
            continue
        inputs[str(path)] = [st.st_mtime_ns, st.st_size]
        if not S_ISREG(st.st_mode) or path.suffix in {".jar", ".zip"}:
            continue  # Archive members resolve inside this same physical file.
        for name in _lombok_imports(path, (st.st_mtime_ns, st.st_size)):
            name = name.split("!", 1)[0]
            if name.startswith("~"):
                name = str(Path.home()) + name[1:]
            name = re.sub(r"<(.+?)>", lambda m: os.environ.get(m[1], m[0]), name)
            if name:
                imported = Path(name) if Path(name).is_absolute() else path.parent / unquote(name)
                pending.add(Path(os.path.abspath(imported)))
    return inputs


def _config_stub(dest, original, *, imports=True):
    if original is None:
        contents = "config.stopBubbling = true\n"  # Never inherit config from joLink's cache.
    elif not original.is_file():
        dest.unlink(missing_ok=True)
        return
    elif not imports:
        # This ABI predates Lombok imports. Preserve its native file contents
        # and bubbling hierarchy instead of emitting unsupported directives.
        contents = original.read_text(encoding="utf-8")
    else:
        try:
            # Lombok resolves relative imports as URIs, including escaped spaces/!.
            target = quote(Path(os.path.relpath(original, dest.parent)).as_posix(), safe="/")
        except ValueError:  # Cross-drive Windows paths must be absolute.
            target = original.as_posix()
        contents = f"import {target}\n"
    if not dest.is_file() or dest.read_text(encoding="utf-8") != contents:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(contents, encoding="utf-8")


def maven_backend(modules, snapshot, build_home, probe_version, previous, **options):
    """Keep the resolved reactor and native command available only until cold compile."""
    model = {"modules": modules, "options": options, "exportScope": "test" if options["tests"] else "runtime"}
    # Compiler inputs only: no request directory, source file list or run-time arguments.
    inputs = [options, build_home, probe_version, snapshot.get("configurationStamps"),
              sorted(compilation_modules(modules), key=lambda m: m["module_root"])]
    return remember_backend(model, "maven", inputs, previous)


def maven_modules(model):
    # Native compilation owns its post-processing. Do not reuse the JDT post plan.
    retry = model.get("verifiedBackend") == "maven_native"
    graph = model["modules"] if retry else model.get("consumers", model["modules"])
    modules = tuple(m.copy() for m in graph)
    attach_maven_native(modules, **model["options"], retry=retry)
    return modules


def attach_maven_native(modules, *, target, build_root, maven_argv, settings, local_repository, offline, profiles, tests, test_plugins=None, retry=False):
    post = [m for m in modules if m.get("post_test_executions")
            and (tests or "plugin-descriptor" in m.get("post_test_kinds", ()))]
    native = retry or any(m.get("native_main_compile") or (tests and m.get("native_test_compile")) for m in modules)
    if not native and not post:
        return
    plan = {
        "command": list(maven_argv), "settings": str(settings) if settings else None,
        "profiles": list(profiles), "repository": str(local_repository), "offline": offline,
        "scope": "test" if tests else "runtime", "test_plugins": test_plugins,
        "plugin_repository": next((m["plugin_repository"] for m in modules if m.get("plugin_repository")), None),
        "prepared_artifacts": {root: jar for m in modules for root, jar in m.get("prepared_artifacts", {}).items()},
        "prepared_test_outputs": {root: outputs for m in modules
                                  for root, outputs in m.get("prepared_test_outputs", {}).items()},
    }
    kinds = {kind for m in post for kind in m.get("post_test_kinds", ())}
    metadata = {"types", "descriptors", "plugin-descriptor"}
    test_tree = kinds <= metadata | {"intermediate", "test-tree", "test-compiler"} and all(
        [k for k in m.get("post_test_kinds", ()) if k not in metadata][-1:]
        in ([], ["test-tree"], ["test-compiler"]) for m in post
    )
    if (not native and kinds and (kinds == {"archive"} or test_tree)
            and all(len(m.get("post_test_kinds", ())) == len(m["post_test_executions"]) for m in post)):
        selected = next(m for m in modules if Path(m["module_root"]) == target)
        selected["maven_post"] = dict(plan, build_root=str(build_root))
        return
    for m in modules:
        # Maven will run the actual compiler configuration, including checks
        # that would have been skipped on the JDT path.
        m["skipped_compiler_checks"] = []
        if tests and "test_compiler" in m:
            m["test_compiler"] = dict(m["test_compiler"], skipped_compiler_checks=[])
        outputs = [m["output_directory"]]
        archives = [m["produced_artifact"]] if m.get("produced_artifact") else []
        outputs.extend(archives)
        if tests and "test_compiler" in m:
            outputs.append(m["test_output_directory"])
        m["native_compile"] = {
            "build_root": str(build_root), "outputs": outputs,
            "archives": archives,
            "extraInputFiles": m.get("artifact_inputs", ()),
            "resource_inputs": m.get("post_test_inputs", ()),
            "extraInputTrees": m.get("preparation_resource_sets", ()),
        }
        if Path(m["module_root"]) == target:
            m["native_compile"]["maven"] = plan
            if retry:
                m["native_compiler_reasons"] = [JDT_FAILED]


def maven_execution_command(plan, directory, target, probe, manifest, *, post_only=False):
    for root, jar in plan.get("prepared_artifacts", {}).items():
        entry = ET.SubElement(manifest, "module", root=root, artifact=jar)
        entry.attrib.update(plan.get("prepared_test_outputs", {}).get(root, {}))
    ET.ElementTree(manifest).write(probe.output_directory/"compile-inputs.xml", encoding="utf-8")
    mode = "post" if post_only else "upstream" if plan.get("upstream") else "true"
    return (*plan["command"], "--batch-mode", "-f", str(directory/"pom.xml"), *probe.settings_arguments,
            *(REQUESTED_TEST_PROPERTIES if plan["scope"] == "test" else ()),
            *(("-Djolink.probe.testPlugins="+",".join(plan["test_plugins"]),) if plan.get("test_plugins") is not None else ()),
            *repository_arguments(plan["repository"], **(plan.get("plugin_repository") or {})),
            *(("--offline",) if plan["offline"] else ()),
            *(("-P", ",".join(plan["profiles"])) if plan["profiles"] else ()),
            probe.goal.replace("export-build-world", "export-reactor-world"), "-Djolink.probe.nativeCompile=" + mode,
            "-Djolink.probe.scope=" + plan["scope"], "-Djolink.probe.targetDirectory=" + str(target),
            "-Djolink.probe.outputDirectory=" + str(probe.output_directory))


def prepare_execution_probe(plan, directory):
    prepared = ProductMavenProbe.load().prepare(attempt_directory=directory,
        source_settings=Path(plan["settings"]) if plan["settings"] else None,
        local_repository=Path(plan["repository"]), offline=plan["offline"])
    if (plan.get("plugin_repository") or {}).get("legacy"):
        add_local_fallback(prepared.settings_file, plan["repository"])
    return prepared


class MavenNativeSession(NativeCompileSession):
    strategy = "maven_native"
    operation_name = "maven_native_compile"
    source_suffixes = (".java",)

    def __init__(self, root, modules, target_module, build_java_home):
        super().__init__(root, modules, target_module, build_java_home)
        # A selected upstream test-jar has sources too, not just the leaf module.
        self.test_source_roots = tuple(dict.fromkeys(Path(p) for m in modules for p in m["test_source_roots"]))
        self.modules, self.target = modules, target_module
        self.options = next(m["native_compile"]["maven"] for m in modules if Path(m["module_root"]) == target_module)
        self._lombok_config_roots = {
            Path(r) for m in modules for roots, compiler in (("source_roots", m), ("test_source_roots", m.get("test_compiler", {})))
            if compiler.get("lombok_entries") for r in m[roots]}
        self._lombok_roots = {
            Path(r) for m in modules for roots, compiler in (("source_roots", m), ("test_source_roots", m.get("test_compiler", {})))
            if compiler.get("lombok_entries") for r in m[roots]
            if any(Path(p).is_relative_to(r) for p in m.get("prepared_source_files", {}))}
        self._lombok_plain_config_roots = {
            Path(r) for m in modules for roots, compiler in (("source_roots", m), ("test_source_roots", m.get("test_compiler", {})))
            if native_lombok_reason(compiler.get("lombok_entries", ())) for r in m[roots]}
        self._config_roots_changed = set()
        self.configuration_inputs = set()
        self.aliases = {}
        for m in modules:
            for test in ("", "test_"):
                for resource in m.get(test + "resource_roots", ()):
                    self.aliases[Path(resource)] = Path(m[test + "output_directory"])

    def runtime_classpath(self, entries):
        return super().runtime_classpath(self.aliases.get(Path(p), p) for p in entries)

    def _inputs(self):
        inputs = super()._inputs()
        self._config_roots_changed.clear()
        self.configuration_inputs.clear()
        if self._lombok_config_roots:
            directories = {Path(p).parent for p in inputs if p.endswith(".java")}
            directories.update(Path(p).parent for m in self.modules for p in m.get("prepared_source_files", {}))
            for root in self._lombok_config_roots:
                config = _config_inputs(d for d in directories if d.is_relative_to(root))
                self.configuration_inputs.update(config)
                if any(p not in self.stamps or self.stamps[p] != stamp for p, stamp in config.items()):
                    self._config_roots_changed.add(root)
                inputs.update(config)
        return inputs

    def _source_view(self, root, overrides):
        """Only roots containing a generated replacement need a private compiler view."""
        root = Path(root)
        replacements = {Path(p).relative_to(root): Path(src) for p, src in overrides.items()
                        if Path(p).is_relative_to(root)}
        if not replacements:
            return None
        view = self.root / "sources" / hashlib.sha256(os.fsencode(root)).hexdigest()
        with_lombok = root in self._lombok_roots
        imports = root not in self._lombok_plain_config_roots
        if with_lombok:
            _config_stub(view / "lombok.config", None)
            for ancestor in reversed(root.parents):
                view = view / "p"
                _config_stub(view / "lombok.config", ancestor / "lombok.config", imports=imports)
            view = view / "p"
        view.mkdir(parents=True, exist_ok=True)
        files = {}
        for folder, dirs, names in os.walk(root):
            parent = Path(folder)
            dirs[:] = [d for d in dirs if d != ".git" and parent / d != self.root]
            for name in names:
                src = parent / name
                if src.is_file():
                    files[src.relative_to(root)] = src
        files.update(replacements)
        # Remove obsolete entries first: a file may have become a directory or vice versa.
        for folder, _, names in os.walk(view, topdown=False):
            parent = Path(folder)
            for name in names:
                old = parent / name
                if old.relative_to(view) not in files:
                    old.unlink()
            if parent != view and not any(parent.iterdir()):
                parent.rmdir()
        for rel, src in files.items():
            dest = view / rel
            if with_lombok and rel.name == "lombok.config":
                _config_stub(dest, src, imports=imports)
                continue
            # Generated files are content addressed. Source mtimes alone do
            # not distinguish two different versions of a replacement.
            if dest.is_file():
                if rel in replacements:
                    if src.read_bytes() == dest.read_bytes():
                        continue
                else:
                    old, new = dest.stat(), src.stat()
                    if (old.st_mtime_ns, old.st_size) == (new.st_mtime_ns, new.st_size):
                        continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            if rel in replacements:
                shutil.copyfile(src, dest)
            else:
                shutil.copy2(src, dest)
        return view

    def _command(self, inputs):
        plan = self.options
        directory = self._attempt_directory
        probe = prepare_execution_probe(plan, directory)
        self._clean_reason = probe.output_directory / "source-removal-requires-clean.txt"
        self.rewrite_marker = probe.output_directory / "source-rewrite.txt"
        manifest = ET.Element("modules")
        refresh = _deletion_refresh(self.modules, self.stamps, inputs, self._config_roots_changed)
        for m in self.modules:
            module = ET.SubElement(manifest, "module", root=m["module_root"])
            for goal, output in (("compile", m["output_directory"]), ("testCompile", m["test_output_directory"])):
                if output in refresh:
                    owner, has_sources = refresh[output]
                    ET.SubElement(module, "refresh", goal=goal, removed=str(owner).lower(), sources=str(has_sources).lower())
            for key, tag in (("source_roots","main"), ("test_source_roots","test"), ("post_test_executions","post")):
                for value in m.get(key, ()):
                    view = self._source_view(value, m.get("prepared_source_files", {})) if tag != "post" else None
                    item = ET.SubElement(module, tag)
                    if view is not None:
                        item.set("replaces", value)
                    item.text = str(view) if view is not None else value
        return maven_execution_command(plan, self.directory, self.target, probe, manifest)

    def _build(self, run_operation=None):
        with TemporaryDirectory(prefix="native-maven-", dir=self.root) as directory:
            self._attempt_directory = Path(directory)
            self._clean_reason = None
            try:
                return super()._build(run_operation)
            except JdtCompileError as error:
                if self._clean_reason and self._clean_reason.is_file():
                    raise JdtCompileError("MAVEN_NATIVE_SOURCE_REMOVAL_REQUIRES_CLEAN",
                                          self._clean_reason.read_text(encoding="utf-8"), context=error.context) from error
                raise
