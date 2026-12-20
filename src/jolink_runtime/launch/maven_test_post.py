"""Run selected Maven metadata and test goals against JDT output, never the compile lifecycle."""

from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import time
import xml.etree.ElementTree as ET

from .build_log import redacted_build_log_tail
from .configuration_inputs import environment_input_stamps, preparation_stamps
from .contracts import BuildOperationSpec
from .jdt_compile_session import JdtCompileError
from .jdt_modules import module_name
from .java_source_layout import javadoc_declarations
from .jdt_workspace_store import _atomic_json
from .maven_native_session import maven_execution_command, prepare_execution_probe
from .toolchain import JavaToolchainResolver

logger = logging.getLogger(__name__)


def _digest(value):
    return hashlib.sha256(repr(value).encode("utf-8", errors="surrogatepass")).hexdigest()


def _shape(path, descriptors):
    """No method bytecode or debug tables. Only examine classes in the build delta."""
    # Importing the Java adapter also initializes FastTestManager.
    from ..adapters.java.classfile import ClassFileFormatError, read_class_file

    try:
        cls = read_class_file(path)
    except ClassFileFormatError:
        return _digest(path.read_bytes())
    annotations = tuple(a for a in cls.metadata if a[0] in ("RuntimeVisibleAnnotations", "RuntimeInvisibleAnnotations"))
    shape = (cls.binary_name, cls.access_flags, cls.super_binary_name, cls.interfaces, annotations)
    if descriptors:
        shape += tuple((member.layout, member.metadata) for member in (*cls.fields, *cls.methods))
    return _digest(shape)


def _resources(module, destination, field="test_resource_roots"):
    for root in module.get(field, ()):
        if Path(root).is_dir():
            shutil.copytree(root, destination, dirs_exist_ok=True)


