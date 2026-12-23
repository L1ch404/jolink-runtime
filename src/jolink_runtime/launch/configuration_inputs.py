"""Shared file/directory inputs for the existing Build World caches."""

import hashlib
import json
import logging
from functools import lru_cache
import os
import re
from stat import S_ISREG
import xml.etree.ElementTree as ET
from pathlib import Path

from ..core.diagnostic_logging import log_diagnostic
from .maven_reactor import maven_build_root
from .source_selection import selected_files


def changed_input_basenames(before, after, *, limit: int = 4) -> list[str]:
    """Return basenames of changed configuration files only, never full local paths."""
    left = before if isinstance(before, dict) else {}
    right = after if isinstance(after, dict) else {}
    return [Path(key).name for key in sorted(set(left) | set(right)) if left.get(key) != right.get(key)][:limit]


def changed_env_names(before, after, *, limit: int = 4) -> list[str]:
    """Return names of changed environment variables only, never their values."""
    left = before if isinstance(before, dict) else {}
    right = after if isinstance(after, dict) else {}
    return [key for key in sorted(set(left) | set(right)) if left.get(key) != right.get(key)][:limit]


def log_probe_cache_miss(logger: logging.Logger, event: str, build_system: str, reason: str, detail=None) -> None:
    """Emit one lazy INFO record for a Probe cache miss without paths or secret values."""
    log_diagnostic(
        logger, logging.INFO,
        "%s build_system=%s reason=%s detail=%s",
        event, build_system, reason,
        lambda: json.dumps(detail() if callable(detail) else detail, ensure_ascii=True),
    )


def environment_input_stamps(names) -> dict[str, str]:
    """Compare build inputs without persisting the contents of environment variables."""
    return {name: hashlib.sha256(os.environ[name].encode()).hexdigest()
            if name in os.environ else "unset" for name in names}


def maven_environment_references(paths):
    """Capture Maven env expressions from small configuration inputs, not all OS env."""
    names = {"MAVEN_ARGS", "MAVEN_OPTS", "JAVA_TOOL_OPTIONS", "JDK_JAVA_OPTIONS"}
    for path in paths:
        path = Path(path)
        if path.is_file():
            names.update(re.findall(r"\$\{env\.([^}]+)\}", path.read_text(encoding="utf-8", errors="replace")))
    return tuple(sorted(names))


def maven_configuration_files(project, additional=()):
    """Small Maven inputs, including parent chains of Probe-discovered modules.

    Do not scan sources, artifacts or the repository. Maven still resolves
    profiles/properties; additional inputs supply its selected module POMs.
    """
    project = Path(project).resolve(strict=False)
    build_root = maven_build_root(project)
    pending = [project / "pom.xml", build_root / "pom.xml", *(Path(p) for p in additional)]
    found = {}
    while pending:
        path = pending.pop().resolve(strict=False)
        if path in found:
            continue
        found[path] = None
        if path.suffix not in {".xml", ".pom"} or not path.is_file():
            continue
        try:
            root = ET.parse(path).getroot()
        except ET.ParseError:
            continue  # Keep its hash; Maven will report malformed configuration.
        if root.tag.rsplit("}", 1)[-1] != "project":
            continue
        for module in root.findall("./{*}modules/{*}module"):
            if module.text and "${" not in module.text:
                pending.append(path.parent / module.text.strip() / "pom.xml")
        parent = root.find("{*}parent")
        if parent is not None:
            relative = parent.find("{*}relativePath")
            value = "../pom.xml" if relative is None else (relative.text or "").strip()
            if value and "${" not in value:
                parent_path = path.parent / value
                pending.append(
                    parent_path / "pom.xml" if parent_path.is_dir() else parent_path
                )
    for name in ("maven.config", "jvm.config", "extensions.xml"):
        found[project / ".mvn" / name] = None
        found[build_root / ".mvn" / name] = None
    return tuple(found)


def build_configuration_stamps(project, build_system, inputs):
    files = (
        maven_configuration_files(project, inputs)
        if build_system == "maven"
        else inputs
    )
    return configuration_file_stamps(files, gradle=build_system == "gradle")


def gradle_directory_files(directory):
    """Read gradle/ configuration, not a nested Gradle project's own runtime outputs."""
    for root, dirs, files in os.walk(directory):
        if not {"settings.gradle", "settings.gradle.kts", "build.gradle", "build.gradle.kts"}.isdisjoint(files):
            dirs[:] = (d for d in dirs if d not in {".gradle", ".kotlin", "build"})
        for name in files:
            file = Path(root) / name
            if file.is_file():
                yield file


