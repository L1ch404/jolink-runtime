"""Run Gradle's configured compiler tasks."""
import json
from pathlib import Path

from .native_compile_session import NativeCompileSession
from .gradle_diagnostics import GradleProgress
from .gradle_probe import gradle_task_command


class GradleNativeSession(NativeCompileSession):
    # Refreshing the model alone doesn't change a compile. The workspace
    # identity captures task settings; the input index covers producer edits.
    rebuild_on_probe = False
    strategy = "gradle_native"
    operation_name = "gradle_joint_compile"

    def __init__(self, root, modules, target_module, build_java_home):
        super().__init__(root, modules, target_module, build_java_home)
        self.modules = modules
        self.output_report = self.root / "gradle-init" / "native-outputs.jsonl"
        self.deferred = list(dict.fromkeys(t for m in modules for t in m["native_compile"].get("deferredInputTasks", ())))
        self.fixed_inputs = len(self.producer_inputs)
        self._read_deferred_inputs()
        self._scopes = {}
        for module in modules:
            for label, settings in (("main", module), ("test", module.get("test_compiler"))):
                if not settings:
                    continue
                output = Path(module["output_directory" if label == "main" else "test_output_directory"])
                self._scopes[str(output)] = dict(
                    output=self._outputs[output], scope=label, module_path=self.runtime_classpath(settings.get("module_path", ())),
                    resources=self.runtime_classpath(module["native_compile"].get(label + "_patches", ())),
                    module_name=settings.get("module_name"), patched_module_name=settings.get("patch_module"),
                )

    @property
    def module_metadata(self):
        # A versioned descriptor inside an exploded classpath directory is not
        # a named module. Only a root descriptor belongs on the module path.
        return {key: dict(module_name=scope["module_name"] if (scope["output"] / "module-info.class").is_file() else None,
                          patched_module_name=scope["patched_module_name"])
                for key, scope in self._scopes.items() if scope["module_name"] or scope["patched_module_name"]}

    def module_runtime_scopes(self):
        return self._scopes

    def output_packages(self, output):
        prefix = output.name + "/"
        return {p[len(prefix):].rsplit("/", 1)[0].replace("/", ".") for p in self.digests
                if p.startswith(prefix) and p.endswith(".class") and "/" in p[len(prefix):]
                and not p[len(prefix):].startswith("META-INF/")}

    def capture_runtime_module_packages(self):
        result = {}
        for k, info in self.module_metadata.items():
            if info["module_name"]:
                scope = self._scopes[k]
                roots = (scope["output"], *scope["resources"])
                packages = tuple(sorted(set().union(*(self.output_packages(root) for root in roots))))
                result.update((root, packages) for root in roots)
        return result

    def _read_deferred_inputs(self, *, required=False):
        del self.producer_inputs[self.fixed_inputs:]
        for i in range(len(self.deferred)):
            path = self.root / "gradle-init" / f"producer-{i}.json"
            if required or path.is_file():
                facts = json.loads(path.read_text(encoding="utf-8"))
                self.producer_inputs.extend(self._producer_specs(facts))

    def _build_outputs(self):
        if not self.output_report.is_file():
            return set()
        with self.output_report.open(encoding="utf-8") as report:
            return {Path(path) for line in report for path in json.loads(line)}

    def _committed_inputs(self, before):
        if self.deferred:
            self._read_deferred_inputs(required=True)
            # Capture newly discovered files without accepting concurrent edits
            # to sources that were already known when compilation started.
            for path, stamp in self._producer_stamps(self.producer_inputs[self.fixed_inputs:]):
                before.setdefault(path, stamp)
        return super()._committed_inputs(before)

    def _command(self, inputs):
        properties = [f"-Djolink.gradle.deferred.{i}={task}" for i, task in enumerate(self.deferred)]
        self.output_report.unlink(missing_ok=True)
        if self.resources or self.producer_inputs or self.deferred:
            properties.append("-Djolink.gradle.recordOutputs=true")
        tasks = (self.main_task,) if self.main_only else self.tasks
        prepared, command = gradle_task_command(self.root, self.directory,
            "test" if self.test_source_roots and not self.main_only else "runtime", tasks, properties)
        self.progress = GradleProgress(prepared)
        self.rewrite_marker = prepared.output_file.with_name("source-rewrite.txt")
        self.rewrite_marker.unlink(missing_ok=True)
        return command
