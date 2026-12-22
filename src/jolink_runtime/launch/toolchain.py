"""Pure discovery and operation specs for Java and Maven toolchains."""

from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from stat import S_ISREG
from typing import Iterable

from .contracts import BuildOperationSpec
from .idea_environment import IdeaBuildPreferences


_IS_WINDOWS = os.name == "nt"


def java_executable_path(java_home: str | Path) -> Path:
    """Resolve an explicit application JDK without scanning or probing other JDKs."""
    return Path(java_home).expanduser().resolve(strict=False) / "bin" / (
        "java.exe" if _IS_WINDOWS else "java"
    )


@dataclass(frozen=True)
class JavaToolchainCandidate:
    home: Path
    java_executable: Path
    javac_executable: Path
    source: str
    detected_major_version: int | None = None
    detected_compiler_major_version: int | None = None

    @classmethod
    def from_home(cls, home: Path, source: str):
        home = home.resolve(strict=False)
        return cls(home, home / "bin" / ("java.exe" if _IS_WINDOWS else "java"),
                   home / "bin" / ("javac.exe" if _IS_WINDOWS else "javac"), source)

    @property
    def has_runtime(self) -> bool:
        return self.java_executable.is_file()

    @property
    def has_compiler(self) -> bool:
        return self.javac_executable.is_file()

    @property
    def major_version(self) -> int | None:
        """Return the probed or static JDK/JRE major.

        PATH can resolve through a platform launcher such as macOS
        ``/usr/bin/java`` whose parent is not a real JAVA_HOME.  Project launch
        therefore records the supervised ``java -version`` result when
        available and falls back to JAVA_HOME/release for ordinary layouts.
        Fast compilation fails closed when neither source can prove the
        platform version.
        """
        if self.detected_major_version is not None:
            return self.detected_major_version
        release_file = self.home / "release"
        try:
            text = release_file.read_text(encoding="utf-8", errors="strict")
        except (OSError, UnicodeError):
            return None
        match = re.search(
            r'(?m)^JAVA_VERSION\s*=\s*"([^"]+)"\s*$',
            text,
        )
        if match is None:
            return None
        version = match.group(1).strip()
        if version.startswith("1."):
            match = re.match(r"1\.(\d+)", version)
        else:
            match = re.match(r"(\d+)", version)
        if match is None:
            return None
        try:
            major = int(match.group(1))
        except ValueError:
            return None
        return major if major > 0 else None

    @staticmethod
    def parse_major_version_output(output: str) -> int | None:
        """Parse common Oracle/OpenJDK ``java -version`` output."""
        match = re.search(
            r'(?im)(?:java|openjdk)\s+version\s+"([^"]+)"',
            output,
        )
        if match is None:
            match = re.search(
                r"(?im)^openjdk\s+([0-9][^\s]*)",
                output,
            )
        if match is None:
            return None
        version = match.group(1).strip()
        if version.startswith("1."):
            major_match = re.match(r"1\.(\d+)", version)
        else:
            major_match = re.match(r"(\d+)", version)
        if major_match is None:
            return None
        try:
            major = int(major_match.group(1))
        except ValueError:
            return None
        return major if major > 0 else None

    @property
    def compiler_major_version(self) -> int | None:
        """Return the probed javac major, then static JDK metadata."""
        if self.detected_compiler_major_version is not None:
            return self.detected_compiler_major_version
        return self.major_version

    @staticmethod
    def parse_compiler_major_version_output(output: str) -> int | None:
        """Parse common ``javac -version`` output."""
        match = re.search(r"(?im)^javac\s+([0-9][^\s]*)", output)
        if match is None:
            return None
        version = match.group(1).strip()
        if version.startswith("1."):
            major_match = re.match(r"1\.(\d+)", version)
        else:
            major_match = re.match(r"(\d+)", version)
        if major_match is None:
            return None
        try:
            major = int(major_match.group(1))
        except ValueError:
            return None
        return major if major > 0 else None


