"""Low-level MCP server boundary for the standalone Runtime dispatcher."""

from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, Protocol

import anyio
import mcp.types as types
from anyio.lowlevel import checkpoint_if_cancelled
from mcp.server.lowlevel import Server

from .. import __version__
from ..core.dispatcher import Dispatcher, runtime_operation
from ..core.json_values import json_values
from ..core.wait_state import WaitControl
from ..diagnostics.tools import debugger_failure, dispatch_failure as _execution_error_payload
from ..launch.application_wait import MAX_WAIT_SECONDS, WAIT_NEXT_STEP, application_waiter, test_waiter
from .http_trigger import (
    HTTPTriggerControl,
    HTTPTriggerValidationError,
    parse_http_trigger,
)
from ..launch.fast_test_manager import FastTestManagerError
from ..launch.project_config import ProjectConfigError, ProjectSettings, entry
from .requests import Request, START, RESTART, RUN, COMPILE, APPLY, STOP
from .progress import report_progress
from .responses import present, missing, take, application
from .tool_schema import SCHEMAS, get_mcp_tools


logger = logging.getLogger(__name__)

SERVER_NAME = "jolink-runtime"
_NO_ACTIVE_SUSPENSION_NEXT_STEP = (
    "List the current breakpoint and exception definitions, and configure "
    "the required one only if it is missing. For a managed local HTTP request, "
    "call wait_event with wait_mode='blocking' and http_trigger. For an "
    "external action, call wait_mode='arm', trigger the scenario after "
    "status='armed', then call wait_event with wait_mode='await' using the "
    "returned wait_handle."
)
SERVER_INSTRUCTIONS = "For verification, prefer java_run_tests when tests cover the change. Use detail for more evidence. Resume or clean up every suspension. Do not resubmit pending or uncertain operations."


def _is_runtime_tool(name: str) -> bool:
    return name in {
        "java_application",
        "java_fast_test",
        "java_status",
        "java_debugger",
        "java_runtime",
    }


def _is_debugger_tool(name: str) -> bool:
    return name in {"java_debugger", "java_runtime"}


class DispatchesRuntimeTools(Protocol):
    """Structural type used by the MCP boundary and its tests."""

    def dispatch(
        self,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
        *,
        session_key: str = "default",
        wait_control: WaitControl | None = None,
    ) -> dict[str, Any]:
        ...

    def settle_cancelled_wait(
        self,
        wait_control: WaitControl,
        *,
        session_key: str = "default",
    ) -> bool:
        ...

    def interrupt_wait(self, session_key: str = "default") -> bool:
        ...

    def close_session(self, session_key: str = "default") -> bool:
        ...

    def force_close_session(self, session_key: str = "default") -> bool:
        ...

    def wait_for_close_session(
        self,
        session_key: str = "default",
        timeout: float | None = None,
    ) -> bool:
        ...


def _argument_parsing_error_payload(_error: Exception) -> dict[str, Any]:
    return {
        "ok": False,
        "error": "Invalid tool argument types.",
        "error_code": "INVALID_ARGUMENT",
        "retryable": True,
    }


def _call_tool_result(payload: dict[str, Any]) -> types.CallToolResult:
    payload = json_values(payload)
    return types.CallToolResult(
        content=[
            types.TextContent(
                type="text",
                text=json.dumps(
                    payload,
                    ensure_ascii=False,
                    allow_nan=False,
                    separators=(",", ":"),
                ),
            )
        ],
        structuredContent=payload,
        isError=payload.get("ok") is False,
    )


def _closing_payload() -> dict[str, Any]:
    return {
        "ok": False,
        "error": "The Runtime MCP server is shutting down.",
        "error_code": "SERVER_SHUTTING_DOWN",
        "retryable": True,
        "suggested_next_step": "Reconnect to the MCP server and retry.",
    }


def _iso_timestamp(epoch_seconds: float) -> str:
    return datetime.fromtimestamp(
        epoch_seconds,
        tz=timezone.utc,
    ).isoformat()


def _active_waiter_payload(control: WaitControl) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "ok": False,
        "error": "A managed wait_event observation is still active.",
        "error_code": "ACTIVE_WAITER_EXISTS",
        "status": "active_waiter_exists",
        "retryable": True,
        "wait_handle": control.wait_handle,
        "wait_phase": control.phase,
        "suggested_next_step": (
            "Call wait_event with wait_mode='await' and this wait_handle, "
            "or call java_debugger(action='cleanup') to cancel it safely."
        ),
    }
    if control.armed_at is not None:
        payload["armed_at"] = _iso_timestamp(control.armed_at)
    if control.trigger_control is not None:
        payload["http_trigger"] = control.trigger_control.snapshot()
    return payload


def _wait_argument_error(
    argument: str,
    message: str,
    suggested_next_step: str,
) -> dict[str, Any]:
    return {
        "ok": False,
        "error": message,
        "error_code": "INVALID_WAIT_ARGUMENTS",
        "argument": argument,
        "retryable": True,
        "suggested_next_step": suggested_next_step,
    }


def _http_trigger_error_payload(
    error: HTTPTriggerValidationError,
) -> dict[str, Any]:
    return {
        "ok": False,
        "error": str(error),
        "error_code": error.code,
        "argument": "http_trigger",
        "retryable": True,
        "suggested_next_step": (
            "Correct the local HTTP trigger and start a new wait_event "
            "observation."
        ),
    }


def _trigger_failed_payload(
    control: WaitControl,
) -> dict[str, Any]:
    trigger = control.trigger_control
    snapshot = trigger.snapshot() if trigger is not None else None
    connection_failed = (
        isinstance(snapshot, dict)
        and snapshot.get("error_code") == "HTTP_TRIGGER_CONNECTION_FAILED"
    )
    return {
        "ok": False,
        "error": (
            "The local HTTP trigger could not be started or connected to "
            "the target."
        ),
        "error_code": "HTTP_TRIGGER_FAILED",
        "status": "http_trigger_failed",
        "retryable": True,
        "wait_handle": control.wait_handle,
        "http_trigger": snapshot,
        "suggested_next_step": (
            (
                "The request was not sent. The application may still be starting; "
                "keep the JVM running and call java_status to check startup_state. "
                "If readiness is unverified, verify the service port and "
                "configure ready_port on a future run/restart. "
                "After startup_state is ready, start a new wait_event "
                "observation."
            )
            if connection_failed
            else (
                "Verify the local application port and URL, then start a new "
                "wait_event observation."
            )
        ),
    }


def _application_not_ready_payload(
    observation: dict[str, Any],
) -> dict[str, Any]:
    state = observation.get("startup_state")
    process_state = str(observation.get("process_state", "absent"))
    launch_phase = observation.get("launch_phase")
    has_process = process_state == "running"
    payload: dict[str, Any] = {
        "ok": False,
        "error": (
            "No runnable application is available yet."
            if not has_process
            else (
                "The configured local application readiness check has not "
                "reached ready state."
            )
        ),
        "error_code": "APPLICATION_NOT_READY",
        "status": "application_not_ready",
        "retryable": True,
        "process_state": process_state,
        "http_trigger_sent": False,
        "next_action": "status",
        "suggested_next_step": (
            "Call java_status until the project launch has produced a running "
            "application, then retry the wait_event observation."
            if not has_process
            else (
                "Keep the application running and call java_status until "
                "startup_state is ready, then retry the wait_event observation."
            )
        ),
    }
    if state is not None:
        payload["startup_state"] = str(state)
    if launch_phase is not None:
        payload["launch_phase"] = launch_phase
    for key in (
        "pid",
        "startup_elapsed_ms",
        "readiness",
        "ready_observed_at",
        "failure_type",
    ):
        if key in observation:
            payload[key] = observation[key]
    if state == "failed":
        payload["next_action"] = "logs"
    return payload


