"""Gradle generation between batches of one persistent JDT workspace."""
import json
import logging
import os
import time
import uuid
from graphlib import TopologicalSorter
from pathlib import Path

from .build_log import redacted_build_log_tail
from .contracts import BuildOperationSpec
from .gradle_probe import gradle_task_command
from .java_source_layout import source_relative_path
from .jdt_compile_session import JdtCompileError
from .jdt_workspace_store import _atomic_json
from .process_supervisor import AttemptToken, ProcessSupervisor
from .source_selection import SourceSelection, selected_files

logger = logging.getLogger(__name__)


def compilation_batches(projects):
    """Only a generator creates a barrier. JDT orders ordinary dependencies."""
    owners = {p["output_directory"]: p["name"] for p in projects}
    parents = {}
    for project in projects:
        name = project["name"]
        edges = {owners[path]: 0 for path in project["classpath"] if path in owners and owners[path] != name}
        if stage := project.get("generation_stage"):
            edges.update({owners[path]: 1 for path in stage["compilers"].values()})
        parents[name] = edges
    ranks = {}
    for name in TopologicalSorter(parents).static_order():
        ranks[name] = max((ranks[p] + cost for p, cost in parents[name].items()), default=0)
    return [[p for p in projects if ranks[p["name"]] == rank] for rank in sorted(set(ranks.values()))]


