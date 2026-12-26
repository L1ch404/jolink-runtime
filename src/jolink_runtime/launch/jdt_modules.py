"""Multiple module projects sharing one persistent JavaBuilder workspace."""

from __future__ import annotations

import hashlib
import os
from functools import cached_property
from pathlib import Path

from .jdt_compile_session import (
    PersistentJdtCompileSession,
    discover_target_system_entries,
)
from .processor_path import write_processor_settings
from .source_selection import SourceSelection


def module_name(directory: str | Path, source_set: str = "") -> str:
    identity = os.path.normcase(str(Path(directory)))
    if source_set:
        identity += "\0" + source_set
    return (
        "module_"
        + hashlib.sha256(identity.encode()).hexdigest()[
            :12
        ]
    )


def compilation_modules(modules):
    """Only compiler arguments; this result is passed to ModuleCompileSession."""
    fields = {
        "module_root", "source_set", "source_roots", "test_source_roots", "source_patterns", "test_source_patterns",
        "output_directory", "test_output_directory", "classpath", "test_classpath",
        "source_encoding", "source_level", "target_level", "release_level", "target_java_home", "method_parameters",
        "processor_entries", "processor_names", "processor_options", "lombok_entries", "test_compiler",
        "generated_source_directory", "generation_stage",
        "processor_source_roots", "processor_output_roots", "processor_cache_files",
        "module_name", "module_descriptor", "module_path", "patch_module", "add_reads", "add_exports",
        "add_modules", "enable_preview",
    }
    return tuple(
        {
            key: {k: v for k, v in value.items() if k in fields}
            if key == "test_compiler" else value
            for key, value in module.items() if key in fields
        }
        for module in modules
    )


class RuntimeClasspath:
    """Aliases and resources belong to the consuming model, not the compiler layout."""

    def __init__(self, modules):
        self.aliases = {str(Path(alias)): str(Path(m["output_directory"]))
                        for m in modules for alias in m.get("artifact_aliases", ())}
        self.resources = {str(Path(m[output])): m.get(resources, ()) for m in modules
                          for output, resources in (("output_directory", "resource_roots"),
                                                    ("test_output_directory", "test_resource_roots"))
                          if output in m}

    def canonical(self, entry):
        key = str(Path(entry))
        return self.aliases.get(key, key)

    def resolve(self, entries, outputs, generated=None):
        generated = generated or {}
        result = []
        for entry in entries:
            key = self.canonical(entry)
            result.append(outputs.get(key) or generated.get(str(entry), Path(entry)))
            result.extend(generated.get(p, Path(p)) for p in self.resources.get(key, ())
                          if p in generated or Path(p).is_dir())
        return tuple(dict.fromkeys(result))


def main_projects(projects, target_name):
    """Follow compiler inputs, not projects used only by the runtime or tests."""
    owners = {p["output_directory"]: p for p in projects}
    selected = set()
    todo = [next(p for p in projects if p["name"] == target_name)]
    while todo:
        project = todo.pop()
        if project["name"] in selected:
            continue
        selected.add(project["name"])
        stage = project.get("generation_stage") or {}
        paths = (*project["classpath"], *project.get("module_path", ()),
                 *stage.get("compilers", {}).values())
        todo.extend(owners[path] for path in paths if path in owners)
    return selected


