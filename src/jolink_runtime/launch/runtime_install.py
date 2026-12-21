"""Small shared pieces for runtime installation, not project compilation."""

from __future__ import annotations

import contextvars
import errno
import os
import re
import shutil
import time
from contextlib import contextmanager
from pathlib import Path

progress_context = contextvars.ContextVar("runtime_install_progress", default=None)


class PreparationCancelled(RuntimeError):
    pass


def report_progress(**values) -> None:
    progress = progress_context.get()
    if progress is not None:
        progress.update(**values)


def check_cancelled() -> None:
    progress = progress_context.get()
    if progress is not None and progress.cancelled.is_set():
        raise PreparationCancelled("Runtime preparation was cancelled.")


def directory_mode() -> int:
    # Windows inherits the user's cache ACL. CPython's special 0700 ACL can
    # deny the same user's non-elevated process after elevated installation.
    return 0o777 if os.name == "nt" else 0o700


def create_directory(path: Path, *, parents=False, exist_ok=False) -> None:
    path.mkdir(parents=parents, exist_ok=exist_ok, mode=directory_mode())


def _lock_nowait(fd: int) -> None:
    if os.name == "nt":
        import msvcrt

        # LK_LOCK gives up after ten retries, shorter than a normal download.
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


@contextmanager
def install_lock(path: Path, *, waiting_phase: str):
    """Serialize cold installs. Closing the handle (including exit) releases the lock."""
    create_directory(path.parent, parents=True, exist_ok=True)
    # Never unlink the lock file: waiters may already have that same file open.
    with path.open("a+b") as handle:
        handle.seek(0)
        waiting = False
        while True:
            check_cancelled()
            try:
                _lock_nowait(handle.fileno())
                break
            except OSError as error:
                if error.errno not in (errno.EACCES, errno.EAGAIN):
                    raise
                if not waiting:
                    report_progress(
                        phase=waiting_phase, current_artifact=None, completed_files=None,
                        total_files=None, downloaded_bytes=None, total_bytes=None,
                        source=None, attempt=None, last_error=None,
                    )
                    waiting = True
                time.sleep(0.2)
        yield


def install_staging(destination: Path) -> Path:
    """Under the install lock, discard only this destination's interrupted attempt."""
    staging = destination.with_name(f".install-{destination.name}")
    if staging.exists():
        shutil.rmtree(staging)
    create_directory(staging)
    return staging


def error_details(error: BaseException) -> dict:
    detail = {"type": type(error).__name__, "message": str(error)}
    cause = error
    while cause.__cause__ is not None and cause.__cause__ is not cause:
        cause = cause.__cause__
    if cause is not error:
        detail.update(cause_type=type(cause).__name__, reason=str(cause))
    for key in ("reason", "code", "errno", "winerror"):
        value = getattr(cause, key, None)
        if value is not None:
            detail[key] = value if isinstance(value, (int, float)) else str(value)
    for key, value in detail.items():
        if isinstance(value, str):
            value = re.sub(r"(?i)(https?://)[^/\s@]+@", r"\1<redacted>@", value)
            detail[key] = re.sub(
                r"(?i)(https?://[^\s?#]+)[?#][^\s]*", r"\1?<redacted>", value
            )
    return detail