class GradleStages:
    def __init__(self, root, projects, home, tests):
        self.root = root
        self.home = home
        self.scope = "test" if tests else "runtime"
        self.batches = compilation_batches(projects)
        self.owners = {p["output_directory"]: p["name"] for p in projects}
        self.stages = {p["name"]: p["generation_stage"] for p in projects if p.get("generation_stage")}
        self.paths = {}
        for name, plan in self.stages.items():
            for i, path in enumerate(plan["outputs"]):
                if path not in plan["sources"]:
                    self.paths[path] = root / "workspace" / name / ("generated-out-" + str(i))
        self.excluded = set(map(Path, self.owners)) | {Path(p) for s in self.stages.values() for p in s["outputs"]}
        self.supervisor = ProcessSupervisor()
        self.owner = AttemptToken(uuid.uuid4().hex, 1)
        self.index = root / "generation.json"
        self.previous = json.loads(self.index.read_bytes()) if self.index.exists() else {}

    def close(self):
        self.supervisor.close(deadline=time.monotonic() + 5)

    def _inputs(self, stage):
        result = {}
        specs = [*stage["extraInputTrees"], *({"directory": f} for f in stage["extraInputFiles"])]
        for spec in specs:
            root = Path(spec["directory"])
            if root in self.excluded or not self.excluded.isdisjoint(root.parents):
                continue
            for file in selected_files(root, spec, self.excluded):
                stat = file.stat()
                result[str(file)] = [stat.st_mtime_ns, stat.st_size]
        return result

    def pending(self, selected=None):
        return any(self.previous.get(name) != self._inputs(stage) for name, stage in self.stages.items()
                   if selected is None or name in selected)

    def _execute(self, plan, name):
        directory = Path(plan["root"])
        bindings = [f"-Djolink.gradle.stage.{i}={task}={self.root / 'workspace' / self.owners[output] / 'bin'}"
                    for i, (task, output) in enumerate(plan["compilers"].items())]
        _, command = gradle_task_command(self.root, directory, self.scope, plan["tasks"], bindings)
        log = self.root / (name + ".generate.log")
        log.unlink(missing_ok=True)
        spec = BuildOperationSpec(
            argv=command,
            cwd=directory, output_capture=log, operation_name="gradle_generate", timeout_seconds=900,
            max_output_bytes=16 * 1024 * 1024,
            environment={"JAVA_HOME": str(self.home), "PATH": str(self.home / "bin") + os.pathsep + os.environ.get("PATH", "")},
        )
        logger.info("gradle.generation.run project=%s tasks=%s log=%s", name, plan["tasks"], log)
        result = self.supervisor.run(spec, owner=self.owner)
        if not result.succeeded:
            # An edited compiler input may already be saved in the source
            # index. Don't accept the old generator outputs on reopen.
            self.index.unlink(missing_ok=True)
            raise JdtCompileError("GRADLE_GENERATION_FAILED", "Gradle generation failed after Java compilation.",
                                  context={"compile_log": str(log), "return_code": result.return_code,
                                           "diagnostics": [{"message": "\n".join(redacted_build_log_tail(log))}]})

    def _mirror(self, project):
        name = project["name"]
        plan = self.stages[name]
        generated = self.root / "workspace" / name / "generated-src"
        mirrors = {generated: {}}
        trees = ([{"directory": root} for root in plan["sources"]]
                 if plan["tasks"] else plan["extraInputTrees"])
        patterns = SourceSelection(project.get("source_patterns", {}))
        for tree in trees:
            source = Path(tree["directory"])
            for file in selected_files(source, tree):
                if file.suffix == ".java" and (not plan["tasks"] or patterns.accepts(file.relative_to(source).as_posix())):
                    data = file.read_bytes()
                    rel = source_relative_path(data, file.name, project["source_encoding"]) or file.relative_to(source)
                    if rel in mirrors[generated] and mirrors[generated][rel] != data:
                        raise JdtCompileError("GRADLE_GENERATION_FAILED", "Generated source paths collide.")
                    mirrors[generated][rel] = data
        for path in plan["outputs"]:
            if path in self.paths:
                mirrors[self.paths[path]] = {file.relative_to(path): file.read_bytes()
                                             for file in Path(path).rglob("*") if file.is_file()}
        touched = []
        runtime_changed = False
        for dest, files in mirrors.items():
            old = {p.relative_to(dest) for p in dest.rglob("*") if p.is_file()}
            for rel in old | files.keys():
                target = dest / rel
                if rel not in files:
                    target.unlink()
                elif rel in old and files[rel] == target.read_bytes():
                    continue
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(files[rel])
                if dest == generated:
                    touched.append(target.relative_to(self.root / "workspace").as_posix())
                else:
                    runtime_changed = True
        return touched, runtime_changed

    def build(self, client, kind, touched, submit, *, selected=None):
        frames = []
        changed = set()
        for batch in self.batches:
            if selected is not None:
                batch = [p for p in batch if p["name"] in selected]
                if not batch:
                    continue
            names = {p["name"] for p in batch}
            paths = [p for p in touched if p.partition("/")[0] in names]
            resources = []
            for project in batch:
                name = project["name"]
                plan = self.stages.get(name)
                if not plan:
                    continue
                inputs = self._inputs(plan)
                upstream = {self.owners[path] for path in plan["compilers"].values()}
                if kind == "FULL" or changed & upstream or self.previous.get(name) != inputs:
                    if plan["tasks"]:
                        self._execute(plan, name)
                    generated, runtime_changed = self._mirror(project)
                    paths.extend(generated)
                    if runtime_changed:
                        resources.append(name + "/generated-resources")
                    self.previous[name] = inputs
            selector = "\t@" + ("+" if frames else "") + ",".join(sorted(names))
            frame = submit(client, kind, paths, selector)
            if not frame.get("operation_ok"):
                return frame
            frame["changed_resources"].extend(resources)
            frames.append(frame)
            for field in ("changed_classes", "deleted_classes", "changed_resources", "deleted_resources"):
                changed.update(path.partition("/")[0] for path in frame[field])
            if not frame.get("compile_ok"):
                logger.debug("gradle.generation.diagnostics %s", frame.get("diagnostics"))
                # An upstream compilation can change some files even when
                # another file fails. Revisit unbuilt stages on recovery.
                self.previous.clear()
                break
        _atomic_json(self.index, self.previous)
        result = dict(frames[-1])
        for key in ("changed_classes", "deleted_classes", "changed_resources", "deleted_resources",
                    "compiled_source_units", "deleted_source_units"):
            result[key] = [item for f in frames for item in f[key]]
        for key in ("elapsed_ms", "diagnostics_ms"):
            result[key] = sum(f[key] for f in frames)
        observed = {f["actual_build_kind"] for f in frames}
        result["actual_build_kind"] = next((k for k in ("FULL", "INCREMENTAL") if k in observed), None)
        result["build_diagnostics"] = dict(result["build_diagnostics"],
            decisions=[d for f in frames for d in f["build_diagnostics"].get("decisions", ())])
        return result
