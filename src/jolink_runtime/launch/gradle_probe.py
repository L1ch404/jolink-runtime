"""Content-checked Gradle init Probe assets and private model protocol."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .configuration_inputs import gradle_directory_files
from .toolchain import wrapper_argv


def _invocation_options(wrapper: Path) -> tuple[str, ...]:
    # Gradle 6.5 introduced this experimental property as OFF/ON/WARN.
    # 6.6 changed its type to boolean. Disable isolation for the same invocation.
    version = wrapper_version(wrapper.parent)
    disabled = "OFF" if version and version.split(".")[:2] == ["6", "5"] else "false"
    return (
        "--no-daemon", "--no-scan",
        "-Dorg.gradle.configuration-cache=false", f"-Dorg.gradle.unsafe.configuration-cache={disabled}",
        "-Dorg.gradle.isolated-projects=false", "-Dorg.gradle.unsafe.isolated-projects=false",
        "--stacktrace",
    )


class GradleProbeError(RuntimeError):
    def __init__(self, error_code: str, message: str, *, context: dict | None = None) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.context = context or {}


@dataclass(frozen=True)
class GradleArguments:
    offline: bool = False
    init_scripts: tuple[Path, ...] = ()

    def argv(self):
        for script in self.init_scripts:
            yield "-I"
            yield str(script)
        if self.offline:
            yield "--offline"


def gradle_arguments(root: Path, value: str | None = None) -> GradleArguments:
    """Resolve user init scripts against the same directory as the Gradle process."""
    tokens = shlex.shlex(os.environ.get("GRADLE_ARGS", "") if value is None else value, posix=True)
    tokens.whitespace_split = True
    tokens.commenters = ""
    if os.name == "nt":
        tokens.escape = ""  # Preserve Windows path separators.
    offline = False
    scripts = []
    try:
        for token in tokens:
            if token in ("-o", "--offline"):
                offline = True
                continue
            if token in ("-I", "--init-script"):
                path = next(tokens, "")
            elif token.startswith("--init-script="):
                path = token.partition("=")[2]
            elif token.startswith("-I"):
                path = token[2:].removeprefix("=")
            else:
                raise ValueError
            if not path or path.startswith("-"):
                raise ValueError
            script = root / Path(path).expanduser()
            if not script.is_file():
                raise GradleProbeError("GRADLE_INIT_SCRIPT_UNAVAILABLE",
                                       "A Gradle init script specified in GRADLE_ARGS is missing or not a file.")
            scripts.append(script.resolve())
    except ValueError:
        raise GradleProbeError("GRADLE_ARGUMENTS_UNSUPPORTED",
                               "Use --offline or -I/--init-script with a local file in GRADLE_ARGS.") from None
    return GradleArguments(offline, tuple(scripts))


@dataclass(frozen=True)
class PreparedGradleProbe:
    probe_jar: Path
    init_script: Path
    output_file: Path
    request_id: str
    probe_sha256: str
    task_name: str
    scope: str = "test"


class ProductGradleProbe:
    def __init__(self, lock: dict[str, Any], raw: bytes, init: bytes) -> None:
        self.lock = dict(lock)
        self.raw = bytes(raw)
        self.init = bytes(init)
        self.sha256 = str(lock["sha256"])
        self.version = str(lock["probe_version"])
        self.supported_versions = tuple(
            str(value) for value in lock["supported_gradle_versions"]
        )
        if hashlib.sha256(raw).hexdigest() != self.sha256:
            raise GradleProbeError(
                "GRADLE_PROBE_ASSET_INTEGRITY_MISMATCH",
                "The bundled Gradle Probe does not match its lock.",
            )

    @classmethod
    def load(cls) -> "ProductGradleProbe":
        package = Path(__file__).parent
        try:
            lock = json.loads(
                (package / "gradle-build-world-probe-lock.json").read_text(
                    encoding="utf-8"
                )
            )
            raw = base64.b64decode(
                (package / "gradle-build-world-probe.jar.b64").read_text(
                    encoding="ascii"
                ),
                validate=False,
            )
            init = (package / "gradle-init.gradle").read_bytes()
        except (OSError, ValueError, KeyError, json.JSONDecodeError) as error:
            raise GradleProbeError(
                "GRADLE_PROBE_ASSETS_UNAVAILABLE",
                "The bundled Gradle Probe assets are unavailable.",
            ) from error
        return cls(lock, raw, init)

    def prepare(
        self,
        attempt_directory: Path,
        *,
        scope: str = "test",
    ) -> PreparedGradleProbe:
        if scope not in {"test", "runtime"}:
            raise GradleProbeError(
                "GRADLE_PROBE_SCOPE_INVALID",
                "The Gradle Probe scope is invalid.",
            )
        attempt_directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        cache = Path.home() / ".cache/jolink-runtime/gradle-probe" / self.sha256
        cache.mkdir(parents=True, exist_ok=True, mode=0o700)
        probe = cache / "jolink-gradle-probe.jar"
        if (
            not probe.is_file()
            or hashlib.sha256(probe.read_bytes()).hexdigest() != self.sha256
        ):
            temporary = probe.with_name(f".{probe.name}.{os.getpid()}.tmp")
            temporary.write_bytes(self.raw)
            os.replace(temporary, probe)
        init = attempt_directory / "gradle-init.private.gradle"
        init.write_bytes(self.init)
        try:
            init.chmod(0o600)
        except OSError:
            pass
        output = attempt_directory / "gradle-build-world.private.json"
        request_id = f"req_{secrets.token_hex(12)}"
        return PreparedGradleProbe(
            probe_jar=probe,
            init_script=init,
            output_file=output,
            request_id=request_id,
            probe_sha256=self.sha256,
            task_name=f"jolinkExportBuildWorld_{self.sha256[:12]}",
            scope=scope,
        )

    def command(
        self,
        *,
        wrapper: Path,
        prepared: PreparedGradleProbe,
        arguments: GradleArguments,
        scope: str | None = None,
        main_class: str | None = None,
        tests: tuple[str, ...] = (),
        test_task: str = "",
        main_only: bool = False,
        target_directory: Path | None = None,
    ) -> tuple[str, ...]:
        scope = prepared.scope if scope is None else scope
        if scope not in {"test", "runtime"}:
            raise GradleProbeError(
                "GRADLE_PROBE_SCOPE_INVALID",
                "The Gradle Probe scope is invalid.",
            )
        command = [
            *wrapper_argv(wrapper),
            *_invocation_options(wrapper),
            *arguments.argv(),
            "-I",
            str(prepared.init_script),
            f"-Djolink.gradle.probeJar={prepared.probe_jar}",
            f"-Djolink.gradle.output={prepared.output_file}",
            "-Djolink.gradle.targetProject=:",
            f"-Djolink.gradle.requestId={prepared.request_id}",
            f"-Djolink.gradle.probeSha256={prepared.probe_sha256}",
            "-Djolink.gradle.slowCompileMillis=0",
            f"-Djolink.gradle.scope={scope}",
        ]
        if main_class:
            command.append(f"-Djolink.gradle.mainClass={main_class}")
        if tests:
            command.append("-Djolink.gradle.testClasses=" + ",".join(tests))
        if test_task:
            command.append("-Djolink.gradle.testTask=" + test_task)
        if main_only:
            command.append("-Djolink.gradle.mainOnly=true")
        if target_directory is not None:
            command.append(f"-Djolink.gradle.targetDirectory={target_directory.resolve()}")
        command.append(prepared.task_name)
        return tuple(command)

    def load_model(self, prepared: PreparedGradleProbe) -> dict[str, Any]:
        try:
            model = json.loads(prepared.output_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise GradleProbeError(
                "GRADLE_PROBE_OUTPUT_UNAVAILABLE",
                "The Gradle Probe did not produce a valid private model.",
            ) from error
        if model.get("ok") is not True:
            if model.get("errorCode") == "ERROR_PRONE_IN_PLACE":
                raise GradleProbeError(
                    "GRADLE_COMPILE_CONFIGURATION_UNMODELED", model["message"],
                    context={"source_rewrite": "Error Prone IN_PLACE"},
                )
            message = str(model.get("message", "The Gradle Build World is unsupported."))
            if "test_task_candidates" in model:
                message = message.replace("test_task", "gradle_test_task")
            raise GradleProbeError(
                str(model.get("errorCode", "GRADLE_BUILD_WORLD_UNSUPPORTED")),
                message,
                context={k: model[k] for k in ("test_task_candidates", "candidate_modules") if k in model},
            )
        if (
            model.get("schema") != "jolink.gradle-build-world-probe.v1"
            or model.get("probeVersion") != self.version
            or model.get("probeSha256") != prepared.probe_sha256
            or model.get("requestId") != prepared.request_id
            or model.get("exportTaskName") != prepared.task_name
            or not str(model.get("targetProjectPath", "")).startswith(":")
            or model.get("exportScope", "test") != prepared.scope
        ):
            raise GradleProbeError(
                "GRADLE_PROBE_IDENTITY_MISMATCH",
                "The Gradle Probe output has invalid identity.",
            )
        return model

    @staticmethod
    def cleanup(prepared: PreparedGradleProbe) -> None:
        prepared.init_script.unlink(missing_ok=True)
        prepared.output_file.unlink(missing_ok=True)
        prepared.output_file.with_name(
            f"{prepared.output_file.name}.started"
        ).unlink(missing_ok=True)


def gradle_task_command(root, directory, scope, tasks, properties):
    """Reuse Probe setup and user init scripts, without requesting another model."""
    probe = ProductGradleProbe.load()
    prepared = probe.prepare(root / "gradle-init", scope=scope)
    args = probe.command(wrapper=gradle_wrapper(directory), prepared=prepared, arguments=gradle_arguments(directory))
    return prepared, (*args[:-1], "-Djolink.gradle.nativeCompile=true", *properties, "--console=plain", *tasks)


def wrapper_version(project: Path) -> str | None:
    """Custom wrapper scripts may not advertise a version. Don't run Gradle to find it."""
    properties = gradle_wrapper(project).parent / "gradle/wrapper/gradle-wrapper.properties"
    try:
        text = properties.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    match = re.search(r"(?m)^[ \t]*distributionUrl[ \t:=]+.*?gradle-(\d+\.\d+(?:\.\d+)?)-", text)
    return match[1] if match else None


