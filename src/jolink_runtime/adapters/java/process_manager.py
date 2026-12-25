"""
Java process lifecycle manager — pure subprocess, no JDWP dependency.
"""

from __future__ import annotations

import logging
import os
import signal
import socket
import subprocess
import threading
import time
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping
from typing import Optional

import psutil

from ...diagnostics.report import direct_exit
from ...launch.process_guard import ProcessDeathGuard, arm_managed_process_guard
from ...launch.process_tree import ProcessTreeHandle, ProcessTreeTerminator
from ...launch.startup_timing import StartupTimings
from ...launch.application_completion import ApplicationCompleted
from .log_manager import read_log_tail_snapshot


logger = logging.getLogger(__name__)
_IS_WINDOWS = os.name == "nt"
_CREATE_NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)


class ReadyPortAlreadyInUseError(RuntimeError):
    """Raised when readiness would observe a listener that predates launch."""


class RuntimeAlreadyRunningError(RuntimeError):
    """Raised when run would implicitly replace an existing target."""


class ProcessStartCancelledError(RuntimeError):
    """Raised when an asynchronous launch owner cancels JVM startup."""


class ProcessStartupError(RuntimeError):
    """Safe, structured failure before a launched JVM becomes usable."""

    def __init__(
        self,
        message: str,
        *,
        failure_type: str,
        exit_code: int | None = None,
        cleanup_settled: bool = True,
    ) -> None:
        super().__init__(message)
        self.failure_type = failure_type
        self.exit_code = exit_code
        self.cleanup_settled = bool(cleanup_settled)


def _iso_timestamp(epoch_seconds: float) -> str:
    return datetime.fromtimestamp(epoch_seconds, tz=timezone.utc).isoformat()


