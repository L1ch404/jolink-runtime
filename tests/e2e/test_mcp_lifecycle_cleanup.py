"""Real stdio MCP lifecycle tests: SIGTERM, SIGKILL, parallel JDWP, and attach safety."""

from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.request import urlopen

import psutil
import pytest

from java_support import REPOSITORY_ROOT, require_real_mcp_java_e2e, reserve_local_port
from test_build_configuration_mcp import project_fixture


def _alive(pid: int) -> bool:
    try:
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except (psutil.NoSuchProcess, psutil.ZombieProcess):
        return False


def _port_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.15):
            return True
    except OSError:
        return False


def _rpc(proc: subprocess.Popen[bytes], msg_id: int | None, method: str, params: dict | None = None):
    payload: dict = {"jsonrpc": "2.0", "method": method}
    if msg_id is not None:
        payload["id"] = msg_id
    if params is not None:
        payload["params"] = params
    assert proc.stdin is not None and proc.stdout is not None
    proc.stdin.write((json.dumps(payload) + "\n").encode("utf-8"))
    proc.stdin.flush()
    if msg_id is None:
        return None
    while True:
        line = proc.stdout.readline()
        if not line:
            raise EOFError("MCP stdout closed unexpectedly")
        reply = json.loads(line.decode("utf-8"))
        if reply.get("id") == msg_id:
            return reply


def _call_tool(proc: subprocess.Popen[bytes], seq: list[int], name: str, arguments: dict) -> dict:
    seq[0] += 1
    reply = _rpc(proc, seq[0], "tools/call", {"name": name, "arguments": arguments})
    return reply["result"]["structuredContent"]


def _finish(proc: subprocess.Popen[bytes], seq: list[int], result: dict) -> dict:
    deadline = time.monotonic() + 180.0
    while (action := result.get("next_action")) and time.monotonic() < deadline:
        assert action["tool"] == "java_status", result
        time.sleep(0.2)
        result = _call_tool(proc, seq, "java_status", action["arguments"])
    return result


@pytest.mark.mcp_java_e2e
@pytest.mark.skipif(os.name == "nt", reason="POSIX SIGTERM/SIGKILL lifecycle test")
@pytest.mark.parametrize("kill_mode", ["sigterm", "sigkill"])
def test_managed_project_jvm_and_workers_exit_on_mcp_signal_or_sigkill(tmp_path: Path, kill_mode: str):
    require_real_mcp_java_e2e()
    java = os.environ.get("JOLINK_TEST_JAVA8_HOME")
    if not java:
        pytest.skip("Set JOLINK_TEST_JAVA8_HOME")
    root, _, _, source, port = project_fixture(tmp_path, "maven", False)
    temp = tmp_path / "temp"
    temp.mkdir()
    env = {
        **os.environ,
        "TMPDIR": str(temp),
        "JAVA_HOME": java,
        "PATH": str(Path(java) / "bin") + os.pathsep + os.environ["PATH"],
        "MAVEN_ARGS": "--offline",
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
        "LOCALAPPDATA": str(tmp_path / "cache"),
    }
    proc = subprocess.Popen(
        [sys.executable, "-m", "jolink_runtime.transport.stdio"],
        cwd=str(REPOSITORY_ROOT),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    seq = [1]
    jvm_pid = 0
    worker_pids: list[int] = []
    try:
        _rpc(proc, 1, "initialize", {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "lifecycle-e2e", "version": "1"},
        })
        _rpc(proc, None, "notifications/initialized")
        started = _finish(
            proc,
            seq,
            _call_tool(proc, seq, "java_start_app", {
                "project_path": str(root),
                "launch_name": "Preparation",
                "ready_port": port,
            }),
        )
        assert started.get("startup_state") == "ready", started
        view, = temp.glob("jolink-main-*")
        assert list(view.rglob("App.class"))
        jvm_pid = int(started["pid"])
        with urlopen(f"http://127.0.0.1:{port}/", timeout=4) as reply:
            assert reply.read() == b"A"

        source.write_text(source.read_text().replace("(char)s.read()", "(char)(s.read()+1)"))
        applied = _finish(proc, seq, _call_tool(proc, seq, "java_apply_changes", {"project_path": str(root)}))
        assert applied.get("applied") is True and applied.get("pid") == jvm_pid, applied
        with urlopen(f"http://127.0.0.1:{port}/", timeout=4) as reply:
            assert reply.read() == b"B"

        tested = _finish(proc, seq, _call_tool(proc, seq, "java_run_tests", {
            "project_path": str(root),
            "tests": ["example.ReadyTest"],
        }))
        assert tested.get("ok") is True and tested.get("passed") is False, tested

        # Record all child JVMs (application + JDT Workers) before killing MCP without stop_app.
        worker_pids = [
            child.pid
            for child in psutil.Process(proc.pid).children(recursive=False)
            if child.pid != jvm_pid and "java" in (child.name() or "").lower()
        ]

        if kill_mode == "sigterm":
            proc.terminate()
        else:
            proc.kill()
        proc.wait(timeout=10)

        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if not _alive(jvm_pid) and not _port_open(port) and all(not _alive(p) for p in worker_pids):
                break
            time.sleep(0.1)

        assert not _alive(jvm_pid), f"Managed JVM {jvm_pid} survived {kill_mode}"
        assert not _port_open(port), f"Ready port {port} still open after {kill_mode}"
        for wp in worker_pids:
            assert not _alive(wp), f"JDT Worker {wp} survived {kill_mode}"
        if kill_mode == "sigkill":
            assert view.exists()
            # No finally blocks ran. A fresh stdio MCP should reclaim this
            # publication even if the new session never launches an app.
            with subprocess.Popen(
                proc.args, cwd=REPOSITORY_ROOT, env=env,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            ) as fresh:
                _rpc(fresh, 1, "initialize", {
                    "protocolVersion": "2024-11-05", "capabilities": {},
                    "clientInfo": {"name": "recovery", "version": "1"},
                })
                _rpc(fresh, None, "notifications/initialized")
                deadline = time.monotonic() + 10
                while view.exists() and time.monotonic() < deadline:
                    time.sleep(0.1)
                fresh.communicate(timeout=10)
        assert not view.exists()
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        if jvm_pid and _alive(jvm_pid):
            try:
                os.killpg(jvm_pid, signal.SIGKILL)
            except OSError:
                pass
        for wp in worker_pids:
            if _alive(wp):
                try:
                    os.killpg(wp, signal.SIGKILL)
                except OSError:
                    pass


