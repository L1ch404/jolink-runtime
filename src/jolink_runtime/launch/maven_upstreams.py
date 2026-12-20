"""Keep plain upstream classes compiled by Maven out of the downstream JDT workspace."""

from pathlib import Path

from .maven_native_session import MavenNativeSession, attach_maven_native
from .native_upstreams import prepare_binaries, producer_closure


def prepare_upstreams(model, home, snapshot, probe_id, execute):
    modules = model["modules"]
    if len(modules) < 2 or model.get("verifiedBackend") == "maven_native":
        return model
    options = model["options"]
    target = str(options["target"])
    native = {m["module_root"] for m in modules
              if m.get("native_main_compile") or (options["tests"] and m.get("native_test_compile"))}
    if not native or target in native:
        return model

    owners = {m[key]: m["module_root"] for m in modules for key in ("output_directory", "test_output_directory")}
    parents = {m["module_root"]: (*m["classpath"], *m["runtime_classpath"], *m["processor_entries"],
                                   *m.get("module_path", ())) for m in modules}
    boundary = producer_closure(target, native, owners, parents)
    producers = tuple(m.copy() for m in modules if m["module_root"] in boundary)
    # Test attachments and transformed JARs belong to the Probe's artifact cache.
    # Never substitute main class directories for a separately selected test output.
    if not producers or any("test_compiler" in m for m in producers):
        return model
    selected = next(m for m in modules if m["module_root"] == target)
    # Producers may depend on already-prepared reactor artifacts, not local-repo versions.
    for key in ("prepared_artifacts", "prepared_test_outputs", "plugin_repository"):
        if key in selected:
            producers[0][key] = selected[key]
    attach_maven_native(producers, **dict(options, target=Path(producers[0]["module_root"]),
                                         tests=False, test_plugins=None))
    producers[0]["native_compile"]["maven"]["upstream"] = True
    binaries = prepare_binaries(MavenNativeSession, producers, home, execute, system="maven",
                                configuration=snapshot.get("configurationStamps"), probe=probe_id)
    upstream = binaries["paths"]
    consumers = []
    for module in modules:
        if module["module_root"] in boundary:
            continue
        consumer = module.copy()
        if "test_compiler" in module:
            consumer["test_compiler"] = module["test_compiler"].copy()
        for scope in (consumer, consumer.get("test_compiler", {})):
            for key in ("classpath", "test_classpath", "runtime_classpath", "processor_entries", "module_path"):
                if key in scope:
                    scope[key] = [upstream.get(p, p) for p in scope[key]]
        if module is selected:
            for key in ("preparation_roots", "preparation_inputs", "preparation_named_outputs",
                        "preparation_resource_sets", "skipped_build_steps"):
                consumer[key] = [*module.get(key, ()), *(p for m in producers for p in m.get(key, ()))]
            consumer["preparation_inputs"].extend(binaries["inputs"])
            consumer["preparation_resource_sets"].extend(binaries["trees"])
            consumer["preparation_roots"].extend(upstream.values())
        consumers.append(consumer)
    return dict(model, consumers=tuple(consumers), upstreamPaths=upstream)


def consumer_snapshot(model, snapshot):
    if "upstreamPaths" not in model or model.get("verifiedBackend") == "maven_native":
        return snapshot
    paths = model["upstreamPaths"]
    result = dict(snapshot)
    for field in ("compileClasspathElements", "testClasspathElements", "runtimeClasspathElements"):
        if field in result:
            result[field] = [paths.get(p, p) for p in result[field]]
    return result