class ProcessInfo:
    """Snapshot of a running Java process."""
    def __init__(
        self,
        proc: subprocess.Popen | None,
        jdwp_port: int,
        main_class: str,
        *,
        jar_path: str = "",
        pid: int | None = None,
        owned: bool = True,
        generation: int = 0,
        ready_port: int = 0,
        startup_wait_timeout_seconds: float = 30.0,
        readiness_config_source: str = "not_configured",
        retained_files: tuple[Path, ...] = (),
        process_tree: ProcessTreeHandle | None = None,
        death_guard: ProcessDeathGuard | None = None,
        startup_timing_key: tuple | None = None,
    ):
        self.proc = proc
        self._pid = proc.pid if proc is not None else int(pid or 0)
        self.jdwp_port = jdwp_port
        self.main_class = main_class
        self.jar_path = jar_path
        self.launch_mode = "jar" if jar_path else "class" if owned else "attached"
        self.owned = owned
        self.generation = generation
        self.ready_port = int(ready_port or 0)
        self.startup_wait_timeout_seconds = float(
            startup_wait_timeout_seconds
        )
        self.readiness_config_source = readiness_config_source
        self._started_monotonic = time.monotonic()
        self.jdwp_startup_ms: float | None = None
        self._startup_timing_key = startup_timing_key
        self._startup_timing_attempted = False
        self._readiness_lock = threading.Lock()
        self._startup_state = (
            "starting" if self.ready_port > 0 else "unverified"
        )
        self._readiness_last_checked_at: float | None = None
        self._readiness_last_result = "not_checked"
        self._ready_observed_at: float | None = None
        self._ready_observed_monotonic: float | None = None
        self._failed_at: float | None = None
        self._failed_monotonic: float | None = None
        self._failure_type = ""
        self.direct_log_file = None
        self._exit_details = {}
        self._startup_wait_timed_out = False
        self.retained_files = tuple(retained_files)
        self.process_tree = process_tree
        self._death_guard = death_guard

    def disarm_death_guard(self) -> None:
        guard = self._death_guard
        self._death_guard = None
        if guard is not None:
            guard.disarm()

    @property
    def pid(self) -> int:
        return self._pid

    def is_alive(self) -> bool:
        if self.proc is not None:
            return self.proc.poll() is None
        if self._pid <= 0:
            return False
        return psutil.pid_exists(self._pid)

    @property
    def exit_code(self) -> int | None:
        return self.proc.poll() if self.proc is not None else None

    def record_readiness_probe(self, ready: bool) -> None:
        """Record one TCP probe while preserving the first ready observation."""
        now = time.time()
        monotonic_now = time.monotonic()
        with self._readiness_lock:
            self._readiness_last_checked_at = now
            self._readiness_last_result = (
                "connection_accepted" if ready else "connection_refused"
            )
            if ready and self._startup_state != "ready":
                self._startup_state = "ready"
                self._ready_observed_at = now
                self._ready_observed_monotonic = monotonic_now
                self._startup_wait_timed_out = False

    def mark_startup_wait_timed_out(self) -> None:
        with self._readiness_lock:
            if self._startup_state == "starting":
                self._startup_wait_timed_out = True

    def record_startup_timing(self, duration_ms: float) -> None:
        if self._startup_timing_key is None or not self.owned:
            return
        with self._readiness_lock:
            if not self._startup_timing_attempted:
                StartupTimings().save(self._startup_timing_key, duration_ms)
                self._startup_timing_attempted = True

    def mark_startup_failed(self, failure_type: str) -> None:
        now = time.time()
        monotonic_now = time.monotonic()
        with self._readiness_lock:
            self._startup_state = "failed"
            self._failure_type = failure_type
            if self._failed_at is None:
                self._failed_at = now
                self._failed_monotonic = monotonic_now
                if self.direct_log_file:
                    self._exit_details = direct_exit(self.direct_log_file, failure_type, self.exit_code)

    def readiness_snapshot(self) -> dict:
        """Return a consistent, protocol-free application readiness snapshot."""
        now_monotonic = time.monotonic()
        with self._readiness_lock:
            state = self._startup_state
            elapsed_until = (
                self._ready_observed_monotonic
                if state == "ready"
                else self._failed_monotonic
                if state == "failed"
                else now_monotonic
            )
            result: dict = {
                "startup_state": state,
                **self._exit_details,
                "readiness_configured": self.ready_port > 0,
                "readiness_config_source": self.readiness_config_source,
            }
            if self.owned:
                result["startup_elapsed_ms"] = max(
                    0,
                    int((elapsed_until - self._started_monotonic) * 1000),
                )
                result["startup_wait_timeout_seconds"] = (
                    self.startup_wait_timeout_seconds
                )
            if self.ready_port <= 0:
                return result

            readiness = {
                "type": "tcp_port",
                "host": "127.0.0.1",
                "port": self.ready_port,
                "verified": state == "ready",
                "last_result": self._readiness_last_result,
            }
            if self._readiness_last_checked_at is not None:
                readiness["last_checked_at"] = _iso_timestamp(
                    self._readiness_last_checked_at
                )
            result["readiness"] = readiness
            if self._ready_observed_at is not None:
                result["ready_observed_at"] = _iso_timestamp(
                    self._ready_observed_at
                )
            if self._failed_at is not None:
                result["startup_failed_at"] = _iso_timestamp(
                    self._failed_at
                )
            if self._failure_type:
                result["failure_type"] = self._failure_type
            if self._startup_wait_timed_out and state == "starting":
                result["startup_wait_timed_out"] = True
            return result


