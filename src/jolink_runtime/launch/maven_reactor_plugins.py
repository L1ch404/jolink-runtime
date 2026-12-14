"""Prepare reactor-local Maven build plugins before Maven plans the consuming goals."""

from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path
import shutil
from dataclasses import replace
from tempfile import TemporaryDirectory
import time

from .build_log import redacted_build_log_tail
from .configuration_inputs import configuration_file_stamps
from .jdt_workspace_store import jolink_cache_root
from .maven_probe import MavenProbeError, ProductMavenProbe

logger = logging.getLogger(__name__)


def repository_arguments(repository, plugins=None, legacy=False):
    if not plugins:
        return ("-Dmaven.repo.local=" + str(repository),)
    return ("-Dmaven.repo.local=" + str(plugins),
            "-Daether.offline.protocols=file" if legacy else "-Dmaven.repo.local.tail=" + str(repository))


def add_local_fallback(settings, repository):
    # Maven < 3.9 has no chained local repository manager. Let it resolve
    # artifacts from the user's existing repository even in offline mode.
    ProductMavenProbe._create_settings(source_settings=settings, destination=settings,
        repository_root=Path(repository), repository_id="jolink-plugin-inputs", local_dependencies=True)


def _stage(root, paths, destination):
    # Selectors and parent relativePaths must see the original reactor layout,
    # but plugin build steps should never rewrite the developer's sources.
    for source in paths:
        if not source.exists():
            continue
        dest = destination / source.relative_to(root)
        if source.is_dir():
            shutil.copytree(source, dest, dirs_exist_ok=True)
        else:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, dest)


def _prepare(request, spec, run, maven, repository, profiles, offline, settings):
    poms = [Path(p) for p in request["poms"]]
    paths = {Path(p) for p in request["inputs"]} | {spec.cwd / ".mvn"}
    inputs = sorted(p for p in paths if paths.isdisjoint(p.parents))
    base = Path(os.path.commonpath([spec.cwd, *poms]))
    legacy = not request["chainedRepository"]
    if legacy:
        add_local_fallback(settings, repository)
    # The digest is computed only during a cold Probe, not on source edits.
    key = [spec.environment.get("JAVA_HOME"), maven, request["mavenVersion"], profiles, str(repository),
           hashlib.sha256(settings.read_bytes()).hexdigest(), request["projects"],
           configuration_file_stamps(inputs)]
    revision = hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()
    cache = jolink_cache_root() / "maven-plugins"
    private = cache / revision
    artifacts = [private / p for p in request["artifacts"]]
    projects = ",".join(request["projects"])
    if all(p.is_file() for p in artifacts):
        logger.info("maven.plugin.reused projects=%s", projects)
    else:
        logger.info("maven.plugin.build projects=%s", projects)
        cache.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=cache) as tmp:
            tree = Path(tmp) / "work"
            work = tree / spec.cwd.relative_to(base)
            head = Path(tmp) / "repository"
            _stage(base, [*poms, *inputs], tree)
            command = (*maven, "--batch-mode", "-f", str(work / "pom.xml"), "-s", str(settings),
                       *repository_arguments(repository, head, legacy), *(("--offline",) if offline else ()),
                       *(("-P", ",".join(profiles)) if profiles else ()),
                       "-pl", projects, "-am", "-DskipTests", "-Dmaven.javadoc.skip=true", "-Dgpg.skip=true", "install")
            result = run(replace(spec, argv=command, cwd=work, operation_name="maven_plugin_bootstrap"))
            if not result.succeeded:
                if result.timed_out or result.output_limit_exceeded or result.cancelled:
                    return result
                raise MavenProbeError("MAVEN_PLUGIN_BOOTSTRAP_FAILED",
                    f"Maven could not prepare local build tools: {projects}.",
                    context={"plugin_projects": request["projects"],
                             "bootstrap_log_tail": redacted_build_log_tail(spec.output_capture)})
            if not all((head / p).is_file() for p in request["artifacts"]):
                raise MavenProbeError("MAVEN_PLUGIN_BOOTSTRAP_FAILED",
                                      f"Maven did not install the reactor plugin inputs for {projects}.")
            if not private.exists():
                head.rename(private)
            else:
                shutil.copytree(head, private, dirs_exist_ok=True)
    return {"repository": str(private), "legacy": legacy, "inputs": list(map(str, inputs)),
            "artifacts": list(map(str, artifacts))}


def run_reactor_probe(prepared, spec, run, *, maven, repository, profiles, offline):
    """Only a reactor containing an active local plugin needs a second pass."""
    request = prepared.output_directory / "reactor-plugins.json"
    ready = prepared.output_directory / "reactor-plugins.ready"
    deadline = time.monotonic() + spec.timeout_seconds

    def execute(operation):
        return run(replace(operation, timeout_seconds=max(0.1, deadline - time.monotonic())))

    if ready.is_file():  # Test provider selection can require another pass.
        plan = json.loads(ready.read_text(encoding="utf-8"))
    else:
        result = run(spec)
        if not result.succeeded or not request.is_file():
            return result
        plan = _prepare(json.loads(request.read_text(encoding="utf-8")), spec, execute,
                        maven, repository, profiles, offline, prepared.settings_file)
        if not isinstance(plan, dict):
            return plan
        request.unlink()
        ready.write_text(json.dumps(plan), encoding="utf-8")
    argv = tuple(a for a in spec.argv if not a.startswith("-Dmaven.repo.local="))
    return execute(replace(spec, argv=(*argv, *repository_arguments(repository, plan["repository"], plan["legacy"]),
                                       "-Djolink.probe.pluginsReady=true")))


def bind_plugin_inputs(directory, modules, target):
    ready = directory / "reactor-plugins.ready"
    if ready.is_file():
        plan = json.loads(ready.read_text(encoding="utf-8"))
        consumer = next(m for m in modules if Path(m["module_root"]) == target)
        consumer["plugin_repository"] = {"plugins": plan["repository"], "legacy": plan["legacy"]}
        consumer["preparation_inputs"].extend([*plan["inputs"], *plan["artifacts"]])
        consumer["preparation_named_outputs"].extend(plan["artifacts"])