class MavenTestPost:
    @classmethod
    def for_launch(cls, prepared, compiler):
        plan = prepared.jdt_build_world_plan
        post = cls.create(plan, compiler, {
            "inputs": plan.configuration_stamps,
            "environment_inputs": environment_input_stamps(plan.configuration_environment_names),
            "preparation_stamps": plan.preparation_baseline or {},
        })
        if post:
            post.build_jdk = prepared.build_jdk
            post.module_root = plan.module_root
        return post

    def update_application(self, result, run):
        self.observe(result)
        return result.compile_ok and self.ensure_outputs(self.build_jdk, self.module_root, run) is not None

    @classmethod
    def create(cls, world, compiler, snapshot):
        plan = next((m["maven_post"] for m in world.modules if "maven_post" in m), None)
        if plan:
            return cls(plan, world, compiler, snapshot)
        return None

    def __init__(self, plan, world, compiler, snapshot):
        self.plan = plan
        self.compiler = compiler
        self.modules = world.modules
        self.tasks = {module_name(m["module_root"]): m for m in self.modules if m.get("post_test_executions")}
        self.kinds = {k for m in self.tasks.values() for k in m["post_test_kinds"]}
        self.main_only = self.kinds == {"plugin-descriptor"}
        self.root = compiler.root / "post-test"
        self.test_outputs = {
            compiler.private_project / (name + "_test") / "bin": self.root / name / "classes"
            for name, m in self.tasks.items() if {"test-tree", "test-compiler"}.intersection(m["post_test_kinds"])
        }
        self.descriptors = {name: self.root / name / "main-resources" for name, m in self.tasks.items()
                            if "plugin-descriptor" in m["post_test_kinds"]}
        self.doc_encodings = {p["name"]: p["source_encoding"] for p in compiler.projects
                              if p["name"] in self.descriptors or
                              (p.get("scope") == "test" and "descriptors" in self.kinds)}
        self.state_file = self.root / "state.json"
        self.inputs = [p for m in self.tasks.values() for p in m["post_test_inputs"]]
        self.resources = {}
        self.merge = set()
        for name, module in self.tasks.items():
            tests = Path(module["test_output_directory"])
            for output in map(Path, module["post_test_outputs"]):
                if output.is_relative_to(tests):
                    self.resources[name] = self.root / name / ("classes" if self.test_outputs else "resources")
                    relative = output.relative_to(tests)
                    if any((Path(r) / relative).is_file() for r in module["test_resource_roots"]):
                        self.merge.add(name)
        # Only full test trees, archives and same-name merges consume prepared resources.
        # Use its existing snapshot, not an extra scan or unrelated plugin logs.
        resource_paths = tuple(str(Path(r)) + os.sep for name, m in self.tasks.items()
                               if self.test_outputs or name in self.merge or "archive" in self.kinds for r in m["test_resource_roots"])
        if self.test_outputs:
            resource_paths += tuple(str(Path(r)) + os.sep for m in self.tasks.values() for r in m["resource_roots"])
        resources = {k: v for k, v in snapshot["preparation_stamps"].items() if k.startswith(resource_paths)}
        config = [
            plan, snapshot["inputs"], snapshot["environment_inputs"], resources,
            [(m["post_test_executions"], m["post_test_outputs"]) for m in self.tasks.values()],
        ]
        if "descriptors" in self.kinds:
            # Old comment-only signatures could already have cached stale XML.
            config.append("javadoc-declarations-v1")
        self.config = hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()
        try:
            self.state = json.loads(self.state_file.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            self.state = None
        if self.state and self.state["config"] != self.config:
            self.invalidate()
        self.shapes = self.state["shapes"] if self.state else None

    def invalidate(self):
        self.state = None
        self.state_file.unlink(missing_ok=True)

    def _signature(self, relative):
        if relative.endswith(".class"):
            _, path = self.compiler.class_file(relative)
            return _shape(path, "descriptors" in self.kinds or bool(self.descriptors))
        # Both metadata generators consume Javadoc even when bytecode is identical.
        path = self.compiler.private_project / relative
        encoding = self.doc_encodings[relative.split("/", 1)[0]]
        return _digest(javadoc_declarations(path.read_bytes(), encoding))

    def _files(self, build):
        if build is not None:
            yield from (p for p in build.changed_classes if self._relevant(p))
            if self.doc_encodings:
                yield from (s for s in build.compiled_source_units if s.partition("/")[0] in self.doc_encodings)
            return
        # Cold baseline (also used after an interrupted or failed post step).
        for project in self.compiler.projects:
            if self.main_only and project.get("scope") == "test":
                continue
            name = project["name"]
            private = self.compiler.private_project / name
            for path in (private / "bin").rglob("*.class"):
                yield name + "/" + path.relative_to(private / "bin").as_posix()
            if name in self.doc_encodings:
                for path in (private / "src").rglob("*.java"):
                    yield path.relative_to(self.compiler.private_project).as_posix()

    def _relevant(self, path):
        return not self.main_only or not path.partition("/")[0].endswith("_test")

    def observe(self, build):
        if self.state is None:
            self.shapes = None
            return
        if not build.compile_ok or build.actual_build_kind == "FULL":
            self.shapes = None
            self.invalidate()
            return
        if self.test_outputs:
            # A transformer can read both main and test bytecode, including method bodies.
            changed = bool(build.changed_classes or build.deleted_classes or build.changed_resources or build.deleted_resources)
        elif self.kinds == {"archive"}:
            # Only archive executions that consume test outputs are detached.
            # A main edit matters when it actually changes a test output.
            prefixes = tuple(name + "_test/" for name in self.tasks)
            changed = any(p.startswith(prefixes) for paths in (
                build.changed_classes, build.deleted_classes, build.changed_resources, build.deleted_resources
            ) for p in paths)
        else:
            changed = any(self._relevant(p) for paths in (build.deleted_classes, build.deleted_source_units,
                          build.changed_resources, build.deleted_resources) for p in paths)
            for path in (*build.deleted_classes, *build.deleted_source_units):
                self.shapes.pop(path, None)
            for path in self._files(build):
                signature = self._signature(path)
                changed |= self.shapes.get(path) != signature
                self.shapes[path] = signature
        if changed:
            self.invalidate()

    def _outputs(self):
        yield from self.descriptors.values()
        for name, module in self.tasks.items():
            tests = Path(module["test_output_directory"])
            for output in map(Path, module["post_test_outputs"]):
                if output.is_relative_to(tests):
                    yield self.resources[name] / output.relative_to(tests)
                if "archive" in module["post_test_kinds"]:
                    yield output

    def ensure(self, project, attempt, supervisor):
        def run(spec):
            attempt.state = "compiling"
            result = supervisor.run(spec, owner=attempt.owner)
            attempt.require_not_cancelled()
            return result

        elapsed = self.ensure_outputs(project.build_jdk, project.module_root, run, attempt.bootstrap_timeout_seconds)
        if elapsed is not None:
            attempt.post_test_ms = elapsed
            if self.test_outputs:
                project.merged_test_module = None

    def ensure_outputs(self, build_jdk, module_root, run, timeout=900):
        inputs = preparation_stamps(self.inputs)
        if (self.state is not None and self.state["inputs"] == inputs and
                all(path.is_dir() for path in self.test_outputs.values()) and
                self.state["outputs"] == preparation_stamps(self._outputs())):
            return
        self.invalidate()
        started = time.monotonic()
        self.root.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=self.root) as temp:
            self._execute(Path(temp), build_jdk, module_root, run, timeout)
        if self.shapes is None:
            self.shapes = {} if self.test_outputs or self.kinds == {"archive"} else {p: self._signature(p) for p in self._files(None)}
        state = {"config": self.config, "inputs": inputs, "outputs": preparation_stamps(self._outputs()),
                 "shapes": self.shapes}
        _atomic_json(self.state_file, state)
        self.state = state
        elapsed = round((time.monotonic() - started) * 1000, 1)
        logger.info("maven.post_test.completed goals=%s elapsed_ms=%s",
                    [m["post_test_executions"] for m in self.tasks.values()], elapsed)
        return elapsed

    def _execute(self, directory, build_jdk, module_root, run, timeout):
        probe = prepare_execution_probe(self.plan, directory)
        manifest = ET.Element("modules")
        for module in self.modules:
            name = module_name(module["module_root"])
            build = directory / name
            original = Path(module["build_directory"])
            tests = Path(module["test_output_directory"])
            classes = self.compiler.private_project / name / "bin"
            test_classes = self.compiler.private_project / (name + "_test") / "bin"
            if name in self.tasks:
                # Recreate the input view from compiler output + prepared resources.
                # Never merge stale plugin products from a previous invocation.
                staged = build / tests.relative_to(original)
                staged.mkdir(parents=True)
                if self.test_outputs or name in self.descriptors:
                    # Plugins may refer to either build.directory/classes or
                    # outputDirectory. Keep both in the same private build.
                    main = build / Path(module["output_directory"]).relative_to(original)
                    _resources(module, main, "resource_roots")
                    if classes.is_dir():
                        shutil.copytree(classes, main, dirs_exist_ok=True)
                    classes = main
                if self.test_outputs or name in self.merge or "archive" in self.kinds:
                    _resources(module, staged)
                if not self.main_only and test_classes.is_dir():
                    shutil.copytree(test_classes, staged, dirs_exist_ok=True)
                test_classes = staged
            entry = ET.SubElement(manifest, "module", root=module["module_root"],
                                  build=str(build), classes=str(classes), testClasses=str(test_classes))
            for source in module.get("test_source_roots", ()):
                ET.SubElement(entry, "test").text = source
            for goal in module.get("post_test_executions", ()):
                ET.SubElement(entry, "post").text = goal

        log = self.root / "maven.log"
        root = Path(self.plan["build_root"])
        command = maven_execution_command(self.plan, root, module_root, probe, manifest, post_only=True)
        result = run(BuildOperationSpec(
            argv=command, cwd=root, environment=JavaToolchainResolver.maven_environment(build_jdk),
            output_capture=log, operation_name="maven_test_post", timeout_seconds=timeout,
            max_output_bytes=16 * 1024 * 1024,
        ))
        if not result.succeeded:
            raise JdtCompileError("MAVEN_PLUGIN_DESCRIPTOR_FAILED" if self.main_only else "MAVEN_TEST_POST_FAILED",
                                  "Maven plugin descriptor generation failed." if self.main_only else "Maven test post-processing failed.",
                                  context={"diagnostics": [{"message": "\n".join(redacted_build_log_tail(log))}],
                                           "compile_log": str(log)})
        for name, module in self.tasks.items():
            self._publish(directory / name, name, module)

    def _publish(self, build, name, module):
        if name in self.descriptors:
            # Publish metadata only. JDT still owns every class on the runtime path.
            main = build / Path(module["output_directory"]).relative_to(module["build_directory"])
            resources = self.descriptors[name]
            if resources.exists():
                shutil.rmtree(resources)
            resources.mkdir(parents=True)
            for xml in (main / "META-INF/maven").rglob("*.xml"):
                dest = resources / xml.relative_to(main)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(xml, dest)
        if self.test_outputs:
            staged = build / Path(module["test_output_directory"]).relative_to(module["build_directory"])
            dest = self.test_outputs[self.compiler.private_project / (name + "_test") / "bin"]
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.exists():
                shutil.rmtree(dest)
            staged.rename(dest)
            return
        resources = self.resources.get(name)
        if resources:
            if resources.exists():
                shutil.rmtree(resources)
            resources.mkdir(parents=True)
            if name in self.merge:
                _resources(module, resources)
        tests = Path(module["test_output_directory"])
        for output in map(Path, module["post_test_outputs"]):
            staged = build / output.relative_to(module["build_directory"])
            archive = "archive" in module["post_test_kinds"]
            if not staged.is_file():
                if archive:
                    raise JdtCompileError("MAVEN_TEST_PRODUCT_MISSING", f"Missing test archive: {output.name}")
                continue
            if output.is_relative_to(tests):
                dest = resources / output.relative_to(tests)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(staged, dest)
            if archive:
                # Some tests open the archive by its configured path, not via ClassLoader.
                output.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(staged, output)

    def classpath(self, entries):
        result = [*self.descriptors.values(), *entries]
        if self.test_outputs:
            # The staged tree already contains the module's prepared resources.
            roots = {Path(r) for module in self.tasks.values() for r in module["test_resource_roots"]}
            return tuple(p for p in result if p not in roots)
        for name, path in self.resources.items():
            module = self.tasks[name]
            roots = {Path(r) for r in module["test_resource_roots"]}
            position = next((i for i, p in enumerate(result) if p in roots), None)
            if position is None:
                output = self.compiler.private_project / (name + "_test") / "bin"
                position = result.index(output) + 1 if output in result else 0
            if name in self.merge:
                result = [p for p in result if p not in roots]
            result.insert(position, path)
        return tuple(result)