def expand_configuration_inputs(paths, *, gradle=False):
    for value in paths:
        path = Path(value)
        yield path
        if path.is_dir():
            if gradle and path.name == "gradle":
                yield from sorted(gradle_directory_files(path))
            elif gradle and path.name == "init.d":
                yield from sorted(item for item in path.iterdir()
                                  if item.name.endswith((".gradle", ".gradle.kts")) and item.is_file())
            else:
                yield from sorted(item for item in path.rglob("*") if item.is_file())


def configuration_file_stamps(paths, *, gradle=False):
    return {
        str(path): hashlib.sha256(path.read_bytes()).hexdigest()
        if path.is_file()
        else "directory"
        if path.is_dir()
        else "missing"
        for path in expand_configuration_inputs(paths, gradle=gradle)
    }


@lru_cache(maxsize=256)
def _named_output_digest(path, observed_stat):
    # The key is the observed file identity, not just the pathname. Ordinary
    # resources and directories never enter this cache.
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def generated_java_roots(modules):
    """Track generated Java by content when a sibling build can recreate it."""
    roots = set()
    for module in modules:
        sources = (*module.get("source_roots", ()), *module.get("test_source_roots", ()))
        if build := module.get("build_directory"):
            roots.update(Path(s) for s in sources if Path(s).is_relative_to(build))
        for output in module.get("native_compile", {}).get("extraGeneratedPaths", ()):
            path = Path(output)
            if any(path.is_relative_to(s) or Path(s).is_relative_to(path) for s in sources):
                roots.add(path)
    return frozenset(roots)


def is_generated_java(path, source_roots):
    return bool(source_roots) and path.suffix == ".java" and (
        path in source_roots or not source_roots.isdisjoint(path.parents)
    )


def preparation_stamps(paths, roots=(), resource_sets=(), named_outputs=(), baseline=None, generated_roots=()):
    """Only read contents for new or restamped outputs in the existing input scan."""
    result = {}
    named = set(map(str, named_outputs))
    generated = set(map(Path, generated_roots))
    for path in expand_configuration_inputs(dict.fromkeys(paths)):
        try:
            stat = path.stat()
            name = str(path)
            if S_ISREG(stat.st_mode) and (name in named or is_generated_java(path, generated)):
                observed = [stat.st_mtime_ns, stat.st_size, stat.st_ctime_ns, stat.st_dev, stat.st_ino]
                old = (baseline or {}).get(name)
                if isinstance(old, dict) and old.get("stat") == observed:
                    result[name] = old
                else:
                    digest = _named_output_digest(path, tuple(observed))
                    if isinstance(old, dict) and old.get("sha256") == digest:
                        # Only advance the stat hint after verifying identical bytes.
                        # Large regenerated trees can exceed the digest LRU.
                        old["stat"] = observed
                        result[name] = old
                    else:
                        result[name] = {"stat": observed, "sha256": digest}
            else:
                result[name] = [stat.st_mtime_ns, stat.st_size] if S_ISREG(stat.st_mode) else "directory"
        except FileNotFoundError:
            result[str(path)] = "missing"
    result.update({"root:" + str(path): Path(path).is_dir() for path in roots})
    for resource in resource_sets:
        root = Path(resource["directory"])
        for path in selected_files(root, resource, tuple(map(Path, resource.get("excluded_outputs", ())))):
            stat = path.stat()
            # A generated resource may also be an explicitly observed output.
            # Preserve that content-aware comparison over the broad resource tree.
            result.setdefault(str(path), [stat.st_mtime_ns, stat.st_size])
    return result


def module_preparation_fields(modules):
    """The same preparation selections feed launch and Fast Test caches."""
    result = {key: tuple(dict.fromkeys(Path(p) for module in modules for p in module.get(key, ())))
              for key in ("preparation_inputs", "preparation_roots", "preparation_named_outputs")}
    result["preparation_resource_sets"] = tuple(r for module in modules for r in module.get("preparation_resource_sets", ()))
    result["preparation_generated_roots"] = tuple(sorted(generated_java_roots(modules)))
    return result


def plan_preparation_stamps(plan):
    return preparation_stamps(
        plan.preparation_inputs, plan.preparation_roots, plan.preparation_resource_sets,
        getattr(plan, "preparation_named_outputs", ()), getattr(plan, "preparation_baseline", None),
        getattr(plan, "preparation_generated_roots", ()),
    )
