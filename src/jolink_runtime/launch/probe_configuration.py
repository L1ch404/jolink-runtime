"""Keep a cold Probe's known configuration baseline with the model it produced."""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from pathlib import Path

from . import compile_observation as observation
from .configuration_inputs import build_configuration_stamps


class ProbeConfigurationChanged(RuntimeError):
    error_code = "BUILD_CONFIGURATION_CHANGED"
    retryable = True
    suggested_next_step = "Wait for build configuration edits to finish, then retry the same request."

    def __init__(self, changed_files):
        super().__init__("Build configuration changed while the Probe was running.")
        self.context = {
            "retryable": self.retryable,
            "changed_configuration_files": list(changed_files),
            "suggested_next_step": self.suggested_next_step,
        }


def _file_version(path):
    try:
        stat = Path(path).stat()
    except (FileNotFoundError, NotADirectoryError):
        return None
    return stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns


@dataclass(frozen=True)
class ProbeConfiguration:
    project: Path
    build_system: str
    inputs: tuple[Path, ...]
    _before: dict[str, str] = field(repr=False)
    _maven_versions: dict[str, tuple[int, ...] | None] = field(default_factory=dict, repr=False)

    @classmethod
    def capture(cls, project, build_system, inputs):
        project = Path(project).resolve(strict=False)
        inputs = tuple(dict.fromkeys(Path(path).resolve(strict=False) for path in inputs))
        before = build_configuration_stamps(project, build_system, inputs)
        # Taken for a Maven Probe, not on the warm path. An edit-and-restore
        # can leave the same bytes but a different file version.
        versions = {}
        if build_system == "maven":
            versions = {path: _file_version(path) for path, stamp in before.items()
                        if stamp not in {"missing", "directory"}}
        return cls(project, build_system, inputs, before, versions)

    def check(self, *, native_sources=()):
        current = build_configuration_stamps(self.project, self.build_system, self.inputs)
        changed = sorted(path for path in self._before.keys() | current.keys()
                         if not any(Path(path).is_relative_to(root) for root in native_sources)
                         and self._before.get(path) != current.get(path))
        if changed:
            raise ProbeConfigurationChanged(changed)

    def finish(self, final_inputs, *, native=()):
        """Keep the original Python/native observations with their resolved model.

        Native Probes supply input observations unavailable before discovery.
        Final-only inputs without such evidence still have a post-Probe baseline,
        not a claim of an atomic snapshot across arbitrary build extensions.
        """
        observed = {}
        changed = set()
        source_roots = []
        for model in native:
            # Maven's retained "original" Model may already be normalized. Only
            # discount that signal for files observed before invocation; native
            # vs final digest and pre-invocation checks still run below.
            mismatches = set(model.get("configurationModelMismatches", ()))
            stamps = model.get("configurationStamps", {})
            for path in model.get("configurationChanges", ()):
                if (path in mismatches and self._maven_versions.get(path) is not None
                        and self._before[path] == stamps.get(path)
                        and self._maven_versions[path] == _file_version(path)):
                    continue
                changed.add(path)
            source_roots.extend(Path(path) for path in model.get("configurationSourceDirectories", ()))
            for path, stamp in stamps.items():
                if path in observed and observed[path] != stamp:
                    changed.add(path)
                observed.setdefault(path, stamp)
        # Config scripts can generate build-logic SourceSet inputs before their
        # native compiler consumes them. All other known config keeps the
        # pre-invocation check too (e.g. settings copied before Probe startup).
        self.check(native_sources=source_roots)
        final_inputs = (*final_inputs, *(Path(path) for path in observed))
        final = build_configuration_stamps(self.project, self.build_system, final_inputs)
        changed.update(path for path, stamp in observed.items() if final.get(path) != stamp)
        directories = [Path(path) for path, stamp in observed.items() if stamp == "directory"]
        if directories:
            def files(values):
                return {Path(path).resolve(strict=False) for path, stamp in values.items()
                        if stamp not in {"directory", "missing"}}
            changed.update(str(path) for path in files(observed) ^ files(final)
                           if any(path.is_relative_to(root) for root in directories))
        if changed:
            raise ProbeConfigurationChanged(sorted(changed))
        final.update(observed)
        final.update((path, value) for path, value in self._before.items() if path in final
                     and not any(Path(path).is_relative_to(root) for root in source_roots))
        return final

    def bind(self, model, *, native=(), modules=None):
        """Both launch and tests retain newly discovered paths and their baseline."""
        native = tuple(native)
        inputs = tuple(dict.fromkeys((*model.configuration_inputs,
            *(Path(path) for item in native for path in item.get("configurationStamps", {})))))
        facts = observation.probe_facts(model, model.modules if modules is None else modules,
                                        native[0] if native else {}, self.build_system)
        return replace(model, configuration_inputs=inputs, compile_environment=facts,
                       configuration_stamps=self.finish(inputs, native=native))


def recorded_probe_inputs(cache_path, key, schema):
    """An older cache may contribute paths but not a compiler choice."""
    try:
        raw = json.loads(Path(cache_path).read_text(encoding="utf-8"))
        values = raw.get(key) if isinstance(raw, dict) else None
        paths = tuple(Path(name) for name in values if Path(name).is_absolute()) if isinstance(values, dict) else ()
        if raw.get("schema") == schema:
            plan = raw.get("world") or raw.get("jdt_plan") or {}
            return paths, plan.get("backend_selection")
        return paths, None
    except (OSError, ValueError, TypeError, AttributeError):
        return (), None
