"""Gradle compiler inputs for the common cold backend decision."""

from .compiler_backend import remember_backend


def source_sets(module):
    """Only the source sets Gradle selected, paired with their own compiler."""
    for scope, name in (("main", "compileJava"), ("test", "compileTestJava")):
        if name in module:
            source = module[scope]
            yield source.get("name", scope), source, module[name]
    for name, source in module.get("selectedVariants", {}).items():
        yield name, source, source["compileTask"]


def remember_choice(model, build_home, previous):
    if not model.get("modules"):
        return model
    # Only computed on Probe refresh, never for ordinary source edits. Resource
    # timestamps and the Probe request id do not identify the Java compiler.
    tasks = []
    setup = False
    for module in model["modules"]:
        for scope, source, task in source_sets(module):
            setup |= bool(task.get("compilerSetupActions"))
            settings = {k: task.get(k) for k in (
                "compilerJavaHome", "compilerJavaVersion", "sourceCompatibility",
                "targetCompatibility", "release", "encoding", "compilerArgsIdentity",
                "sourcePath", "sourceIncludes", "sourceExcludes", "annotationProcessorPath",
                "classpath", "destinationDirectory", "generatedSourceOutputDirectory",
            )}
            tasks.append((module["projectDirectory"], scope, source["javaSourceDirectories"],
                          source.get("javaIncludes"), source.get("javaExcludes"), settings))
    inputs = [model["projectDirectory"], model["exportScope"], model.get("requestedTestTask"),
              model.get("gradleVersion"), model.get("probeSha256"), str(build_home),
              model.get("configurationStamps"), tasks]
    return remember_backend(dict(model, retryLombokSetup=setup), "gradle", inputs, previous)
