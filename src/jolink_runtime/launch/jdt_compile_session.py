"""Persistent headless JDT compiler session used by Java project reload.

Maven/IDE discovery supplies the frozen Build World.  This module owns only
the verified Equinox Worker process, private source mirror, JavaBuilder state,
and compile result.  Mutable Worker output is never a publishable Generation.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import queue
import re
import shutil
import subprocess
import threading
import time
import urllib.parse
import uuid
import zipfile
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable, Sequence

from ..diagnostics import report
from ..core.diagnostic_logging import log_diagnostic
from . import compile_observation as observation
from .build_world_identity import build_world_fingerprint
from .java_source_layout import source_relative_path
from .lombok_configuration import LombokConfigurationInputs
from .processor_file_inputs import ProcessorFileInputs
from .process_guard import attach_to_owner_job
from .process_tree import ProcessTreeHandle, ProcessTreeTerminator
from .product_assets import canonical_lf_bytes
from .runtime_download import DownloadIntegrityError, download_file
from .runtime_install import (
    PreparationCancelled,
    check_cancelled,
    create_directory,
    error_details,
    install_lock,
    install_staging,
    report_progress,
)
from .toolchain import JavaToolchainCandidate

logger = logging.getLogger(__name__)
SUPPORTED_JAVA_LEVELS = range(8, 27)


class JdtCompileError(RuntimeError):
    def __init__(
        self,
        error_code: str,
        message: str,
        *,
        context: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.context = dict(context or {})


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _scan_java_files(
    root: Path,
    *,
    include=None,
    reject_symlinks: bool = False,
    sort_entries: bool = False,
) -> list[tuple[Path, str, tuple[int, int, int]]]:
    """Walk *.java under root via os.scandir, resolving root once and filtering before symlink checks."""
    resolved_root = root.resolve(strict=False)
    if not resolved_root.is_dir():
        return []
    found: list[tuple[Path, str, tuple[int, int, int]]] = []
    stack: list[tuple[str, str]] = [(str(resolved_root), "")]
    while stack:
        directory, prefix = stack.pop()
        try:
            with os.scandir(directory) as scanner:
                entries = list(scanner)
        except FileNotFoundError:
            continue
        if sort_entries:
            entries.sort(key=lambda item: item.name)
        subdirs: list[tuple[str, str]] = []
        for entry in entries:
            name = entry.name
            rel = f"{prefix}/{name}" if prefix else name
            if entry.is_symlink():
                if name.endswith(".java"):
                    if include is not None and not include(rel):
                        continue
                    if reject_symlinks:
                        raise JdtCompileError(
                            "SOURCE_LINK_UNSUPPORTED",
                            "CompileSession source roots may not contain links.",
                        )
                    if entry.is_file(follow_symlinks=True):
                        target = Path(entry.path).resolve(strict=False)
                        try:
                            st = target.stat()
                        except FileNotFoundError:
                            continue
                        found.append((target, rel, (st.st_mtime_ns, st.st_size, st.st_ctime_ns)))
                continue
            if entry.is_dir(follow_symlinks=False):
                subdirs.append((entry.path, rel))
            elif name.endswith(".java") and entry.is_file(follow_symlinks=False):
                if include is not None and not include(rel):
                    continue
                st = entry.stat(follow_symlinks=False)
                found.append((resolved_root / rel, rel, (st.st_mtime_ns, st.st_size, st.st_ctime_ns)))
        if sort_entries:
            subdirs.reverse()
        stack.extend(subdirs)
    return found


def _scan_mirror_java_files(root: Path) -> list[Path]:
    """Walk mirrored *.java entries without following or resolving symlinks."""
    resolved_root = root.resolve(strict=False)
    if not resolved_root.is_dir():
        return []
    found: list[Path] = []
    stack: list[tuple[str, str]] = [(str(resolved_root), "")]
    while stack:
        directory, prefix = stack.pop()
        try:
            with os.scandir(directory) as scanner:
                entries = list(scanner)
        except FileNotFoundError:
            continue
        for entry in entries:
            name = entry.name
            rel = f"{prefix}/{name}" if prefix else name
            if entry.is_symlink():
                if name.endswith(".java"):
                    found.append(resolved_root / rel)
                continue
            if entry.is_dir(follow_symlinks=False):
                stack.append((entry.path, rel))
            elif name.endswith(".java") and entry.is_file(follow_symlinks=False):
                found.append(resolved_root / rel)
    return found


def _prune_empty_dirs(root: Path) -> None:
    if not root.is_dir():
        return
    for current, dirs, files in os.walk(root, topdown=False):
        if current == str(root):
            continue
        if not dirs and not files:
            try:
                os.rmdir(current)
            except OSError:
                pass


@dataclass(frozen=True)
class WorkerJavaRuntime:
    home: Path
    executable: Path
    major: int
    data_model: int


def lombok_worker_jvm_arguments(
    worker_major: int,
    *,
    lombok_enabled: bool,
) -> tuple[str, ...]:
    if not lombok_enabled or worker_major < 9:
        return ()
    return ("--add-opens=java.base/java.lang=ALL-UNNAMED",)


@dataclass(frozen=True)
class JdtCandidate:
    candidate_id: str
    root: Path
    launcher: Path
    worker_java_sha256: str | None
    lock: dict[str, Any]
    worker_java_minimum: int = 17
    worker_class_major: int = 61

    @classmethod
    def load_product(cls) -> "JdtCandidate":
        """Load or atomically install the content-addressed product candidate."""

        lock_path = Path(__file__).with_name("jdt-product-candidate.json")
        try:
            lock_raw = canonical_lf_bytes(lock_path.read_bytes())
            lock = json.loads(lock_raw)
            candidate_id = str(lock["candidate_id"])
            if Path(candidate_id).name != candidate_id:
                raise ValueError("invalid candidate_id")
        except (
            OSError,
            KeyError,
            TypeError,
            ValueError,
            json.JSONDecodeError,
        ) as error:
            raise JdtCompileError(
                "JDT_CANDIDATE_LOCK_INVALID",
                "The JDT Worker product lock is unavailable or invalid.",
            ) from error
        identity = hashlib.sha256(lock_raw).hexdigest()
        cache_base = Path.home() / ".cache/jolink-runtime"
        product_root = (
            cache_base
            / "jdt-worker/candidates"
            / candidate_id
            / identity
        )
        try:
            return cls._load_root(lock, product_root, verify=False)
        except JdtCompileError:
            pass
        # Different Worker identities can share the same candidate's plugins/.
        with install_lock(product_root.parent / ".install.lock", waiting_phase="waiting_for_jdt"):
            try:
                return cls._load_root(lock, product_root, verify=False)
            except JdtCompileError:
                cls._install_product_candidate(
                    lock,
                    product_root=product_root,
                    legacy_roots=(
                        cache_base / "jdt-worker/candidates" / candidate_id,
                        cache_base / "jdt-poc/candidates" / candidate_id,
                    ),
                )
                return cls._load_root(lock, product_root, verify=False)

    @classmethod
    def load(cls, lock_path: Path, cache_root: Path) -> "JdtCandidate":
        try:
            lock = json.loads(lock_path.read_text(encoding="utf-8"))
            candidate_id = str(lock["candidate_id"])
            if Path(candidate_id).name != candidate_id:
                raise ValueError("invalid candidate_id")
        except (
            OSError,
            KeyError,
            TypeError,
            ValueError,
            json.JSONDecodeError,
        ) as error:
            raise JdtCompileError(
                "JDT_CANDIDATE_LOCK_INVALID",
                "The JDT Worker candidate lock is unavailable or invalid.",
            ) from error
        root = cache_root.expanduser().resolve(strict=False) / "candidates" / (
            candidate_id
        )
        return cls._load_root(lock, root)

    @classmethod
    def _load_root(
        cls,
        lock: dict[str, Any],
        root: Path,
        *,
        verify: bool = True,
    ) -> "JdtCandidate":
        try:
            candidate_id = str(lock["candidate_id"])
            artifacts = [*lock["artifacts"], lock["worker_artifact"]]
            equinox = lock["equinox"]
            worker_java_sha256 = (
                str(
                    lock["worker_build"]["java_home_identity"][
                        "java_binary_sha256"
                    ]
                )
                if int(lock.get("schema_version", 0)) >= 2
                else None
            )
            worker_java_minimum = int(lock.get("worker_java_minimum", 17))
            worker_class_major = int(lock.get("worker_class_major", 61))
        except (KeyError, TypeError, ValueError) as error:
            raise JdtCompileError(
                "JDT_CANDIDATE_LOCK_INVALID",
                "The JDT Worker candidate lock is unavailable or invalid.",
            ) from error
        root = root.expanduser().resolve(strict=False)
        launcher = root / "plugins" / str(equinox["launcher_filename"])
        if not verify:
            if not launcher.is_file() or not (root / "plugins" / str(
                lock["worker_artifact"]["filename"]
            )).is_file():
                raise JdtCompileError(
                    "JDT_CANDIDATE_UNAVAILABLE", "The installed Worker is absent."
                )
        else:
            for artifact in artifacts:
                filename = str(artifact["filename"])
                if Path(filename).name != filename:
                    raise JdtCompileError(
                        "JDT_CANDIDATE_LOCK_INVALID",
                        "The JDT Candidate lock contains an invalid artifact name.",
                    )
                path = root / "plugins" / filename
                if (
                    not path.is_file()
                    or _sha256_file(path) != str(artifact["sha256"])
                ):
                    raise JdtCompileError(
                        "JDT_CANDIDATE_INTEGRITY_MISMATCH",
                        f"Locked JDT artifact is missing or changed: {filename}.",
                        context={"artifact": filename},
                    )
            config = root / "configuration/config.ini"
            if (
                not config.is_file()
                or _sha256_file(config)
                != str(equinox["configuration_sha256"])
            ):
                raise JdtCompileError(
                    "JDT_CANDIDATE_INTEGRITY_MISMATCH",
                    "The locked Equinox configuration is missing or changed.",
                    context={"artifact": "configuration/config.ini"},
                )
            launcher = root / "plugins" / str(equinox["launcher_filename"])
            worker_path = root / "plugins" / str(lock["worker_artifact"]["filename"])
            observed_majors: set[int] = set()
            try:
                with zipfile.ZipFile(worker_path) as archive:
                    for name in archive.namelist():
                        if not name.endswith(".class"):
                            continue
                        raw = archive.read(name)
                        if len(raw) < 8 or raw[:4] != b"\xca\xfe\xba\xbe":
                            raise ValueError("invalid class")
                        observed_majors.add(int.from_bytes(raw[6:8], "big"))
            except (OSError, ValueError, zipfile.BadZipFile) as error:
                raise JdtCompileError(
                    "JDT_CANDIDATE_INTEGRITY_MISMATCH",
                    "The locked JDT Worker class version cannot be verified.",
                    context={"artifact": worker_path.name},
                ) from error
            if not observed_majors or observed_majors != {worker_class_major}:
                raise JdtCompileError(
                    "JDT_CANDIDATE_INTEGRITY_MISMATCH",
                    "The locked JDT Worker class version does not match its lock.",
                    context={"artifact": worker_path.name},
                )
        return cls(
            candidate_id=candidate_id,
            root=root,
            launcher=launcher,
            worker_java_sha256=worker_java_sha256,
            lock=lock,
            worker_java_minimum=worker_java_minimum,
            worker_class_major=worker_class_major,
        )

    @classmethod
    def _install_product_candidate(
        cls,
        lock: dict[str, Any],
        *,
        product_root: Path,
        legacy_roots: Sequence[Path],
    ) -> None:
        create_directory(product_root.parent, parents=True, exist_ok=True)
        temporary = install_staging(product_root)
        plugins = temporary / "plugins"
        configuration = temporary / "configuration"
        create_directory(plugins, parents=True)
        create_directory(configuration)
        jar_cache = product_root.parent / "plugins"
        artifact_name = "candidate"
        try:
            create_directory(jar_cache, exist_ok=True)
            repository = str(lock["repository_url"]).rstrip("/")
            for index, artifact in enumerate(lock["artifacts"]):
                check_cancelled()
                artifact_name = str(artifact["filename"])
                report_progress(phase="download_jdt", current_artifact=artifact_name,
                                completed_files=index, total_files=len(lock["artifacts"]),
                                downloaded_bytes=None, total_bytes=None, source=None, attempt=None)
                expected = str(artifact["sha256"])
                destination = plugins / artifact_name
                source = next(
                    (
                        root / "plugins" / artifact_name
                        for root in (jar_cache.parent, *legacy_roots)
                        if (root / "plugins" / artifact_name).is_file()
                        and _sha256_file(root / "plugins" / artifact_name)
                        == expected
                    ),
                    None,
                )
                if source is not None:
                    shutil.copyfile(source, destination)
                    if _sha256_file(destination) != expected:
                        raise JdtCompileError(
                            "JDT_CANDIDATE_INTEGRITY_MISMATCH",
                            f"Copied JDT artifact failed verification: {artifact_name}.",
                            context={"artifact": artifact_name},
                        )
                else:
                    cls._download_product_artifact(
                        f"{repository}/plugins/{artifact_name}",
                        destination,
                        artifact=artifact_name,
                        expected_sha256=expected,
                    )
                cached = jar_cache / artifact_name
                if source != cached:
                    partial = temporary / "cache.part"
                    shutil.copyfile(destination, partial)
                    partial.replace(cached)
                report_progress(completed_files=index + 1)

            check_cancelled()
            report_progress(phase="install_jdt", current_artifact=None,
                            downloaded_bytes=None, total_bytes=None, source=None, attempt=None)
            worker = lock["worker_artifact"]
            artifact_name = str(worker["filename"])
            worker_bytes = base64.b64decode(
                "".join(
                    Path(__file__).with_name(
                        "jdt-product-worker.jar.b64"
                    ).read_text(encoding="ascii").split()
                ),
                validate=True,
            )
            worker_path = plugins / artifact_name
            worker_path.write_bytes(worker_bytes)
            if _sha256_file(worker_path) != str(worker["sha256"]):
                raise JdtCompileError(
                    "JDT_CANDIDATE_INTEGRITY_MISMATCH",
                    "The packaged JDT Worker failed verification.",
                    context={"artifact": artifact_name},
                )

            config_path = configuration / "config.ini"
            config_path.write_bytes(
                canonical_lf_bytes(
                    Path(__file__).with_name(
                        "jdt-product-config.ini"
                    ).read_bytes()
                )
            )
            cls._load_root(lock, temporary)
            if product_root.exists():
                try:
                    cls._load_root(lock, product_root)
                except JdtCompileError:
                    product_root.rename(
                        product_root.with_name(
                            f".{product_root.name}.corrupt-{uuid.uuid4().hex}"
                        )
                    )
                else:
                    return
            try:
                temporary.rename(product_root)
            except OSError as error:
                # Another MCP server may have published the same immutable
                # lock identity after our existence check. Accept only a
                # fully verified winner; otherwise preserve the real failure.
                try:
                    cls._load_root(lock, product_root)
                except JdtCompileError:
                    raise error
        except (JdtCompileError, PreparationCancelled):
            raise
        except Exception as error:
            details = error_details(error)
            logger.error("jdt.install.failed artifact=%s details=%s", artifact_name, details)
            raise JdtCompileError(
                "JDT_CANDIDATE_INSTALL_FAILED",
                "The locked JDT Candidate could not be installed.",
                context={
                    "artifact": artifact_name,
                    "retryable": True,
                },
            ) from error
        finally:
            shutil.rmtree(temporary, ignore_errors=True)

    @staticmethod
    def _download_product_artifact(
        url: str,
        destination: Path,
        *,
        artifact: str,
        expected_sha256: str,
    ) -> str:
        parsed = urllib.parse.urlsplit(url)
        try:
            return download_file(
                url, destination,
                mirror_path=parsed.path.lstrip("/")
                if parsed.hostname == "download.eclipse.org" else None,
                max_bytes=64 * 1024 * 1024,
                expected_sha256=expected_sha256,
            )
        except DownloadIntegrityError as error:
            raise JdtCompileError(
                "JDT_CANDIDATE_INTEGRITY_MISMATCH",
                f"Downloaded JDT artifact failed verification: {artifact}.",
                context={"artifact": artifact},
            ) from error
        except PreparationCancelled:
            raise
        except Exception as error:
            raise JdtCompileError(
                "JDT_CANDIDATE_INSTALL_FAILED",
                f"Unable to install locked JDT artifact: {artifact}.",
                context={"artifact": artifact, "retryable": True},
            ) from error

    def verify_worker_java(self, java_home: Path) -> WorkerJavaRuntime:
        home = java_home.expanduser().resolve(strict=False)

        def mismatch(message, major=None):
            override = self.lock.get("worker_runtime") == "temurin-21" and os.environ.get("JOLINK_WORKER_JAVA_HOME")
            worker = {"major": major, "required_minimum": self.worker_java_minimum,
                      "source": "JOLINK_WORKER_JAVA_HOME" if override else "candidate"}
            hint = ("Unset JOLINK_WORKER_JAVA_HOME to use the managed runtime, or set it to "
                    if override else "Use ")
            hint += (f"a 64-bit Java {self.worker_java_minimum}+ runtime and restart joLink MCP. "
                     "app_jdk_home, test_jdk_home and build_jdk_home do not select the Worker.")
            return JdtCompileError("JDT_WORKER_JDK_IDENTITY_MISMATCH", message,
                                   context={"worker_java": worker, "suggested_next_step": hint})

        executable = home / "bin" / (
            "java.exe" if os.name == "nt" else "java"
        )
        if not executable.is_file():
            raise mismatch("The JDT Worker Java executable is unavailable.")
        if self.worker_java_sha256 is not None:
            if _sha256_file(executable) != self.worker_java_sha256:
                raise mismatch("The JDT Worker JDK does not match the locked candidate.")
        try:
            observed = subprocess.run(
                [str(executable), "-XshowSettings:properties", "-version"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise mismatch("The JDT Worker JDK version could not be verified.") from error
        output = (observed.stderr or observed.stdout)
        match = re.search(
            r'version\s+"(?P<first>\d+)(?:\.(?P<second>\d+))?',
            output,
        )
        if match is None:
            raise mismatch("The JDT Worker JDK version output is unrecognized.")
        major = int(match.group("first"))
        if major == 1 and match.group("second") is not None:
            major = int(match.group("second"))
        if major < self.worker_java_minimum:
            raise mismatch(f"JDT Worker Java {major} is below the required minimum of "
                           f"Java {self.worker_java_minimum}.", major)
        data_model_match = re.search(
            r"(?m)^\s*sun\.arch\.data\.model\s*=\s*(32|64)\s*$",
            output,
        )
        if data_model_match is None:
            raise mismatch("The JDT Worker JDK data model could not be verified.", major)
        return WorkerJavaRuntime(
            home=home,
            executable=executable,
            major=major,
            data_model=int(data_model_match.group(1)),
        )

    def select_worker_java(
        self,
        preferred: Iterable[Path] = (),
    ) -> WorkerJavaRuntime:
        if self.lock.get("worker_runtime") == "temurin-21":
            from .worker_runtime import WorkerRuntimeError, managed_worker_java_home

            try:
                home = managed_worker_java_home()
                if not os.environ.get("JOLINK_WORKER_JAVA_HOME"):
                    # The pinned distribution was verified once at installation.
                    # Do not start another JVM just to re-probe it on every launch.
                    return WorkerJavaRuntime(
                        home, home / "bin" / ("java.exe" if os.name == "nt" else "java"), 21, 64
                    )
                return self.verify_worker_java(home)
            except WorkerRuntimeError as error:
                raise JdtCompileError("JDT_WORKER_RUNTIME_UNAVAILABLE", str(error)) from error
        candidates: list[Path] = [
            path.expanduser().resolve(strict=False) for path in preferred
        ]
        java_on_path = shutil.which("java")
        if java_on_path:
            candidates.append(Path(java_on_path).resolve().parent.parent)
        candidates.extend(Path.home().glob(".jdks/*"))
        candidates.extend(
            Path.home().glob(
                "Library/Java/JavaVirtualMachines/*/Contents/Home"
            )
        )
        candidates.extend(
            Path("/Library/Java/JavaVirtualMachines").glob("*/Contents/Home")
        )
        candidates.extend(Path("/usr/lib/jvm").glob("*"))
        for environment_name in ("JAVA_HOME",):
            value = os.environ.get(environment_name)
            if value:
                candidates.append(Path(value))
        seen: set[str] = set()
        compatible_32_bit = False
        for candidate in candidates:
            key = os.path.normcase(str(candidate))
            if key in seen:
                continue
            seen.add(key)
            try:
                runtime = self.verify_worker_java(candidate)
            except (OSError, JdtCompileError):
                continue
            if runtime.data_model != 64:
                compatible_32_bit = True
                continue
            return runtime
        if compatible_32_bit:
            raise JdtCompileError(
                "JDT_WORKER_64_BIT_JDK_UNAVAILABLE",
                "Only a 32-bit compatible Worker JDK was found; the product "
                "heap policy requires a 64-bit JDK.",
            )
        raise JdtCompileError(
            "JDT_WORKER_JDK_UNAVAILABLE",
            "The JDT Worker JDK used by the locked candidate was not found.",
        )

    def select_worker_java_home(
        self,
        preferred: Iterable[Path] = (),
    ) -> Path:
        """Compatibility wrapper for experiment callers."""

        return self.select_worker_java(preferred).home


class JdtWorkerClient:
    def __init__(
        self,
        process: subprocess.Popen[str],
        stderr_stream: Any,
        *,
        timeout: float,
        process_tree: ProcessTreeHandle | None = None,
    ) -> None:
        self.process = process
        self._stderr_stream = stderr_stream
        self.timeout = timeout
        self._process_tree = process_tree or ProcessTreeHandle.from_process(
            process  # type: ignore[arg-type]
        )
        self._terminator = ProcessTreeTerminator()
        self._close_lock = threading.Lock()
        self._closed = False
        self._frames: queue.Queue[str | None] = queue.Queue()
        self._reader = threading.Thread(target=self._read_stdout, daemon=True)
        self._reader.start()

    def _read_stdout(self) -> None:
        assert self.process.stdout is not None
        try:
            for line in self.process.stdout:
                self._frames.put(line.rstrip("\r\n"))
        finally:
            self._frames.put(None)

    def receive(self, timeout: float | None = None) -> dict[str, Any]:
        try:
            line = self._frames.get(
                timeout=self.timeout if timeout is None else timeout
            )
        except queue.Empty as error:
            raise JdtCompileError(
                "JDT_WORKER_TIMEOUT",
                "Timed out waiting for a JDT Worker response.",
            ) from error
        if line is None:
            raise JdtCompileError(
                "JDT_WORKER_EXITED",
                "The JDT Worker exited before returning a response.",
                context={"return_code": self.process.poll()},
            )
        try:
            frame = json.loads(line)
        except json.JSONDecodeError as error:
            raise JdtCompileError(
                "JDT_WORKER_PROTOCOL_ERROR",
                "The JDT Worker returned a non-JSON protocol frame.",
            ) from error
        if not isinstance(frame, dict):
            raise JdtCompileError(
                "JDT_WORKER_PROTOCOL_ERROR",
                "The JDT Worker response is not an object.",
            )
        return frame

    def command(
        self,
        command: str,
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        if self.process.stdin is None:
            raise JdtCompileError(
                "JDT_WORKER_EXITED",
                "The JDT Worker input stream is unavailable.",
            )
        try:
            self.process.stdin.write(command + "\n")
            self.process.stdin.flush()
        except (BrokenPipeError, OSError) as error:
            raise JdtCompileError(
                "JDT_WORKER_EXITED",
                "The JDT Worker input stream closed unexpectedly.",
            ) from error
        return self.receive(timeout=timeout)

    def close(self) -> bool:
        with self._close_lock:
            if self._closed:
                return self.process.poll() is not None
            self._closed = True
        try:
            if self.process.poll() is None:
                try:
                    frame = self.command("STOP", timeout=1.5)
                    acknowledged = (
                        frame.get("ok") is True
                        and frame.get("status") == "stopped"
                    )
                except JdtCompileError:
                    acknowledged = False
                try:
                    self.process.wait(timeout=1.5)
                except subprocess.TimeoutExpired:
                    self.process.terminate()
                    try:
                        self.process.wait(timeout=1.0)
                    except subprocess.TimeoutExpired:
                        self.process.kill()
                        self.process.wait(timeout=1.0)
                return acknowledged and self.process.poll() is not None
            return True
        finally:
            if not self._stderr_stream.closed:
                self._stderr_stream.close()

    def force_close(self) -> bool:
        with self._close_lock:
            if self._closed:
                return self.process.poll() is not None
            self._closed = True
        report = self._terminator.terminate(
            self._process_tree,
            deadline=time.monotonic() + 5.0,
            force=True,
        )
        if not self._stderr_stream.closed:
            self._stderr_stream.close()
        return report.terminated


@dataclass(frozen=True)
class JdtCompileResult:
    compile_ok: bool
    actual_build_kind: str | None
    compiled_source_count: int | None
    compiled_source_units: tuple[str, ...]
    changed_classes: tuple[str, ...]
    deleted_classes: tuple[str, ...]
    changed_resources: tuple[str, ...]
    deleted_resources: tuple[str, ...]
    error_count: int
    warning_count: int
    diagnostics: tuple[dict[str, Any], ...]
    diagnostics_truncated: bool
    elapsed_ms: float
    source_changes_pending: bool
    output_directory: Path
    runtime_changed_classes: tuple[str, ...] = ()
    runtime_deleted_classes: tuple[str, ...] = ()
    runtime_changed_resources: tuple[str, ...] = ()
    runtime_deleted_resources: tuple[str, ...] = ()
    main_compile_ok: bool = True
    test_compile_ok: bool = True
    main_error_count: int = 0
    test_error_count: int = 0
    main_warning_count: int = 0
    test_warning_count: int = 0
    test_output_directory: Path | None = None
    deleted_source_units: tuple[str, ...] = ()
    jdt_build_ms: float = 0.0
    diagnostics_ms: float = 0.0


@dataclass(frozen=True)
class JdtBuildWorldPlan:
    project_root: Path
    module_root: Path
    source_roots: tuple[Path, ...]
    dependency_entries: tuple[Path, ...]
    processor_entries: tuple[Path, ...]
    lombok_entries: tuple[Path, ...]
    target_java_home: Path
    source_encoding: str
    source_level: int
    target_level: int
    fingerprint: str
    configuration_inputs: tuple[Path, ...]
    configuration_environment_names: tuple[str, ...]
    javac_executable: Path
    release_level: int | None = None
    method_parameters: bool = False
    freshness_entries: tuple[Path, ...] = ()
    resource_roots: tuple[Path, ...] = ()
    resource_fingerprint: str = ""
    worker_min_heap_mb: int = 64
    worker_max_heap_mb: int = 2048
    worker_java_home: Path | None = None
    worker_java_major: int | None = None
    system_entries: tuple[Path, ...] = ()
    modules: tuple[dict[str, Any], ...] = ()
    skipped_compiler_checks: tuple[str, ...] = ()
    skipped_build_steps: tuple[str, ...] = ()
    processor_names: tuple[str, ...] = ()
    processor_options: dict[str, str | None] = field(default_factory=dict)
    preparation_inputs: tuple[Path, ...] = ()
    preparation_named_outputs: tuple[Path, ...] = ()
    preparation_generated_roots: tuple[Path, ...] = ()
    preparation_roots: tuple[Path, ...] = ()
    preparation_resource_sets: tuple[dict[str, Any], ...] = ()
    configuration_stamps: dict[str, str] | None = None
    environment_stamps: dict[str, str] | None = None
    preparation_baseline: dict[str, Any] | None = None
    compilation_configuration: dict[str, Any] = field(default_factory=dict)
    compile_environment: dict[str, Any] = field(default_factory=dict)
    backend_selection: dict[str, str] | None = None
    generated_source_directory: Path | None = None
    processor_source_roots: tuple[Path, ...] | None = None
    module_name: str | None = None
    module_descriptor: Path | None = None
    module_path: tuple[Path, ...] = ()
    patch_module: str | None = None
    add_reads: tuple[str, ...] = ()
    add_exports: tuple[str, ...] = ()

    def is_fresh(self) -> bool:
        configuration_fresh = self.fingerprint == build_world_fingerprint(
            configuration_inputs=self.configuration_inputs,
            configuration_environment_names=(
                self.configuration_environment_names
            ),
            javac_executable=self.javac_executable,
            compile_classpath=(
                self.freshness_entries or self.dependency_entries
            ),
        )
        if not configuration_fresh:
            return False
        if not self.resource_roots:
            return True
        return self.resource_fingerprint == resource_tree_fingerprint(
            self.resource_roots
        )


def resource_tree_fingerprint(roots: Sequence[Path]) -> str:
    digest = hashlib.sha256()
    for root in roots:
        normalized = root.expanduser().resolve(strict=False)
        digest.update(
            str(normalized).encode("utf-8", errors="surrogateescape")
        )
        if not normalized.is_dir():
            digest.update(b"<absent>")
            continue
        for path in sorted(normalized.rglob("*")):
            if not path.is_file():
                continue
            digest.update(
                path.relative_to(normalized).as_posix().encode("utf-8")
            )
            try:
                digest.update(path.read_bytes())
            except OSError:
                digest.update(b"<unreadable>")
    return digest.hexdigest()


def discover_java8_system_entries(java_home: Path) -> tuple[Path, ...]:
    """Return the Java 8 boot/ext archives needed by the frozen JDT model."""

    home = java_home.expanduser().resolve(strict=True)
    runtime = home / "jre" if (home / "jre").is_dir() else home
    candidates = [
        runtime / "lib" / name
        for name in (
            "resources.jar",
            "rt.jar",
            "jsse.jar",
            "jce.jar",
            "charsets.jar",
            "jfr.jar",
        )
    ]
    for directory in (
        runtime / "lib" / "ext",
        runtime / "lib" / "endorsed",
        home / "lib" / "endorsed",
    ):
        if directory.is_dir():
            candidates.extend(sorted(directory.glob("*.jar")))
    entries: list[Path] = []
    seen: set[str] = set()
    for candidate in candidates:
        resolved = candidate.resolve(strict=False)
        key = os.path.normcase(str(resolved))
        if not resolved.is_file() or key in seen:
            continue
        seen.add(key)
        entries.append(resolved)
    if not any(path.name == "rt.jar" for path in entries):
        raise JdtCompileError(
            "JDT_TARGET_PLATFORM_UNAVAILABLE",
            "The frozen product JDT model requires a Java 8 rt.jar platform.",
        )
    return tuple(entries)


def _ct_sym_release_code(level: int) -> str:
    return str(level) if level < 10 else chr(65 + level - 10)


@lru_cache(maxsize=32)
def _inspect_ct_sym(path_text: str, mtime_ns: int, size: int) -> tuple[frozenset[str], dict[str, frozenset[str]]]:
    releases: set[str] = set()
    modules_by_code: dict[str, set[str]] = {}
    with zipfile.ZipFile(path_text) as archive:
        for name in archive.namelist():
            parts = name.split("/")
            codes = parts[0]
            if not codes:
                continue
            for code in codes:
                releases.add(code)
            if len(parts) >= 3 and parts[2] == "module-info.sig":
                for code in codes:
                    modules_by_code.setdefault(code, set()).add(parts[1])
    return frozenset(releases), {code: frozenset(mods) for code, mods in modules_by_code.items()}


def _ct_sym_info(java_home: Path) -> tuple[frozenset[str], dict[str, frozenset[str]]] | None:
    try:
        home = java_home.expanduser().resolve(strict=True)
        if not (home / "lib/jrt-fs.jar").is_file():
            return None
        ct_sym = home / "lib/ct.sym"
        if not ct_sym.is_file():
            return None
        stat = ct_sym.stat()
        return _inspect_ct_sym(str(ct_sym), stat.st_mtime_ns, stat.st_size)
    except (OSError, zipfile.BadZipFile):
        return None


def ct_sym_release_supported(java_home: Path, release_level: int) -> bool:
    info = _ct_sym_info(java_home)
    if info is None:
        return False
    return _ct_sym_release_code(int(release_level)) in info[0]


def ct_sym_modules(java_home: Path, release_level: int) -> frozenset[str] | None:
    info = _ct_sym_info(java_home)
    if info is None:
        return None
    code = _ct_sym_release_code(int(release_level))
    if code not in info[0]:
        return None
    return info[1].get(code, frozenset())


def discover_target_system_entries(
    java_home: Path,
    target_level: int = 8,
) -> tuple[Path, ...]:
    level = int(target_level)
    if level not in SUPPORTED_JAVA_LEVELS:
        raise JdtCompileError(
            "JDT_TARGET_PLATFORM_UNSUPPORTED",
            "The product JDT model supports Java target 8 through 26.",
        )
    home = java_home.expanduser().resolve(strict=True)
    jrt = home / "lib/jrt-fs.jar"
    if jrt.is_file():
        return (jrt,)
    if level == 8:
        return discover_java8_system_entries(home)
    raise JdtCompileError(
        "JDT_TARGET_PLATFORM_UNAVAILABLE",
        "The target JDK has no jrt-fs.jar system image.",
    )


def resolve_compile_platform(
    compiler_home: Path,
    *,
    compiler_major: int | None,
    target_level: int,
    release_level: int | None,
    preferred: Iterable[Path] = (),
) -> tuple[Path, int | None]:
    """Choose the system library JDK and whether JDT --release (ct.sym) is active.

    - Without --release (source/target only), javac compiles against the active
      compiler JDK's own standard library while emitting target_level bytecode.
    - With --release N, use the compiler JDK's ct.sym when available (matching
      native javac --release N without requiring an older JDK installation), or
      fall back to an installed JDK N target platform.
    """
    target = int(target_level)
    if target not in SUPPORTED_JAVA_LEVELS:
        raise JdtCompileError(
            "JDT_TARGET_PLATFORM_UNSUPPORTED",
            "The bundled JDT supports target 8 through 26.",
        )
    home = compiler_home.expanduser().resolve(strict=False)
    if release_level is None:
        return home, None
    release = int(release_level)
    if release not in SUPPORTED_JAVA_LEVELS:
        raise JdtCompileError(
            "JDT_TARGET_PLATFORM_UNSUPPORTED",
            "The bundled JDT supports target 8 through 26.",
        )
    major = compiler_major
    if major is None and home.is_dir():
        major = JavaToolchainCandidate.from_home(home, "compile_platform").major_version
    if major == release:
        return home, None
    if major is not None and major > release and ct_sym_release_supported(home, release):
        return home, release
    return select_target_system_home((home, *preferred), release), None


def select_target_system_home(
    preferred: Iterable[Path], target_level: int
) -> Path:
    """Find a project target platform independently of the private Worker runtime."""

    if int(target_level) not in SUPPORTED_JAVA_LEVELS:
        raise JdtCompileError(
            "JDT_TARGET_PLATFORM_UNSUPPORTED",
            "The bundled JDT supports target 8 through 26.",
        )
    candidates = [path.expanduser() for path in preferred]
    java_home = os.environ.get("JAVA_HOME")
    if java_home:
        candidates.append(Path(java_home))
    candidates.extend(Path.home().glob(".jdks/*"))
    candidates.extend(Path.home().glob(
        "Library/Java/JavaVirtualMachines/*/Contents/Home"
    ))
    candidates.extend(Path("/Library/Java/JavaVirtualMachines").glob(
        "*/Contents/Home"
    ))
    candidates.extend(Path("/usr/lib/jvm").glob("*"))
    for environment in ("ProgramFiles", "ProgramFiles(x86)"):
        base = os.environ.get(environment)
        if base:
            candidates.extend(Path(base).joinpath("Java").glob("*"))
    seen: set[str] = set()
    def installed_homes():
        # Preserve the existing preference order. Only consult additional local
        # registrations if none of those candidates provides this exact target.
        yield from candidates
        from .idea_environment import IdeaBuildPreferences, IdeaEnvironmentImporter
        from .toolchain import JavaToolchainResolver

        yield from IdeaEnvironmentImporter().registered_jdk_homes()
        yield from (candidate.home for candidate in JavaToolchainResolver().candidates(
            preferences=IdeaBuildPreferences(), explicit_reference=None, for_build=True,
        ))

    for candidate in installed_homes():
        home = candidate.resolve(strict=False)
        key = os.path.normcase(str(home))
        if key in seen:
            continue
        seen.add(key)
        try:
            if int(target_level) == 8:
                discover_java8_system_entries(home)
                return home
            version = JavaToolchainCandidate(
                home=home,
                java_executable=home / "bin" / (
                    "java.exe" if os.name == "nt" else "java"
                ),
                javac_executable=home / "bin" / (
                    "javac.exe" if os.name == "nt" else "javac"
                ),
                source="target_system_discovery",
            ).major_version
            if version == int(target_level):
                discover_target_system_entries(home, target_level)
                return home
        except (OSError, JdtCompileError):
            continue
    raise JdtCompileError(
        "JDT_TARGET_PLATFORM_UNAVAILABLE",
        f"No installed JDK {int(target_level)} target platform was found.",
    )


class PersistentJdtCompileSession:
    """One long-lived JavaBuilder state for one frozen Build World."""

    def __init__(
        self,
        *,
        root: Path,
        candidate: JdtCandidate,
        worker_java_home: Path,
        source_roots: Sequence[Path],
        baseline_source_roots: Sequence[Path] | None = None,
        classpath_entries: Sequence[Path],
        source_encoding: str,
        source_level: int = 8,
        target_level: int | None = None,
        release_level: int | None = None,
        method_parameters: bool = False,
        test_source_roots: Sequence[Path] = (),
        baseline_test_source_roots: Sequence[Path] | None = None,
        test_classpath_entries: Sequence[Path] = (),
        baseline_main_output: Path | None = None,
        baseline_test_output: Path | None = None,
        processor_entries: Sequence[Path] = (),
        processor_names: Sequence[str] = (),
        processor_options: dict[str, str | None] | None = None,
        generated_source_directory: Path | None = None,
        processor_source_roots: Sequence[Path] | None = None,
        module_name: str | None = None,
        module_descriptor: Path | None = None,
        module_path: Sequence[Path] = (),
        patch_module: str | None = None,
        add_reads: Sequence[str] = (),
        add_exports: Sequence[str] = (),
        java_agents: Sequence[str] = (),
        extra_jvm_arguments: Sequence[str] = (),
        min_heap_mb: int = 64,
        max_heap_mb: int = 2048,
        timeout: float = 600.0,
        preserve_root_on_close: bool = False,
    ) -> None:
        self.root = root.expanduser().resolve(strict=False)
        self.candidate = candidate
        self.worker_java_home = worker_java_home
        self.source_roots = tuple(
            path.expanduser().resolve(strict=False) for path in source_roots
        )
        self.baseline_source_roots = tuple(
            path.expanduser().resolve(strict=baseline_source_roots is not None)
            for path in (baseline_source_roots or source_roots)
        )
        if len(self.baseline_source_roots) != len(self.source_roots):
            raise JdtCompileError(
                "JDT_SOURCE_SNAPSHOT_INVALID",
                "The frozen source snapshot does not match source roots.",
            )
        self.classpath_entries = tuple(Path(path) for path in classpath_entries)
        self.test_source_roots = tuple(
            path.expanduser().resolve(strict=False) for path in test_source_roots
        )
        self.baseline_test_source_roots = tuple(
            path.expanduser().resolve(strict=baseline_test_source_roots is not None)
            for path in (baseline_test_source_roots or test_source_roots)
        )
        if len(self.baseline_test_source_roots) != len(self.test_source_roots):
            raise JdtCompileError(
                "JDT_TEST_SOURCE_SNAPSHOT_INVALID",
                "The frozen test source snapshot does not match test roots.",
            )
        self.test_classpath_entries = tuple(
            # A workspace dependency may not have any output before JDT's first build.
            path.expanduser().resolve(strict=False)
            for path in test_classpath_entries
        )
        self.baseline_main_output = (
            baseline_main_output.expanduser().resolve(strict=True)
            if baseline_main_output is not None
            else None
        )
        self.baseline_test_output = (
            baseline_test_output.expanduser().resolve(strict=True)
            if baseline_test_output is not None
            else None
        )
        self.source_encoding = source_encoding
        if int(source_level) not in SUPPORTED_JAVA_LEVELS:
            raise JdtCompileError(
                "JDT_SOURCE_LEVEL_UNSUPPORTED",
                "The product JDT Worker supports source level 8 through 26.",
            )
        self.source_level = int(source_level)
        effective_target = self.source_level if target_level is None else int(target_level)
        if effective_target not in SUPPORTED_JAVA_LEVELS or effective_target < self.source_level:
            raise JdtCompileError(
                "JDT_TARGET_LEVEL_UNSUPPORTED",
                "The product JDT Worker supports target level 8 through 26 at or above source level.",
            )
        self.target_level = effective_target
        if release_level is not None and int(release_level) not in SUPPORTED_JAVA_LEVELS:
            raise JdtCompileError(
                "JDT_TARGET_PLATFORM_UNSUPPORTED",
                "The product JDT Worker supports release level 8 through 26.",
            )
        self.release_level = int(release_level) if release_level is not None else None
        self.method_parameters = bool(method_parameters)
        self.processor_entries = tuple(
            path.expanduser().resolve(strict=True) for path in processor_entries
        )
        self.java_agents = tuple(java_agents)
        lombok = tuple(a for a in self.java_agents if a.endswith("=ECJ"))
        self._lombok = LombokConfigurationInputs(self.root, enabled=bool(lombok), java_agents=lombok)
        self._processor_inputs = ProcessorFileInputs()
        self.module_name = module_name
        self.module_descriptor = module_descriptor
        self.module_path = tuple(Path(p) for p in module_path)
        self.patch_module = patch_module
        self.add_reads = tuple(add_reads)
        self.add_exports = tuple(add_exports)
        self.processor_source_roots = (tuple(Path(p) for p in processor_source_roots)
                                       if processor_source_roots is not None else None)
        self.generated_source_directory = (
            Path(generated_source_directory).resolve(strict=False)
            if generated_source_directory is not None else None
        )
        self.processor_names = tuple(processor_names)
        self.processor_options = dict(processor_options or {})
        self.extra_jvm_arguments = tuple(extra_jvm_arguments)
        if not 32 <= int(min_heap_mb) <= 8192:
            raise JdtCompileError(
                "JDT_WORKER_HEAP_INVALID",
                "JDT Worker min_heap_mb must be between 32 and 8192.",
            )
        if not 256 <= int(max_heap_mb) <= 8192:
            raise JdtCompileError(
                "JDT_WORKER_HEAP_INVALID",
                "JDT Worker max_heap_mb must be between 256 and 8192.",
            )
        if int(min_heap_mb) > int(max_heap_mb):
            raise JdtCompileError(
                "JDT_WORKER_HEAP_INVALID",
                "JDT Worker min_heap_mb may not exceed max_heap_mb.",
            )
        self.min_heap_mb = int(min_heap_mb)
        self.max_heap_mb = int(max_heap_mb)
        self.timeout = timeout
        self.preserve_root_on_close = bool(preserve_root_on_close)
        self.private_project = self.root / "workspace/plain-fixture"
        self.private_source = self.private_project / "src"
        self.output_directory = self.private_project / "bin"
        self.private_test_source = self.private_project / "test-src"
        self.test_output_directory = self.private_project / "test-bin"
        self._source_map: dict[Path, Path] = {}
        self._source_stamps: dict[Path, tuple[int, ...]] = {}
        self._pending_outputs: dict[str, bool] = {}
        self._client: JdtWorkerClient | None = None
        self._poisoned = False
        self._poison_reason = ""
        self._baseline_ready = False
        self._working_compile_state = "unknown"
        self._last_compile_diagnostics: tuple[dict[str, Any], ...] = ()
        self._last_compile_error_count = 0
        self._native_full_resource_manifest: dict[str, str] = {}
        self._worker_ready_frame: dict[str, Any] = {}
        self._last_close_clean = False
        self._state_lock = threading.RLock()
        self._operation_lock = threading.Lock()

    @property
    def ready(self) -> bool:
        with self._state_lock:
            return bool(
                self._client is not None
                and self._client.process.poll() is None
                and not self._poisoned
                and self._baseline_ready
            )

    @property
    def working_compile_state(self) -> str:
        with self._state_lock:
            return self._working_compile_state

    @property
    def last_compile_diagnostics(self) -> tuple[dict[str, Any], ...]:
        with self._state_lock:
            return tuple(dict(value) for value in self._last_compile_diagnostics)

    @property
    def last_compile_error_count(self) -> int:
        with self._state_lock:
            return self._last_compile_error_count

    @property
    def native_full_resource_manifest(self) -> dict[str, str]:
        """Resources produced by JDT FULL before formal-resource overlay."""

        with self._state_lock:
            return dict(self._native_full_resource_manifest)

    @property
    def last_close_clean(self) -> bool:
        with self._state_lock:
            return self._last_close_clean

    @property
    def workspace_reopened(self) -> bool:
        with self._state_lock:
            return self._worker_ready_frame.get(
                "workspace_project_state"
            ) == "reopened"

    def start(
        self,
        *,
        reuse_workspace: bool = False,
        build_on_reuse: bool = True,
        reuse_source_mirror: bool = False,
    ) -> JdtCompileResult:
        with self._operation_lock:
            with self._state_lock:
                if self._poisoned:
                    raise self._poisoned_error()
                if self._client is not None:
                    raise JdtCompileError(
                        "JDT_SESSION_ALREADY_STARTED",
                        "The JDT CompileSession is already active.",
                    )
            client: JdtWorkerClient | None = None
            try:
                if reuse_workspace:
                    if not self.private_project.is_dir():
                        raise JdtCompileError(
                            "JDT_WORKSPACE_RESTORE_UNAVAILABLE",
                            "The saved JDT workspace is unavailable.",
                        )
                    if build_on_reuse:
                        with observation.measure("source_prepare"):
                            self._synchronize_persisted_sources()
                    else:
                        with observation.measure("source_prepare"):
                            self._restore_persisted_source_map()
                elif reuse_source_mirror:
                    self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
                    with observation.measure("source_prepare"):
                        self._sync_source_mirror_from_index()
                else:
                    self.root.mkdir(parents=True, exist_ok=False, mode=0o700)
                    with observation.measure("source_prepare"):
                        self._materialize_sources()
                with observation.measure("worker_start"):
                    client = self._start_worker(reuse_workspace=reuse_workspace)
                with self._state_lock:
                    self._client = client
                self._lombok.generated_roots = self._generated_source_origins()
                self._processor_inputs.configure(self._processor_input_scopes())
                t_cfg = time.monotonic()
                self._configure_processor_resources(client)
                t_lombok = time.monotonic()
                self._lombok.refresh(client, self._source_map, force=True)
                lombok_ms = (time.monotonic() - t_lombok) * 1000
                t_proc = time.monotonic()
                config_changed = self._lombok.dirty | self._processor_inputs.refresh(self._source_map)
                proc_inputs_ms = (time.monotonic() - t_proc) * 1000
                log_diagnostic(
                    logger, logging.INFO,
                    "jdt.worker.configured workspace=%r reuse_workspace=%s "
                    "total_ms=%.1f lombok_ms=%.1f processor_inputs_ms=%.1f config_changed=%s",
                    str(self.root), reuse_workspace,
                    (time.monotonic() - t_cfg) * 1000, lombok_ms, proc_inputs_ms, len(config_changed),
                )
                if reuse_workspace and not self.workspace_reopened:
                    raise JdtCompileError(
                        "JDT_WORKSPACE_NOT_REOPENED",
                        "The Worker did not reopen the saved JDT workspace.",
                    )
                if reuse_workspace and not build_on_reuse:
                    self._baseline_ready = True
                    result = JdtCompileResult(
                        compile_ok=self._working_compile_state == "valid",
                        actual_build_kind=None,
                        compiled_source_count=0,
                        compiled_source_units=(),
                        changed_classes=(),
                        deleted_classes=(),
                        changed_resources=(),
                        deleted_resources=(),
                        error_count=self._last_compile_error_count,
                        warning_count=0,
                        diagnostics=self._last_compile_diagnostics,
                        diagnostics_truncated=False,
                        elapsed_ms=0.0,
                        source_changes_pending=False,
                        output_directory=self.output_directory,
                    )
                else:
                    result = self._build(
                        "INCREMENTAL" if reuse_workspace else "FULL",
                        source_changes_pending=False,
                        touched_sources=tuple(self._source_map[source].relative_to(self.private_project).as_posix()
                                              for source in config_changed) if reuse_workspace else (),
                    )
                if self.test_source_roots or self.baseline_main_output is not None:
                    self._native_full_resource_manifest = (
                        self._native_resource_manifest()
                    )
                self._restore_frozen_resources()
                return result
            except Exception:
                with self._state_lock:
                    self._client = None
                if client is not None:
                    client.force_close()
                self._source_map.clear()
                report.worker_failed(self.root / "worker.stderr.log")
                shutil.rmtree(self.root, ignore_errors=True)
                raise

    def _write_worker_inputs(
        self,
    ) -> tuple[Path, Path | None, Path | None]:
        classpath_file = self.root / "worker-classpath.private.txt"
        classpath_file.write_text(
            "".join(f"{path}\n" for path in self.classpath_entries),
            encoding="utf-8",
        )
        processor_file: Path | None = None
        if self.processor_entries:
            processor_file = self.root / "apt-processors.private.txt"
            processor_file.write_text(
                "".join(f"{path}\n" for path in self.processor_entries),
                encoding="utf-8",
            )
        else:
            (self.root / "apt-processors.private.txt").unlink(missing_ok=True)
        test_classpath_file: Path | None = None
        if self.test_source_roots:
            test_classpath_file = self.root / "worker-test-classpath.private.txt"
            test_classpath_file.write_text(
                "".join(f"{path}\n" for path in self.test_classpath_entries),
                encoding="utf-8",
            )
        else:
            (self.root / "worker-test-classpath.private.txt").unlink(
                missing_ok=True
            )
        return classpath_file, processor_file, test_classpath_file

    def compile_snippet(
        self, expression: str, declaring_type: str,
        local_types: Iterable[str] = (), local_names: Iterable[str] = (),
        is_static: bool = False, imports: Iterable[str] = (),
        is_constructor: bool = False,
    ) -> dict[str, object]:
        """Compile a suspended-frame expression; never write business outputs."""
        def encode(value: str) -> str:
            return base64.b64encode(value.encode("utf-8")).decode("ascii")

        names, types, imported = tuple(local_names), tuple(local_types), tuple(imports)
        if len(names) != len(types):
            raise ValueError("Local variable names and types must have equal lengths.")
        properties = {
            "expression": encode(expression), "declaring_type": encode(declaring_type),
            "is_static": str(is_static).lower(), "is_constructor": str(is_constructor).lower(),
            "local_count": str(len(names)), "import_count": str(len(imported)),
        }
        for index, (name, signature) in enumerate(zip(names, types)):
            properties[f"local_name.{index}"] = encode(name)
            properties[f"local_type.{index}"] = encode(signature)
        for index, imported_type in enumerate(imported):
            properties[f"import.{index}"] = encode(imported_type)
        request = encode("\n".join(f"{key}={value}" for key, value in properties.items()))
        with self._operation_lock:
            if not self.ready:
                raise JdtCompileError("JDT_SESSION_NOT_READY", "The JDT CompileSession is not active.")
            return self._client.command(f"COMPILE_SNIPPET\t{request}")

    def compile(self, source_files: Iterable[Path]) -> JdtCompileResult:
        """Copy only requested edits and consume JavaBuilder's output delta."""
        with self._operation_lock:
            if self._poisoned:
                raise self._poisoned_error()
            if not self.ready:
                raise JdtCompileError(
                    "JDT_SESSION_NOT_READY", "The JDT CompileSession is not active."
                )
            touched: list[str] = []
            config_changed = self._configuration_source_changes()
            selected = {}
            index_changed = False
            for raw in dict.fromkeys((*source_files, *config_changed)):
                source = raw.expanduser().resolve(strict=False)
                roots = [root for root in self.workspace_source_roots() if source.is_relative_to(root)]
                if roots and not any(self._source_included(source, root) for root in roots):
                    continue
                content = source.read_bytes() if source.is_file() else None
                previous = self._source_map.get(source)
                if (
                    source not in config_changed and content is not None and previous is not None
                    and source in self._source_stamps and previous.is_file()
                    and content == previous.read_bytes()
                ):
                    # Explicit reload of unchanged bytes needs no header parse.
                    # A legacy index has no stamps until its layout is migrated.
                    index_changed |= not self._stamp_matches(
                        self._source_stamps[source], self._source_stamp(source)
                    )
                    self._remember_source(source, previous)
                    continue
                private = (
                    self._private_path_for_workspace_source(source, content)
                    if content is not None else self._source_map.get(source)
                )
                if private is None:
                    raise JdtCompileError(
                        "SOURCE_OUTSIDE_BUILD_WORLD",
                        "A reload source is outside this CompileSession.",
                    )
                selected[source] = (private, content)
            # Check destinations once before writes, including package swaps in
            # one batch. Never silently overwrite another compilation unit.
            owners = {p: s for s, p in self._source_map.items() if s not in selected}
            planned = {}
            for source, (private, content) in selected.items():
                if content is None:
                    continue
                self._check_source_collision(private, content, owners)
                if private in planned and planned[private] != content:
                    self._source_collision()
                planned[private] = content
            retained = set(owners) | set(planned)
            for source in selected:
                old = self._source_map.pop(source, None)
                self._source_stamps.pop(source, None)
                if old is not None and old not in retained:
                    old.unlink(missing_ok=True)
                    touched.append(old.relative_to(self.private_project).as_posix())
            for source, (private, content) in selected.items():
                if content is None:
                    continue
                original = private.read_bytes() if private.is_file() else None
                self._remember_source(source, private)
                if content == original:
                    if source in config_changed:
                        touched.append(private.relative_to(self.private_project).as_posix())
                    continue
                private.parent.mkdir(parents=True, exist_ok=True)
                private.write_bytes(content)
                touched.append(private.relative_to(self.private_project).as_posix())
            # New files/directories also need their original configuration scope.
            self._lombok.refresh(self._client, self._source_map)
            touched.extend(self._source_map[source].relative_to(self.private_project).as_posix()
                           for source in self._lombok.dirty if source in self._source_map)
            touched = list(dict.fromkeys(touched))
            if touched or self.generation_pending:
                result = self._build(
                    "INCREMENTAL",
                    source_changes_pending=False,
                    touched_sources=tuple(touched),
                )
                # Fast Test still overlays its baseline test resources. Runtime
                # keeps resources outside bin, so its reload copies none.
                if self.baseline_main_output is not None or self.baseline_test_output is not None:
                    self._restore_frozen_resources()
            else:
                if selected or index_changed:
                    self.save_source_index()
                result = JdtCompileResult(
                    compile_ok=self._working_compile_state == "valid",
                    actual_build_kind=None,
                    compiled_source_count=0,
                    compiled_source_units=(),
                    changed_classes=(),
                    deleted_classes=(),
                    changed_resources=(),
                    deleted_resources=(),
                    error_count=self._last_compile_error_count,
                    warning_count=0,
                    diagnostics=self._last_compile_diagnostics,
                    diagnostics_truncated=False,
                    elapsed_ms=0.0,
                    source_changes_pending=False,
                    output_directory=self.output_directory,
                )
            return replace(result, **self._publication_delta())

    def _private_path_for_workspace_source(
        self, source: Path, content: bytes | None = None,
    ) -> Path | None:
        matches: list[Path] = []
        for root, _baseline, destination, encoding in self._source_locations():
            if source.is_relative_to(root) and self._source_included(source, root, destination):
                relative = (
                    source_relative_path(content, source.name, encoding)
                    if content is not None else None
                )
                matches.append(destination / (relative or source.relative_to(root)))
        if len(matches) != 1:
            return None
        return matches[0]

    @staticmethod
    def _source_collision() -> None:
        raise JdtCompileError(
            "SOURCE_ROOT_COLLISION",
            "Two source roots map different Java files to one compilation path.",
        )

    def _check_source_collision(self, private, content, owners) -> None:
        if private in owners and private.read_bytes() != content:
            self._source_collision()

    def class_file(self, relative: str) -> tuple[str, Path]:
        return relative, self.output_directory / relative

    def accept_baseline(self) -> None:
        with self._state_lock:
            self._pending_outputs.clear()
            self._baseline_ready = True
            self._working_compile_state = "valid"
            self._last_compile_diagnostics = ()
            self._last_compile_error_count = 0

    @staticmethod
    def _source_stamp(source: Path) -> tuple[int, int, int] | None:
        try:
            metadata = source.stat()
            return metadata.st_mtime_ns, metadata.st_size, metadata.st_ctime_ns
        except FileNotFoundError:
            return None

    @staticmethod
    def _stamp_matches(saved: tuple[int, ...] | None, current: tuple[int, int, int] | None) -> bool:
        if saved is None or current is None:
            return False
        if len(saved) == 3:
            return saved == current
        if len(saved) == 2:
            return saved == current[:2]
        return False

    def _remember_source(self, source: Path, private: Path) -> None:
        stamp = self._source_stamp(source)
        if stamp is not None:
            self._source_map[source] = private
            self._source_stamps[source] = stamp

    def workspace_source_changes(self) -> tuple[Path, ...]:
        """Find edits using saved size/mtime/ctime via os.scandir; do not reread unchanged sources."""
        observed: set[Path] = set()
        changed: set[Path] = set()
        scan_started = time.monotonic()
        with observation.measure("source_scan"):
            for root in self.workspace_source_roots():
                for source, _rel, stamp in _scan_java_files(
                    root,
                    include=lambda rel, root=root: self._source_included(root / rel, root),
                    reject_symlinks=False,
                ):
                    observed.add(source)
                    if not self._stamp_matches(self._source_stamps.get(source), stamp):
                        changed.add(source)
            changed.update(set(self._source_map) - observed)
        scan_ms = (time.monotonic() - scan_started) * 1000
        config_started = time.monotonic()
        with self._operation_lock:
            if self._client is not None:
                changed.update(self._configuration_source_changes())
        config_ms = (time.monotonic() - config_started) * 1000
        result = tuple(sorted(changed, key=str))
        log_diagnostic(
            logger, logging.INFO,
            "jdt.sources.changed workspace=%r observed_sources=%s changed_sources=%s "
            "added_sources=%s deleted_sources=%s scan_ms=%.1f config_ms=%.1f sample=%s sample_truncated=%s",
            str(self.root), len(observed), len(result),
            lambda: len(observed - set(self._source_map)),
            lambda: len(set(self._source_map) - observed),
            scan_ms, config_ms,
            lambda: json.dumps([str(path) for path in result[:16]], ensure_ascii=True), len(result) > 16,
        )
        return result

    def workspace_source_roots(self) -> tuple[Path, ...]:
        return (*self.source_roots, *self.test_source_roots)

    @property
    def module_metadata(self) -> dict:
        return dict(self._worker_ready_frame.get("module_metadata", {}))

    def module_runtime_scopes(self):
        return {self.private_project.name: {
            "output": self.output_directory, "module_path": self.module_path,
            "resources": (), "scope": "main",
        }}

    def capture_runtime_module_packages(self) -> dict[Path, tuple[str, ...]]:
        """Snapshot named-module packages once per application JVM, not per edit."""
        if not any(info.get("module_name") for info in self.module_metadata.values()):
            return {}
        with self._operation_lock:
            if self._client is None:
                raise JdtCompileError("JDT_SESSION_NOT_READY", "JDT is not running.")
            result = self._client.command("MODULE_PACKAGES")
        if result.get("ok") is not True:
            raise JdtCompileError("MODULE_PACKAGES_FAILED", result.get("message", "Cannot read module packages."))
        scopes = self.module_runtime_scopes()
        return {Path(scopes[name]["output"]): tuple(info["packages"])
                for name, info in result["modules"].items() if info is not None}

    def _processor_input_scopes(self) -> dict[Path, dict]:
        return {self.private_project: self.processor_options} if self.processor_entries else {}

    def _processor_resource_scopes(self):
        roots = self.workspace_source_roots() if self.processor_source_roots is None else self.processor_source_roots
        return {self.private_project: (roots, ())} if self.processor_entries else {}

    def _configure_processor_resources(self, client) -> None:
        scopes = self._processor_resource_scopes()
        if not scopes:
            return
        encode = lambda value: base64.b64encode(str(value).encode("utf-8")).decode("ascii")
        mapping = self.root / "apt-source-paths.txt"
        lines = []
        for project, (sources, outputs) in scopes.items():
            name = encode(project.name)
            lines.append(name)  # An explicitly empty source path must stay empty.
            lines.extend(f"{name}\t{encode(root)}" for root in sources)
            lines.extend(f"{name}\t{encode(root)}\tCLASS_OUTPUT" for root in outputs)
        mapping.write_text("\n".join(lines) + "\n", encoding="utf-8")
        result = client.command("APT_SOURCE_PATH\t" + encode(mapping))
        if result.get("ok") is not True:
            raise JdtCompileError("APT_SOURCE_PATH_FAILED", result.get("message", "Cannot configure processor source paths."))

    def _processor_resource_reads(self, client) -> dict:
        scopes = self._processor_resource_scopes()
        if not scopes:
            return {}
        result = client.command("APT_SOURCE_INPUTS")
        if result.get("ok") is not True:
            raise JdtCompileError("APT_SOURCE_PATH_FAILED", result.get("message", "Cannot read processor source dependencies."))
        return {str(project): result.get("projects", {}).get(project.name, {}) for project in scopes}

    def _configuration_source_changes(self) -> set[Path]:
        return (set(self._lombok.refresh(self._client, self._source_map))
                | self._processor_inputs.refresh(self._source_map))

    def _generated_source_origins(self) -> dict[Path, Path]:
        if self.generated_source_directory is None or not self.processor_entries:
            return {}
        return {self.private_project / ".apt_generated": self.generated_source_directory}

    def _source_included(self, source: Path, root: Path, destination: Path | None = None) -> bool:
        return True

    def mark_published(self) -> None:
        with self._state_lock:
            self._pending_outputs.clear()

    def reset_publication_baseline(self, _output_directory: Path) -> None:
        """Restart now loads the current JDT output, including pending edits."""
        with self._state_lock:
            self._pending_outputs.clear()

    def indexed_sources(self, filenames=None):
        """Expose the same package layout to live consumers and workspace persistence."""
        for source, private in self._source_map.items():
            if filenames is not None and source.name not in filenames:
                continue
            yield str(source), [
                private.relative_to(self.private_project).as_posix(),
                list(self._source_stamps.get(source, ())),
            ]

    def save_source_index(self) -> None:
        path = self.root / "source-index.json"
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps({
            "source_layout": "package-v1",
            "sources": dict(self.indexed_sources()),
            "compile_state": self._working_compile_state,
            "tests_pending": getattr(self, "tests_pending", False),
            "error_count": self._last_compile_error_count,
            "diagnostics": self._last_compile_diagnostics,
            "lombok_configuration": self._lombok.snapshot(),
            "processor_file_inputs": self._processor_inputs.snapshot(),
        }), encoding="utf-8")
        temporary.replace(path)

    def save_workspace(self) -> bool:
        with self._operation_lock:
            with self._state_lock:
                client = self._client
                if self._poisoned or client is None:
                    return False
            return self._save_workspace_locked(client)

    def _save_workspace_locked(
        self,
        client: JdtWorkerClient,
        *,
        lombok_post_ms: float = 0.0,
        processor_reads_ms: float = 0.0,
    ) -> bool:
        # start()/compile() already hold the non-reentrant operation lock.
        # A completed build has written classes, but JavaBuilder's incremental
        # state stays in the Worker until SAVE (or shutdown).
        started = time.monotonic()
        with observation.measure("workspace_save"):
            try:
                frame = client.command("SAVE", timeout=self.timeout)
            except JdtCompileError as error:
                log_diagnostic(logger, logging.ERROR, "jdt.workspace.save_failed workspace=%r error_code=%s", str(self.root), error.error_code)
                raise
            worker_save_ms = (time.monotonic() - started) * 1000
            if frame.get("ok") is not True or frame.get("status") != "saved":
                log_diagnostic(logger, logging.ERROR, "jdt.workspace.save_failed workspace=%r reason=not_acknowledged", str(self.root))
                return False
            index_started = time.monotonic()
            self.save_source_index()
            index_save_ms = (time.monotonic() - index_started) * 1000
        log_diagnostic(
            logger, logging.INFO,
            "jdt.workspace.saved workspace=%r elapsed_ms=%.1f worker_save_ms=%.1f "
            "index_save_ms=%.1f lombok_post_ms=%.1f processor_reads_ms=%.1f build_states=%s",
            str(self.root), (time.monotonic() - started) * 1000,
            worker_save_ms, index_save_ms, lombok_post_ms, processor_reads_ms,
            lambda: json.dumps(self._saved_build_states(), ensure_ascii=True),
        )
        return True

    def _saved_build_states(self) -> dict[str, Any]:
        """Small diagnostic stat only; this does not decide workspace reuse."""
        directory = self.root / "workspace/.metadata/.plugins/org.eclipse.core.resources/.projects"
        try:
            return {
                path.parent.parent.name: {"bytes": path.stat().st_size}
                for path in directory.glob("*/org.eclipse.jdt.core/state.dat")
            }
        except OSError as error:
            return {"unavailable": type(error).__name__}

    def close(self) -> bool:
        operation_owned = self._operation_lock.acquire(blocking=False)
        if operation_owned and self.root.is_dir():
            try:
                self.save_source_index()
            except OSError:
                pass
        with self._state_lock:
            client = self._client
            self._client = None
            baseline_ready = self._baseline_ready
            previously_poisoned = self._poisoned
            self._poisoned = True
            self._poison_reason = "SESSION_CLOSED"
            self._baseline_ready = False
            self._working_compile_state = "unknown"
        clean = False
        try:
            if client is None:
                settled = True
            elif operation_owned and baseline_ready and not previously_poisoned:
                settled = client.close()
                clean = settled
            else:
                settled = client.force_close()
        finally:
            if operation_owned:
                self._operation_lock.release()
        with self._state_lock:
            self._last_close_clean = clean
        if not self.preserve_root_on_close:
            shutil.rmtree(self.root, ignore_errors=True)
        with self._state_lock:
            self._source_map.clear()
        return settled

    def interrupt(self, reason: str = "JDT_SESSION_INTERRUPTED") -> None:
        """Force-close the Worker so a synchronous build unblocks promptly."""

        self._poison(reason)

    def _ensure_source_directories(self) -> None:
        self.private_source.mkdir(parents=True, exist_ok=True)

    def _materialize_sources(self) -> None:
        for root, baseline, destination, encoding in self._source_locations():
            self._materialize_source_group(
                source_roots=(root,), baseline_roots=(baseline,),
                destination_root=destination, encoding=encoding,
            )
        self._ensure_source_directories()

    def _sync_source_mirror_from_index(self) -> None:
        """Reuse unchanged mirrored Java files via source-index.json without rereading or hashing."""
        self._source_map.clear()
        self._source_stamps.clear()
        index = self.root / "source-index.json"
        saved_by_key: dict[str, tuple[str, tuple[int, ...]]] = {}
        if index.is_file():
            saved = json.loads(index.read_text(encoding="utf-8"))
            if saved.get("source_layout") == "package-v1" and isinstance(saved.get("sources"), dict):
                for original, item in saved["sources"].items():
                    if isinstance(item, (list, tuple)) and len(item) == 2:
                        relative, stamp = item
                        if isinstance(relative, str) and isinstance(stamp, (list, tuple)) and len(stamp) in (2, 3):
                            saved_by_key[os.path.normcase(original)] = (relative, tuple(int(v) for v in stamp))

        owners: dict[Path, Path] = {}
        desired: set[Path] = set()
        existing_mirrors: dict[Path, Path] = {}
        seen_destinations: set[Path] = set()
        resolved_private_project = self.private_project.resolve(strict=False)
        reused = rewritten = deleted = 0

        for _source_root, _baseline_root, destination_root, _encoding in self._source_locations():
            destination_root.mkdir(parents=True, exist_ok=True)
            resolved_dest = destination_root.resolve(strict=False)
            if resolved_dest not in seen_destinations:
                seen_destinations.add(resolved_dest)
                for existing in _scan_mirror_java_files(destination_root):
                    existing_mirrors[existing] = destination_root

        for source_root, baseline_root, destination_root, encoding in self._source_locations():
            resolved_dest = destination_root.resolve(strict=False)
            resolved_source_root = source_root.resolve(strict=False)
            resolved_baseline_root = baseline_root.resolve(strict=False)
            same_root = resolved_source_root == resolved_baseline_root
            for baseline_source, rel, stamp in _scan_java_files(
                baseline_root,
                include=lambda rel, sr=source_root, dr=destination_root: self._source_included(sr / rel, sr, dr),
                reject_symlinks=True,
                sort_entries=True,
            ):
                source = resolved_source_root / rel
                source_stamp = stamp if same_root else self._source_stamp(source)
                entry = saved_by_key.get(os.path.normcase(str(source)))
                candidate = None
                resolved_candidate = None
                saved_stamp = None
                if entry is not None and source_stamp is not None:
                    saved_rel, saved_stamp = entry
                    resolved_candidate = resolved_private_project / saved_rel
                    if (
                        resolved_candidate in existing_mirrors
                        and resolved_candidate.is_relative_to(resolved_dest)
                        and not resolved_candidate.is_symlink()
                    ):
                        candidate = self.private_project / saved_rel
                        if len(saved_stamp) == 3 and saved_stamp == source_stamp and candidate not in owners:
                            self._source_map[source] = candidate
                            self._source_stamps[source] = source_stamp
                            owners[candidate] = source
                            desired.add(resolved_candidate)
                            reused += 1
                            continue
                content = baseline_source.read_bytes()
                relative = source_relative_path(
                    content, baseline_source.name, encoding or self.source_encoding,
                ) or Path(rel)
                destination = destination_root / relative
                resolved_destination = resolved_dest / relative
                self._check_source_collision(destination, content, owners)
                if (
                    candidate is not None
                    and resolved_candidate == resolved_destination
                    and candidate not in owners
                    and saved_stamp is not None
                    and source_stamp is not None
                    and saved_stamp[:2] == source_stamp[:2]
                    and candidate.read_bytes() == content
                ):
                    # Metadata (ctime) changed or legacy 2-field index, but bytes match: skip disk write.
                    self._source_map[source] = candidate
                    self._source_stamps[source] = source_stamp
                    owners[candidate] = source
                    desired.add(resolved_candidate)
                    reused += 1
                    continue
                if resolved_destination.is_symlink():
                    resolved_destination.unlink(missing_ok=True)
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(content)
                if source_stamp is not None:
                    self._source_map[source] = destination
                    self._source_stamps[source] = source_stamp
                owners[destination] = source
                desired.add(resolved_destination)
                rewritten += 1

        dirty_destinations: set[Path] = set()
        for existing, dest_root in existing_mirrors.items():
            if existing not in desired and existing.is_relative_to(resolved_private_project):
                existing.unlink(missing_ok=True)
                deleted += 1
                dirty_destinations.add(dest_root)
        for destination_root in dirty_destinations:
            _prune_empty_dirs(destination_root)

        self._ensure_source_directories()
        observation.record(
            source_mirror_reused=True,
            source_mirror_rewritten=rewritten,
        )
        log_diagnostic(
            logger, logging.INFO,
            "jdt.sources.mirror_synced workspace=%r reused=%s rewritten=%s deleted=%s",
            str(self.root), reused, rewritten, deleted,
        )

    def _source_locations(self):
        for roots, baselines, destination in (
            (self.source_roots, self.baseline_source_roots, self.private_source),
            (self.test_source_roots, self.baseline_test_source_roots, self.private_test_source),
        ):
            for root, baseline in zip(roots, baselines):
                yield root, baseline, destination, self.source_encoding

    def _synchronize_persisted_sources(self) -> None:
        index = self.root / "source-index.json"
        if index.is_file():
            self._restore_compile_input_state(json.loads(index.read_text(encoding="utf-8")))
        self._source_map.clear()
        self._source_stamps.clear()
        groups = {}
        for root, baseline, destination, encoding in self._source_locations():
            roots, baselines = groups.setdefault((destination, encoding), ([], []))
            roots.append(root)
            baselines.append(baseline)
        for (destination, encoding), (roots, baselines) in groups.items():
            self._synchronize_persisted_source_group(
                source_roots=roots, baseline_roots=baselines,
                destination_root=destination, encoding=encoding,
            )

    def _restore_compile_input_state(self, saved: dict) -> None:
        self._lombok.restore(saved.get("lombok_configuration", {}))
        self._processor_inputs.restore(saved.get("processor_file_inputs", {}))

    def _restore_persisted_source_map(self) -> None:
        """Reconnect original source paths without changing the saved mirror."""

        self._source_map.clear()
        self._source_stamps.clear()
        index = self.root / "source-index.json"
        if index.is_file():
            saved = json.loads(index.read_text(encoding="utf-8"))
            self._restore_compile_input_state(saved)
            self._working_compile_state = saved.get("compile_state", "valid")
            self.tests_pending = saved.get("tests_pending", False)
            self._last_compile_error_count = saved.get("error_count", 0)
            self._last_compile_diagnostics = tuple(saved.get("diagnostics", ()))
            for original, (relative, stamp) in saved.get("sources", saved).items():
                source = Path(original)
                self._source_map[source] = self.private_project / relative
                if len(stamp) in (2, 3) and saved.get("source_layout") == "package-v1":
                    self._source_stamps[source] = tuple(int(v) for v in stamp)
            return
        for source_roots, destination_root in (
            (self.source_roots, self.private_source),
            (self.test_source_roots, self.private_test_source),
        ):
            if not source_roots:
                continue
            if not destination_root.is_dir():
                raise JdtCompileError(
                    "JDT_WORKSPACE_SOURCE_MIRROR_UNAVAILABLE",
                    "The saved JDT source mirror is unavailable.",
                )
            for source_root in source_roots:
                relatives = {
                    path.relative_to(source_root)
                    for path in source_root.rglob("*.java")
                    if path.is_file() and self._source_included(path, source_root)
                }
                relatives.update(
                    path.relative_to(destination_root)
                    for path in destination_root.rglob("*.java")
                    if path.is_file()
                )
                for relative in relatives:
                    if not self._source_included(source_root / relative, source_root):
                        continue
                    self._source_map[
                        (source_root / relative).resolve(strict=False)
                    ] = destination_root / relative

    def _synchronize_persisted_source_group(
        self,
        *,
        source_roots: Sequence[Path],
        baseline_roots: Sequence[Path],
        destination_root: Path,
        encoding: str | None = None,
    ) -> None:
        if not destination_root.is_dir():
            raise JdtCompileError(
                "JDT_WORKSPACE_SOURCE_MIRROR_UNAVAILABLE",
                "The saved JDT source mirror is unavailable.",
            )
        desired: dict[str, tuple[str, Path, tuple[Path, ...]]] = {}
        sources_by_key: dict[str, list[Path]] = {}
        for source_root, baseline_root in zip(source_roots, baseline_roots):
            for baseline_source in sorted(baseline_root.rglob("*.java")):
                if not self._source_included(source_root / baseline_source.relative_to(baseline_root), source_root, destination_root):
                    continue
                if baseline_source.is_symlink():
                    raise JdtCompileError(
                        "SOURCE_LINK_UNSUPPORTED",
                        "CompileSession source roots may not contain links.",
                    )
                relative = (
                    source_relative_path(
                        baseline_source.read_bytes(), baseline_source.name, encoding or self.source_encoding,
                    ) or baseline_source.relative_to(baseline_root)
                )
                key = relative.as_posix()
                digest = _sha256_file(baseline_source)
                source = source_root / baseline_source.relative_to(baseline_root)
                existing = desired.get(key)
                if existing is not None and existing[0] != digest:
                    raise JdtCompileError(
                        "SOURCE_ROOT_COLLISION",
                        "Two source roots map different Java files to one path.",
                    )
                sources_by_key.setdefault(key, []).append(source)
                desired[key] = (
                    digest,
                    baseline_source,
                    tuple(sources_by_key[key]),
                )

        observed = {
            path.relative_to(destination_root).as_posix(): path
            for path in destination_root.rglob("*.java")
            if path.is_file()
        }
        for key, path in observed.items():
            if key not in desired:
                path.unlink(missing_ok=True)
        for key, (digest, baseline_source, workspace_sources) in desired.items():
            destination = destination_root / key
            if not destination.is_file() or _sha256_file(destination) != digest:
                previous_mtime = (
                    destination.stat().st_mtime_ns
                    if destination.is_file()
                    else 0
                )
                destination.parent.mkdir(parents=True, exist_ok=True)
                temporary = destination.with_name(
                    f".{destination.name}.{time.time_ns()}.tmp"
                )
                shutil.copyfile(baseline_source, temporary)
                temporary.replace(destination)
                forced_mtime = max(
                    time.time_ns(),
                    previous_mtime + 2_000_000_000,
                )
                os.utime(destination, ns=(forced_mtime, forced_mtime))
            for source in workspace_sources:
                self._remember_source(source.resolve(strict=False), destination)

    def _materialize_source_group(
        self,
        *,
        source_roots: Sequence[Path],
        baseline_roots: Sequence[Path],
        destination_root: Path,
        encoding: str | None = None,
    ) -> None:
        destination_root.mkdir(parents=True, exist_ok=True)
        owners = {private: source for source, private in self._source_map.items()}
        for source_root, baseline_root in zip(
            source_roots, baseline_roots
        ):
            resolved_source_root = source_root.resolve(strict=False)
            resolved_baseline_root = baseline_root.resolve(strict=False)
            same_root = resolved_source_root == resolved_baseline_root
            for baseline_source, rel, stamp in _scan_java_files(
                baseline_root,
                include=lambda rel, sr=source_root, dr=destination_root: self._source_included(sr / rel, sr, dr),
                reject_symlinks=True,
                sort_entries=True,
            ):
                content = baseline_source.read_bytes()
                relative = source_relative_path(
                    content, baseline_source.name, encoding or self.source_encoding,
                ) or Path(rel)
                source = resolved_source_root / rel
                destination = destination_root / relative
                self._check_source_collision(destination, content, owners)
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(content)
                source_stamp = stamp if same_root else self._source_stamp(source)
                if source_stamp is not None:
                    self._source_map[source] = destination
                    self._source_stamps[source] = source_stamp
                owners[destination] = source

    @staticmethod
    def _copy_frozen_resources(source_root: Path, output_root: Path) -> None:
        output_root.mkdir(parents=True, exist_ok=True)
        for source in sorted(source_root.rglob("*")):
            if not source.is_file() or source.suffix == ".class":
                continue
            relative = source.relative_to(source_root)
            destination = output_root / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, destination)

    def _restore_frozen_resources(self) -> None:
        if self.baseline_main_output is None and self.baseline_test_output is None:
            return
        state_file = self.root / "frozen-resource-paths.json"
        try:
            previous = json.loads(state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            previous = {}
        if not isinstance(previous, dict):
            previous = {}
        current: dict[str, list[str]] = {}
        for name, source_root, output_root in (
            ("main", self.baseline_main_output, self.output_directory),
            ("test", self.baseline_test_output, self.test_output_directory),
        ):
            paths = {
                path.relative_to(source_root).as_posix()
                for path in source_root.rglob("*")
                if path.is_file() and path.suffix != ".class"
            } if source_root is not None else set()
            for relative in set(previous.get(name, ())) - paths:
                path = Path(relative)
                if path.is_absolute() or ".." in path.parts:
                    continue
                (output_root / path).unlink(missing_ok=True)
            if source_root is not None:
                self._copy_frozen_resources(source_root, output_root)
            current[name] = sorted(paths)
        temporary = state_file.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(current, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        temporary.replace(state_file)

    def _prepare_worker_command(self) -> list[str]:
        classpath_file, processor_file, test_classpath_file = self._write_worker_inputs()
        java = self.worker_java_home / "bin" / (
            "java.exe" if os.name == "nt" else "java"
        )
        configuration = self.root / "configuration"
        configuration.mkdir(exist_ok=True)
        template = (
            self.candidate.root / "configuration/config.ini"
        ).read_text(encoding="utf-8")
        prefix = (self.candidate.root / "plugins").resolve().as_uri() + "/"
        (configuration / "config.ini").write_text(
            template.replace("file:plugins/", prefix),
            encoding="utf-8",
        )
        command = [
            str(java),
            f"-Xms{self.min_heap_mb}m",
            f"-Xmx{self.max_heap_mb}m",
            *self.extra_jvm_arguments,
            *(f"-javaagent:{agent}" for agent in self.java_agents),
            "-jar",
            str(self.candidate.launcher),
            "-nosplash",
            "-install",
            str(self.candidate.root),
            "-configuration",
            str(configuration),
            "-data",
            str(self.root / "workspace"),
            "-application",
            "net.jolink.runtime.jdt.worker",
            "--system-libraries",
            str(classpath_file),
            "--source-encoding",
            self.source_encoding,
            "--source-level",
            str(self.source_level),
            "--target-level",
            str(self.target_level),
            "--parameters",
            "true" if self.method_parameters else "false",
            "--instrumentation",
            "enabled",
        ]
        if self.release_level is not None:
            command.extend(["--release", "true"])
        if processor_file is not None:
            command.extend(["--apt-processors-file", str(processor_file)])
        if self.processor_names or self.processor_options:
            from .processor_path import write_processor_settings
            settings = write_processor_settings(self.root / "apt-settings.properties",
                self.processor_names, self.processor_options)
            command.extend(["--apt-settings-file", str(settings)])
        if test_classpath_file is not None:
            command.extend(
                ["--test-classpath-file", str(test_classpath_file)]
            )
        for option, values in (("module-path", self.module_path), ("add-reads", self.add_reads),
                               ("add-exports", self.add_exports)):
            if values:
                path = self.root / (option + ".txt")
                path.write_text("".join(str(value) + "\n" for value in values), encoding="utf-8")
                command.extend(["--" + option + "-file", str(path)])
        if self.patch_module:
            command.extend(["--patch-module", self.patch_module])
        return command

    def _start_worker(self, *, reuse_workspace: bool = False) -> JdtWorkerClient:
        launch_file = self.root / "worker-launch.json"
        reused = reuse_workspace and launch_file.is_file()
        command = (
            json.loads(launch_file.read_text(encoding="utf-8"))
            if reused else self._prepare_worker_command()
        )
        command[0] = str(self.worker_java_home / "bin" / ("java.exe" if os.name == "nt" else "java"))
        if reuse_workspace and self.refresh_tests:
            command.extend(["--refresh-tests", "true"])
        log_diagnostic(
            logger, logging.INFO,
            "jdt.worker.start workspace=%r reuse_requested=%s command_reused=%s "
            "java=%r build_states=%s",
            str(self.root), reuse_workspace, reused, command[0],
            lambda: json.dumps(self._saved_build_states(), ensure_ascii=True),
        )
        stderr_stream = (self.root / "worker.stderr.log").open("w", encoding="utf-8")
        try:
            process_options: dict[str, Any] = {}
            if os.name == "nt":
                process_options["creationflags"] = getattr(
                    subprocess, "CREATE_NEW_PROCESS_GROUP", 0
                )
            else:
                process_options["start_new_session"] = True
            process = subprocess.Popen(
                command,
                cwd=self.candidate.root,
                env={**os.environ, "JAVA_HOME": str(self.worker_java_home),
                     "PATH": str(self.worker_java_home / "bin") + os.pathsep + os.environ.get("PATH", "")},
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=stderr_stream,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                **process_options,
            )
            attach_to_owner_job(process)
        except Exception:
            stderr_stream.close()
            raise
        client = JdtWorkerClient(process, stderr_stream, timeout=self.timeout)
        try:
            ready = client.receive()
        except Exception:
            client.force_close()
            raise
        if ready.get("ok") is not True or ready.get("status") != "ready":
            client.close()
            raise JdtCompileError(
                "JDT_WORKER_NOT_READY",
                "The JDT Worker did not start successfully.",
            )
        if not reused:
            launch_file.write_text(json.dumps(
                command + ["--reuse-configuration", "true"]
            ), encoding="utf-8")
        with self._state_lock:
            self._worker_ready_frame = dict(ready)
        log_diagnostic(
            logger, logging.INFO,
            "jdt.worker.ready workspace=%r worker_pid=%s project_state=%s configuration_reused=%s",
            str(self.root), process.pid, ready.get("workspace_project_state"), ready.get("configuration_reused"),
        )
        return client

    generation_pending = False
    refresh_tests = False

    @staticmethod
    def _build_frame(client, kind, touched_sources, batch=""):
        command = f"BUILD\t{kind}" + batch
        if touched_sources:
            command += "\t" + "\t".join(
                base64.b64encode(path.encode("utf-8")).decode("ascii")
                for path in touched_sources
            )
        return client.command(command)

    def _build(
        self,
        kind: str,
        *,
        source_changes_pending: bool,
        touched_sources: tuple[str, ...] = (),
    ) -> JdtCompileResult:
        with self._state_lock:
            if self._poisoned:
                raise self._poisoned_error()
            client = self._client
        if client is None:
            raise JdtCompileError(
                "JDT_SESSION_NOT_READY",
                "The JDT CompileSession is not active.",
            )
        started = time.monotonic()
        build_id = uuid.uuid4().hex[:12]
        log_diagnostic(
            logger, logging.INFO,
            "jdt.build.started build_id=%s workspace=%r worker_pid=%s requested=%s "
            "touched_sources=%s build_states=%s",
            build_id, str(self.root), getattr(client.process, "pid", None), kind,
            len(touched_sources), lambda: json.dumps(self._saved_build_states(), ensure_ascii=True),
        )
        try:
            with observation.measure("jdt_compile"):
                frame = self._build_frame(client, kind, touched_sources)
        except JdtCompileError as error:
            report.worker_failed(self.root / "worker.stderr.log")
            log_diagnostic(logger, logging.ERROR, "jdt.build.failed build_id=%s error_code=%s", build_id, error.error_code)
            self._poison(error.error_code)
            raise
        if frame.get("operation_ok") is not True:
            self._poison("JDT_BUILD_ABORTED")
            raise JdtCompileError(
                "JDT_BUILD_ABORTED",
                "The JDT build operation did not complete.",
            )
        compiled = frame.get("compiled_source_units")
        deleted_sources = frame.get("deleted_source_units", [])
        changed = frame.get("changed_classes")
        deleted = frame.get("deleted_classes")
        if not all(
            isinstance(value, list)
            for value in (compiled, deleted_sources, changed, deleted)
        ):
            self._poison("JDT_WORKER_PROTOCOL_ERROR")
            raise JdtCompileError(
                "JDT_WORKER_PROTOCOL_ERROR",
                "The JDT build result omitted output delta fields.",
            )
        changed_resources = tuple(frame.get("changed_resources", ()))
        deleted_resources = tuple(frame.get("deleted_resources", ()))
        raw_diagnostics = frame.get("diagnostic_details", [])
        if not isinstance(raw_diagnostics, list) or not all(
            isinstance(value, dict) for value in raw_diagnostics
        ):
            self._poison("JDT_WORKER_PROTOCOL_ERROR")
            raise JdtCompileError(
                "JDT_WORKER_PROTOCOL_ERROR",
                "The JDT build result contains invalid diagnostics.",
            )
        diagnostics = tuple(
            {
                key: value
                for key, value in diagnostic.items()
                if key in {"resource", "module", "line", "severity_name", "message"}
            }
            for diagnostic in raw_diagnostics
        )
        originals = (
            {private: str(source) for source, private in self._source_map.items()}
            if diagnostics else {}
        )
        diagnostics = tuple(
            {
                **diagnostic,
                "resource": originals.get(
                    self.private_project / str(diagnostic.get("module", ""))
                    / str(diagnostic.get("resource", "")),
                    diagnostic.get("resource"),
                ),
            }
            if "resource" in diagnostic else diagnostic
            for diagnostic in diagnostics
        )
        compiled_source_units = tuple(
            sorted({str(value).replace("\\", "/") for value in compiled})
        )
        compile_ok = frame.get("compile_ok") is True
        error_count = int(frame.get("error_count", 0))
        actual_kind = frame.get("actual_build_kind")
        diagnostics_summary = frame.get("build_diagnostics")
        if not isinstance(diagnostics_summary, dict):
            diagnostics_summary = {"source": "unavailable"}
        full_fallback = kind == "INCREMENTAL" and actual_kind == "FULL"
        log_level = logging.ERROR if not compile_ok else logging.WARNING if full_fallback else logging.INFO
        log_diagnostic(
            logger, log_level,
            "jdt.build.finished build_id=%s workspace=%r requested=%s actual=%s "
            "full_fallback=%s compiled_sources=%s errors=%s worker_elapsed_ms=%s%s diagnostics=%s",
            build_id, str(self.root), kind, actual_kind, full_fallback, len(compiled_source_units),
            error_count, frame.get("elapsed_ms"), lambda: self._scope_counts(compiled_source_units),
            lambda: json.dumps(diagnostics_summary, ensure_ascii=True),
        )
        with self._state_lock:
            self._pending_outputs.update(
                (str(path), False) for path in (*changed, *changed_resources)
            )
            self._pending_outputs.update(
                (str(path), True) for path in (*deleted, *deleted_resources)
            )
            self._working_compile_state = "valid" if compile_ok else "failed"
            self._last_compile_diagnostics = diagnostics if not compile_ok else ()
            self._last_compile_error_count = error_count if not compile_ok else 0
        try:
            t_lombok_post = time.monotonic()
            self._lombok.built(client)
            lombok_post_ms = (time.monotonic() - t_lombok_post) * 1000
            t_proc_reads = time.monotonic()
            self._processor_inputs.built(self._processor_resource_reads(client))
            processor_reads_ms = (time.monotonic() - t_proc_reads) * 1000
            if not self._save_workspace_locked(
                client,
                lombok_post_ms=lombok_post_ms,
                processor_reads_ms=processor_reads_ms,
            ):
                raise JdtCompileError(
                    "JDT_WORKSPACE_SAVE_FAILED",
                    "JDT compilation finished, but saving its workspace failed.",
                )
            if (
                actual_kind in {"FULL", "INCREMENTAL"}
                and os.environ.get("JOLINK_JDT_GC_AFTER_BUILD", "0").strip() == "1"
            ):
                self._request_build_gc(client, build_id)
        except JdtCompileError as error:
            self._poison(error.error_code)
            raise
        # Include persistence and optional GC in the user-visible duration.
        elapsed_ms = round((time.monotonic() - started) * 1000, 1)
        return JdtCompileResult(
            compile_ok=compile_ok,
            actual_build_kind=(
                str(frame["actual_build_kind"])
                if frame.get("actual_build_kind") is not None
                else None
            ),
            compiled_source_count=len(compiled_source_units),
            compiled_source_units=compiled_source_units,
            changed_classes=tuple(str(value) for value in changed),
            deleted_classes=tuple(str(value) for value in deleted),
            changed_resources=changed_resources,
            deleted_resources=deleted_resources,
            error_count=error_count,
            warning_count=int(frame.get("warning_count", 0)),
            diagnostics=diagnostics,
            diagnostics_truncated=frame.get("diagnostics_truncated") is True,
            elapsed_ms=elapsed_ms,
            jdt_build_ms=float(frame.get("elapsed_ms", 0)),
            diagnostics_ms=float(frame.get("diagnostics_ms", 0)),
            source_changes_pending=source_changes_pending,
            output_directory=self.output_directory,
            main_compile_ok=frame.get("main_compile_ok") is not False,
            test_compile_ok=frame.get("test_compile_ok") is not False,
            main_error_count=int(frame.get("main_error_count", 0)),
            test_error_count=int(frame.get("test_error_count", 0)),
            main_warning_count=int(frame.get("main_warning_count", 0)),
            test_warning_count=int(frame.get("test_warning_count", 0)),
            test_output_directory=(
                self.test_output_directory if self.test_source_roots else None
            ),
            deleted_source_units=tuple(
                sorted(
                    {
                        str(value).replace("\\", "/")
                        for value in deleted_sources
                    }
                )
            ),
        )

    def _scope_counts(self, units):
        test = sum(p.startswith("test-src/") or p.partition("/")[0].endswith("_test") for p in units)
        return f" main_compiled={len(units)-test} test_compiled={test}"

    def _request_build_gc(self, client: JdtWorkerClient, build_id: str) -> None:
        """One request after the complete workspace build and its saved state."""
        started = time.monotonic()
        frame = client.command("GC")
        metrics = frame.get("metrics", {})
        log_diagnostic(
            logger, logging.INFO,
            "jdt.gc.requested build_id=%s workspace=%r worker_pid=%s status=%s "
            "elapsed_ms=%.1f heap_used_bytes=%s heap_committed_bytes=%s",
            build_id, str(self.root), getattr(client.process, "pid", None),
            frame.get("status"), (time.monotonic() - started) * 1000,
            metrics.get("heap_used_bytes"), metrics.get("heap_committed_bytes"),
        )


    def _native_resource_manifest(self) -> dict[str, str]:
        result: dict[str, str] = {}
        for prefix, root in (
            ("main", self.output_directory),
            ("test", self.test_output_directory),
        ):
            if not root.is_dir():
                continue
            for path in sorted(root.rglob("*")):
                if not path.is_file() or path.suffix == ".class":
                    continue
                result[f"{prefix}/{path.relative_to(root).as_posix()}"] = (
                    _sha256_file(path)
                )
        return result


    def _publication_delta(self) -> dict[str, tuple[str, ...]]:
        with self._state_lock:
            pending = dict(self._pending_outputs)
        return self.publication_delta(pending)

    @staticmethod
    def publication_delta(pending) -> dict[str, tuple[str, ...]]:
        return {
            "runtime_changed_classes": tuple(sorted(
                path for path, deleted in pending.items()
                if not deleted and path.endswith(".class")
            )),
            "runtime_deleted_classes": tuple(sorted(
                path for path, deleted in pending.items()
                if deleted and path.endswith(".class")
            )),
            "runtime_changed_resources": tuple(sorted(
                path for path, deleted in pending.items()
                if not deleted and not path.endswith(".class")
            )),
            "runtime_deleted_resources": tuple(sorted(
                path for path, deleted in pending.items()
                if deleted and not path.endswith(".class")
            )),
        }

    def _poison(self, reason: str) -> None:
        with self._state_lock:
            if self._poisoned:
                return
            self._poisoned = True
            self._poison_reason = reason
            self._baseline_ready = False
            self._working_compile_state = "unknown"
            client = self._client
            self._client = None
        if client is not None:
            client.force_close()

    def _poisoned_error(self) -> JdtCompileError:
        return JdtCompileError(
            "JDT_SESSION_POISONED",
            "The JDT CompileSession cannot be reused after an unconfirmed "
            f"Worker outcome ({self._poison_reason or 'unknown'}).",
        )


__all__ = [
    "JdtCandidate",
    "JdtCompileError",
    "JdtCompileResult",
    "JdtBuildWorldPlan",
    "JdtWorkerClient",
    "WorkerJavaRuntime",
    "lombok_worker_jvm_arguments",
    "PersistentJdtCompileSession",
    "discover_java8_system_entries",
    "discover_target_system_entries",
    "ct_sym_release_supported",
    "ct_sym_modules",
    "resolve_compile_platform",
    "select_target_system_home",
    "resource_tree_fingerprint",
]