@dataclass(frozen=True)
class MavenToolCandidate:
    argv_prefix: tuple[str, ...]
    source: str
    home: Path | None = None

    @property
    def display_executable(self) -> str:
        return Path(self.argv_prefix[-1]).name if self.argv_prefix else ""


class JavaToolchainResolver:
    """Return ordered candidates; validation remains supervised."""

    def build_choice(self, preferences: IdeaBuildPreferences) -> dict | None:
        """Cheap cache key using the same priority as cold selection, without running Java."""
        for candidate in self._ordered(preferences, None, True):
            try:
                java = candidate.java_executable.stat()
                javac = candidate.javac_executable.stat()
                if not S_ISREG(java.st_mode) or not S_ISREG(javac.st_mode):
                    continue
            except OSError:
                continue
            try:
                release = (candidate.home / "release").stat().st_mtime_ns
            except OSError:
                release = None
            return {"home": os.path.normcase(str(candidate.home)), "source": candidate.source,
                    "java": java.st_mtime_ns, "javac": javac.st_mtime_ns, "release": release}
        return None

    def candidates(
        self,
        *,
        preferences: IdeaBuildPreferences,
        explicit_reference: str | None,
        for_build: bool,
    ) -> tuple[JavaToolchainCandidate, ...]:
        return tuple(self._ordered(preferences, explicit_reference, for_build))

    def _ordered(self, preferences, explicit_reference, for_build):
        """Stop at authoritative IDEA/caller references. Defer PATH lookup until needed."""
        name = preferences.maven_runner_jdk_name if for_build else explicit_reference
        source = getattr(preferences, "build_jdk_source", None) or "idea_maven_runner"
        project = name in {"#USE_PROJECT_JDK", "Project JDK"} or not name
        if project:
            name = preferences.project_jdk_name
            source = "idea_project_jdk"
        if name == "#JAVA_HOME":
            if home := os.environ.get("JAVA_HOME"):
                yield JavaToolchainCandidate.from_home(Path(home).expanduser(), "JAVA_HOME")
            return

        def references():
            if name:
                if self._looks_like_path(name):
                    yield Path(name).expanduser(), source if project or for_build else "idea_explicit_jdk"
                else:
                    for home in preferences.jdk_homes_by_name.get(name, ()):
                        yield home, source if project or for_build else "idea_named_jdk"
                return
            if home := os.environ.get("JAVA_HOME"):
                yield Path(home).expanduser(), "JAVA_HOME"
            if java := shutil.which("java.exe" if _IS_WINDOWS else "java"):
                yield Path(java).resolve().parent.parent, "PATH"

        seen = set()
        for home, origin in references():
            candidate = JavaToolchainCandidate.from_home(home, origin)
            if candidate.home not in seen:
                seen.add(candidate.home)
                yield candidate

    @staticmethod
    def probe_spec(
        candidate: JavaToolchainCandidate,
        *,
        cwd: Path,
        output_capture: Path,
        operation_name: str,
    ) -> BuildOperationSpec:
        return BuildOperationSpec(
            argv=(str(candidate.java_executable), "-version"),
            cwd=cwd,
            timeout_seconds=15.0,
            output_capture=output_capture,
            operation_name=operation_name,
        )

    @staticmethod
    def compiler_probe_spec(
        candidate: JavaToolchainCandidate,
        *,
        cwd: Path,
        output_capture: Path,
        operation_name: str,
    ) -> BuildOperationSpec:
        return BuildOperationSpec(
            argv=(str(candidate.javac_executable), "-version"),
            cwd=cwd,
            timeout_seconds=15.0,
            output_capture=output_capture,
            operation_name=operation_name,
        )

    @staticmethod
    def maven_environment(
        candidate: JavaToolchainCandidate,
    ) -> dict[str, str]:
        inherited_path = os.environ.get("PATH", "")
        environment = {
            "PATH": os.pathsep.join(
                [
                    str(candidate.java_executable.parent),
                    inherited_path,
                ]
            ),
        }
        # PATH may point at the macOS /usr/bin launcher rather than a true
        # JAVA_HOME. Preserve Maven's own discovery in that fallback case.
        if candidate.source != "PATH" or (candidate.home / "release").is_file():
            environment["JAVA_HOME"] = str(candidate.home)
        return environment

    @staticmethod
    def _looks_like_path(reference: str) -> bool:
        return (
            "/" in reference
            or "\\" in reference
            or reference.startswith((".", "~"))
            or (len(reference) >= 2 and reference[1] == ":")
        )


