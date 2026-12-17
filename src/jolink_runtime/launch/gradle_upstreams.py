"""Materialize only the Gradle projects whose outputs JDT must consume as binaries."""
from __future__ import annotations

import logging
from pathlib import Path

from .gradle_backend import source_sets
from .gradle_module_world import LANGUAGE_SUFFIXES, _foreign_inputs, _native_reason, module_world
from .gradle_native_session import GradleNativeSession
from .jdt_workspace_store import _fingerprint, jolink_cache_root

logger = logging.getLogger(__name__)


def native_partition(model):
    """Cut only between projects. Include prerequisites of each native producer."""
    modules = model["modules"]
    target = model["projectDirectory"]
    if len(modules) < 2 or model.get("compositeCompilation"):
        return set()
    owners = {p: a["projectDirectory"] for p, a in model.get("projectArtifacts", {}).items()}
    parents = {}
    native = set()
    for module in modules:
        key = module["projectDirectory"]
        tasks = [(s, t) for _, s, t in source_sets(module)]
        foreign = {}
        inputs = set()
        for source, task in tasks:
            foreign.update(_foreign_inputs(source, task))
            for path in (*source["classesDirectories"], task["destinationDirectory"], source.get("resourcesDirectory")):
                if path:
                    owners[path] = key
            inputs.update(task["classpath"])
            inputs.update(task.get("annotationProcessorPath", ()))
            inputs.update(source.get("runtimeClasspath", ()))
            inputs.update(task.get("generationStage", {}).get("compilers", {}).values())
        parents[key] = inputs
        if _native_reason(model, tasks, foreign):
            native.add(key)
    pending = list(native)
    while pending:
        for path in parents[pending.pop()]:
            owner = owners.get(path)
            if owner and owner not in native:
                pending.append(owner)
                native.add(owner)
    return set() if target in native else native


def prepare_upstreams(model, home, execute):
    """Called on Probe misses only, before either consumer opens a JDT workspace."""
    if model.get("verifiedBackend") == "gradle_native" or not model.get("modules"):
        return model
    boundary = native_partition(model)
    if not boundary:
        return model
    remaining = [m for m in model["modules"] if m["projectDirectory"] not in boundary]
    consumers = [(s, t) for m in remaining for _, s, t in source_sets(m)]
    if _native_reason(model, consumers, {}):
        return model
    # Keep the complete Probe model for a cold JDT failure. A native retry
    # must run the real graph, not feed JDT's partial graph back to Gradle.
    modules, _, _ = module_world(dict(model, verifiedBackend="gradle_native"), planning=True)
    producers = tuple(m for m in modules if m["module_root"] in boundary)
    if any(m["native_compile"].get("deferredInputTasks") for m in producers):
        return model
    root = jolink_cache_root() / "gradle-artifacts"
    target = Path(producers[0]["module_root"])
    # The same input snapshot is shareable between launch and test. Never
    # replace files underneath a running JVM when a test builds new inputs.
    snapshot = GradleNativeSession(root, producers, target, home)
    try:
        inputs = snapshot._inputs()
        trees = [dict(directory=str(p), includes=["**/*" + ext for ext in LANGUAGE_SUFFIXES])
                 for p in snapshot.workspace_source_roots() if p not in snapshot.generated_outputs]
        trees.extend(dict(spec, directory=str(path),
                          excluded_outputs=sorted(map(str, excluded)))
                     for path, spec, excluded in snapshot.producer_inputs)
        resources = list(map(str, snapshot.resources))
    finally:
        snapshot.close()
    key = _fingerprint(dict(modules=producers, inputs=inputs, home=str(home),
                            configuration=model.get("configurationStamps"), probe=model.get("probeSha256")))
    session = GradleNativeSession(root / key, producers, target, home)
    try:
        paths = {str(p): str(session.runtime_classpath([p])[0]) for p in session._outputs}
        reuse = session.index.is_file() and all(Path(p).exists() for p in paths.values())
        result = session.start(reuse_workspace=reuse, run_operation=execute)
        logger.info("gradle.upstream modules=%s tasks=%s reused=%s", sorted(boundary),
                    session.tasks, result.actual_build_kind is None)
    finally:
        session.close()
    return dict(model, preparedUpstreams=dict(roots=sorted(boundary), paths=paths,
                                              inputs=resources, trees=trees))
