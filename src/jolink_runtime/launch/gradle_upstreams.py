"""Materialize only the Gradle projects whose outputs JDT must consume as binaries."""
from __future__ import annotations

from .gradle_backend import source_sets
from .gradle_module_world import _foreign_inputs, _native_reason, module_world
from .gradle_native_session import GradleNativeSession
from .native_upstreams import prepare_binaries, producer_closure


def native_partition(model):
    """Cut only between projects. Include prerequisites of each native producer."""
    modules = model["modules"]
    target = model["projectDirectory"]
    if len(modules) < 2 or model.get("compositeCompilation"):
        return set()
    owners = {p: a["projectDirectory"] for p, a in model.get("projectArtifacts", {}).items()}
    parents = {}
    processors = set()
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
            processors.update(task.get("annotationProcessorPath", ()))
            inputs.update(source.get("runtimeClasspath", ()))
            inputs.update(task.get("generationStage", {}).get("compilers", {}).values())
        parents[key] = inputs
        if _native_reason(model, tasks, foreign):
            native.add(key)
    # Processors must already be loadable when the consumer is configured.
    # Materialize only their producing projects and dependencies.
    native.update(owners[path] for path in processors if path in owners)
    return producer_closure(target, native, owners, parents)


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
    prepared = prepare_binaries(GradleNativeSession, producers, home, execute, system="gradle",
                                configuration=model.get("configurationStamps"), probe=model.get("probeSha256"))
    return dict(model, preparedUpstreams=dict(roots=sorted(boundary), **prepared))
