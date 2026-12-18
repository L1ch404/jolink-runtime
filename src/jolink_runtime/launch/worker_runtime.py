"""One private, version-pinned Java runtime shared by this user's product Workers."""

from __future__ import annotations

import http.client
import json
import logging
import os
import platform
import shutil
import tarfile
import threading
import uuid
import zipfile
from pathlib import Path

from .runtime_download import DownloadIntegrityError, download_file
from .runtime_install import (
    check_cancelled,
    create_directory,
    error_details,
    report_progress,
)

logger = logging.getLogger(__name__)
_install_lock = threading.Lock()


class WorkerRuntimeError(RuntimeError):
    pass


def managed_worker_java_home() -> Path:
    override = os.environ.get("JOLINK_WORKER_JAVA_HOME")
    if override:
        return Path(override).expanduser().resolve()
    lock = json.loads(Path(__file__).with_name("worker-runtime.json").read_text())
    system = platform.system()
    arch = {"AMD64": "x86_64", "aarch64": "arm64", "ARM64": "arm64"}.get(
        platform.machine(), platform.machine()
    )
    key = f"{system}-{arch}"
    distribution = lock["distributions"].get(key)
    if distribution is None:
        raise WorkerRuntimeError(
            f"No bundled Worker Java runtime for {key}; set JOLINK_WORKER_JAVA_HOME."
        )
    root = (
        Path.home()
        / ".cache/jolink-runtime/runtimes"
        / ("temurin-" + lock["image_type"] + "-" + lock["version"])
        / key
    )
    relative = Path(lock["archive_root"])
    if system == "Darwin":
        relative /= "Contents/Home"
    home = root / relative
    executable = Path("bin/java.exe" if system == "Windows" else "bin/java")
    if (home / executable).is_file():
        return home
    with _install_lock:
        if (home / executable).is_file():
            return home
        create_directory(root.parent, parents=True, exist_ok=True)
        staging = root.parent / (".install-" + uuid.uuid4().hex)
        create_directory(staging)
        try:
            check_cancelled()
            archive = staging / distribution["filename"]
            report_progress(
                phase="download_java_runtime",
                completed_files=0,
                total_files=1,
                current_artifact=archive.name,
                downloaded_bytes=0,
                total_bytes=None,
            )
            logger.info(
                "jdt.worker.runtime.install version=%s platform=%s",
                lock["version"],
                key,
            )
            download_file(
                lock["release_url"] + "/" + archive.name,
                archive,
                mirror_path=f"{lock['image_type']}/temurin-{lock['version']}/{archive.name}",
                expected_sha256=distribution["sha256"],
            )
            check_cancelled()
            report_progress(phase="install_java_runtime", completed_files=1)
            unpacked = staging / "runtime"
            create_directory(unpacked)
            if archive.suffix == ".zip":
                with zipfile.ZipFile(archive) as bundle:
                    bundle.extractall(unpacked)
            else:
                with tarfile.open(archive) as bundle:
                    bundle.extractall(unpacked, filter="data")
            if not (unpacked / relative / executable).is_file():
                raise WorkerRuntimeError(
                    "Worker Java runtime archive contains no Java executable."
                )
            check_cancelled()
            try:
                unpacked.rename(root)
            except OSError:
                if not (home / executable).is_file():
                    raise
            return home
        except DownloadIntegrityError as error:
            raise WorkerRuntimeError("Worker Java runtime archive checksum mismatch.") from error
        except (OSError, ValueError, http.client.HTTPException, tarfile.TarError, zipfile.BadZipFile) as error:
            details = error_details(error)
            logger.exception("jdt.worker.runtime.install_failed details=%s", details)
            raise WorkerRuntimeError(
                "Unable to install the private Worker Java runtime. Prepare the Worker offline bundle "
                "or set JOLINK_WORKER_JAVA_HOME to an installed compatible Java runtime."
            ) from error
        finally:
            shutil.rmtree(staging, ignore_errors=True)