class ModuleCompileSession(PersistentJdtCompileSession):
    def __init__(
        self,
        *,
        modules: tuple[dict, ...],
        target_module: Path,
        split_tests: bool = False,
        runtime_modules=None,
        generation_java_home=None,
        **kwargs,
    ):
        super().__init__(**kwargs)
        self.split_tests = split_tests
        self.main_only = False
        self.tests_pending = False
        self.refresh_runtime_inputs(modules if runtime_modules is None else runtime_modules)
        self.target_name = module_name(target_module)
        self.private_project = self.root / "workspace"
        self.output_directory = self.private_project / self.target_name / "bin"
        self.test_output_directory = (
            self.private_project / (self.target_name + "_test") / "bin"
            if split_tests
            else self.private_project / self.target_name / "test-bin"
        )
        self._layout(modules)
        self.stages = None
        if generation_java_home:
            from .gradle_stages import GradleStages
            self.stages = GradleStages(self.root, self.projects, Path(generation_java_home), self.split_tests)

    def _layout(self, modules):
        self.modules = modules
        split_tests = self.split_tests
        self._module_destinations = {}
        self._outputs = {}
        self.projects = []
        for module in self.modules:
            name = module_name(module["module_root"], module.get("source_set", ""))
            self.projects.append(
                {
                    **module,
                    "name": name,
                    "test_source_roots": []
                    if split_tests
                    else module.get("test_source_roots", ()),
                }
            )
            if split_tests and (module.get("test_source_roots") or module.get("test_compiler", {}).get("generation_stage")):
                self.projects.append(
                    {
                        **module,
                        "classpath": [
                            module["output_directory"],
                            *module["classpath"],
                            *module.get("test_classpath", ()),
                        ],
                        # A test compiler can inherit processor options but
                        # never the production CLASS_OUTPUT resource view.
                        "processor_output_roots": (),
                        "processor_cache_files": {},
                        "generation_stage": None,
                        **module.get("test_compiler", {}),
                        "name": name + "_test",
                        "scope": "test",
                        "source_patterns": module.get("test_source_patterns", {}),
                        "source_roots": module["test_source_roots"],
                        "test_source_roots": [],
                        "output_directory": module["test_output_directory"],
                    }
                )
        for module in self.projects:
            name = module["name"]
            destination = self.private_project / name
            for field, leaf in (
                ("source_roots", "src"),
                ("test_source_roots", "test-src"),
            ):
                for source in module.get(field, ()):
                    patterns = module.get(
                        "source_patterns" if field == "source_roots" else "test_source_patterns", {}
                    )
                    self._module_destinations.setdefault(Path(source), {})[destination / leaf] = (
                        module["source_encoding"], SourceSelection(patterns) if patterns else None
                    )
            self._outputs[str(Path(module["output_directory"]))] = destination / "bin"
            if not split_tests and "test_output_directory" in module:
                self._outputs[str(Path(module["test_output_directory"]))] = (
                    destination / "test-bin"
                )

    def _reset_test_index(self):
        main = {p["name"] for p in self.projects if p.get("scope") != "test"}
        for source, mirror in list(self._source_map.items()):
            if mirror.relative_to(self.private_project).parts[0] not in main:
                del self._source_map[source]
                self._source_stamps.pop(source, None)
        self.tests_pending = True

    def attach_tests(self, options):
        """Main inputs match. Add or replace only the test projects in this Worker."""
        with self._operation_lock:
            self._layout(tuple(options["modules"].values()))
            self.test_source_roots = tuple(map(Path, options["test_source_roots"]))
            self._write_modules()
            frame = self._client.command("REFRESH_TESTS")
            self._worker_ready_frame["module_metadata"] = frame["module_metadata"]
            self._reset_test_index()
            self._lombok.generated_roots = self._generated_source_origins()
            self._processor_inputs.configure(self._processor_input_scopes())
            self._configure_processor_resources(self._client)
            self.save_source_index()

    def _restore_persisted_source_map(self):
        super()._restore_persisted_source_map()
        if self.refresh_tests:
            self._reset_test_index()
            self._write_modules()

    @cached_property
    def _main_projects(self):
        return main_projects(self.projects, self.target_name)

    def workspace_source_changes(self):
        changes = super().workspace_source_changes()
        if not self.main_only or not changes:
            return changes
        roots = tuple(root for root, destinations in self._module_destinations.items()
                      if any(dest.parent.name in self._main_projects for dest in destinations))
        return tuple(p for p in changes if any(p.is_relative_to(root) for root in roots))

    @property
    def generation_pending(self):
        if (self.working_compile_state == "failed" if self.main_only else self.tests_pending):
            return True
        return self.stages is not None and self.stages.pending(self._main_projects if self.main_only else None)

    def _build_frame(self, client, kind, touched_sources):
        # Keep the full project graph open. Only restrict the JavaBuilder batch,
        # not the workspace identity or the source index.
        selected = self._main_projects if self.main_only else None
        self.tests_pending = selected is not None and len(selected) < len(self.projects)
        if self.stages:
            return self.stages.build(client, kind, touched_sources, super()._build_frame,
                                     selected=selected)
        batch = ""
        if selected:
            batch = "\t@" + ",".join(sorted(selected))
        return super()._build_frame(client, kind, touched_sources, batch)

    def interrupt(self, reason="JDT_SESSION_INTERRUPTED"):
        if self.stages:
            self.stages.close()
        super().interrupt(reason)

    def refresh_runtime_inputs(self, modules):
        self._runtime = RuntimeClasspath(modules)

    def _ensure_source_directories(self):
        for module in self.projects:
            (self.private_project / module["name"] / "src").mkdir(
                parents=True, exist_ok=True
            )

    def _materialize_sources(self):
        for source, baseline, destination, encoding in self._source_locations():
            self._materialize_source_group(
                source_roots=(source,), baseline_roots=(baseline,),
                destination_root=destination, encoding=encoding,
            )
        self._ensure_source_directories()

    def _source_locations(self):
        for root, targets in self._module_destinations.items():
            for destination, (encoding, _) in targets.items():
                yield root, root, destination, encoding

    def workspace_source_roots(self):
        return tuple(self._module_destinations)

    def _processor_input_scopes(self):
        return {self.private_project / project["name"]: {
                    key: value for key, value in project.get("processor_options", {}).items()
                    if key not in project.get("processor_cache_files", {})
                }
                for project in self.projects if project.get("processor_entries")}

    def _processor_resource_scopes(self):
        return {
            self.private_project / project["name"]: (
                project["source_roots"] if project.get("processor_source_roots") is None
                else project["processor_source_roots"],
                project.get("processor_output_roots", ()),
            )
            for project in self.projects if project.get("processor_entries")
        }

    def _generated_source_origins(self):
        return {self.private_project / project["name"] / ".apt_generated":
                    Path(project["generated_source_directory"]).resolve(strict=False)
                for project in self.projects
                if project.get("generated_source_directory") and project.get("processor_entries")}

    def _source_included(self, source, root, destination=None):
        # Scan a shared root once, but mirror a file only for the selecting project.
        targets = self._module_destinations[root]
        if destination is not None or len(targets) == 1:
            selection = targets[destination or next(iter(targets))][1]
            return selection is None or selection.accepts(source.relative_to(root).as_posix())
        return any(s is None or s.accepts(source.relative_to(root).as_posix()) for _, s in targets.values())

    def class_file(self, relative):
        name, path = relative.split("/", 1)
        return path, self.private_project / name / "bin" / path

    def runtime_classpath(self, entries):
        return self._runtime.resolve(entries, self._outputs, self.stages.paths if self.stages else None)

    def module_runtime_scopes(self):
        return {project["name"]: {
            "output": self._outputs[str(Path(project["output_directory"]))],
            "module_path": tuple(self._outputs.get(self._runtime.canonical(p), Path(p))
                                 for p in project.get("module_path", ())),
            "resources": tuple(Path(p) for p in self._runtime.resources.get(str(Path(project["output_directory"])), ())),
            "scope": project.get("scope", "main"),
        } for project in self.projects}

    def _prepare_worker_command(self):
        # Reuse the existing JVM command/configuration materialization once.
        command = super()._prepare_worker_command()
        return [*command, "--modules-file", str(self._write_modules())]

    def _write_modules(self):
        generated = self.stages.paths if self.stages else {}
        if self.stages:
            for name in self.stages.stages:
                (self.private_project / name / "generated-src").mkdir(parents=True, exist_ok=True)
        for path in generated.values():
            path.mkdir(parents=True, exist_ok=True)
        properties = []
        names = {str(Path(m["output_directory"])): m["name"] for m in self.projects}
        test_outputs = {
            str(Path(m["test_output_directory"])): m["name"] for m in self.projects
            if "test_output_directory" in m
        }
        properties.append("modules=" + ",".join(m["name"] for m in self.projects))
        for module in self.projects:
            name = module["name"]

            def write_paths(suffix, paths, name=name):
                path = self.root / (name + suffix)
                path.write_text(
                    "".join(str(item) + "\n" for item in paths), encoding="utf-8"
                )
                return path.as_posix()

            target_level = module.get("target_level") or module["source_level"]
            entries = list(
                discover_target_system_entries(
                    Path(module["target_java_home"]), target_level
                )
            )
            for entry in module["classpath"]:
                local = names.get(str(Path(entry)))
                if entry in generated:
                    entries.append("workspace:/" + generated[entry].relative_to(self.private_project).as_posix())
                else:
                    entries.append("project:" + local if local else entry)
            prefix = name + "."
            if module.get("enable_preview"):
                properties.append(prefix + "enable_preview=true")
            for field in ("module_path", "add_reads", "add_exports", "add_modules"):
                values = module.get(field, ())
                if field == "module_path":
                    values = ["project:" + names[str(Path(p))] if str(Path(p)) in names else str(p) for p in values]
                if values:
                    properties.append(prefix + field + "=" + write_paths("." + field + ".txt", values))
            if module.get("patch_module"):
                properties.append(prefix + "patch_module=" + module["patch_module"])
            properties.extend(
                (
                    prefix + "classpath=" + write_paths(".classpath.txt", entries),
                    prefix + "encoding=" + module["source_encoding"],
                    prefix + "level=" + str(module["source_level"]),
                    prefix + "target_level=" + str(target_level),
                    prefix + "scope=" + module.get("scope", "main"),
                    prefix
                    + "parameters="
                    + str(module.get("method_parameters", False)).lower(),
                )
            )
            if module.get("release_level") is not None:
                properties.append(prefix + "release=true")
            if module.get("processor_entries"):
                properties.append(
                    prefix
                    + "processors="
                    + write_paths(".processors.txt", module["processor_entries"])
                )
            if module.get("processor_names") or module.get("processor_options"):
                options = dict(module.get("processor_options", {}))
                for key, relative in module.get("processor_cache_files", {}).items():
                    path = self.root / "apt-cache" / name / relative
                    path.parent.mkdir(parents=True, exist_ok=True)
                    options[key] = str(path)
                settings = write_processor_settings(
                    self.root / (name + ".apt.properties"),
                    module.get("processor_names", ()),
                    options,
                )
                properties.append(prefix + "apt_settings=" + settings.as_posix())
            if module.get("test_source_roots"):
                test_entries = [
                    "project-tests:" + test_outputs[str(Path(p))]
                    if str(Path(p)) in test_outputs
                    else "project:" + names[str(Path(p))]
                    if str(Path(p)) in names
                    else p
                    for p in module.get("test_classpath", ())
                ]
                properties.append(
                    prefix + "tests=" + write_paths(".tests.txt", test_entries)
                )
        spec = self.root / "modules.properties"
        spec.write_text("\n".join(properties) + "\n", encoding="utf-8")
        return spec