def gradle_wrapper(project: Path) -> Path:
    """The Wrapper selects a distribution, not the build/settings directory."""
    name = "gradlew.bat" if os.name == "nt" else "gradlew"
    for root in (project, *project.parents):
        if (root / name).is_file():
            return root / name
    return project / name


def gradle_build_root(project: Path) -> Path | None:
    wrapper = gradle_wrapper(project)
    if not wrapper.is_file():
        return None
    for root in (project, *project.parents):
        if any((root / name).is_file() for name in ("settings.gradle", "settings.gradle.kts")):
            return root
    if any((project / name).is_file() for name in ("build.gradle", "build.gradle.kts")):
        return project
    return wrapper.parent


def gradle_configuration_inputs(project: Path) -> tuple[Path, ...]:
    entry = project.expanduser().resolve(strict=True)
    root = gradle_build_root(entry) or entry
    gradle_home = (
        Path(os.environ.get("GRADLE_USER_HOME", str(Path.home() / ".gradle")))
        .expanduser()
        .resolve(strict=False)
    )
    candidates = [
        root / "build.gradle",
        root / "build.gradle.kts",
        root / "settings.gradle",
        root / "settings.gradle.kts",
        root / "gradle.properties",
        root / "gradle/libs.versions.toml",
        root / "gradle/wrapper/gradle-wrapper.properties",
        root / "gradle/wrapper/gradle-wrapper.jar",
        gradle_home / "gradle.properties",
        gradle_home / "init.gradle",
        gradle_home / "init.gradle.kts",
        gradle_home / "init.d",
        *gradle_arguments(root).init_scripts,
        Path(__file__).parent / "gradle-build-world-probe-lock.json",
        Path(__file__).parent / "jdt-product-candidate.json",
    ]
    # Include the borrowed Wrapper too; its version/JAR can change independently
    # of this build's settings. Missing local wrappers track a later replacement.
    candidates.extend(directory / relative for directory in (root, gradle_wrapper(root).parent)
                      for relative in ("gradlew", "gradlew.bat", "gradle/wrapper/gradle-wrapper.properties",
                                       "gradle/wrapper/gradle-wrapper.jar"))
    candidates.extend(entry / name for name in ("build.gradle", "build.gradle.kts", "gradle.properties",
                                                "settings.gradle", "settings.gradle.kts"))
    candidates.extend(path for path in root.glob("*.gradle") if path.is_file())
    candidates.extend(path for path in root.glob("*.gradle.kts") if path.is_file())
    candidates.extend(path for path in gradle_directory_files(root / "gradle")
                      if path.name.endswith((".gradle", ".gradle.kts")))
    return tuple(dict.fromkeys(path.resolve(strict=False) for path in candidates))


def gradle_configuration_environment_names() -> tuple[str, ...]:
    return tuple(
        sorted(
            {
                "GRADLE_USER_HOME",
                "GRADLE_ARGS",
                "GRADLE_OPTS",
                "JAVA_TOOL_OPTIONS",
                "JAVA_OPTS",
                *(
                    name
                    for name in os.environ
                    if name.startswith("ORG_GRADLE_PROJECT_")
                ),
            }
        )
    )


__all__ = [
    "GradleProbeError",
    "GradleArguments",
    "gradle_arguments",
    "PreparedGradleProbe",
    "ProductGradleProbe",
    "gradle_configuration_inputs",
    "gradle_configuration_environment_names",
    "wrapper_version",
]
