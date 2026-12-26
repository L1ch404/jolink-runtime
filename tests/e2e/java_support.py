from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, TextIO

import anyio
import mcp.types as types
import psutil
import pytest
from jolink_runtime import __version__
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
RUN_REAL_MCP_JAVA_E2E = os.environ.get("JOLINK_RUN_MCP_JAVA_E2E") == "1"


def require_real_mcp_java_e2e() -> None:
    if not RUN_REAL_MCP_JAVA_E2E:
        pytest.skip(
            "set JOLINK_RUN_MCP_JAVA_E2E=1 to run the real MCP/JVM E2E suite"
        )
    missing = [
        command
        for command in ("java", "javac")
        if shutil.which(command) is None
    ]
    if missing:
        pytest.skip(f"JDK commands are required: {', '.join(missing)}")


def compile_java(
    directory: Path,
    class_name: str,
    source: str,
) -> Path:
    source_path = directory / f"{class_name}.java"
    source_path.write_text(source, encoding="utf-8")
    subprocess.run(
        ["javac", "-encoding", "UTF-8", "-g", str(source_path)],
        cwd=directory,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return source_path


def source_line(source: str, fragment: str) -> int:
    return next(
        line_number
        for line_number, line in enumerate(source.splitlines(), start=1)
        if fragment in line
    )


def reserve_local_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@asynccontextmanager
async def open_mcp_session(
    stderr: TextIO,
    *,
    environment: dict[str, str] | None = None,
) -> AsyncIterator[ClientSession]:
    parameters = StdioServerParameters(
        command=sys.executable,
        args=["-m", "jolink_runtime.transport.stdio"],
        cwd=REPOSITORY_ROOT,
        env=environment,
    )
    async with stdio_client(parameters, errlog=stderr) as (
        read_stream,
        write_stream,
    ):
        async with ClientSession(read_stream, write_stream) as session:
            initialized = await session.initialize()
            assert initialized.serverInfo.name == "jolink-runtime"
            assert initialized.serverInfo.version == __version__
            yield session


def temporary_stderr() -> TextIO:
    return tempfile.TemporaryFile(mode="w+", encoding="utf-8")


async def fixture_call(session, workflow: str, options: dict):
    """Build V2 requests for compiler fixtures with explicit build environments.

    Keep fixture-level inputs (including build JDKs and launch flags) together;
    the server only sees actual public tools. Never adapt the server's answers.
    """
    args = dict(options)
    action = args.pop("action", None)
    name = workflow
    config = {}
    if workflow == "tests":
        name = {"cancel":"java_cancel_tests", "result":"java_status"}.get(action, "java_run_tests")
        if name == "java_run_tests":
            if "test_task" in args:
                args["gradle_test_task"] = args.pop("test_task")
            if "java_home" in args:
                config["test_jdk_home"] = args.pop("java_home")
            args.pop("source_files", None)
    elif workflow == "app":
        if action == "restart":
            name = "java_apply_changes" if args.pop("hotswap", True) and not args.keys() & {"java_home","ready_port","app_args","vm_args","jdwp_port"} else "java_restart_app"
            args.pop("source_files", None)
        elif action in ("attach","detach"):
            name = "java_debugger"
            args["action"] = action
        else:
            name = {"launch":"java_start_app","stop":"java_stop_app"}[action]
        if name in ("java_start_app","java_restart_app"):
            launch = {k:args.pop(k) for k in ("jdwp_port","app_args","vm_args") if k in args}
            if "java_home" in args:
                launch["app_jdk_home"] = args.pop("java_home")
            if launch:
                args["launch_options"] = launch
    elif workflow == "java_status":
        name = {"processes":"java_list_processes","logs":"java_logs"}.get(action,"java_status")
    elif action:
        args["action"] = action
    if name in ("java_run_tests","java_start_app") and "project_path" in args:
        for key in ("build_system","build_java_home","maven_home","maven_settings"):
            if key in args:
                config["build_jdk_home" if key == "build_java_home" else key] = args.pop(key)
        if config:
            saved = await session.call_tool("java_project_config", {
                "project_path":args["project_path"], "scope":"session", **config})
            if saved.isError:
                return saved
    if "timeout" in args:
        args["timeout_seconds" if name=="java_debugger" else "wait_seconds"] = args.pop("timeout")
    args["detail"] = args.pop("details",True)
    return await session.call_tool(name,args)


async def read_test_evidence(session, test_run_id):
    """Read retained results and console output separately for evidence assertions."""
    fields = {"test_run_id": test_run_id, "detail": True}
    result = dict((await session.call_tool("java_status", dict(fields, wait_seconds=0))).structuredContent)
    assert "output" not in result
    output = (await session.call_tool("java_logs", {"source":"test", **fields})).structuredContent
    assert output.get("test_run_id") == test_run_id, output
    if output.get("log_files"):
        for key in ("output", "truncated", "output_unavailable", "log_files"):
            if key in output:
                result[key] = output[key]
    return result


async def call_workflow(session, tool: str, arguments: dict, output: Path | None = None) -> dict:
    """Follow only the pending operation's own ID, never the latest unrelated result."""
    if tool == "tests" and arguments.get("action") == "result":
        return await read_test_evidence(session, arguments["test_run_id"])
    result = dict((await fixture_call(session, tool, arguments)).structuredContent)
    with anyio.fail_after(180):
        while result.get("status") in {"starting", "updating", "running", "cancel_requested"}:
            query = result["next_action"]
            assert query["tool"] == "java_status"
            await anyio.sleep(.25)
            result = dict((await session.call_tool("java_status", {**query["arguments"],"detail":True})).structuredContent)
    if output is not None:
        with output.open("a", encoding="utf-8") as log:
            log.write(json.dumps({"tool": tool, "result": result}, ensure_ascii=False) + "\n")
    return result


async def call_payload(
    session: ClientSession,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    external = dict(arguments)
    action = external.pop("action")
    external["detail"] = external.pop("details", True)
    if action in ("run","update","restart","stop"):
        tool_name = {"run":"java_start_app", "update":"java_apply_changes",
                     "restart":"java_restart_app", "stop":"java_stop_app"}[action]
        if "timeout" in external:
            external["wait_seconds"] = external.pop("timeout")
        if action == "update":
            external.setdefault("wait_seconds", 0)
        options = {k:external.pop(k) for k in ("jdwp_port","app_args","vm_args") if k in external}
        if options:
            external["launch_options"] = options
    elif action in ("status", "logs"):
        tool_name = "java_" + action
    else:
        tool_name = "java_debugger"
        external["action"] = action
    result = await session.call_tool(tool_name, external)
    assert result.structuredContent is not None
    assert len(result.content) == 1
    assert isinstance(result.content[0], types.TextContent)
    payload = dict(result.structuredContent)
    assert json.loads(result.content[0].text) == payload
    return payload


def assert_ok(payload: dict[str, Any]) -> dict[str, Any]:
    assert payload.get("ok") is True, payload
    return payload


async def wait_until_async(
    predicate: Callable[[], bool],
    *,
    timeout: float = 10.0,
    interval: float = 0.05,
) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError("condition did not become true before timeout")
        await anyio.sleep(interval)


def wait_until(
    predicate: Callable[[], bool],
    *,
    timeout: float = 10.0,
    interval: float = 0.05,
) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError("condition did not become true before timeout")
        time.sleep(interval)


def pid_is_alive(pid: int) -> bool:
    if not psutil.pid_exists(pid):
        return False
    try:
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.Error:
        return False


def terminate_process(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def kill_pid(pid: int) -> None:
    try:
        process = psutil.Process(pid)
        process.kill()
        process.wait(timeout=5)
    except psutil.Error:
        pass


def launch_external_java(
    directory: Path,
    class_name: str,
    app_args: list[str],
    jdwp_port: int,
) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        [
            "java",
            (
                "-agentlib:jdwp=transport=dt_socket,server=y,suspend=n,"
                f"address=127.0.0.1:{jdwp_port}"
            ),
            "-cp",
            str(directory),
            class_name,
            *app_args,
        ],
        cwd=directory,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=os.name != "nt",
    )