@pytest.mark.mcp_java_e2e
@pytest.mark.skipif(os.name == "nt", reason="POSIX parallel and attach survival test")
def test_parallel_sessions_isolate_jdwp_and_external_attach_survives_mcp_kill(tmp_path: Path):
    require_real_mcp_java_e2e()
    jdk = os.environ.get("JOLINK_TEST_JAVA17_HOME")
    if not jdk:
        pytest.skip("Set JOLINK_TEST_JAVA17_HOME")

    src = tmp_path / "HoldApp.java"
    src.write_text(
        "import com.sun.net.httpserver.HttpServer;\n"
        "import java.net.InetSocketAddress;\n"
        "public class HoldApp {\n"
        "  public static void main(String[] args) throws Exception {\n"
        "    int port = Integer.parseInt(args[0]);\n"
        "    HttpServer s = HttpServer.create(new InetSocketAddress(\"127.0.0.1\", port), 0);\n"
        "    s.createContext(\"/\", e -> {\n"
        "      byte[] out = args[1].getBytes();\n"
        "      e.sendResponseHeaders(200, out.length);\n"
        "      e.getResponseBody().write(out);\n"
        "      e.close();\n"
        "    });\n"
        "    s.start();\n"
        "  }\n"
        "}\n",
        encoding="utf-8",
    )
    subprocess.run([str(Path(jdk) / "bin" / "javac"), str(src)], check=True)

    p1, p2, ext_port, ext_jdwp = (reserve_local_port() for _ in range(4))
    env1 = {**os.environ, "JAVA_HOME": jdk, "XDG_CACHE_HOME": str(tmp_path / "c1")}
    env2 = {**os.environ, "JAVA_HOME": jdk, "XDG_CACHE_HOME": str(tmp_path / "c2")}

    m1 = subprocess.Popen(
        [sys.executable, "-m", "jolink_runtime.transport.stdio"],
        cwd=str(REPOSITORY_ROOT), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env1,
    )
    m2 = subprocess.Popen(
        [sys.executable, "-m", "jolink_runtime.transport.stdio"],
        cwd=str(REPOSITORY_ROOT), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env2,
    )
    ext = subprocess.Popen(
        [
            str(Path(jdk) / "bin" / "java"),
            f"-agentlib:jdwp=transport=dt_socket,server=y,suspend=n,address=127.0.0.1:{ext_jdwp}",
            "-cp", str(tmp_path), "HoldApp", str(ext_port), "EXT",
        ],
        start_new_session=True,
    )
    j1 = j2 = 0
    try:
        for _ in range(80):
            if _port_open(ext_port):
                break
            time.sleep(0.05)
        assert _port_open(ext_port)

        s1, s2 = [1], [1]
        for proc in (m1, m2):
            _rpc(proc, 1, "initialize", {
                "protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "par", "version": "1"},
            })
            _rpc(proc, None, "notifications/initialized")

        r1 = _call_tool(m1, s1, "java_start_app", {
            "main_class": "HoldApp", "classpath": str(tmp_path), "ready_port": p1, "detail": True,
            "launch_options": {"app_jdk_home": jdk, "app_args": [str(p1), "S1"]},
        })
        r2 = _call_tool(m2, s2, "java_start_app", {
            "main_class": "HoldApp", "classpath": str(tmp_path), "ready_port": p2, "detail": True,
            "launch_options": {"app_jdk_home": jdk, "app_args": [str(p2), "S2"]},
        })
        assert r1["ok"] and r2["ok"], (r1, r2)
        assert r1["jdwp_port"] != r2["jdwp_port"]
        j1, j2 = int(r1["pid"]), int(r2["pid"])

        # Hard-killing session 1 cleans up j1 but never touches j2.
        m1.kill()
        m1.wait(timeout=5)
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and _alive(j1):
            time.sleep(0.1)
        assert not _alive(j1) and not _port_open(p1)
        with urlopen(f"http://127.0.0.1:{p2}/", timeout=4) as reply:
            assert reply.read() == b"S2"

        # Stop j2, attach to external JVM, then SIGKILL MCP — external JVM must survive.
        assert _call_tool(m2, s2, "java_stop_app", {})["ok"]
        assert _call_tool(m2, s2, "java_debugger", {
            "action": "attach", "pid": ext.pid, "jdwp_port": ext_jdwp,
        })["ok"]
        m2.kill()
        m2.wait(timeout=5)
        time.sleep(0.8)
        assert _alive(ext.pid)
        with urlopen(f"http://127.0.0.1:{ext_port}/", timeout=4) as reply:
            assert reply.read() == b"EXT"
    finally:
        for proc in (m1, m2):
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        for pid in (j1, j2):
            if pid and _alive(pid):
                try:
                    os.killpg(pid, signal.SIGKILL)
                except OSError:
                    pass
        if ext.poll() is None:
            ext.kill()
            ext.wait()
