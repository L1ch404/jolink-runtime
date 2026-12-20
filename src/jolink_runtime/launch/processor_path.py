"""Maven-exported processor paths shared by launch and Fast Test."""

from pathlib import Path

from .compiler_profile import classify_compiler_arguments
from .maven import MavenBuildSystemAdapter


def processor_path(processing: dict, *, local_outputs=(), compiler_major=None) -> tuple[Path, ...]:
    # Since javac 23 a service entry by itself no longer enables processing.
    # Use the selected compiler JDK, not --release or the Worker JVM.
    if ((compiler_major or 0) >= 23 and processing.get("processingMode") == "DEFAULT"
            and processing.get("discoveryMode") == "IMPLICIT_COMPILE_CLASSPATH"
            and not processing.get("explicitProcessorNames")):
        return ()
    # Only outstanding reactor outputs may be absent. Prepared processor JARs
    # are already materialized and behave like other resolved dependencies.
    local = {Path(value).resolve(strict=False) for value in local_outputs}
    return tuple(
        Path(str(value)).resolve(strict=Path(str(value)).resolve(strict=False) not in local)
        for value in processing.get(
            "processorPath", processing.get("processorProviderArtifactPaths", ())
        )
    )


def jdt_processor_paths(
    processing: dict,
    paths: tuple[Path, ...],
    *,
    local_outputs=(),
) -> tuple[tuple[Path, ...], tuple[Path, ...]]:
    local = {Path(value).resolve(strict=False) for value in local_outputs}
    lombok = tuple(
        path for path in paths if path not in local and MavenBuildSystemAdapter._jdt_dependency_facts(path)[2]
    )
    # Explicit paths are loading paths: keep helper JARs even without a
    # Processor service, exactly as Eclipse Factory Path does.
    # Agent transformation and APT initialization are distinct responsibilities.
    # Keep an explicit Factory Path intact; retain the old implicit-path behavior.
    factories = (
        paths
        if processing.get("discoveryMode") == "EXPLICIT_PROCESSOR_PATH"
        or processing.get("explicitProcessorNames")
        else tuple(path for path in paths if path not in lombok)
    )
    return factories, lombok


def processor_settings(processing: dict) -> dict:
    return {
        "processor_names": list(processing.get("explicitProcessorNames", ())),
        "processor_options": classify_compiler_arguments(
            processing.get("options", ())
        ).processor_options,
    }


def write_processor_settings(path: Path, names, options) -> Path:
    """UTF-8 Java Properties in the existing private workspace; flags stay null."""
    from .java_properties import write_properties
    values = {"names": ",".join(names)}
    values.update({("flag." if value is None else "option.") + key:
                   "" if value is None else value for key, value in options.items()})
    return write_properties(path, values)
