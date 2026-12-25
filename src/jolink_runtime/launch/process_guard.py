"""OS-level owner-death cleanup for managed child processes.

Never touches externally attached processes or other sessions:
- Windows: attaches managed child processes (application JVMs and JDT Workers)
  to a process-owned Job Object with ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE``.
- POSIX: arms a tiny ``/bin/sh`` pipe-EOF guard for each managed application
  process group so even ``SIGKILL`` or a crash cannot leave an orphan JVM.
  Normal stop/exit disarms the guard cleanly by writing a line to its pipe.
"""

from __future__ import annotations

import logging
import os
import subprocess
import threading
from typing import Any

logger = logging.getLogger(__name__)
_IS_WINDOWS = os.name == "nt"
_REAL_POPEN = subprocess.Popen

_JOB_LOCK = threading.Lock()
_JOB_HANDLE: int | None = None
_JOB_UNAVAILABLE = False

_POSIX_GUARD_SCRIPT = (
    'if read _; then exit 0; fi\n'
    'kill -TERM -"$1" 2>/dev/null || exit 0\n'
    'sleep 0.5 2>/dev/null || sleep 1\n'
    'kill -KILL -"$1" 2>/dev/null || true\n'
)


def _windows_owner_job() -> int | None:
    """Create one Job Object with KILL_ON_JOB_CLOSE for this MCP process."""
    global _JOB_HANDLE, _JOB_UNAVAILABLE
    if not _IS_WINDOWS:
        return None
    with _JOB_LOCK:
        if _JOB_HANDLE is not None:
            return _JOB_HANDLE
        if _JOB_UNAVAILABLE:
            return None
        try:
            import ctypes
            from ctypes import wintypes

            class _IoCounters(ctypes.Structure):
                _fields_ = [
                    ("ReadOperationCount", ctypes.c_uint64),
                    ("WriteOperationCount", ctypes.c_uint64),
                    ("OtherOperationCount", ctypes.c_uint64),
                    ("ReadTransferCount", ctypes.c_uint64),
                    ("WriteTransferCount", ctypes.c_uint64),
                    ("OtherTransferCount", ctypes.c_uint64),
                ]

            class _BasicLimitInformation(ctypes.Structure):
                _fields_ = [
                    ("PerProcessUserTimeLimit", ctypes.c_int64),
                    ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD),
                ]

            class _ExtendedLimitInformation(ctypes.Structure):
                _fields_ = [
                    ("BasicLimitInformation", _BasicLimitInformation),
                    ("IoInfo", _IoCounters),
                    ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t),
                ]

            kernel32 = ctypes.windll.kernel32
            kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
            kernel32.CreateJobObjectW.restype = wintypes.HANDLE
            kernel32.SetInformationJobObject.argtypes = [
                wintypes.HANDLE,
                ctypes.c_int,
                wintypes.LPVOID,
                wintypes.DWORD,
            ]
            kernel32.SetInformationJobObject.restype = wintypes.BOOL
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL

            job = kernel32.CreateJobObjectW(None, None)
            if not job:
                _JOB_UNAVAILABLE = True
                return None

            info = _ExtendedLimitInformation()
            # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
            info.BasicLimitInformation.LimitFlags = 0x00002000
            # JobObjectExtendedLimitInformation = 9
            ok = kernel32.SetInformationJobObject(
                job,
                9,
                ctypes.byref(info),
                ctypes.sizeof(info),
            )
            if not ok:
                kernel32.CloseHandle(job)
                _JOB_UNAVAILABLE = True
                return None
            _JOB_HANDLE = int(job)
            return _JOB_HANDLE
        except Exception as exc:
            logger.debug("process_guard.windows_job_unavailable error=%s", exc)
            _JOB_UNAVAILABLE = True
            return None


def attach_to_owner_job(process: Any) -> bool:
    """Bind a real Windows child Popen into this MCP process's KILL_ON_JOB_CLOSE Job."""
    if not _IS_WINDOWS or not isinstance(process, _REAL_POPEN):
        return False
    handle = getattr(process, "_handle", None)
    job = _windows_owner_job()
    if not job or not handle:
        return False
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.windll.kernel32
        kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
        if not kernel32.AssignProcessToJobObject(wintypes.HANDLE(job), wintypes.HANDLE(int(handle))):
            logger.debug("process_guard.assign_job_failed pid=%s", process.pid)
            return False
        return True
    except Exception as exc:
        logger.debug("process_guard.assign_job_error pid=%s error=%s", getattr(process, "pid", "-"), exc)
        return False


class ProcessDeathGuard:
    """Pipe-EOF orphan guard for a single managed POSIX process group."""

    def __init__(self, guard_proc: subprocess.Popen[bytes] | None) -> None:
        self._proc = guard_proc
        self._lock = threading.Lock()
        self._disarmed = guard_proc is None

    def disarm(self) -> None:
        """Cancel the guard cleanly (normal stop or natural target exit)."""
        with self._lock:
            if self._disarmed:
                return
            self._disarmed = True
            proc = self._proc
            self._proc = None
        if proc is None:
            return
        try:
            if proc.stdin is not None and not proc.stdin.closed:
                try:
                    proc.stdin.write(b"ok\n")
                    proc.stdin.flush()
                except OSError:
                    pass
                try:
                    proc.stdin.close()
                except OSError:
                    pass
            try:
                proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    pass
        except OSError:
            pass


def arm_managed_process_guard(
    process: Any,
    process_tree: Any,
) -> ProcessDeathGuard | None:
    """Ensure a managed application process tree cannot outlive a crashed MCP."""
    if not isinstance(process, _REAL_POPEN):
        return None
    if _IS_WINDOWS:
        attach_to_owner_job(process)
        return None
    pgid = getattr(process_tree, "process_group_id", None)
    if not isinstance(pgid, int) or pgid <= 1:
        return None
    try:
        guard = subprocess.Popen(
            ["/bin/sh", "-c", _POSIX_GUARD_SCRIPT, "jolink-guard", str(pgid)],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        )
        return ProcessDeathGuard(guard)
    except OSError as exc:
        logger.debug("process_guard.posix_arm_failed pgid=%s error=%s", pgid, exc)
        return None


__all__ = [
    "ProcessDeathGuard",
    "arm_managed_process_guard",
    "attach_to_owner_job",
]