def _with_http_trigger(
    payload: dict[str, Any],
    control: WaitControl,
) -> dict[str, Any]:
    trigger = control.trigger_control
    if trigger is None:
        return payload
    combined = dict(payload)
    combined["http_trigger"] = trigger.snapshot()
    if payload.get("status") == "timeout" and combined["http_trigger"].get("server_execution_state") != "not_started":
        combined["suggested_next_step"] = (
            "Only the event wait timed out. The HTTP request may have executed; do not resend it."
        )
    return combined


def _variables_observation_state(payload: dict[str, Any]) -> str:
    """Summarize variable evidence without changing Runtime lineage payloads."""
    variables = payload.get("variables")
    if not isinstance(variables, list):
        return "partial"
    if not variables:
        if payload.get("complete") is True and not payload.get("partial"):
            return "complete"
        if payload.get("getvalues_error"):
            return "unavailable"
        return "partial"

    states = [
        variable.get("value_state")
        for variable in variables
        if isinstance(variable, dict)
    ]
    if len(states) != len(variables):
        return "partial"
    if all(state == "observed" for state in states):
        return "complete"
    if all(state == "unavailable" for state in states):
        return "unavailable"
    return "partial"


def _normalize_mcp_payload(
    name: str,
    arguments: dict[str, Any],
    payload: dict[str, Any],
) -> dict[str, Any]:
    if (
        _is_debugger_tool(name)
        and payload.get("ok") is False
        and str(payload.get("error", "")).startswith(
            "No active debug suspension."
        )
    ):
        payload = dict(payload)
        payload["error"] = "No active debug suspension."
        payload["error_code"] = "NO_ACTIVE_SUSPENSION"
        payload["retryable"] = True
        payload["suggested_next_step"] = _NO_ACTIVE_SUSPENSION_NEXT_STEP
    if (
        _is_debugger_tool(name)
        and arguments.get("action") == "variables"
        and payload.get("ok") is True
        and "observation_state" not in payload
    ):
        payload = dict(payload)
        payload["observation_state"] = _variables_observation_state(payload)
    return payload