class ProcessManager:
    """Start, stop, and monitor a Java process."""

    JDWP_HANDSHAKE = b"JDWP-Handshake"

    def __init__(
        self,
        host: str = "localhost",
        *,
        terminator: ProcessTreeTerminator | None = None,
    ):
        self._host = host
        self._process: Optional[ProcessInfo] = None
        self._generation = 0
        self._state_lock = threading.RLock()
        self._spawn_lock = threading.Lock()
        self._accept_new_targets = True
        self._terminator = terminator or ProcessTreeTerminator()
        self.completed: dict | None = None

    def _publish(self, process: ProcessInfo) -> ProcessInfo:
        """Publish a new target with a manager-local monotonic generation."""
        with self._state_lock:
            self._generation += 1
            process.generation = self._generation
            self._process = process
            self.completed = None
        return process

    def prevent_new_targets(self) -> None:
        """Close the spawn/attach gate before Runtime shutdown inspects state."""
        with self._spawn_lock:
            with self._state_lock:
                self._accept_new_targets = False

    # -- helpers --

    @staticmethod
    def _read_log_tail(log_file: str | None, n: int = 20) -> str:
        """Read a UTF-8 log tail, returning a visible diagnostic on failure."""
        if not log_file:
            return "[No log file configured]"
        try:
            result = read_log_tail_snapshot(log_file, n)
            text = "".join(result["lines"])
            if result["truncated"]:
                return f"[Log tail was truncated]\n{text}"
            return text
        except OSError as exc:
            logger.warning(
                "java_runtime.process.log_tail.failed path=%s error_type=%s error=%s",
                log_file, type(exc).__name__, exc,
            )
            return f"[Unable to read log file: {type(exc).__name__}: {exc}]"

    @staticmethod
    def _check_jdwp_port(host: str, port: int, timeout: float = 0.2) -> bool:
        """Check if a JDWP port is accepting connections AND replies with handshake."""
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                sock.settimeout(timeout)
                sock.connect((host, port))
                sock.sendall(ProcessManager.JDWP_HANDSHAKE)
                reply = sock.recv(14)
                return reply == ProcessManager.JDWP_HANDSHAKE
        except (ConnectionRefusedError, socket.timeout, OSError):
            return False

    @staticmethod
    def _check_tcp_port(host: str, port: int, timeout: float = 0.2) -> bool:
        """Return whether a local TCP listener accepts a connection."""
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except (ConnectionRefusedError, socket.timeout, OSError):
            return False

    # -- lifecycle --

    def start(
        self,
        classpath: str,
        main_class: str,
        *,
        jar_path: str = "",
        app_args: list[str] | None = None,
        jdwp_port: int = 5005,
        vm_args: list[str] | None = None,
        log_file: str | None = None,
        startup_timeout: float = 30.0,
        ready_port: int = 0,
        startup_wait_timeout_seconds: float = 30.0,
        readiness_config_source: str = "not_configured",
        java_executable: str | os.PathLike[str] = "java",
        working_directory: str | os.PathLike[str] | None = None,
        environment_overrides: Mapping[str, str] | None = None,
        should_stop: Callable[[], bool] | None = None,
        on_published: Callable[[ProcessInfo], None] | None = None,
        command_argv: tuple[str, ...] | None = None,
        retained_files: tuple[Path, ...] = (),
        startup_timing_key: tuple | None = None,
    ) -> ProcessInfo:
        """Launch a Java process with JDWP enabled, return ProcessInfo.

        Waits up to ``startup_timeout`` seconds only for JDWP reachability
        (handshake verified + process survives 2s after, or configured
        ``ready_port`` accepts connections while the process remains alive).
        Optional application TCP readiness is observed separately and never
        terminates the process when its bounded wait expires.
        """
        started_at = time.monotonic()
        launch_mode = "jar" if jar_path else "class"
        if jar_path and main_class:
            raise RuntimeError("Provide either jar_path or main_class, not both")
        if not jar_path and not main_class:
            raise RuntimeError("run requires either jar_path or main_class")
        if ready_port < 0 or ready_port > 65535:
            raise RuntimeError("ready_port must be between 1 and 65535")

        logger.info(
            "java_runtime.process.start.request launch_mode=%s main_class=%s "
            "jar_path=%s classpath_chars=%s "
            "jdwp_port=%s ready_port=%s app_args_count=%s vm_args_count=%s "
            "jdwp_startup_timeout=%s readiness_wait_timeout=%s",
            launch_mode, main_class or "-", jar_path or "-", len(classpath), jdwp_port,
            ready_port or "-", len(app_args or []), len(vm_args or []),
            startup_timeout, startup_wait_timeout_seconds,
        )
        with self._state_lock:
            previous = self._process
        if previous and previous.is_alive():
            raise RuntimeAlreadyRunningError(
                f"Runtime already manages process {previous.pid}"
            )

        if should_stop is not None and should_stop():
            raise ProcessStartCancelledError(
                "Java process startup was cancelled before spawn"
            )
        if ready_port and self._check_tcp_port("127.0.0.1", ready_port):
            logger.warning(
                "java_runtime.process.readiness.port_in_use port=%s",
                ready_port,
            )
            raise ReadyPortAlreadyInUseError(
                f"Readiness port {ready_port} is already accepting connections"
            )

        log_fp = None
        proc: subprocess.Popen | None = None
        process: ProcessInfo | None = None
        try:
            if log_file:
                # The Java child writes bytes directly to this file descriptor.
                # Binary mode avoids applying the host's Windows text encoding.
                log_fp = open(log_file, "wb")

            if command_argv is not None:
                cmd = list(command_argv)
            else:
                cmd = [
                    str(java_executable),
                    f"-agentlib:jdwp=transport=dt_socket,server=y,suspend=n,"
                    f"address=127.0.0.1:{jdwp_port}",
                ]
                if vm_args:
                    cmd.extend(vm_args)
                if jar_path:
                    cmd.extend(["-jar", jar_path])
                else:
                    cmd.extend(["-cp", classpath, main_class])
                if app_args:
                    cmd.extend(app_args)

            popen_kwargs = {
                # The MCP server's stdin carries protocol frames. Give a
                # managed application its own stream, held open until stop.
                "stdin": subprocess.PIPE,
                "stdout": log_fp or subprocess.DEVNULL,
                "stderr": subprocess.STDOUT,
            }
            if working_directory is not None:
                popen_kwargs["cwd"] = str(working_directory)
            if environment_overrides:
                environment = os.environ.copy()
                environment.update(
                    {
                        str(key): str(value)
                        for key, value in environment_overrides.items()
                    }
                )
                popen_kwargs["env"] = environment
            if _IS_WINDOWS:
                popen_kwargs["creationflags"] = _CREATE_NEW_PROCESS_GROUP
            else:
                popen_kwargs["start_new_session"] = True
            # The dedicated gate prevents shutdown from observing an empty
            # manager after Popen while the state lock remains short-lived.
            with self._spawn_lock:
                with self._state_lock:
                    if not self._accept_new_targets:
                        raise RuntimeError("Process manager is shutting down")
                    current = self._process
                    if current is not None and current.is_alive():
                        raise RuntimeAlreadyRunningError(
                            "Runtime already manages process "
                            f"{current.pid}"
                        )
                if current is not None:
                    stale = self.stop_target(
                        current,
                        deadline=time.monotonic() + 2.0,
                        force=True,
                    )
                    if stale.get("status") == "stop_failed":
                        raise RuntimeAlreadyRunningError(
                            "The previous managed process tree is still alive"
                        )
                proc = subprocess.Popen(
                    cmd,
                    **popen_kwargs,
                )
                process_tree = ProcessTreeHandle.from_process(proc)
                death_guard = arm_managed_process_guard(proc, process_tree)
                process = ProcessInfo(
                    proc,
                    jdwp_port,
                    main_class,
                    jar_path=jar_path,
                    ready_port=ready_port,
                    startup_wait_timeout_seconds=(
                        startup_wait_timeout_seconds
                    ),
                    readiness_config_source=readiness_config_source,
                    retained_files=retained_files,
                    process_tree=process_tree,
                    death_guard=death_guard,
                    startup_timing_key=startup_timing_key,
                )
                with self._state_lock:
                    if not self._accept_new_targets:
                        raise RuntimeError("Process manager is shutting down")
                    self._publish(process)
                if on_published is not None:
                    on_published(process)
                else:
                    process.direct_log_file = log_file
                if should_stop is not None and should_stop():
                    raise ProcessStartCancelledError(
                        "Java process startup was cancelled during spawn"
                    )
            logger.info(
                "java_runtime.process.spawned pid=%s launch_mode=%s target=%s jdwp_port=%s",
                proc.pid, launch_mode, jar_path or main_class, jdwp_port,
            )
        except Exception as exc:
            if log_fp:
                log_fp.close()
            if process is not None:
                try:
                    self.stop_target(process)
                except Exception:
                    logger.exception(
                        "java_runtime.process.spawn.rollback_failed pid=%s",
                        process.pid,
                    )
            elif proc is not None:
                self._close_stdin(proc)
                try:
                    proc.kill()
                except Exception:
                    pass
            if process is None:
                self._cleanup_paths(retained_files)
            logger.error(
                "java_runtime.process.spawn.failed launch_mode=%s target=%s jdwp_port=%s "
                "error_type=%s error=%s",
                launch_mode, jar_path or main_class, jdwp_port, type(exc).__name__,
                str(exc).splitlines()[0] if str(exc) else "-",
            )
            raise

        # Wait for process to confirm ready (JDWP handshake verified)
        assert process is not None
        assert proc is not None
        deadline = time.time() + startup_timeout
        jdwp_poll_interval = 0.05
        while time.time() < deadline:
            if should_stop is not None and should_stop():
                self.stop_target(process)
                if log_fp:
                    log_fp.close()
                raise ProcessStartCancelledError(
                    "Java process startup was cancelled"
                )
            if proc.poll() is not None:
                settlement = self.stop_target(
                    process,
                    deadline=time.monotonic() + 2.0,
                    force=True,
                )
                if log_fp:
                    log_fp.close()
                log_tail = self._read_log_tail(log_file)
                logger.warning(
                    "java_runtime.process.start.exited pid=%s exit_code=%s "
                    "elapsed_ms=%.1f captured_log_chars=%s",
                    proc.pid, proc.returncode,
                    (time.monotonic() - started_at) * 1000, len(log_tail),
                )
                if settlement.get("status") == "stop_failed":
                    logger.warning(
                        "java_runtime.process.start.exit_tree_unsettled "
                        "pid=%s remaining_pids=%s",
                        proc.pid,
                        settlement.get("remaining_pids", []),
                    )
                self._complete_exited_command(process, log_file, settlement)
                raise ProcessStartupError(
                    f"Process exited with code {proc.returncode} before JDWP "
                    "became ready.",
                    failure_type="process_exited_before_jdwp",
                    exit_code=proc.returncode,
                    cleanup_settled=(
                        settlement.get("status") != "stop_failed"
                    ),
                )

            if self._check_jdwp_port("127.0.0.1", jdwp_port):
                # JDWP handshake verified — confirm the process remains alive,
                # while preserving cooperative cancellation. When ready_port was
                # preflighted free before spawn, accepting connections on it
                # confirms the target is live without waiting out the full 2s.
                stability_deadline = time.monotonic() + 2.0
                while time.monotonic() < stability_deadline:
                    if should_stop is not None and should_stop():
                        self.stop_target(process)
                        if log_fp:
                            log_fp.close()
                        raise ProcessStartCancelledError(
                            "Java process startup was cancelled"
                        )
                    if proc.poll() is not None:
                        break
                    if (
                        ready_port > 0
                        and self._check_tcp_port("127.0.0.1", ready_port)
                    ):
                        if proc.poll() is None:
                            process.record_readiness_probe(True)
                        break
                    time.sleep(
                        min(
                            0.05,
                            max(0.0, stability_deadline - time.monotonic()),
                        )
                    )
                if proc.poll() is not None:
                    settlement = self.stop_target(
                        process,
                        deadline=time.monotonic() + 2.0,
                        force=True,
                    )
                    if log_fp:
                        log_fp.close()
                    log_tail = self._read_log_tail(log_file)
                    logger.warning(
                        "java_runtime.process.start.unstable pid=%s exit_code=%s "
                        "elapsed_ms=%.1f captured_log_chars=%s",
                        proc.pid, proc.returncode,
                        (time.monotonic() - started_at) * 1000, len(log_tail),
                    )
                    if settlement.get("status") == "stop_failed":
                        logger.warning(
                            "java_runtime.process.start.unstable_tree_unsettled "
                            "pid=%s remaining_pids=%s",
                            proc.pid,
                            settlement.get("remaining_pids", []),
                        )
                    self._complete_exited_command(process, log_file, settlement)
                    raise ProcessStartupError(
                        f"Process exited with code {proc.returncode} shortly "
                        "after JDWP became ready.",
                        failure_type="process_exited_during_jdwp_stability",
                        exit_code=proc.returncode,
                        cleanup_settled=(
                            settlement.get("status") != "stop_failed"
                        ),
                    )
                break

            remaining = deadline - time.time()
            if remaining > 0:
                time.sleep(min(jdwp_poll_interval, remaining))
                jdwp_poll_interval = min(jdwp_poll_interval * 1.5, 0.2)
        else:
            # Timeout: JDWP never ready
            if log_fp:
                log_fp.close()
            log_tail = self._read_log_tail(log_file)
            settlement = self.stop_target(process)
            logger.warning(
                "java_runtime.process.start.timeout pid=%s jdwp_port=%s "
                "timeout_seconds=%s captured_log_chars=%s",
                proc.pid, jdwp_port, startup_timeout, len(log_tail),
            )
            raise ProcessStartupError(
                f"JDWP startup timed out after {startup_timeout}s.",
                failure_type="jdwp_startup_timeout",
                cleanup_settled=(
                    settlement.get("status") != "stop_failed"
                ),
            )

        if log_fp:
            log_fp.close()
        process.jdwp_startup_ms = (time.monotonic() - started_at) * 1000
        if process.ready_port <= 0:
            process.record_startup_timing(process.jdwp_startup_ms)
        logger.info(
            "java_runtime.process.start.ready pid=%s launch_mode=%s target=%s jdwp_port=%s "
            "elapsed_ms=%.1f log_file=%s",
            proc.pid, launch_mode, jar_path or main_class, jdwp_port,
            (time.monotonic() - started_at) * 1000, log_file or "-",
        )
        return process

    def _complete_exited_command(self, process, log_file, settlement):
        if process.exit_code == 0 and not process.ready_port and settlement.get("status") != "stop_failed":
            completion = ApplicationCompleted(process, log_file)
            self.completed = completion.data
            raise completion

    def observe_readiness(
        self,
        process: ProcessInfo,
        *,
        refresh: bool = True,
    ) -> dict:
        """Observe process/TCP readiness without reading application logs."""
        alive = process.is_alive()
        if not alive:
            process.disarm_death_guard()
            prior_state = process.readiness_snapshot()["startup_state"]
            if process.exit_code == 0 and (not process.ready_port or prior_state == "ready"):
                return {**process.readiness_snapshot(), "status": "completed",
                        "startup_state": "completed", "process_state": "exited", "exit_code": 0}
            failure_type = (
                "process_exited_after_ready"
                if prior_state == "ready"
                else "process_exited_without_readiness"
                if prior_state == "unverified"
                else "process_exited_before_ready"
            )
            process.mark_startup_failed(failure_type)
            snapshot = process.readiness_snapshot()
            snapshot["process_state"] = "exited"
            return snapshot

        snapshot = process.readiness_snapshot()
        if (
            refresh
            and process.ready_port > 0
            and snapshot["startup_state"] == "starting"
        ):
            process.record_readiness_probe(
                self._check_tcp_port("127.0.0.1", process.ready_port)
            )
            if not process.is_alive():
                prior_state = process.readiness_snapshot()["startup_state"]
                process.mark_startup_failed(
                    "process_exited_after_ready"
                    if prior_state == "ready"
                    else "process_exited_before_ready"
                )
                snapshot = process.readiness_snapshot()
                snapshot["process_state"] = "exited"
                return snapshot
        snapshot = process.readiness_snapshot()
        snapshot["process_state"] = "running"
        if snapshot["startup_state"] == "ready" and process.owned:
            process.record_startup_timing(snapshot["startup_elapsed_ms"])
        return snapshot

    def wait_for_readiness(
        self,
        process: ProcessInfo,
        timeout: float,
        *,
        should_stop: Callable[[], bool] | None = None,
    ) -> dict:
        """Wait only for the configured TCP probe; never terminate on timeout."""
        if process.ready_port <= 0:
            return process.readiness_snapshot()

        deadline = time.monotonic() + max(0.0, float(timeout))
        while True:
            snapshot = self.observe_readiness(process)
            if snapshot["startup_state"] in {"ready", "failed"}:
                return snapshot
            if should_stop is not None and should_stop():
                return snapshot
            if time.monotonic() >= deadline:
                process.mark_startup_wait_timed_out()
                return process.readiness_snapshot()
            time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))

    def attach(
        self,
        pid: int,
        jdwp_port: int,
        main_class: str = "attached",
        host: str | None = None,
    ) -> ProcessInfo:
        """Track an existing local JVM after verifying its process exists.

        The debugger layer performs the one and only JDWP handshake. Performing
        a probe handshake here would briefly consume the JVM's single debugger
        connection and race the real attach that immediately follows.
        """
        target_host = host or self._host
        logger.info(
            "java_runtime.process.attach.request pid=%s jdwp=%s:%s main_class=%s",
            pid, target_host, jdwp_port, main_class or "-",
        )
        if pid <= 0:
            raise RuntimeError("attach requires a positive pid")
        if not psutil.pid_exists(pid):
            raise RuntimeError(f"Java process {pid} is not running")
        with self._spawn_lock:
            with self._state_lock:
                if not self._accept_new_targets:
                    raise RuntimeError("Process manager is shutting down")
                current = self._process
                if current is not None and current.is_alive():
                    raise RuntimeAlreadyRunningError(
                        f"Runtime already manages process {current.pid}"
                    )
            if current is not None:
                stale = self.stop_target(
                    current,
                    deadline=time.monotonic() + 2.0,
                    force=True,
                )
                if stale.get("status") == "stop_failed":
                    raise RuntimeAlreadyRunningError(
                        "The previous managed process tree is still alive"
                    )
            with self._state_lock:
                process = ProcessInfo(
                    None,
                    jdwp_port,
                    main_class,
                    pid=pid,
                    owned=False,
                )
                self._publish(process)
        logger.info(
            "java_runtime.process.attach.ready pid=%s jdwp=%s:%s main_class=%s",
            pid, target_host, jdwp_port, main_class or "-",
        )
        return process

    def detach(self) -> dict:
        """Forget an attached process without terminating it."""
        with self._state_lock:
            process = self._process
        return self.detach_target(process)

    def detach_target(self, process: ProcessInfo | None) -> dict:
        """Forget ``process`` without clearing a newer published target."""
        if process is None:
            logger.info("java_runtime.process.detach.skipped reason=not_attached")
            return {"status": "not_attached"}
        pid = process.pid
        with self._state_lock:
            if self._process is process:
                self._process = None
                status = "detached"
            else:
                # The expected target is already outside this manager. Treat
                # that as an idempotent release without forgetting its
                # replacement.
                status = "already_detached"
        logger.info("java_runtime.process.detached pid=%s", pid)
        return {"status": status, "pid": pid}

    def stop(self) -> dict:
        """Stop the process. Returns {'status': ..., 'pid': ...}."""
        with self._state_lock:
            process = self._process
        return self.stop_target(process)

    def stop_target(
        self,
        process: ProcessInfo | None,
        *,
        deadline: float | None = None,
        force: bool = False,
    ) -> dict:
        """Stop exactly ``process`` without clearing a newer target.

        Shutdown can race a slow ``run``/``restart``.  Operating on an
        expected ProcessInfo object prevents a close that captured target A
        from accidentally stopping or forgetting a later target B.
        """
        if process is None:
            logger.info("java_runtime.process.stop.skipped reason=not_running")
            return {"status": "not_running"}

        if (
            not process.is_alive()
            and (not process.owned or process.process_tree is None)
        ):
            with self._state_lock:
                if self._process is process:
                    self._process = None
            logger.info(
                "java_runtime.process.stop.skipped reason=not_running pid=%s",
                process.pid,
            )
            self._cleanup_retained_files(process)
            return {"status": "not_running", "pid": process.pid}

        if not process.owned:
            return self.detach_target(process)

        pid = process.pid
        proc = process.proc
        if proc is None:
            return self.detach_target(process)
        handle = process.process_tree
        if handle is None:
            # Compatibility for externally constructed ProcessInfo objects.
            # Every process spawned by start() has an identity-bound handle.
            if _IS_WINDOWS:
                self._stop_windows(proc)
            else:
                self._stop_posix(proc)
            settled = not process.is_alive()
            forced = force
            remaining_pids = () if settled else (pid,)
            error_types: tuple[str, ...] = ()
        else:
            stop_deadline = (
                float(deadline)
                if deadline is not None
                else time.monotonic() + 6.0
            )
            report = self._terminator.terminate(
                handle,
                deadline=stop_deadline,
                force=force,
            )
            settled = report.terminated and not process.is_alive()
            forced = report.forced
            remaining_pids = report.remaining_pids
            error_types = report.error_types
        if not settled:
            logger.warning(
                "java_runtime.process.stop.unsettled pid=%s forced=%s "
                "remaining_pids=%s errors=%s",
                pid,
                forced,
                list(remaining_pids),
                list(error_types),
            )
            return {
                "status": "stop_failed",
                "pid": pid,
                "settled": False,
                "forced": forced,
                "remaining_pids": list(remaining_pids),
                "error_types": list(error_types),
            }

        with self._state_lock:
            if self._process is process:
                self._process = None
        self._cleanup_retained_files(process)
        logger.info(
            "java_runtime.process.stop.finish pid=%s exit_code=%s",
            pid, proc.poll(),
        )
        return {"status": "stopped", "pid": pid}

    @staticmethod
    def _cleanup_retained_files(process: ProcessInfo) -> None:
        if process.owned:
            process.disarm_death_guard()
            ProcessManager._close_stdin(process.proc)
        ProcessManager._cleanup_paths(process.retained_files)

    @staticmethod
    def _close_stdin(proc) -> None:
        stream = getattr(proc, "stdin", None)
        if stream is not None:
            stream.close()

    @staticmethod
    def _cleanup_paths(paths: tuple[Path, ...]) -> None:
        for path in paths:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                logger.warning(
                    "java_runtime.process.retained_file_cleanup_failed "
                    "file_name=%s",
                    path.name,
                )

    @staticmethod
    def _stop_posix(proc: subprocess.Popen) -> None:
        """Request graceful group shutdown, then escalate on POSIX."""
        try:
            logger.info(
                "java_runtime.process.stop.signal pid=%s signal=SIGTERM",
                proc.pid,
            )
            os.killpg(  # windows-footgun: ok — _stop_posix is never called on Windows
                os.getpgid(proc.pid),
                signal.SIGTERM,
            )
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            logger.warning(
                "java_runtime.process.stop.escalate pid=%s signal=SIGKILL",
                proc.pid,
            )
            try:
                proc.kill()
                proc.wait(timeout=3)
            except (OSError, subprocess.TimeoutExpired):
                pass
        except OSError as exc:
            logger.warning(
                "java_runtime.process.stop.signal_failed pid=%s error=%s",
                proc.pid, exc,
            )
            try:
                proc.kill()
            except OSError:
                pass

    @staticmethod
    def _stop_windows(proc: subprocess.Popen) -> None:
        """Request a Windows process-tree stop, then force it if needed."""
        graceful = ["taskkill", "/PID", str(proc.pid), "/T"]
        force = [*graceful, "/F"]
        try:
            logger.info(
                "java_runtime.process.stop.signal pid=%s signal=taskkill_tree",
                proc.pid,
            )
            result = subprocess.run(
                graceful,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=5,
                check=False,
            )
            if result.returncode != 0:
                logger.warning(
                    "java_runtime.process.stop.graceful_failed pid=%s returncode=%s",
                    proc.pid, result.returncode,
                )
            proc.wait(timeout=3)
            return
        except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
            logger.warning(
                "java_runtime.process.stop.escalate pid=%s signal=taskkill_tree_force",
                proc.pid,
            )

        try:
            subprocess.run(
                force,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
                check=False,
            )
            proc.wait(timeout=3)
        except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
            try:
                proc.kill()
            except OSError:
                pass

    # -- query --

    @property
    def current(self) -> Optional[ProcessInfo]:
        with self._state_lock:
            return self._process

    @property
    def is_running(self) -> bool:
        with self._state_lock:
            process = self._process
        return process is not None and process.is_alive()
