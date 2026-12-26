"""Optional, request-scoped MCP progress. Notifications never drive the work."""
from __future__ import annotations

import time
from contextlib import asynccontextmanager

import anyio

from .requests import APPLY, COMPILE, RESTART, RUN, START, STOP

_FIRST = 1.0
_DOWNLOAD_INTERVAL = 2.0

_STATUS_TOOLS = {"test_run_id": RUN, "compile_id": COMPILE, "attempt_id": START, "reload_id": APPLY}

_MESSAGES = {
    STOP: "Stopping the application",
    "java_cancel_tests": "Stopping the tests",
    "java_logs": "Reading logs",
    "java_status": "Checking the current task",
    "java_project_config": "Checking project settings",
    "java_list_processes": "Finding local Java applications",
    "java_debugger": "Waiting for the debugger",
    "wait_event": "Waiting for a breakpoint or exception",
    "evaluate": "Evaluating the expression",
    "attach": "Connecting the debugger",
    "waiting_for_java_runtime": "Waiting for Java to be installed",
    "waiting_for_jdt": "Waiting for the compiler to be installed",
    "download_java_runtime": "Downloading Java",
    "install_java_runtime": "Installing Java",
    "download_jdt": "Downloading compiler components",
    "install_jdt": "Installing compiler components",
}


def _stage(request):
    """Report the operation's current step, even on a later status request."""
    tool, stage = request.name, request.stage
    if tool == "java_status":
        tool = next((name for key, name in _STATUS_TOOLS.items() if key in request.args), tool)
    if stage == "waiting_for_workspace":
        return 0, None, "Waiting for another build or test to finish"
    if tool == RUN:
        if stage == "running":
            return 2, 2, "Running tests"
        return 1, 2, "Preparing and compiling Java code"
    if tool == COMPILE:
        if stage == "compiling":
            return 2, 2, "Compiling Java code"
        return 1, 2, "Preparing the project"
    if tool == START:
        if "jar_path" in request.args or "classpath" in request.args:
            return 1, None, "Starting the application"
        if stage in ("starting_jvm", "waiting_readiness"):
            return 3, 3, "Starting the application"
        if stage in ("compiling", "preparing_code"):
            return 2, 3, "Compiling Java code"
        return 1, 3, "Preparing the project"
    if tool in (APPLY, RESTART):
        if stage == "waiting_readiness":
            return 1, None, "Restarting the application"
        if stage == "restarting":
            return 2, 2, "Restarting the application"
        if stage == "applying_hotswap":
            return 2, 2, "Updating the running application"
        return 1, 2, "Compiling changes"
    action = request.args.get("action")
    return 1, None, _MESSAGES.get(action) or _MESSAGES.get(tool, "Working on your request")


def _download(info):
    phase = info.get("phase")
    label = _MESSAGES.get(phase, "Preparing Java tools")
    if phase == "download_jdt" and info.get("total_files"):
        label += f" ({info.get('completed_files', 0)}/{info['total_files']} files)"
    elif phase == "download_java_runtime" and info.get("downloaded_bytes") is not None:
        size = f"{info['downloaded_bytes'] / 1048576:.1f}"
        if info.get("total_bytes"):
            size += f" / {info['total_bytes'] / 1048576:.1f}"
        label += f" ({size} MiB)"
    return label


async def _notify(context, token, request, preparation):
    if request.name not in (START, RUN, COMPILE, APPLY, RESTART, "java_status"):
        preparation = None
    previous = None
    last_sent = 0.0
    value = -1
    last_stage = 0
    try:
        delay = _FIRST
        while True:
            await anyio.sleep(delay)
            delay = 0.5
            now = time.monotonic()
            info = preparation.snapshot() if preparation is not None else None
            if info and info["state"] == "preparing":
                message = _download(info)
                if message == previous or (previous is not None and now - last_sent < _DOWNLOAD_INTERVAL):
                    continue
                step, total = value + 1, None
            else:
                step, total, message = _stage(request)
                if message == previous or (total and step <= last_stage):
                    continue
                if total:
                    last_stage = step
                # MCP progress cannot restart at 1 after several download
                # notifications on this same token. Keep the stage in the text.
                if step <= value:
                    if total:
                        message += f" (step {step}/{total})"
                    step, total = value + 1, None
            with anyio.move_on_after(0.5) as sending:
                await context.session.send_progress_notification(token, step, total=total, message=message)
            if sending.cancel_called or step == total:
                return
            value, last_sent, previous = step, now, message
    except Exception:
        # A disconnected or slow progress consumer must not fail the tool.
        return


@asynccontextmanager
async def report_progress(context, request, preparation):
    token = context.meta.progressToken if context is not None and context.meta else None
    if token is None:
        yield
        return
    async with anyio.create_task_group() as group:
        group.start_soon(_notify, context, token, request, preparation)
        try:
            yield
        finally:
            group.cancel_scope.cancel()
