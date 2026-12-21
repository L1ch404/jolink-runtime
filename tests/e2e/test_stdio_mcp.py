from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import TextIO

import anyio
import mcp.types as types
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from jolink_runtime import __version__
from java_support import open_mcp_session, temporary_stderr


def test_stdio_start_refreshes_only_managed_hooks(tmp_path: Path) -> None:
    # Simulate installing an earlier release through its standalone installer.
    source = Path(__file__).resolve().parents[2] / "src/jolink_runtime/discovery_hook.py"
    old = tmp_path / "old.py"
    old.write_bytes(source.read_bytes() + b"\n# previous release\n")
    env = dict(os.environ, HOME=str(tmp_path), USERPROFILE=str(tmp_path),
               CODEX_HOME=str(tmp_path / ".codex"), CLAUDE_CONFIG_DIR=str(tmp_path / ".claude"),
               XDG_CACHE_HOME=str(tmp_path), LOCALAPPDATA=str(tmp_path),
               https_proxy="http://127.0.0.1:1", no_proxy="")
    for client in ("codex", "claude"):
        subprocess.run([sys.executable, "-I", str(old), "install", client], env=env, check=True)
    hooks = tmp_path / ".jolink/hooks"
    managed = hooks / "codex/jolink-discovery.py"
    custom = hooks / "claude/jolink-discovery.py"
    edited = custom.read_bytes() + b"# user edit\n"
    custom.write_bytes(edited)
    settings = tmp_path / ".codex/hooks.json"
    config_before = settings.read_bytes()
    assert managed.read_bytes().endswith(old.read_bytes())

    async def scenario():
        with temporary_stderr() as log, anyio.fail_after(30):
            async with open_mcp_session(log, environment=env) as session:
                assert managed.read_bytes().endswith(source.read_bytes())
                assert custom.read_bytes() == edited
                assert settings.read_bytes() == config_before
                assert not (hooks / "gemini").exists()
                assert not (await session.call_tool("java_status", {"action": "status"})).isError

    anyio.run(scenario)


def test_real_stdio_subprocess_initialize_list_status_and_shutdown(
    tmp_path: Path,
) -> None:
    repository_root = Path(__file__).resolve().parents[2]

    async def scenario(stderr: TextIO) -> None:
        parameters = StdioServerParameters(
            command=sys.executable,
            args=["-m", "jolink_runtime.transport.stdio"],
            cwd=repository_root,
            env={
                **os.environ,
                "XDG_CACHE_HOME": str(tmp_path),
                "LOCALAPPDATA": str(tmp_path),
                "JOLINK_LOG_LEVEL": "INFO",
            },
        )
        with anyio.fail_after(30):
            async with stdio_client(parameters, errlog=stderr) as (
                read_stream,
                write_stream,
            ):
                async with ClientSession(read_stream, write_stream) as session:
                    initialized = await session.initialize()
                    assert initialized.serverInfo.name == "jolink-runtime"
                    assert initialized.serverInfo.version == __version__

                    listed = await session.list_tools()
                    assert [tool.name for tool in listed.tools] == [
                        "java_application",
                        "java_fast_test",
                        "java_status",
                        "java_debugger",
                    ]

                    result = await session.call_tool(
                        "java_status",
                        {"action": "status"},
                    )
                    assert result.isError is False
                    assert result.structuredContent is not None
                    assert result.structuredContent["ok"] is True
                    assert result.structuredContent["process_state"] == "absent"
                    assert result.structuredContent["debug_state"] == "detached"
                    assert "server_diagnostics" not in result.structuredContent
                    assert (tmp_path / "jolink-runtime/logs/mcp.log").is_file()

                    assert len(result.content) == 1
                    assert isinstance(result.content[0], types.TextContent)
                    assert json.loads(result.content[0].text) == (
                        result.structuredContent
                    )

            # Exiting both contexts closes stdin and waits for the subprocess.
            # A log written to stdout would corrupt the protocol before here.

    with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as stderr:
        anyio.run(scenario, stderr)
        stderr.seek(0)
        log_text = stderr.read()
        assert "java_runtime.action.start action=status" in log_text
        assert "java_runtime.action.finish action=status" in log_text
    private_log = tmp_path / "jolink-runtime/logs/mcp.log"
    assert private_log.is_file()
    assert "java_runtime.action.start action=status" in private_log.read_text(
        encoding="utf-8"
    )
