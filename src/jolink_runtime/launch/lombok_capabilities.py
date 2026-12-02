"""Select the compiler from the configuration API in the actual Lombok JAR."""

from functools import lru_cache
from pathlib import Path
from zipfile import ZipFile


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
