"""Real stdio MCP and pinned JARs: handshake, progress, continuation and restart."""

from java_support import fixture_call
import http.client
import json
import os
import shutil
import sys
import threading
import time
from collections import Counter
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from xml.etree import ElementTree as ET

import anyio
import pytest
from java_support import (
    REPOSITORY_ROOT,
    call_workflow,
    require_real_mcp_java_e2e,
    reserve_local_port,
    temporary_stderr,
)
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from jolink_runtime.launch.jdt_compile_session import JdtCandidate
from jolink_runtime.launch import lombok_agent


@contextmanager
def paused_mirror(candidate, blocked_index, runtime_archive=None, *, interrupt=False, fault=None):
    release = threading.Event()
    requests = Counter()
    artifacts = [a["filename"] for a in candidate.lock["artifacts"]]
    if runtime_archive is not None:
        artifacts.append(runtime_archive.name)
    lombok_agent.ensure_agent()
    lombok = lombok_agent.ARTIFACT.rsplit("/", 1)[-1]
    artifacts.append(lombok)
    blocked = artifacts[blocked_index]

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            name = self.path.rsplit("/", 1)[-1]
            if fault == "jre" and name.startswith("OpenJDK"):
                self.send_error(403)
                return
            if fault == "jdt" and name == blocked and not release.is_set():
                self.send_response(200)
                self.send_header("Content-Length", "3")
                self.end_headers()
                self.wfile.write(b"bad")
                return
            if name not in artifacts:
                self.send_error(404)
                return
            requests[name] += 1
            if name == lombok:
                path = lombok_agent.agent_path()
            elif runtime_archive is not None and name == runtime_archive.name:
                path = runtime_archive
            else:
                path = candidate.root / "plugins" / name
            size = path.stat().st_size
            offset = 0
            if self.headers.get("Range") == "bytes=65536-":
                offset = 65536
                requests["range:" + name] += 1
            self.send_response(206 if offset else 200)
            if offset:
                self.send_header("Content-Range", f"bytes {offset}-{size - 1}/{size}")
            self.send_header("Content-Length", str(size - offset))
            self.end_headers()
            try:
                with path.open("rb") as stream:
                    stream.seek(offset)
                    if name == blocked and not offset:
                        self.wfile.write(stream.read(65536))
                        self.wfile.flush()
                        if not release.wait(45) or (interrupt and requests[name] == 1):
                            return
                    shutil.copyfileobj(stream, self.wfile, 65536)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", release, requests, artifacts
    finally:
        release.set()
        server.shutdown()
        server.server_close()
        thread.join(2)


@asynccontextmanager
async def mcp(tmp_path, env, label, *, setup=""):
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    exited = tmp_path / (label + ".exited")
    # Only Python's runtime asset cache is isolated. Java retains its existing
    # Maven repository; this is not a product environment override/backdoor.
    script = (
        "from pathlib import Path; import atexit; "
        f"Path.home=staticmethod(lambda:Path({str(home)!r})); "
        f"atexit.register(lambda:Path({str(exited)!r}).write_text('done')); "
        f"{setup}"
        "from jolink_runtime.transport.stdio import main; main()"
    )
    parameters = StdioServerParameters(
        command=sys.executable, args=["-c", script], cwd=REPOSITORY_ROOT, env=env
    )
    with temporary_stderr() as stderr:
        try:
            async with (
                stdio_client(parameters, errlog=stderr) as (read, write),
                ClientSession(read, write) as session,
            ):
                with anyio.fail_after(5):
                    await session.initialize()
                yield session
        finally:
            stderr.seek(0)
            (tmp_path / (label + ".log")).write_text(stderr.read())
    assert exited.is_file(), "MCP was killed instead of exiting normally"


async def status(session):
    return dict(
        (await fixture_call(session, "java_status", {"action": "status"})).structuredContent
    )


async def wait_progress(session, filename):
    with anyio.fail_after(10):
        while True:
            result = await status(session)
            progress = result.get("runtime_preparation", {})
            if (
                progress.get("current_artifact") == filename
                and progress.get("downloaded_bytes", 0) > 0
            ):
                return result
            await anyio.sleep(0.05)


