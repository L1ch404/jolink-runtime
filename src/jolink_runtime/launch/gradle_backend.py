"""One cold compiler choice for a Gradle Probe result, before tests or JVM launch."""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path


logger = logging.getLogger(__name__)
JDT_FAILED = "JDT_INITIAL_COMPILE_FAILED"


def source_sets(module):
    """Only the source sets Gradle selected, paired with their own compiler."""
    for scope, name in (("main", "compileJava"), ("test", "compileTestJava")):
        if name in module:
            source = module[scope]
            yield source.get("name", scope), source, module[name]
    for name, source in module.get("selectedVariants", {}).items():
        yield name, source, source["compileTask"]


def _selection_key(model, build_home):
    # Only computed on Probe refresh, never for ordinary source edits. Resource
    # timestamps and the Probe request id do not identify the Java compiler.
    tasks = []
    for module in model["modules"]:
        for scope, source, task in source_sets(module):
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
    engine = Path(__file__).with_name("jdt-product-candidate.json")
    digest = hashlib.sha256(engine.read_bytes())
    digest.update(json.dumps(inputs, sort_keys=True).encode())
    return digest.hexdigest()


def remember_choice(model, build_home, previous):
    """Only a successfully cached decision may survive a resource-only re-Probe."""
    if not model.get("modules"):
        return model
    key = _selection_key(model, build_home)
    facts = dict(model, gradleSelection=key)
    if isinstance(previous, dict) and previous.get("key") == key and previous.get("backend") in ("jdt", "gradle_native"):
        facts["verifiedBackend"] = previous["backend"]
    return facts


def verify_gradle_backend(model, start, check_cancelled):
    """Try the other compiler once, only on cold JDT compilation diagnostics."""
    if model.get("verifiedBackend") or not model.get("modules"):
        return start(model)
    try:
        return start(model)
    except RuntimeError as first:
        code = getattr(first, "error_code", "")
        if code not in {"JDT_TEST_FULL_COMPILE_FAILED", "JDT_STARTUP_COMPILE_FAILED",
                        "LOMBOK_JDT_INCOMPATIBLE"}:
            raise
        # Leave the existing explicit unsupported-Lombok response alone for
        # plain JDT projects. Setup-action builds used Gradle before this change.
        if code == "LOMBOK_JDT_INCOMPATIBLE" and not any(
            task.get("compilerSetupActions")
            for m in model["modules"] for _, _, task in source_sets(m)
        ):
            raise
        check_cancelled()
        logger.info("gradle.backend.retry scope=%s reason=%s jdt_error=%s",
                    model["exportScope"], JDT_FAILED, code)
        native = dict(model, verifiedBackend="gradle_native")
        try:
            return start(native)
        except RuntimeError as second:
            if getattr(second, "error_code", "") != "GRADLE_NATIVE_COMPILE_FAILED":
                raise
            # Keep the source-located JDT diagnostics, plus the Gradle compiler log.
            first.context["gradle_error_code"] = second.error_code
            if log := second.context.get("compile_log"):
                first.context["compile_log"] = log
            raise first from second
