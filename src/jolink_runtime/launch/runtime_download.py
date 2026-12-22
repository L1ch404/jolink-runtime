"""Shared transport for pinned Java runtime and Eclipse artifacts."""

from __future__ import annotations

import hashlib
import http.client
import logging
import os
import re
import ssl
import time
import urllib.error
import urllib.request
from pathlib import Path

from .runtime_install import (
    check_cancelled,
    error_details,
    progress_context,
    report_progress,
)

logger = logging.getLogger(__name__)
JOLINK_MIRROR = "https://7355608.net/jolink/assets"
TUNA_MIRROR = "https://mirrors.tuna.tsinghua.edu.cn"


def _download_sources(
    official_url: str, mirror_path: str | None
) -> list[tuple[str, str]]:
    mirror = os.environ.get("JOLINK_DOWNLOAD_MIRROR", "official").strip().rstrip("/")
    official = [("official", official_url)]
    if not mirror_path or not mirror or mirror.lower() == "official":
        return official
    path = mirror_path.lstrip("/")
    if mirror.lower() == "cn":
        jolink = ("jolink", f"{JOLINK_MIRROR}/{path}")
        # The source kit has no architecture/OS directory on the JDK mirror.
        # It is requested only by the offline packaging command.
        if path.startswith(("jdk/temurin-", "jre/temurin-")) and "-sources_" not in path:
            image_type, version, filename = path.split("/", 2)
            major = version.removeprefix("temurin-").split(".", 1)[0]
            arch, system = filename.split("_")[1:3]
            tuna = ("tuna", f"{TUNA_MIRROR}/Adoptium/{major}/{image_type}/{arch}/{system}/{filename}")
            # TUNA may rotate out the pinned JRE when a newer build arrives.
            if image_type == "jre":
                return [jolink, tuna, *official]
            return [tuna, jolink, *official]
        if path.startswith("eclipse/"):
            return [("tuna", f"{TUNA_MIRROR}/eclipse/{path}"), jolink, *official]
        if path.startswith("maven/"):
            artifact = path.removeprefix("maven/")
            return [("aliyun", f"https://maven.aliyun.com/repository/central/{artifact}"),
                    ("huawei", f"https://repo.huaweicloud.com/repository/maven/{artifact}"), *official]
        return [jolink, *official]
    return [("mirror", f"{mirror}/{path}")] + official


class DownloadIntegrityError(http.client.HTTPException):
    """No source delivered the pinned digest."""


def _response_window(response, offset: int, expected: int | None) -> tuple[int, int | None]:
    """Only append a tail covering the requested offset through the known end."""
    headers = getattr(response, "headers", {})
    length = headers.get("Content-Length")
    length = int(length) if length and str(length).isdigit() else None
    if getattr(response, "status", 200) != 206:
        return 0, length
    match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", headers.get("Content-Range", ""), re.I)
    if offset and match:
        start, end, total = map(int, match.groups())
        if (start == offset and total == expected and end == total - 1
                and length in (None, total - offset)):
            return start, total
    raise http.client.HTTPException("Invalid Content-Range for runtime download")


def _retryable(error):
    if isinstance(error, urllib.error.HTTPError):
        return error.code in {408, 500, 502, 503, 504}
    return not isinstance(getattr(error, "reason", error), ssl.SSLCertVerificationError)


def _wait_for_retry():
    progress = progress_context.get()
    if progress is None:
        time.sleep(1)
    else:
        progress.cancelled.wait(1)


def download_file(
    official_url: str,
    destination: Path,
    *,
    mirror_path: str | None,
    max_bytes: int | None = None,
    expected_sha256: str | None = None,
) -> str:
    """Two full attempts per source, plus up to three same-source continuations."""
    sources = _download_sources(official_url, mirror_path)
    for index, (source, url) in enumerate(sources):
        offset = full_attempts = resumes = 0
        while True:
            check_cancelled()
            headers = {"User-Agent": "joLink-Runtime"}
            if offset:
                resumes += 1
                headers["Range"] = f"bytes={offset}-"
            else:
                full_attempts += 1
                digest = hashlib.sha256()
                expected = None
            total = offset
            attempt = full_attempts + resumes
            report_progress(
                current_artifact=destination.name, source=source, attempt=attempt,
                downloaded_bytes=offset, total_bytes=expected, last_error=None, failed_phase=None,
            )
            logger.info(
                "jdt.download.started source=%s artifact=%s attempt=%s offset=%s",
                source, destination.name, attempt, offset,
            )
            request = urllib.request.Request(url, headers=headers)
            phase = "connect"
            try:
                with urllib.request.urlopen(request, timeout=30) as response:
                    phase = "response_headers"
                    total, expected = _response_window(response, offset, expected)
                    if offset:
                        logger.info(
                            "jdt.download.range source=%s artifact=%s requested=%s accepted=%s",
                            source, destination.name, offset, total,
                        )
                    if offset and not total:
                        # Server ignored Range and returned the entire file.
                        digest = hashlib.sha256()
                    report_progress(downloaded_bytes=total, total_bytes=expected)
                    phase = "open_local_file"
                    with destination.open("ab" if total else "wb") as output:
                        while True:
                            check_cancelled()
                            phase = "read_network"
                            chunk = response.read(64 * 1024)
                            if not chunk:
                                break
                            total += len(chunk)
                            if max_bytes is not None and total > max_bytes:
                                raise ValueError("Runtime artifact exceeded the download limit.")
                            phase = "write_local_file"
                            output.write(chunk)
                            digest.update(chunk)
                            report_progress(downloaded_bytes=total)
                        phase = "close_local_file"
                phase = "read_network"
                if expected is not None and total != expected:
                    raise http.client.HTTPException("Runtime download length mismatch")
                phase = "checksum"
                actual = digest.hexdigest()
                if expected_sha256 is not None and actual != expected_sha256:
                    raise DownloadIntegrityError("Runtime artifact checksum mismatch")
                logger.info(
                    "jdt.download.finished source=%s artifact=%s bytes=%s",
                    source, destination.name, total,
                )
                return actual
            except (OSError, http.client.HTTPException) as error:
                details = error_details(error)
                logger.warning(
                    "jdt.download.failed source=%s artifact=%s phase=%s attempt=%s "
                    "expected_bytes=%s received_bytes=%s expected_sha256=%s actual_sha256=%s details=%s",
                    source, destination.name, phase, attempt, expected, total,
                    expected_sha256, digest.hexdigest() if total else None, details,
                )
                report_progress(last_error=details, failed_phase=phase)
                if isinstance(error, urllib.error.HTTPError):
                    error.close()
                if phase not in {"connect", "response_headers", "read_network", "checksum"}:
                    raise
                refused_range = (
                    offset and isinstance(error, urllib.error.HTTPError)
                    and error.code in {400, 416, 501}
                )
                # A truncated transfer can continue; a bad checksum or bad
                # range must start over. Never carry a prefix between mirrors.
                can_resume = (
                    phase in {"connect", "read_network"} and not refused_range
                    and resumes < 3 and expected is not None and 0 < total < expected
                )
                offset = total if can_resume else 0
                if (refused_range or _retryable(error)) and (can_resume or full_attempts < 2):
                    _wait_for_retry()
                    continue
                if index == len(sources) - 1:
                    raise
                logger.warning(
                    "jdt.download.fallback source=%s artifact=%s error=%s status=%s next=%s",
                    source, destination.name, type(error).__name__,
                    getattr(error, "code", None), sources[index + 1][0],
                )
                break
    raise AssertionError("No runtime download source")
