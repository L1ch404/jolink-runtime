"""Observe an existing launch/Test attempt without holding the MCP call lock."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from ..core.models import RuntimeAction

WAIT_NEXT_STEP = (
    "The task is still running in the background. Choose a suitable waiting "
    "interval based on its current stage; you can use sleep or PowerShell "
    "Start-Sleep before calling java_status(action='status'). Avoid rapid "
    "repeated queries and do not submit this task again."
)
_LAUNCH_FINISHED = {"runtime_active", "completed", "failed", "cancelled", "stopped"}


@dataclass
class ApplicationWait:
    pending: Callable[[], bool]
    result: Callable[[], dict]


def application_waiter(runtime, action: str, initial: dict) -> ApplicationWait | None:
    """Capture the original attempt so another request cannot replace its result."""
    if initial.get("ok") is False:
        return None
    if action == "restart" and initial.get("reload_id"):
        return runtime._jdt_reload_service.restart_waiter(initial)
    if action == "test":
        manager = runtime._fast_tests
        with manager._lock:
            attempt = manager._active or manager._last
            if attempt is None or attempt.test_run_id != initial.get("test_run_id"):
                return None
        return ApplicationWait(
            pending=lambda: not attempt.done.is_set(),
            result=attempt.run_response,
        )
    if action not in {"launch", "restart"}:
        return None
    if action == "restart":
        initial = {**initial, "apply_method": "restart", "applied": None}
    if initial.get("attempt_id"):
        controller = runtime._launch_controller
        with controller._lock:
            record = controller._current
            if record is None or record.attempt.attempt_id != initial["attempt_id"]:
                return None

        def pending():
            with controller._lock:
                return record.attempt.phase not in _LAUNCH_FINISHED

        def result():
            # Full status only once when returning, never on every wait tick.
            with controller._lock:
                current = controller._current is record
                snapshot = record.attempt.public_snapshot()
            if current:
                query = RuntimeAction(action="status")
                query._product_status = True  # Don't read/duplicate build.log in a synchronous reply.
                status = runtime.status(query)
                snapshot = {**snapshot, **(status.data or {})}
                snapshot.pop("fast_test", None)
            phase = snapshot.get("launch_phase")
            # Discard submission-time waiting guidance, then use the current
            # observation, including any unverified-readiness instructions.
            payload = dict(initial)
            payload.pop("suggested_next_step", None)
            payload = {
                **payload,
                **snapshot,
                "ok": phase not in {"failed", "cancelled", "stopped"},
            }
            if phase == "runtime_active":
                payload["status"] = "restarted" if action == "restart" else "process_started"
            elif phase == "completed":
                payload["status"] = "completed"
            elif phase == "failed":
                failure = snapshot.get("launch_error", {})
                payload.update(
                    status="failed",
                    error=failure.get("message", "Application launch failed."),
                    error_code=failure.get("error_code", "JVM_START_FAILED"),
                    suggested_next_step=failure.get(
                        "suggested_next_step", "Inspect application logs."
                    ),
                )
            elif phase in {"cancelled", "stopped"}:
                payload.update(
                    status=phase,
                    error="Application launch was stopped.",
                    error_code="LAUNCH_CANCELLED",
                )
            if action == "restart" and phase in _LAUNCH_FINISHED:
                payload["applied"] = phase in {"runtime_active", "completed"}
            return payload

        return ApplicationWait(pending=pending, result=result)

    process = runtime._proc.current
    if process is None or process.pid != initial.get("pid"):
        return None

    def pending():
        return runtime._proc.observe_readiness(process)["startup_state"] == "starting"

    def result():
        observation = runtime._proc.observe_readiness(process)
        payload = {**initial, **observation}
        if observation.get("status") == "completed":
            payload.update(ok=True, running=False)
            for name in ("next_action", "startup_wait_timed_out", "suggested_next_step", "warnings"):
                payload.pop(name, None)
            if action == "restart":
                payload["applied"] = True
            return payload
        failed = observation.get("startup_state") == "failed" or not process.is_alive()
        if failed or observation.get("startup_state") in {"ready", "unverified"}:
            for name in ("next_action", "startup_wait_timed_out"):
                payload.pop(name, None)
            if failed or observation.get("startup_state") == "ready":
                payload.pop("suggested_next_step", None)
        if failed:
            payload.update(
                ok=False,
                error="Application exited during startup.",
                error_code="JVM_START_FAILED",
                next_action="logs",
                suggested_next_step="Inspect application logs before launching again.",
            )
        if action == "restart":
            finished = failed or observation.get("startup_state") in {"ready", "unverified"}
            payload["applied"] = not failed if finished else None
            if finished and not failed:
                payload["status"] = "restarted"
        return payload

    return ApplicationWait(pending=pending, result=result)