def environment(tmp_path, candidate, mirror):
    home = os.environ.get("JOLINK_TEST_JAVA8_HOME")
    if not home:
        pytest.skip("set JOLINK_TEST_JAVA8_HOME")
    return {
        **os.environ,
        "JAVA_HOME": home,
        "PATH": str(Path(home) / "bin") + os.pathsep + os.environ.get("PATH", ""),
        "JOLINK_WORKER_JAVA_HOME": str(candidate.select_worker_java().home),
        "JOLINK_DOWNLOAD_MIRROR": mirror,
        "MAVEN_ARGS": "--offline",
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
        "JOLINK_LOG_LEVEL": "INFO",
    }


def make_test_project(tmp_path, http_port=None):
    project = tmp_path / "project"
    source = project / "src/test/java/example/ReadyTest.java"
    source.parent.mkdir(parents=True)
    idea = project / ".idea"
    idea.mkdir()
    settings = ET.Element("project")
    component = ET.SubElement(settings, "component", name="MavenImportPreferences")
    option = ET.SubElement(component, "option", name="generalSettings")
    general = ET.SubElement(option, "MavenGeneralSettings")
    ET.SubElement(
        general,
        "option",
        name="localRepository",
        value=str(Path.home() / ".m2/repository"),
    )
    if http_port is not None:
        manager = ET.SubElement(settings, "component", name="RunManager")
        launch = ET.SubElement(
            manager,
            "configuration",
            name="Preparation",
            type="Application",
            factoryName="Application",
        )
        ET.SubElement(launch, "option", name="MAIN_CLASS_NAME", value="example.App")
        main = project / "src/main/java/example/App.java"
        main.parent.mkdir(parents=True)
        main.write_text(
            """package example; public class App {
public static void main(String[] args) throws Exception {
 com.sun.net.httpserver.HttpServer s=com.sun.net.httpserver.HttpServer.create(new java.net.InetSocketAddress("127.0.0.1", PORT),0);
 s.createContext("/", e -> {byte[] b="42".getBytes("UTF-8");e.sendResponseHeaders(200,b.length);e.getResponseBody().write(b);e.close();});s.start();
}}""".replace("PORT", str(http_port))
        )
    (idea / "workspace.xml").write_text(ET.tostring(settings, encoding="unicode"))
    source.write_text(
        "package example; public class ReadyTest { @org.junit.Test public void ready(){org.junit.Assert.assertEquals(42, 40+2);} }"
    )
    (project / "pom.xml").write_text("""<project><modelVersion>4.0.0</modelVersion>
<groupId>example</groupId><artifactId>preparation</artifactId><version>1</version>
<properties><maven.compiler.source>8</maven.compiler.source><maven.compiler.target>8</maven.compiler.target><project.build.sourceEncoding>UTF-8</project.build.sourceEncoding></properties>
<dependencies><dependency><groupId>junit</groupId><artifactId>junit</artifactId><version>4.13.2</version><scope>test</scope></dependency></dependencies>
<build><plugins><plugin><artifactId>maven-compiler-plugin</artifactId><version>3.13.0</version></plugin></plugins></build></project>""")
    return project


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("asset", ["jdt", "jre"])
def test_failed_download_diagnostic_reaches_mcp_without_polling_writes(tmp_path, asset):
    require_real_mcp_java_e2e()
    candidate = JdtCandidate.load_product()
    project = make_test_project(tmp_path)
    # Only isolate source selection. Never contact a public mirror to force an outage.
    isolate = ("from jolink_runtime.launch import runtime_download as d; "
               "sources=d._download_sources; d._download_sources=lambda url,path:sources(url,path)[:1]; ")
    with paused_mirror(candidate, 0, fault=asset) as (mirror, release, _, names):
        env = environment(tmp_path, candidate, mirror)
        env["LOCALAPPDATA"] = env["XDG_CACHE_HOME"]
        if asset == "jre":
            env["JOLINK_WORKER_JAVA_HOME"] = ""
            release.set()

        async def scenario():
            async with mcp(tmp_path, env, "download", setup=isolate) as session:
                args = dict(project_path=str(project), tests=["example.ReadyTest"], timeout=30)
                result = await call_workflow(session, "tests", args, tmp_path / "calls.jsonl")
                assert not result["ok"], result
                diagnostic = result["diagnostic"]
                assert diagnostic["stage"] == "runtime_download"
                assert diagnostic["source"] == "mirror"
                if asset == "jre":
                    assert diagnostic["http_status"] == 403 and diagnostic["current_artifact"].startswith("OpenJDK")
                else:
                    assert diagnostic["failed_phase"] == "checksum" and diagnostic["current_artifact"] == names[0]
                index = Path(diagnostic["diagnostic_file"])
                before = set((tmp_path / "cache").rglob("summary.json"))
                assert index in before
                for _ in range(2):
                    observed = await status(session)
                    assert observed["test"]["diagnostic"]["diagnostic_file"] == str(index)
                    assert observed["runtime_preparation"]["diagnostic"] == diagnostic
                assert set((tmp_path / "cache").rglob("summary.json")) == before
                if asset == "jdt":
                    release.set()
                    assert (await call_workflow(session, "tests", args))["passed"]
                    assert "runtime_preparation" not in await status(session) and index.exists()
        anyio.run(scenario)


