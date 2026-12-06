"""Select the compiler from the configuration API in the actual Lombok JAR."""

from functools import lru_cache
from pathlib import Path
from zipfile import BadZipFile, ZipFile


def lombok_artifacts(java_agents) -> list[dict]:
    """Read the installed JAR's identity, not its filename or a declared POM version."""
    artifacts = []
    for value in dict.fromkeys(java_agents):
        path = Path(str(value).removesuffix("=ECJ"))
        artifact = {"path": str(path), "version": None}
        try:
            with ZipFile(path) as archive:
                if "META-INF/MANIFEST.MF" in archive.namelist():
                    text = archive.read("META-INF/MANIFEST.MF").decode("utf-8", errors="replace").replace("\r\n", "\n")
                    headers = dict(line.split(":", 1) for line in text.split("\n\n", 1)[0].replace("\n ", "").splitlines() if ":" in line)
                    version = next((v.strip() for k, v in headers.items() if k.lower() == "lombok-version"), "")
                    if version:
                        artifact.update(version=version, version_source="manifest:Lombok-Version")
                properties = "META-INF/maven/org.projectlombok/lombok/pom.properties"
                if artifact["version"] is None and properties in archive.namelist():
                    for line in archive.read(properties).decode("utf-8", errors="replace").splitlines():
                        key, _, value = line.partition("=")
                        if key.strip() == "version" and value.strip():
                            artifact.update(version=value.strip(), version_source="maven:pom.properties")
        except (OSError, BadZipFile) as error:
            artifact["metadata_error"] = type(error).__name__
        artifacts.append(artifact)
    return artifacts


@lru_cache(maxsize=128)
def _has_configuration_files(path: Path, stamp: tuple[int, int]) -> bool:
    # Older Lombok exposes a different configuration resolver ABI. The bridge
    # needs these types to preserve original-source paths and invalidation;
    # merely finding LombokConfiguration does not make that ABI available.
    with ZipFile(path) as archive:
        names = set(archive.namelist())
    return all(any(prefix + name + suffix in names
                   for prefix in ("", "SCL.lombok/")
                   for suffix in (".class", ".SCL.lombok"))
               for name in ("lombok/core/configuration/ConfigurationFile",
                            "lombok/core/configuration/ConfigurationFileToSource"))


def native_lombok_reason(entries) -> str | None:
    for entry in entries:
        path = Path(entry)
        stat = path.stat()
        if not _has_configuration_files(path, (stat.st_mtime_ns, stat.st_size)):
            return ("Maven native compilation selected: the configured Lombok JAR "
                    "does not provide the configuration-file API required by the JDT bridge. "
                    "The project's Lombok dependency and compiler configuration are unchanged.")
    return None


def native_compiler_warnings(modules) -> tuple[str, ...]:
    return tuple(dict.fromkeys(reason for module in modules
                               for reason in module.get("native_compiler_reasons", ())))