def wrapper_argv(wrapper: Path) -> tuple[str, ...]:
    """Run checked-out wrappers without changing the user's executable bits."""
    if _IS_WINDOWS or os.access(wrapper, os.X_OK):
        return (str(wrapper),)
    return ("/bin/sh", str(wrapper))


class MavenToolResolver:
    """Resolve Maven command candidates without invoking them."""

    def candidates(
        self,
        *,
        project_root: Path,
        preferences: IdeaBuildPreferences,
        explicit_home: Path | None = None,
    ) -> tuple[MavenToolCandidate, ...]:
        if explicit_home is not None:
            return (MavenToolCandidate(
                argv_prefix=(str(self._home_executable(explicit_home)),),
                source="explicit_maven", home=explicit_home,
            ),)
        candidates: list[MavenToolCandidate] = []

        if preferences.custom_maven_home is not None:
            executable = self._home_executable(
                preferences.custom_maven_home
            )
            candidates.append(
                MavenToolCandidate(
                    argv_prefix=(str(executable),),
                    source="idea_custom_maven",
                    home=preferences.custom_maven_home,
                )
            )

        wrapper = project_root / ("mvnw.cmd" if _IS_WINDOWS else "mvnw")
        if wrapper.is_file():
            prefix = wrapper_argv(wrapper)
            candidates.append(
                MavenToolCandidate(
                    argv_prefix=prefix,
                    source="project_wrapper",
                    home=None,
                )
            )

        for variable in ("MAVEN_HOME", "M2_HOME"):
            value = os.environ.get(variable)
            if value:
                home = Path(value).expanduser().resolve(strict=False)
                candidates.append(
                    MavenToolCandidate(
                        argv_prefix=(str(self._home_executable(home)),),
                        source=variable,
                        home=home,
                    )
                )

        executable = shutil.which("mvn.cmd" if _IS_WINDOWS else "mvn")
        if executable:
            candidates.append(
                MavenToolCandidate(
                    argv_prefix=(str(Path(executable).resolve()),),
                    source="PATH",
                    home=None,
                )
            )
        return tuple(self._deduplicate(candidates))

    @staticmethod
    def probe_spec(
        candidate: MavenToolCandidate,
        *,
        cwd: Path,
        environment: dict[str, str],
        output_capture: Path,
    ) -> BuildOperationSpec:
        timeout = (
            120.0
            if candidate.source == "project_wrapper"
            else 15.0
        )
        return BuildOperationSpec(
            argv=(*candidate.argv_prefix, "--version"),
            cwd=cwd,
            environment=environment,
            timeout_seconds=timeout,
            output_capture=output_capture,
            operation_name="maven_probe",
        )

    @staticmethod
    def _home_executable(home: Path) -> Path:
        return home / "bin" / ("mvn.cmd" if _IS_WINDOWS else "mvn")

    @staticmethod
    def _deduplicate(
        candidates: Iterable[MavenToolCandidate],
    ) -> list[MavenToolCandidate]:
        unique: list[MavenToolCandidate] = []
        seen: set[tuple[str, ...]] = set()
        for candidate in candidates:
            key = tuple(
                os.path.normcase(str(Path(value).resolve(strict=False)))
                if index == len(candidate.argv_prefix) - 1
                else value
                for index, value in enumerate(candidate.argv_prefix)
            )
            if key in seen:
                continue
            seen.add(key)
            unique.append(candidate)
        return unique


__all__ = [
    "JavaToolchainCandidate",
    "JavaToolchainResolver",
    "MavenToolCandidate",
    "MavenToolResolver",
]