@pytest.mark.mcp_java_e2e
def test_dispatch_failure_is_local_to_one_stdio_call(tmp_path):
    require_real_mcp_java_e2e()
    # Inject only the discovery failure inside the child. Transport, validation,
    # dispatch, diagnostics and the following healthy call are all real.
    inject = ("from jolink_runtime.core import dispatcher as d; "
              "d.discover_java_processes=lambda **kw:(_ for _ in ()).throw(RuntimeError('token=private-fault')); ")
    candidate = JdtCandidate.load_product()
    with paused_mirror(candidate, 0) as (mirror, release, _, _):
        release.set()
        env = environment(tmp_path, candidate, mirror)
        env["LOCALAPPDATA"] = env["XDG_CACHE_HOME"]

        async def scenario():
            async with mcp(tmp_path, env, "dispatch", setup=inject) as session:
                failed = await fixture_call(session, "java_status", {"action": "processes", "filter": "private-input"})
                result = failed.structuredContent
                assert failed.isError and result["error_code"] == "MCP_DISPATCH_FAILED", result
                diagnostic = result["diagnostic"]
                raw = Path(diagnostic["diagnostic_file"]).read_text(encoding="utf-8")
                assert "private-" not in (raw + str(result))
                assert any("dispatcher:dispatch" in site for site in json.loads(raw)["frames"])
                assert (await status(session))["ok"]

        anyio.run(scenario)
        assert "private-fault" not in (tmp_path / "dispatch.log").read_text()
        assert "private-fault" not in (tmp_path / "cache/jolink-runtime/logs/mcp.log").read_text()