class RuntimeMCPBoundary:
    """Serialize MCP calls and adapt Dispatcher dictionaries to MCP results."""

    def __init__(
        self,
        dispatcher: DispatchesRuntimeTools | None = None,
        *,
        session_key: str = "default",
        wait_poll_interval: float = 0.2,
        cancellation_grace_seconds: float = 3.0,
        unclaimed_suspension_grace_seconds: float = 45.0,
        completed_wait_limit: int = 32,
        preparation=None,
    ) -> None:
        self.dispatcher = dispatcher if dispatcher is not None else Dispatcher()
        self.session_key = session_key
        self._settings = ProjectSettings()
        self._operations = {}
        self._call_lock = anyio.Lock()
        self._shutdown_lock = anyio.Lock()
        self._state_lock = threading.Lock()
        self._closing = False
        self._closed = False
        self._poisoned_reason = ""
        self._wait_generation = 0
        self._current_waiter: WaitControl | None = None
        self._completed_waits: dict[str, WaitControl] = {}
        self._http_triggers: dict[str, HTTPTriggerControl] = {}
        self._wait_poll_interval = wait_poll_interval
        self._cancellation_grace_seconds = cancellation_grace_seconds
        self._unclaimed_suspension_grace_seconds = (
            unclaimed_suspension_grace_seconds
        )
        self._completed_wait_limit = max(completed_wait_limit, 1)
        self._runtime_preparation = preparation

    def _register_http_trigger(
        self,
        wait_handle: str,
        trigger: HTTPTriggerControl,
    ) -> None:
        with self._state_lock:
            self._http_triggers[wait_handle] = trigger

    def _http_trigger_finished(
        self,
        wait_handle: str,
        trigger: HTTPTriggerControl,
    ) -> None:
        with self._state_lock:
            if self._http_triggers.get(wait_handle) is trigger:
                self._http_triggers.pop(wait_handle, None)

    def _cancel_http_trigger(
        self,
        control: WaitControl,
        *,
        reason: str,
    ) -> None:
        trigger = control.trigger_control
        if trigger is None:
            return
        trigger.cancel_client_wait(reason)

    def _cancel_all_http_triggers(self, *, reason: str) -> int:
        with self._state_lock:
            triggers = list(self._http_triggers.values())
        for trigger in triggers:
            trigger.cancel_client_wait(reason)
        return len(triggers)

    async def list_tools(self) -> list[types.Tool]:
        return get_mcp_tools()

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None,
        *,
        request_id: str | None = None,
        context=None,
    ) -> types.CallToolResult:
        """Only V2 is advertised and accepted; dispatch existing internal runtime actions."""
        if name not in SCHEMAS:
            raise ValueError(f"Unknown tool: {name}")
        request = Request(name, dict(arguments or {}))
        async with report_progress(context, request, self._runtime_preparation):
            return await self._call_request(request, request_id)

    async def _call_request(self, request, request_id):
        name = request.name
        try:
            payload = await self._invoke(request, request_id)
        except FastTestManagerError as error:
            payload = {"ok": False, "error_code": error.error_code, "error": str(error), **error.context}
        except ProjectConfigError:
            payload = {
                "ok": False, "error_code": "PROJECT_CONFIG_UNAVAILABLE",
                "error": "The saved project settings are malformed.",
                "suggested_next_step": (
                    'Restore the project settings or use java_project_config with the same project_path, '
                    'scope="project" and reset=["all"] to discard saved settings and remembered defaults.'
                ),
            }
        except (OSError, json.JSONDecodeError) as error:
            payload = {"ok": False, "error_code": "PROJECT_CONFIG_UNAVAILABLE", "error": str(error)}
        except Exception as error:
            payload = _execution_error_payload(error, name)
        if request.ignored:
            payload["ignored_arguments"] = request.ignored
        return _call_tool_result(payload)

    def _current_runtime(self):
        sessions = getattr(self.dispatcher, "sessions", None)
        return sessions.get_existing_runtime(self.session_key) if sessions is not None else None

    async def _invoke(self, request, request_id):
        name, args = request.name, request.args
        waiter = None
        if self._closing:
            return _closing_payload()
        async with self._call_lock:
            runtime = self._current_runtime()
            command = await anyio.to_thread.run_sync(request.prepare, self._settings, runtime)
            if isinstance(command, dict):
                return command
            if name == "java_status":
                if "reload_id" in args:
                    waiter = runtime and runtime._jdt_reload_service.restart_waiter(take(args, "reload_id"))
                    if not waiter:
                        return missing("reload")
                elif "attempt_id" in args:
                    waiter = runtime and application_waiter(runtime, "status", take(args, "attempt_id"))
                    if not waiter:
                        return missing("attempt")
                elif "test_run_id" in args or "compile_id" in args:
                    if not runtime:
                        return missing("compile" if "compile_id" in args else "test_run")
                    waiter = test_waiter(runtime._fast_tests.find_attempt(
                        args.get("compile_id", args.get("test_run_id")), compile_only="compile_id" in args))
            if name == "java_logs" and args.get("source") == "test":
                if runtime is None:
                    return missing("test_run")
                data = await anyio.to_thread.run_sync(lambda: runtime._fast_tests.result(
                    args.get("test_run_id"), tail=args.get("tail", 50)))
                return present({"ok": True, **take(data, "test_run_id", "output", "output_truncated",
                                                     "output_unavailable", "log_files")}, request)
        if waiter is not None:
            data = await self._wait_for_result(waiter, request, args.get("wait_seconds", MAX_WAIT_SECONDS))
            self._restore_request(request, data)
            if "reload_id" in args:
                return application(data, request)
            return present(data, request)
        internal, params = command
        raw = await self._call_tool(internal, params, request_id=request_id, request=request)
        data = dict(raw.structuredContent or {})
        if name == "java_debugger" and raw.isError:
            data = debugger_failure(params.get("action"), data)
        if name in (START, RUN, COMPILE, RESTART, APPLY) and request.root:
            self._remember(request, data)
        if name == "java_status":
            self._restore_request(request, data)
            if test := data.get("fast_test"):
                self._restore_request(request, test)
        return present(data, request)

    def _register_operation(self, request, payload):
        # The dispatch lock still protects the new owner. A busy response can
        # reference another request's ID; it must never claim that operation.
        if not request or not request.root:
            return
        for key in ("test_run_id", "reload_id", "attempt_id"):
            if ident := payload.get(key):
                request.args = take(request.args, "ready_port", "gradle_test_task")
                request.target = None
                self._operations["compile_id" if request.name == COMPILE else key] = (ident, request)
                return

    def _restore_request(self, request, data):
        for key, (ident, owner) in self._operations.items():
            if data.get("test_run_id" if key == "compile_id" else key) != ident:
                continue
            self._remember(owner, data)
            if request.args.get(key) == ident:
                request.config, request.sources = owner.config, owner.sources

    def _remember(self, request, data):
        if request.remembered or not data.get("ok", True):
            return
        if request.name == RUN and data.get("passed"):
            fields = take(request.args, "gradle_test_task")
        elif request.name in (START, RESTART) and data.get("startup_state") in ("ready", "unverified"):
            target = entry(request.config)
            fields = {k: v for k, v in target.items() if request.name == START and request.sources.get(k) in ("request", "idea")}
            if data["startup_state"] == "ready":
                fields.update(take(request.args, "ready_port"))
            if any(request.sources.get(k) == "session" for k in target):
                return
        else:
            return
        request.remembered = True
        if not fields or request.sources.get("build_system") == "session":
            return
        try:
            # A restart inherits its entry; it cannot choose a new project default.
            if request.name == RESTART:
                saved, _ = self._settings.effective(request.root, scope="project")
                if entry(saved) != target:
                    return
            self._settings.change(request.root, fields, remember=True)
        except (ValueError, OSError):
            logger.warning("project_config.remember_failed")

    async def _wait_for_result(self, waiter, request, seconds, *, started=None):
        # Only the submitting call breaks early on prolonged workspace contention.
        # A follow-up by ID is an explicit decision to keep waiting.
        deadline = (time.monotonic() if started is None else started) + min(float(seconds), MAX_WAIT_SECONDS)
        blocked_since = None
        while not self._closing and time.monotonic() < deadline:
            if not await anyio.to_thread.run_sync(waiter.pending):
                break
            now = time.monotonic()
            if request is not None:
                request.stage = waiter.stage()
                if started is not None and request.stage == "waiting_for_workspace":
                    if blocked_since is None:
                        blocked_since = now
                    if now - blocked_since >= 2:
                        break
                else:
                    blocked_since = None
            await anyio.sleep(min(0.05, max(0, deadline - now)))
        # Keep the originally bound attempt even if a new operation has started.
        async with self._call_lock:
            return await anyio.to_thread.run_sync(waiter.result)

    async def _call_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None,
        *,
        request_id: str | None = None,
        request: Request | None = None,
    ) -> types.CallToolResult:
        call_started = time.monotonic()
        application_wait = None
        with self._state_lock:
            if self._closing:
                return _call_tool_result(_closing_payload())

        args = dict(arguments or {})
        operation = runtime_operation(name, args)
        wait_for_application = (
            name in {"java_application", "java_fast_test"} and operation in {"run", "restart", "test"}
        )
        if (
            _is_debugger_tool(name)
            and args.get("http_trigger") is not None
            and args.get("action") != "wait_event"
        ):
            return _call_tool_result(_wait_argument_error(
                "http_trigger",
                "http_trigger is only valid for wait_event with wait_mode="
                "'blocking' or 'arm'.",
                "Remove http_trigger or use action='wait_event' with "
                "wait_mode='blocking' or 'arm'.",
            ))

        if _is_debugger_tool(name) and args.get("action") == "wait_event":
            return await self._route_wait_event(
                name,
                args,
                request_id=request_id,
            )

        try:
            async with self._call_lock:
                with self._state_lock:
                    if self._closing or self._closed:
                        return _call_tool_result(_closing_payload())

                if request and request.name in (STOP, APPLY, RESTART) and request.root:
                    if getattr(self._current_runtime(), "_last_project_request", None) is not request.target:
                        request.issue("project_path","conflict","The active project changed before dispatch.")
                        return _call_tool_result(request.error())
                if _is_runtime_tool(name):
                    active = self._active_background_waiter()
                    action = operation
                    if active is not None:
                        if action in {
                            "cleanup_debug_state",
                            "stop",
                            "restart",
                            "detach",
                        }:
                            cancelled = await self._cancel_background_wait(
                                active,
                                reason=f"superseded_by_{action}",
                            )
                            if not cancelled:
                                return _call_tool_result({
                                    "ok": False,
                                    "error": (
                                        "The active wait_event could not be "
                                        "cancelled safely."
                                    ),
                                    "error_code": "WAIT_CANCEL_FAILED",
                                    "retryable": False,
                                    "wait_handle": active.wait_handle,
                                    "suggested_next_step": (
                                        "Restart the MCP server before issuing "
                                        "another Runtime action."
                                    ),
                                })
                        else:
                            return _call_tool_result(
                                _active_waiter_payload(active)
                            )
                    if action in {
                        "cleanup_debug_state",
                        "stop",
                        "restart",
                        "detach",
                    }:
                        self._cancel_all_http_triggers(
                            reason=f"superseded_by_{action}",
                        )
                dispatch_args = dict(args)
                if wait_for_application and operation in {"run", "restart"}:
                    # Readiness is observed outside the control lock below.
                    dispatch_args["_mcp_background_launch"] = True
                payload = await anyio.to_thread.run_sync(
                    lambda: self.dispatcher.dispatch(
                        name,
                        dispatch_args,
                        session_key=self.session_key,
                    ),
                    abandon_on_cancel=False,
                )
                if wait_for_application and payload.get("ok") is not False:
                    self._register_operation(request, payload)
                    make_waiter = getattr(self.dispatcher, "application_waiter", None)
                    if make_waiter is not None:
                        application_wait = make_waiter(
                            operation, payload, session_key=self.session_key
                        )
                if (
                    _is_runtime_tool(name)
                    and action in {
                        "cleanup_debug_state",
                        "stop",
                        "restart",
                        "detach",
                    }
                    and payload.get("ok") is True
                ):
                    self._invalidate_completed_waits(
                        reason=f"superseded_by_{action}",
                    )
                    if action == "cleanup_debug_state":
                        payload = self._augment_cleanup_verification(payload)
            if application_wait is not None:
                payload = await self._wait_for_result(
                    application_wait, request, args.get("timeout", MAX_WAIT_SECONDS), started=call_started)
        except (TypeError, ValueError) as error:
            payload = _argument_parsing_error_payload(error)
        except Exception as error:
            payload = _execution_error_payload(error, request.name if request else name)

        payload = _normalize_mcp_payload(name, args, payload)
        if name == "java_application":
            if failure := payload.get("launch_error"):
                failure = dict(failure)
                if not request or not request.detail:
                    failure.pop("compile_details", None)
                if diagnostic := failure.get("diagnostic"):
                    if not request or not request.detail:
                        failure.pop("native_failure", None)
                    failure.pop("bootstrap_log_tail", None)
                    failure = {"diagnostic": diagnostic, **failure}
                payload["launch_error"] = failure
            if "launch_error" in payload or "jdwp_error_code" in payload:
                # Keep the outcome and fallback reason visible on clients that clip replies.
                first = ("ok", "error_code", "attempt_id", "reload_id", "applied", "apply_method",
                         "restart_reason", "jdwp_error_code", "jdwp_error_name", "jdwp_error_reason", "launch_error")
                payload = {**{k: payload[k] for k in first if k in payload}, **payload}
        request_needs_runtime = (
            wait_for_application and bool(args.get("project_path"))
        )
        if self._runtime_preparation is not None and (
            request_needs_runtime or (name == "java_status" and args.get("action") == "status")
        ):
            accepted_request = request_needs_runtime and payload.get("ok") is not False
            progress = self._runtime_preparation.snapshot(requested=accepted_request)
            if request_needs_runtime and payload.get("ok") is False and progress and progress["state"] == "preparing":
                progress = None
            if progress is not None:
                payload = dict(payload)
                payload["runtime_preparation"] = progress
                if progress["state"] == "preparing":
                    payload["suggested_next_step"] = (
                        "Runtime dependencies are being prepared in the background. "
                        + WAIT_NEXT_STEP
                    )
        return _call_tool_result(payload)

    def _start_waiter(
        self,
        request_id: str | None,
        *,
        wait_handle: str = "",
        background: bool = False,
        event_timeout: float = 30.0,
    ) -> WaitControl:
        with self._state_lock:
            if self._closing:
                raise RuntimeError("SERVER_SHUTTING_DOWN")
            if self._current_waiter is not None:
                raise RuntimeError("A wait_event worker is already active")
            self._wait_generation += 1
            control = WaitControl(
                waiter_id=request_id or f"local_{uuid.uuid4().hex}",
                wait_generation=self._wait_generation,
                poll_interval=self._wait_poll_interval,
                wait_handle=wait_handle,
                background=background,
                event_timeout=event_timeout,
            )
            self._current_waiter = control
            return control

    def _active_background_waiter(self) -> WaitControl | None:
        with self._state_lock:
            control = self._current_waiter
            if (
                control is None
                or not control.background
                or control.worker_done
            ):
                return None
            return control

    def _remember_completed_wait(self, control: WaitControl) -> None:
        if not control.wait_handle:
            return
        with self._state_lock:
            self._completed_waits[control.wait_handle] = control
            while len(self._completed_waits) > self._completed_wait_limit:
                oldest = next(iter(self._completed_waits))
                self._completed_waits.pop(oldest, None)

    def _background_wait_finished(self, control: WaitControl) -> None:
        with self._state_lock:
            if self._current_waiter is control:
                self._current_waiter = None
        self._remember_completed_wait(control)

    def _find_wait(self, wait_handle: str) -> WaitControl | None:
        with self._state_lock:
            if (
                self._current_waiter is not None
                and self._current_waiter.wait_handle == wait_handle
            ):
                return self._current_waiter
            return self._completed_waits.get(wait_handle)

    def _forget_wait(self, control: WaitControl) -> None:
        with self._state_lock:
            if self._current_waiter is control and control.worker_done:
                self._current_waiter = None
            if control.wait_handle:
                self._completed_waits.pop(control.wait_handle, None)

    def _invalidate_completed_waits(self, *, reason: str) -> None:
        """Prevent lifecycle cleanup from leaving stale suspension results."""
        with self._state_lock:
            controls = list(self._completed_waits.values())
            self._completed_waits.clear()
        for control in controls:
            control.request_cancel(reason)

    def _augment_cleanup_verification(
        self,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        """Add MCP wait/trigger state to Runtime cleanup verification."""
        with self._state_lock:
            current_waiter = self._current_waiter
            triggers = list(self._http_triggers.values())

        # A trigger completion callback takes the trigger lock before this
        # boundary lock, so snapshots must be read after releasing it.
        trigger_snapshots = [trigger.snapshot() for trigger in triggers]
        active_wait = bool(
            current_waiter is not None and not current_waiter.worker_done
        )
        pending_http_clients = sum(
            snapshot.get("status")
            in {"running", "client_wait_cancel_requested"}
            for snapshot in trigger_snapshots
        )
        cancel_requested = sum(
            snapshot.get("client_wait_cancel_requested") is True
            for snapshot in trigger_snapshots
        )
        server_execution_unknown = sum(
            snapshot.get("server_execution_state") == "unknown"
            for snapshot in trigger_snapshots
        )

        combined = dict(payload)
        verification = dict(combined.get("verification") or {})
        verification.update({
            "active_wait": active_wait,
            "http_trigger_client_wait_count": pending_http_clients,
            "http_trigger_cancel_requested_count": cancel_requested,
            "http_trigger_server_execution_unknown_count": (
                server_execution_unknown
            ),
        })
        combined["verification"] = verification

        warnings = list(combined.get("warnings") or [])
        if active_wait:
            combined["verification_state"] = "partial"
            warning = (
                "A Runtime wait worker remained active after debug cleanup."
            )
            if warning not in warnings:
                warnings.append(warning)
        if pending_http_clients:
            combined["http_trigger_cleanup_state"] = "settling"
            warning = (
                "A local HTTP client cancellation is settling in the "
                "background; server-side request execution may already have "
                "started and cannot be inferred from client cancellation."
            )
            if warning not in warnings:
                warnings.append(warning)
        else:
            combined["http_trigger_cleanup_state"] = "complete"
        combined["warnings"] = warnings

        if combined.get("verification_state") == "complete" and pending_http_clients:
            combined["suggested_next_step"] = (
                "Debug state is clean. The local HTTP client cancellation is "
                "settling in the background; do not assume that server-side "
                "business execution was undone."
            )
        return combined

    def _clear_waiter(self, control: WaitControl) -> None:
        with self._state_lock:
            if self._current_waiter is control:
                if control.worker_done:
                    self._current_waiter = None
                else:
                    self._closing = True
                    self._poisoned_reason = "wait_event_worker_stuck"

    def _poison(self, reason: str, control: WaitControl | None = None) -> None:
        if control is not None:
            control.mark_dirty()
        with self._state_lock:
            self._closing = True
            if not self._poisoned_reason:
                self._poisoned_reason = reason

    def _run_wait_worker(
        self,
        name: str,
        arguments: dict[str, Any],
        control: WaitControl,
    ) -> dict[str, Any]:
        try:
            return self.dispatcher.dispatch(
                name,
                arguments,
                session_key=self.session_key,
                wait_control=control,
            )
        finally:
            control.mark_worker_done()

    def _run_background_wait_worker(
        self,
        name: str,
        arguments: dict[str, Any],
        control: WaitControl,
    ) -> None:
        try:
            payload = self.dispatcher.dispatch(
                name,
                arguments,
                session_key=self.session_key,
                wait_control=control,
            )
            suspension_id = payload.get("suspension_id")
            has_suspension = bool(
                payload.get("ok") is True
                and isinstance(suspension_id, str)
                and suspension_id
            )
            if not has_suspension:
                self._cancel_http_trigger(
                    control,
                    reason="runtime_wait_finished_without_suspension",
                )
            control.publish_result(payload)

            if not has_suspension:
                return

            deadline = (
                time.monotonic()
                + self._unclaimed_suspension_grace_seconds
            )
            while True:
                if control.result_claimed or control.cancelled:
                    return
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                control.wait_until_result_claimed(min(remaining, 0.05))

            if not control.expire_unclaimed_result():
                # An await caller won ownership at the lease boundary.
                return
            control.request_cancel("unclaimed_wait_result_expired")
            resumed = False
            try:
                resume_payload = self.dispatcher.dispatch(
                    "java_debugger",
                    {
                        "action": "resume",
                        "suspension_id": suspension_id,
                    },
                    session_key=self.session_key,
                )
                resumed = resume_payload.get("ok") is True
            except Exception:
                logger.exception(
                    "mcp.wait_event.unclaimed_resume_failed wait_handle=%s",
                    control.wait_handle,
                )
            if not resumed:
                # The wait worker has finished reading the event, but this
                # background wrapper has not yet published worker_done.  Do
                # not call settle_cancelled_wait(), whose contract requires
                # worker_done.  Closing JDWP is the safe final fallback and
                # resumes debugger-owned suspensions without killing the JVM.
                try:
                    resumed = self.dispatcher.interrupt_wait(self.session_key)
                except Exception:
                    logger.exception(
                        "mcp.wait_event.unclaimed_disconnect_failed "
                        "wait_handle=%s",
                        control.wait_handle,
                    )
                if resumed:
                    control.mark_dirty()
            if not resumed:
                self._poison("unclaimed_suspension_resume_failed", control)

            self._cancel_http_trigger(
                control,
                reason="unclaimed_wait_result_expired",
            )

            control.replace_result({
                "ok": False,
                "error": (
                    "The wait_event result was not collected before its "
                    "delivery safety deadline."
                ),
                "error_code": "WAIT_RESULT_EXPIRED",
                "status": "wait_result_expired",
                "wait_handle": control.wait_handle,
                "invalidated_suspension_id": suspension_id,
                "retryable": bool(resumed),
                "suggested_next_step": (
                    "Start a new wait_event observation. Use blocking with a "
                    "managed HTTP trigger, or arm before an external trigger "
                    "and await it promptly."
                ),
            })
        except Exception as error:
            self._cancel_http_trigger(
                control,
                reason="runtime_wait_worker_failed",
            )
            control.publish_result(_execution_error_payload(error, "wait_event"))
        finally:
            control.mark_worker_done()
            self._background_wait_finished(control)

    async def _wait_for_worker_exit(
        self,
        control: WaitControl,
    ) -> bool:
        done = await anyio.to_thread.run_sync(
            control.wait_until_worker_done,
            self._cancellation_grace_seconds,
            abandon_on_cancel=False,
        )
        if done:
            return True

        logger.warning(
            "mcp.wait_event.cancel.force_disconnect waiter_id=%s generation=%s",
            control.waiter_id,
            control.wait_generation,
        )
        try:
            interrupted = await anyio.to_thread.run_sync(
                self.dispatcher.interrupt_wait,
                self.session_key,
                abandon_on_cancel=False,
            )
            control.mark_dirty()
            if not interrupted:
                logger.error(
                    "mcp.wait_event.cancel.force_disconnect_failed "
                    "waiter_id=%s reason=runtime_rejected",
                    control.waiter_id,
                )
        except Exception:
            control.mark_dirty()
            logger.exception(
                "mcp.wait_event.cancel.force_disconnect_failed waiter_id=%s",
                control.waiter_id,
            )

        done = await anyio.to_thread.run_sync(
            control.wait_until_worker_done,
            self._cancellation_grace_seconds,
            abandon_on_cancel=False,
        )
        if not done:
            self._poison("wait_event_worker_stuck", control)
            logger.critical(
                "mcp.wait_event.cancel.worker_stuck waiter_id=%s generation=%s",
                control.waiter_id,
                control.wait_generation,
            )
        return done

    async def _settle_cancelled_wait(self, control: WaitControl) -> bool:
        if not await self._wait_for_worker_exit(control):
            return False
        try:
            settled = await anyio.to_thread.run_sync(
                lambda: self.dispatcher.settle_cancelled_wait(
                    control,
                    session_key=self.session_key,
                ),
                abandon_on_cancel=False,
            )
            if not settled:
                self._poison("cancel_settle_failed", control)
                logger.error(
                    "mcp.wait_event.cancel.settle_failed waiter_id=%s "
                    "generation=%s reason=runtime_rejected",
                    control.waiter_id,
                    control.wait_generation,
                )
                return False
            if not control.dirty:
                control.mark_phase("cancelled_clean")
            return True
        except Exception:
            self._poison("cancel_settle_crashed", control)
            logger.exception(
                "mcp.wait_event.cancel.settle_failed waiter_id=%s generation=%s",
                control.waiter_id,
                control.wait_generation,
            )
            return False

    async def _cancel_background_wait(
        self,
        control: WaitControl,
        *,
        reason: str,
    ) -> bool:
        trigger = control.trigger_control
        if trigger is not None:
            trigger.cancel_client_wait(reason)
        control.request_cancel(reason)
        with anyio.CancelScope(shield=True):
            settled = await self._settle_cancelled_wait(control)
        self._forget_wait(control)
        return settled

    async def _route_wait_event(
        self,
        name: str,
        arguments: dict[str, Any],
        *,
        request_id: str | None,
    ) -> types.CallToolResult:
        wait_mode = str(arguments.get("wait_mode", "blocking"))
        wait_handle = str(arguments.get("wait_handle", "") or "")
        has_http_trigger = arguments.get("http_trigger") is not None
        if wait_mode == "blocking":
            if wait_handle:
                return _call_tool_result(_wait_argument_error(
                    "wait_handle",
                    "wait_handle is only valid with wait_mode='await'.",
                    "Remove wait_handle or set wait_mode to 'await'.",
                ))
            if has_http_trigger:
                return await self._call_wait_event_blocking_with_trigger(
                    name,
                    arguments,
                    request_id=request_id,
                )
            return await self._call_wait_event_blocking(
                name,
                arguments,
                request_id=request_id,
            )
        if wait_mode == "arm":
            if wait_handle:
                return _call_tool_result(_wait_argument_error(
                    "wait_handle",
                    "wait_mode='arm' creates a new wait_handle.",
                    "Remove wait_handle and retry the arm call.",
                ))
            return await self._call_wait_event_arm(
                name,
                arguments,
                request_id=request_id,
            )
        if has_http_trigger:
            return _call_tool_result(_wait_argument_error(
                "http_trigger",
                "http_trigger cannot be supplied with wait_mode='await'.",
                "Use the trigger attached during arm; remove it from await.",
            ))
        if not wait_handle:
            return _call_tool_result(_wait_argument_error(
                "wait_handle",
                "wait_mode='await' requires an active wait_handle.",
                "Use the handle returned by arm or by a nonterminal blocking "
                "result.",
            ))
        return await self._call_wait_event_await(
            wait_handle,
            timeout=float(arguments.get("timeout", 30.0)),
            request_id=request_id,
        )

    async def _call_wait_event_blocking_with_trigger(
        self,
        name: str,
        arguments: dict[str, Any],
        *,
        request_id: str | None,
    ) -> types.CallToolResult:
        """Compose the existing arm/trigger/await lifecycle in one MCP call."""
        armed = await self._call_wait_event_arm(
            name,
            arguments,
            request_id=request_id,
        )
        armed_payload = dict(armed.structuredContent or {})
        if armed.isError or armed_payload.get("status") != "armed":
            return armed

        wait_handle = armed_payload.get("wait_handle")
        if not isinstance(wait_handle, str) or not wait_handle:
            logger.error("mcp.wait_event.blocking.arm_missing_wait_handle")
            control = self._active_background_waiter()
            if control is not None:
                await self._cancel_background_wait(
                    control,
                    reason="blocking_arm_missing_wait_handle",
                )
            return _call_tool_result(_execution_error_payload(RuntimeError(
                "wait_event arm completed without a wait_handle"
            )))

        try:
            await checkpoint_if_cancelled()
            awaited = await self._call_wait_event_await(
                wait_handle,
                timeout=float(arguments.get("timeout", 30.0)),
                request_id=request_id,
            )
        except anyio.get_cancelled_exc_class():
            # _call_wait_event_await owns cancellation settlement after it
            # starts. This branch covers cancellation in the narrow handoff
            # window between the composed arm and await operations.
            control = self._find_wait(wait_handle)
            if control is not None:
                with anyio.CancelScope(shield=True):
                    await self._cancel_background_wait(
                        control,
                        reason="mcp_blocking_trigger_request_cancelled",
                    )
            raise

        payload = dict(awaited.structuredContent or {})
        arm_warnings = armed_payload.get("warnings")
        if isinstance(arm_warnings, list):
            warnings = list(payload.get("warnings") or [])
            for warning in arm_warnings:
                if isinstance(warning, str) and warning not in warnings:
                    warnings.append(warning)
            if warnings:
                payload["warnings"] = warnings
        return _call_tool_result(payload)

    async def _call_wait_event_blocking(
        self,
        name: str,
        arguments: dict[str, Any],
        *,
        request_id: str | None,
    ) -> types.CallToolResult:
        async with self._call_lock:
            try:
                control = self._start_waiter(request_id)
            except RuntimeError as error:
                if str(error) == "SERVER_SHUTTING_DOWN":
                    return _call_tool_result(_closing_payload())
                return _call_tool_result({
                    "ok": False,
                    "error": str(error),
                    "error_code": "ACTIVE_WAITER_EXISTS",
                    "retryable": True,
                    "suggested_next_step": (
                        "Cancel or wait for the current wait_event call to finish."
                    ),
                })

            try:
                payload = await anyio.to_thread.run_sync(
                    self._run_wait_worker,
                    name,
                    arguments,
                    control,
                    abandon_on_cancel=True,
                )
                # Linearize result publication against an MCP cancellation.
                # If cancellation won while the worker result was crossing the
                # thread boundary, enter the existing settlement path before a
                # suspension can be returned to a caller that will not see it.
                await checkpoint_if_cancelled()
                if control.cancelled:
                    await self._settle_cancelled_wait(control)
                    return _call_tool_result(_closing_payload())
                return _call_tool_result(payload)
            except anyio.get_cancelled_exc_class():
                control.request_cancel("mcp_request_cancelled")
                with anyio.CancelScope(shield=True):
                    await self._settle_cancelled_wait(control)
                raise
            except (TypeError, ValueError) as error:
                return _call_tool_result(_argument_parsing_error_payload(error))
            except Exception as error:
                return _call_tool_result(_execution_error_payload(error, "wait_event"))
            finally:
                self._clear_waiter(control)

    async def _call_wait_event_arm(
        self,
        name: str,
        arguments: dict[str, Any],
        *,
        request_id: str | None,
    ) -> types.CallToolResult:
        trigger_spec = None
        readiness_warning = ""
        raw_trigger = arguments.get("http_trigger")
        if raw_trigger is not None:
            try:
                trigger_spec = parse_http_trigger(raw_trigger)
            except HTTPTriggerValidationError as error:
                return _call_tool_result(_http_trigger_error_payload(error))

        async with self._call_lock:
            if trigger_spec is not None:
                startup_observer = getattr(
                    self.dispatcher,
                    "startup_observation",
                    None,
                )
                if callable(startup_observer):
                    observation = await anyio.to_thread.run_sync(
                        startup_observer,
                        self.session_key,
                        abandon_on_cancel=False,
                    )
                    startup_state = str(
                        observation.get("startup_state", "unverified")
                    )
                    process_state = str(
                        observation.get("process_state", "")
                    )
                    if (
                        process_state != "running"
                        or startup_state in {"starting", "failed"}
                    ):
                        return _call_tool_result(
                            _application_not_ready_payload(observation)
                        )
                    if (
                        startup_state == "unverified"
                        and process_state == "running"
                    ):
                        readiness_warning = (
                            "Application readiness is unverified. The HTTP "
                            "trigger was allowed for compatibility; a failed "
                            "request must not be treated as runtime-path evidence."
                        )

            wait_handle = f"wait_{uuid.uuid4().hex[:12]}"
            event_timeout = float(arguments.get("timeout", 30.0))
            try:
                control = self._start_waiter(
                    request_id,
                    wait_handle=wait_handle,
                    background=True,
                    event_timeout=event_timeout,
                )
            except RuntimeError as error:
                if str(error) == "SERVER_SHUTTING_DOWN":
                    return _call_tool_result(_closing_payload())
                active = self._active_background_waiter()
                if active is not None:
                    return _call_tool_result(_active_waiter_payload(active))
                return _call_tool_result({
                    "ok": False,
                    "error": str(error),
                    "error_code": "ACTIVE_WAITER_EXISTS",
                    "retryable": True,
                    "suggested_next_step": (
                        "Cancel or wait for the current wait_event call to finish."
                    ),
                })

            if trigger_spec is not None:
                trigger = HTTPTriggerControl(
                    trigger_spec,
                    on_done=lambda item: self._http_trigger_finished(
                        wait_handle,
                        item,
                    ),
                )
                control.attach_trigger(trigger)
                self._register_http_trigger(wait_handle, trigger)

            runtime_arguments = {
                key: value
                for key, value in arguments.items()
                if key not in {"wait_mode", "wait_handle", "http_trigger"}
            }
            worker = threading.Thread(
                target=self._run_background_wait_worker,
                args=(name, runtime_arguments, control),
                name=f"jolink-wait-{wait_handle}",
                daemon=True,
            )
            worker.start()

            try:
                ready = await anyio.to_thread.run_sync(
                    control.wait_until_ready,
                    max(min(event_timeout, 30.0), 5.0),
                    abandon_on_cancel=False,
                )
                await checkpoint_if_cancelled()
                if not ready:
                    await self._cancel_background_wait(
                        control,
                        reason="wait_arm_timeout",
                    )
                    return _call_tool_result({
                        "ok": False,
                        "error": "wait_event did not finish arming before the setup deadline.",
                        "error_code": "WAIT_ARM_TIMEOUT",
                        "retryable": True,
                        "wait_handle": wait_handle,
                        "suggested_next_step": (
                            "Check status and stderr logs, then start a new "
                            "wait_event observation."
                        ),
                    })

                result = control.result_copy()
                if control.armed_at is None:
                    self._cancel_http_trigger(
                        control,
                        reason="wait_ended_before_arm",
                    )
                    if result is None:
                        result = _execution_error_payload(RuntimeError(
                            "wait_event ended before arming without a result"
                        ))
                    control.claim_result()
                    await anyio.to_thread.run_sync(
                        control.wait_until_worker_done,
                        self._cancellation_grace_seconds,
                        abandon_on_cancel=False,
                    )
                    self._forget_wait(control)
                    return _call_tool_result(
                        _with_http_trigger(result, control)
                    )

                trigger = control.trigger_control
                if trigger is not None:
                    if control.claim_trigger_start():
                        trigger.start()
                    else:
                        trigger.skip_event_already_ready()

                expires_at = control.armed_at + event_timeout
                result_ready = control.result_copy() is not None
                if trigger is not None:
                    suggested_next_step = (
                        "The local HTTP trigger is managed by joLink. Call "
                        "wait_event with wait_mode='await' and this wait_handle "
                        "now; do not send the HTTP request again."
                    )
                else:
                    suggested_next_step = (
                        "The wait result is already ready. Call wait_event with "
                        "wait_mode='await' and this wait_handle now; do not "
                        "trigger the scenario again."
                        if result_ready
                        else
                        "Start the target scenario without waiting for its "
                        "response, then call wait_event with wait_mode='await' "
                        "and this wait_handle immediately."
                    )
                payload = {
                    "ok": True,
                    "status": "armed",
                    "wait_handle": wait_handle,
                    "armed_at": _iso_timestamp(control.armed_at),
                    "expires_at": _iso_timestamp(expires_at),
                    "timeout_seconds": event_timeout,
                    "armed_breakpoint_ids": list(
                        control.armed_breakpoint_ids
                    ),
                    "armed_exception_ids": list(
                        control.armed_exception_ids
                    ),
                    "result_ready": result_ready,
                    "suggested_next_step": suggested_next_step,
                }
                if trigger is not None:
                    payload["required_next_action"] = {
                        "action": "wait_event",
                        "wait_mode": "await",
                        "wait_handle": wait_handle,
                    }
                if readiness_warning:
                    payload.setdefault("warnings", []).append(
                        readiness_warning
                    )
                return _call_tool_result(
                    _with_http_trigger(payload, control)
                )
            except anyio.get_cancelled_exc_class():
                with anyio.CancelScope(shield=True):
                    await self._cancel_background_wait(
                        control,
                        reason="mcp_arm_request_cancelled",
                    )
                raise

    async def _call_wait_event_await(
        self,
        wait_handle: str,
        *,
        timeout: float,
        request_id: str | None,
    ) -> types.CallToolResult:
        control = self._find_wait(wait_handle)
        if control is None:
            return _call_tool_result({
                "ok": False,
                "error": f"Unknown or expired wait_handle: {wait_handle}",
                "error_code": "WAIT_HANDLE_NOT_FOUND",
                "retryable": True,
                "wait_handle": wait_handle,
            })

        if not control.background:
            return _call_tool_result(_wait_argument_error(
                "wait_handle",
                "The supplied wait_handle does not identify an awaitable wait.",
                "Use the handle returned by arm or by a nonterminal blocking "
                "result.",
            ))

        await_owner = request_id or f"local_await_{uuid.uuid4().hex}"
        if not control.claim_await(await_owner):
            return _call_tool_result({
                "ok": False,
                "error": "Another await call already owns this wait_handle.",
                "error_code": "WAIT_HANDLE_IN_USE",
                "retryable": True,
                "wait_handle": wait_handle,
                "suggested_next_step": (
                    "Wait for the current await call to finish, then retry with "
                    "the same wait_handle if the observation is still active."
                ),
            })

        deadline = anyio.current_time() + max(timeout, 0.1)
        try:
            while control.result_copy() is None:
                trigger = control.trigger_control
                if trigger is not None and trigger.definite_failure:
                    async with self._call_lock:
                        # A Runtime event always wins over a simultaneous HTTP
                        # client failure.  The WaitControl state lock provides
                        # the exact publication/cancellation linearization.
                        if not control.cancel_if_result_pending(
                            "http_trigger_failed_before_send"
                        ):
                            break
                        await self._cancel_background_wait(
                            control,
                            reason="http_trigger_failed_before_send",
                        )
                        return _call_tool_result(
                            _trigger_failed_payload(control)
                        )

                remaining = deadline - anyio.current_time()
                if remaining <= 0:
                    payload = {
                        "ok": True,
                        "status": "waiting",
                        "wait_handle": wait_handle,
                        "wait_phase": control.phase,
                        "suggested_next_step": (
                            "Call wait_event with wait_mode='await' and the same "
                            "wait_handle again, or call java_debugger(action='cleanup') to cancel it."
                        ),
                    }
                    return _call_tool_result(
                        _with_http_trigger(payload, control)
                    )

                await anyio.to_thread.run_sync(
                    control.wait_until_result,
                    min(remaining, max(self._wait_poll_interval, 0.01)),
                    abandon_on_cancel=False,
                )
                await checkpoint_if_cancelled()

            async with self._call_lock:
                if self._find_wait(wait_handle) is not control:
                    if control.cancelled:
                        return _call_tool_result({
                            "ok": False,
                            "error": "The wait_event observation was cancelled.",
                            "error_code": "WAIT_CANCELLED",
                            "retryable": True,
                            "wait_handle": wait_handle,
                        })
                    return _call_tool_result({
                        "ok": False,
                        "error": f"Unknown or expired wait_handle: {wait_handle}",
                        "error_code": "WAIT_HANDLE_NOT_FOUND",
                        "retryable": True,
                        "wait_handle": wait_handle,
                    })

                payload = control.result_copy()
                if payload is None:
                    return _call_tool_result(_with_http_trigger({
                        "ok": True,
                        "status": "waiting",
                        "wait_handle": wait_handle,
                        "wait_phase": control.phase,
                        "suggested_next_step": (
                            "Call wait_event with wait_mode='await' and the same "
                            "wait_handle again."
                        ),
                    }, control))

                claimed = control.claim_result()
                await anyio.to_thread.run_sync(
                    control.wait_until_worker_done,
                    self._cancellation_grace_seconds,
                    abandon_on_cancel=False,
                )
                if not claimed:
                    # Safety expiration won at the same instant as await.
                    # Re-read only after auto-resume has replaced the stale
                    # hit with WAIT_RESULT_EXPIRED.
                    payload = control.result_copy() or _execution_error_payload(
                        RuntimeError("wait_event result ownership was lost")
                    )
                self._forget_wait(control)
                payload = dict(payload)
                payload.setdefault("wait_handle", wait_handle)
                payload = _with_http_trigger(payload, control)
                await checkpoint_if_cancelled()
                return _call_tool_result(payload)
        except anyio.get_cancelled_exc_class():
            with anyio.CancelScope(shield=True):
                async with self._call_lock:
                    if self._find_wait(wait_handle) is control:
                        await self._cancel_background_wait(
                            control,
                            reason="mcp_await_request_cancelled",
                        )
            raise
        finally:
            control.release_await(await_owner)

    async def shutdown(self) -> None:
        """Cancel active waits, then close the existing Runtime session once."""
        async with self._shutdown_lock:
            with self._state_lock:
                if self._closed:
                    return
                self._closing = True
                control = self._current_waiter
                if control is not None:
                    control.request_cancel("server_shutdown")

            self._cancel_all_http_triggers(reason="server_shutdown")

            worker_done = True
            if control is not None and not control.worker_done:
                with anyio.CancelScope(shield=True):
                    worker_done = await self._wait_for_worker_exit(control)

            normal_close_completed = False
            lock_acquired = False
            if worker_done:
                with anyio.move_on_after(
                    self._cancellation_grace_seconds
                ):
                    await self._call_lock.acquire()
                    lock_acquired = True
                if lock_acquired:
                    close_timed_out = False
                    try:
                        with anyio.move_on_after(
                            self._cancellation_grace_seconds
                        ) as close_scope:
                            close_result = await anyio.to_thread.run_sync(
                                self.dispatcher.close_session,
                                self.session_key,
                                abandon_on_cancel=True,
                            )
                        normal_close_completed = (
                            not close_scope.cancel_called
                            and bool(close_result)
                        )
                        close_timed_out = close_scope.cancel_called
                    except Exception:
                        logger.exception(
                            "mcp.runtime.shutdown_failed context=%s",
                            self.session_key,
                        )
                    finally:
                        self._call_lock.release()

                    if close_timed_out:
                        try:
                            await anyio.to_thread.run_sync(
                                self.dispatcher.interrupt_wait,
                                self.session_key,
                                abandon_on_cancel=False,
                            )
                            normal_close_completed = (
                                await anyio.to_thread.run_sync(
                                    self.dispatcher.wait_for_close_session,
                                    self.session_key,
                                    self._cancellation_grace_seconds,
                                    abandon_on_cancel=False,
                                )
                            )
                        except Exception:
                            logger.exception(
                                "mcp.runtime.shutdown.close_settle_failed "
                                "context=%s",
                                self.session_key,
                            )

            if not normal_close_completed:
                self._poison("shutdown_forced", control)
                logger.warning(
                    "mcp.runtime.shutdown.force context=%s "
                    "worker_done=%s lock_acquired=%s",
                    self.session_key,
                    worker_done,
                    lock_acquired,
                )
                try:
                    force_completed = False
                    with anyio.move_on_after(
                        self._cancellation_grace_seconds
                    ) as force_scope:
                        force_completed = bool(
                            await anyio.to_thread.run_sync(
                                self.dispatcher.force_close_session,
                                self.session_key,
                                abandon_on_cancel=True,
                            )
                        )
                    if (
                        not force_scope.cancel_called
                        and not force_completed
                    ):
                        logger.warning(
                            "mcp.runtime.shutdown.force_unsettled_retry "
                            "context=%s",
                            self.session_key,
                        )
                        with anyio.move_on_after(
                            self._cancellation_grace_seconds
                        ) as retry_scope:
                            force_completed = bool(
                                await anyio.to_thread.run_sync(
                                    self.dispatcher.force_close_session,
                                    self.session_key,
                                    abandon_on_cancel=True,
                                )
                            )
                        if retry_scope.cancel_called:
                            logger.critical(
                                "mcp.runtime.shutdown.force_retry_timeout "
                                "context=%s",
                                self.session_key,
                            )
                    if force_scope.cancel_called:
                        logger.critical(
                            "mcp.runtime.shutdown.force_timeout context=%s",
                            self.session_key,
                        )
                    elif not force_completed:
                        logger.critical(
                            "mcp.runtime.shutdown.force_unsettled context=%s",
                            self.session_key,
                        )
                except Exception:
                    logger.exception(
                        "mcp.runtime.shutdown.force_failed context=%s",
                        self.session_key,
                    )

            with self._state_lock:
                self._closed = True
                if control is None or control.worker_done:
                    self._current_waiter = None
                self._completed_waits.clear()
                self._http_triggers.clear()


def create_mcp_server(
    dispatcher: DispatchesRuntimeTools | None = None,
    *,
    preparation=None,
) -> Server:
    """Create the official low-level MCP Server with Runtime handlers."""
    boundary = RuntimeMCPBoundary(dispatcher, preparation=preparation)

    @asynccontextmanager
    async def lifespan(_server: Server):
        if preparation is not None:
            preparation.start()
        try:
            yield boundary
        finally:
            if preparation is not None:
                preparation.close()
            with anyio.CancelScope(shield=True):
                await boundary.shutdown()

    server = Server(
        SERVER_NAME,
        version=__version__,
        instructions=SERVER_INSTRUCTIONS,
        lifespan=lifespan,
    )

    @server.list_tools()
    async def list_tools() -> list[types.Tool]:
        return await boundary.list_tools()

    @server.call_tool(validate_input=False)
    async def call_tool(
        name: str,
        arguments: dict[str, Any],
    ) -> types.CallToolResult:
        try:
            context = server.request_context
        except LookupError:
            context = None
        return await boundary.call_tool(
            name,
            arguments,
            request_id=str(context.request_id) if context is not None else None,
            context=context,
        )

    return server


__all__ = [
    "SERVER_INSTRUCTIONS",
    "SERVER_NAME",
    "RuntimeMCPBoundary",
    "create_mcp_server",
]