@pytest.mark.mcp_java_e2e
def test_optional_lombok_prefetch_does_not_delay_plain_java(tmp_path):
    require_real_mcp_java_e2e()
    candidate = JdtCandidate.load_product()
    port = reserve_local_port()
    project = make_test_project(tmp_path, port)
    cached = tmp_path / "home" / lombok_agent.agent_path().relative_to(Path.home())

    with paused_mirror(candidate, -1) as (mirror, release, requests, names):
        env = environment(tmp_path, candidate, mirror)

        async def scenario():
            async with mcp(tmp_path, env, "lombok") as session:
                # No tool request yet. Keep the transfer open until both paths finish.
                with anyio.fail_after(30):
                    while not requests[names[-1]]:
                        await anyio.sleep(.05)
                assert not cached.exists()
                assert "runtime_preparation" not in await status(session)
                result = await call_workflow(session, "tests", {
                    "project_path": str(project), "tests": ["example.ReadyTest"],
                })
                assert result.get("passed"), result
                try:
                    launched = await call_workflow(session, "app", {
                        "action": "launch", "project_path": str(project), "launch_name": "Preparation",
                        "jdwp_port": reserve_local_port(), "ready_port": port,
                    })
                    assert launched.get("startup_state") == "ready", launched
                    main = project / "src/main/java/example/App.java"
                    main.write_text(main.read_text().replace('"42"', '"43"'))
                    updated = await call_workflow(session, "app", {
                        "action": "restart", "hotswap": False, "timeout": 30,
                    })
                    assert updated.get("applied"), updated
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                    try:
                        conn.request("GET", "/")
                        assert conn.getresponse().read() == b"43"
                    finally:
                        conn.close()
                finally:
                    await fixture_call(session, "app", {"action": "stop"})
                assert not cached.exists()
                release.set()
                with anyio.fail_after(10):
                    while not cached.is_file():
                        await anyio.sleep(.05)
                assert cached.read_bytes() == lombok_agent.agent_path().read_bytes()
                assert requests[names[-1]] == 1

        anyio.run(scenario)


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("action", ["test", "launch"])
@pytest.mark.parametrize("private_runtime", [False, True])
@pytest.mark.parametrize("concurrent", [False, True])
def test_mcp_prepares_before_request_and_continues_test(tmp_path, action, private_runtime, concurrent):
    require_real_mcp_java_e2e()
    candidate = JdtCandidate.load_product()
    archive = None
    if private_runtime:
        supplied = os.environ.get("JOLINK_TEST_WORKER_RUNTIME_ARCHIVE")
        if not supplied:
            pytest.skip(
                "set JOLINK_TEST_WORKER_RUNTIME_ARCHIVE to this host's pinned runtime archive"
            )
        archive = Path(supplied)
    port = reserve_local_port() if action == "launch" else None
    project = make_test_project(tmp_path, port)
    arguments = {"action": action, "project_path": str(project), "timeout": 0}
    if action == "test":
        arguments.pop("action")
        arguments["tests"] = ["example.ReadyTest"]
    else:
        arguments.update(
            launch_name="Preparation",
            jdwp_port=reserve_local_port(),
            ready_port=port,
        )

    blocked_index = len(candidate.lock["artifacts"]) if private_runtime else 0
    with paused_mirror(candidate, blocked_index, archive, interrupt=not concurrent) as (
        mirror,
        release,
        requests,
        names,
    ):
        env = environment(tmp_path, candidate, mirror)
        if private_runtime:
            env.pop("JOLINK_WORKER_JAVA_HOME", None)
            # A previous complete JDK must not satisfy the new JRE cache key.
            old = tmp_path / "home/.cache/jolink-runtime/runtimes/temurin-21.0.12.1+1/previous-jdk/bin/java"
            old.parent.mkdir(parents=True)
            old.write_bytes(b"keep previous runtime")

        async def scenario():
            async with AsyncExitStack() as clients:
                session = await clients.enter_async_context(mcp(tmp_path, env, "installer"))
                observed = await wait_progress(session, names[blocked_index])
                progress = observed["runtime_preparation"]
                assert progress["state"] == "preparing"
                assert progress["phase"] == (
                    "download_java_runtime" if private_runtime else "download_jdt"
                )
                assert progress["total_files"] == (1 if private_runtime else len(candidate.lock["artifacts"]))
                assert progress["downloaded_bytes"] < progress["total_bytes"]
                if concurrent:
                    # Another real MCP, same empty cache. Hold the first transfer
                    # until the new client has submitted work while waiting.
                    session = await clients.enter_async_context(mcp(tmp_path, env, "request"))
                    phase = "waiting_for_java_runtime" if private_runtime else "waiting_for_jdt"
                    with anyio.fail_after(10):
                        while (await status(session)).get("runtime_preparation", {}).get("phase") != phase:
                            await anyio.sleep(0.05)
                    assert requests[names[blocked_index]] == 1
                with anyio.fail_after(8):
                    started = dict(
                        (
                            await fixture_call(session,
                                "tests" if action == "test" else "app",
                                arguments,
                            )
                        ).structuredContent
                    )
                assert started["runtime_preparation"]["state"] == "preparing", started
                if concurrent:
                    assert started["runtime_preparation"]["phase"] == phase
                assert started.get("test_run_id") or started.get("attempt_id")
                messages = []

                async def receive(step, total, message):
                    messages.append(message)

                key = "test_run_id" if action == "test" else "attempt_id"
                await session.call_tool("java_status", {key: started[key], "wait_seconds": 1.6},
                                        progress_callback=receive)
                expected = ("Waiting for" if concurrent else "Downloading Java" if private_runtime
                            else "Downloading compiler components")
                assert len(messages) == 1 and messages[0].startswith(expected), messages
                release.set()
                with anyio.fail_after(120):
                    while True:
                        final = await status(session)
                        result = (
                            final.get("test", {}) if action == "test" else final["app"]
                        )
                        if action == "test":
                            if result.get("status") in {
                                "completed",
                                "failed",
                                "cancelled",
                            }:
                                break
                        elif result.get("launch_phase") in {"runtime_active", "failed"}:
                            break
                        await anyio.sleep(0.1)
                (tmp_path / "result.json").write_text(json.dumps(result, indent=2))
                if action == "test":
                    assert result.get("passed") is True, json.dumps(result)
                    assert result["test_run_id"] == started["test_run_id"]
                else:
                    assert result.get("launch_phase") == "runtime_active", json.dumps(
                        result
                    )
                    def http_value():
                        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                        try:
                            connection.request("GET", "/")
                            response = connection.getresponse()
                            assert response.status == 200
                            return response.read()
                        finally:
                            connection.close()

                    assert http_value() == b"42"
                    main = project / "src/main/java/example/App.java"
                    main.write_text(main.read_text().replace('"42"', '"43"'))
                    restarted = await call_workflow(session, "app", {
                        "action": "restart", "hotswap": False, "timeout": 30,
                    })
                    assert restarted.get("applied") and http_value() == b"43", restarted
                    await fixture_call(session, "app", {"action": "stop"})
                assert "runtime_preparation" not in final
            if concurrent:
                assert requests == Counter(names)
            else:
                assert requests["range:" + names[blocked_index]] == 1
                assert all(requests[name] == 1 + (i == blocked_index) for i, name in enumerate(names))
            before = requests.copy()
            async with mcp(tmp_path, env, "cached") as session:
                assert "runtime_preparation" not in await status(session)
            assert requests == before
            if private_runtime:
                assert old.read_bytes() == b"keep previous runtime"
                installed = list((tmp_path / "home/.cache/jolink-runtime/runtimes").glob("temurin-jre-*/*/jdk-*-jre"))
                assert len(installed) == 1
                java_home = installed[0] / "Contents/Home" if sys.platform == "darwin" else installed[0]
                assert (java_home / "bin" / ("java.exe" if os.name == "nt" else "java")).is_file()
                assert not (java_home / "bin" / ("javac.exe" if os.name == "nt" else "javac")).exists()

        anyio.run(scenario)


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("with_request", [False, True])
def test_mcp_close_during_download_preserves_completed_jars(tmp_path, with_request):
    require_real_mcp_java_e2e()
    candidate = JdtCandidate.load_product()
    project = make_test_project(tmp_path) if with_request else None
    with paused_mirror(candidate, 2) as (mirror, release, requests, names):
        env = environment(tmp_path, candidate, mirror)

        async def scenario():
            async with mcp(tmp_path, env, "interrupted") as session:
                observed = await wait_progress(session, names[2])
                assert observed["runtime_preparation"]["completed_files"] == 2
                if project is not None:
                    started = dict(
                        (
                            await fixture_call(session,
                                "tests",
                                {
                                    "action": "run",
                                    "project_path": str(project),
                                    "tests": ["example.ReadyTest"],
                                    "timeout": 0,
                                },
                            )
                        ).structuredContent
                    )
                    assert started["runtime_preparation"]["state"] == "preparing"
                before = time.monotonic()
            assert time.monotonic() - before < 5
            cache = (
                tmp_path
                / "home/.cache/jolink-runtime/jdt-worker/candidates"
                / candidate.candidate_id
                / "plugins"
            )
            assert (cache / names[0]).is_file() and (cache / names[1]).is_file()
            release.set()
            async with mcp(tmp_path, env, "resumed") as session:
                with anyio.fail_after(30):
                    while "runtime_preparation" in await status(session):
                        await anyio.sleep(0.1)
                    # A completed candidate has its bundled config installed.
                    while not list(cache.parent.glob("*/configuration/config.ini")):
                        await anyio.sleep(0.1)
            assert requests[names[0]] == requests[names[1]] == 1
            assert requests[names[2]] == 2

        anyio.run(scenario)
