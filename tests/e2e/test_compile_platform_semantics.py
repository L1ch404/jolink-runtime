"""Real MCP E2E verification of Java source/target vs --release platform semantics."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
from urllib.request import urlopen

import anyio
import pytest

from java_support import call_workflow, open_mcp_session, require_real_mcp_java_e2e, reserve_local_port
from jolink_runtime.launch.jdt_compile_session import JdtCandidate
from jolink_runtime.launch.worker_runtime import managed_worker_java_home


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _app_source(provider_expr: str) -> str:
    return f"""package example;
import com.sun.net.httpserver.HttpServer;
import java.io.DataInputStream;
import java.net.InetSocketAddress;
import java.security.Provider;
public class App {{
    public static String value() {{
        Provider p = {provider_expr};
        return p.getInfo() + ":" + major(App.class);
    }}
    static int major(Class<?> type) {{
        try (DataInputStream in = new DataInputStream(type.getResourceAsStream(type.getSimpleName() + ".class"))) {{
            in.readInt();
            in.readUnsignedShort();
            return in.readUnsignedShort();
        }} catch (Exception e) {{
            throw new RuntimeException(e);
        }}
    }}
    public static void main(String[] args) throws Exception {{
        HttpServer s = HttpServer.create(new InetSocketAddress("127.0.0.1", Integer.parseInt(args[0])), 0);
        s.createContext("/", e -> {{
            byte[] b = value().getBytes("UTF-8");
            e.sendResponseHeaders(200, b.length);
            e.getResponseBody().write(b);
            e.close();
        }});
        s.start();
    }}
}}
"""


def _test_source(expected: str) -> str:
    return f"""package example;
import org.junit.Assert;
import org.junit.Test;
public class AppTest {{
    @Test
    public void checksPlatform() {{
        Assert.assertEquals("{expected}", App.value());
    }}
}}
"""


def _write_build_config(
    project: Path,
    system: str,
    *,
    source: int,
    target: int,
    release: int | None,
) -> None:
    if system == "maven":
        if release is not None:
            props = f"<maven.compiler.release>{release}</maven.compiler.release>"
        else:
            props = f"<maven.compiler.source>{source}</maven.compiler.source><maven.compiler.target>{target}</maven.compiler.target>"
        _write(
            project / "pom.xml",
            f"""<project><modelVersion>4.0.0</modelVersion>
<groupId>example</groupId><artifactId>platform-semantics</artifactId><version>1</version>
<properties>{props}<project.build.sourceEncoding>UTF-8</project.build.sourceEncoding></properties>
<dependencies><dependency><groupId>junit</groupId><artifactId>junit</artifactId><version>4.13.2</version><scope>test</scope></dependency></dependencies>
<build><plugins>
<plugin><artifactId>maven-compiler-plugin</artifactId><version>3.11.0</version></plugin>
<plugin><artifactId>maven-surefire-plugin</artifactId><version>3.2.5</version></plugin>
</plugins></build></project>
""",
        )
        return
    gradle = os.environ.get("JOLINK_FAST_TEST_GRADLE")
    if not gradle:
        pytest.skip("set JOLINK_FAST_TEST_GRADLE")
    wrapper = project / ("gradlew.bat" if os.name == "nt" else "gradlew")
    _write(wrapper, f'@call "{gradle}" %*\r\n' if os.name == "nt" else f'#!/bin/sh\nexec "{gradle}" "$@"\n')
    wrapper.chmod(0o755)
    _write(
        project / "gradle/wrapper/gradle-wrapper.properties",
        "distributionUrl=https://services.gradle.org/distributions/gradle-"
        + os.environ.get("JOLINK_FAST_TEST_GRADLE_VERSION", "9.5.1")
        + "-bin.zip\n",
    )
    _write(project / "settings.gradle", "rootProject.name='platform-semantics'\n")
    jars = [
        Path.home() / ".m2/repository" / p
        for p in ("junit/junit/4.13.2/junit-4.13.2.jar", "org/hamcrest/hamcrest-core/1.3/hamcrest-core-1.3.jar")
    ]
    if release is not None:
        levels = f"tasks.withType(JavaCompile).configureEach {{ options.release = {release} }}"
    else:
        levels = (
            f"java {{ sourceCompatibility = JavaVersion.toVersion('{source}'); "
            f"targetCompatibility = JavaVersion.toVersion('{target}') }}"
        )
    _write(
        project / "build.gradle",
        f"""plugins {{ id 'java' }}
{levels}
tasks.withType(JavaCompile).configureEach {{ options.encoding = 'UTF-8' }}
dependencies {{ testImplementation files({','.join(json.dumps(p.as_posix()) for p in jars)}) }}
""",
    )


def _isolated_env(tmp_path: Path, build_jdk: str) -> tuple[dict[str, str], Path]:
    home = tmp_path / "home"
    candidate = JdtCandidate.load_product()
    destination = home / candidate.root.relative_to(Path.home())
    shutil.copytree(candidate.root, destination)
    settings = tmp_path / "settings.xml"
    _write(settings, f'<settings><localRepository>{Path.home() / ".m2/repository"}</localRepository></settings>')
    worker = os.environ.get("JOLINK_WORKER_JAVA_HOME") or str(managed_worker_java_home())
    env = {
        **os.environ,
        "HOME": str(home),
        "JAVA_HOME": build_jdk,
        "PATH": str(Path(build_jdk) / "bin") + os.pathsep + os.environ["PATH"],
        "JOLINK_WORKER_JAVA_HOME": worker,
        "MAVEN_ARGS": "--offline",
        "GRADLE_ARGS": "--offline",
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
    }
    if os.name == "nt":
        env["LOCALAPPDATA"] = str(tmp_path / "cache")
    return env, settings


def _run_native(native_dir: Path, system: str, env: dict[str, str], settings: Path) -> Path:
    if system == "maven":
        cmd = ["mvn.cmd" if os.name == "nt" else "mvn", "-B", "-o", "-s", str(settings), "test"]
        cls = native_dir / "target/classes/example/App.class"
    else:
        cmd = [str(native_dir / ("gradlew.bat" if os.name == "nt" else "gradlew")), "--no-daemon", "--offline", "test"]
        cls = native_dir / "build/classes/java/main/example/App.class"
    result = subprocess.run(cmd, cwd=native_dir, env=env, capture_output=True, text=True, timeout=180)
    assert result.returncode == 0, result.stdout + result.stderr
    assert cls.is_file(), f"missing compiled class: {cls}"
    return cls


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("system", ["maven", "gradle"])
def test_source_target_8_vs_release_8_under_jdk17(tmp_path, system):
    require_real_mcp_java_e2e()
    java17 = os.environ.get("JOLINK_TEST_JAVA17_HOME")
    if not java17 or (system == "maven" and not shutil.which("mvn")):
        pytest.skip(f"requires {system} and JOLINK_TEST_JAVA17_HOME")

    project = tmp_path / "project"
    jdk9_provider_v1 = 'new Provider("dilithium", "1.0", "v1") {}'
    jdk9_provider_v2 = 'new Provider("dilithium", "2.0", "v2") {}'
    jdk8_provider_v2 = 'new Provider("dilithium", 2.0, "v2") {}'
    app_file = project / "src/main/java/example/App.java"
    test_file = project / "src/test/java/example/AppTest.java"
    _write_build_config(project, system, source=8, target=8, release=None)
    _write(app_file, _app_source(jdk9_provider_v1))
    _write(test_file, _test_source("v1:52"))

    env, settings = _isolated_env(tmp_path, java17)

    # 1. Native baseline: JDK 17 with source/target=8 compiles JDK 9+ Provider(String,String,String) into major 52.
    native = tmp_path / "native"
    shutil.copytree(project, native)
    native_class = _run_native(native, system, env, settings)
    assert int.from_bytes(native_class.read_bytes()[6:8], "big") == 52

    common = dict(project_path=str(project), build_system=system, build_java_home=java17, java_home=java17, timeout=30)
    if system == "maven":
        common["maven_settings"] = str(settings)
    port = reserve_local_port()

    def http_body() -> str:
        with urlopen(f"http://127.0.0.1:{port}/", timeout=5) as resp:
            return resp.read().decode("utf-8")

    async def scenario():
        with (tmp_path / "mcp-1.log").open("w") as log:
            async with open_mcp_session(log, environment=env) as session:
                async def call(tool, args):
                    res = await call_workflow(session, tool, args, tmp_path / "calls.jsonl")
                    if tool == "java_fast_test" and not res.get("passed") and res.get("test_run_id"):
                        return await call_workflow(
                            session, tool, dict(action="result", test_run_id=res["test_run_id"]), tmp_path / "calls.jsonl"
                        )
                    return res

                try:
                    # 2. Cold Fast Test under JDT (no JDK 8 required) compiles Provider(3 Strings) -> major 52.
                    cold = await call("java_fast_test", dict(common, tests=["example.AppTest"]))
                    assert cold.get("passed"), cold
                    assert cold.get("compile_backend") not in {"maven_native", "gradle_native"}, cold
                    assert cold.get("compiled_source_count", 0) >= 2, cold

                    # Warm reuse: zero compilation, no re-bootstrap.
                    warm = await call("java_fast_test", dict(common, tests=["example.AppTest"]))
                    assert warm.get("passed") and warm.get("compiled_source_count") == 0, warm
                    assert "bootstrap_ms" not in warm, warm

                    # Adjacent counterexample: source=8 syntax is still enforced (Java 10 `var` fails).
                    orig_app = app_file.read_text(encoding="utf-8")
                    app_file.write_text(
                        orig_app.replace("Provider p =", "var p ="), encoding="utf-8"
                    )
                    bad_syntax = await call("java_fast_test", dict(common, tests=["example.AppTest"]))
                    assert bad_syntax.get("ok") is False, bad_syntax
                    app_file.write_text(orig_app, encoding="utf-8")
                    recovered = await call("java_fast_test", dict(common, tests=["example.AppTest"]))
                    assert recovered.get("passed") and recovered.get("compiled_source_count") == 1, recovered

                    # 3. Launch application, HotSwap edit, and forced restart.
                    launched = await call(
                        "java_application",
                        dict(
                            common,
                            action="launch",
                            main_class="example.App",
                            app_args=[str(port)],
                            ready_port=port,
                            jdwp_port=reserve_local_port(),
                        ),
                    )
                    assert launched.get("startup_state") == "ready", launched
                    assert http_body() == "v1:52"

                    _write(app_file, _app_source(jdk9_provider_v2))
                    _write(test_file, _test_source("v2:52"))
                    edited_test = await call("java_fast_test", dict(common, tests=["example.AppTest"]))
                    assert edited_test.get("passed") and edited_test.get("compiled_source_count", 0) >= 1, edited_test
                    assert http_body() == "v1:52"

                    reloaded = await call("java_application", dict(action="restart", timeout=30))
                    assert reloaded.get("ok") and reloaded.get("apply_method") == "hotswap", reloaded
                    assert http_body() == "v2:52"

                    before_pid = (await session.call_tool("java_status", {"action": "status"})).structuredContent["pid"]
                    restarted = await call("java_application", dict(action="restart", hotswap=False, timeout=30))
                    assert restarted.get("startup_state") == "ready" and restarted["pid"] != before_pid, restarted
                    assert http_body() == "v2:52"

                    # 4. Switch to explicit --release 8 (still JDK 17 only, ct.sym enforces Java 8 API).
                    _write_build_config(project, system, source=8, target=8, release=8)
                    rejected = await call("java_fast_test", dict(common, tests=["example.AppTest"]))
                    assert rejected.get("ok") is False, rejected

                    # Fix code to Java 8 Provider(String, double, String): both Fast Test and restart pass.
                    _write(app_file, _app_source(jdk8_provider_v2))
                    rel_ok = await call("java_fast_test", dict(common, tests=["example.AppTest"]))
                    assert rel_ok.get("passed"), rel_ok
                    assert rel_ok.get("compile_backend") not in {"maven_native", "gradle_native"}, rel_ok

                    rel_restart = await call("java_application", dict(action="restart", hotswap=False, timeout=30))
                    assert rel_restart.get("startup_state") == "ready", rel_restart
                    assert http_body() == "v2:52"
                finally:
                    await session.call_tool("java_application", {"action": "stop"})

        # 5. Reopen new MCP session under --release 8: cache reused and ct.sym still rejects JDK 9+ API.
        with (tmp_path / "mcp-2.log").open("w") as log:
            async with open_mcp_session(log, environment=env) as session:
                async def call(tool, args):
                    res = await call_workflow(session, tool, args, tmp_path / "calls.jsonl")
                    if tool == "java_fast_test" and not res.get("passed") and res.get("test_run_id"):
                        return await call_workflow(
                            session, tool, dict(action="result", test_run_id=res["test_run_id"]), tmp_path / "calls.jsonl"
                        )
                    return res

                reopened = await call("java_fast_test", dict(common, tests=["example.AppTest"]))
                assert reopened.get("passed") and reopened.get("compiled_source_count") == 0, reopened

                saved = app_file.read_text(encoding="utf-8")
                app_file.write_text(saved.replace("p.getInfo()", 'java.util.List.of("v2").get(0)'), encoding="utf-8")
                reopen_rejected = await call("java_fast_test", dict(common, tests=["example.AppTest"]))
                assert reopen_rejected.get("ok") is False, reopen_rejected
                app_file.write_text(saved, encoding="utf-8")
                assert (await call("java_fast_test", dict(common, tests=["example.AppTest"]))).get("passed")

                # 6. Cross-JDK runtime check if JDK 8 is installed: JDK 9+ API compiled at source/target=8
                # passes on JDK 17 runner and throws NoSuchMethodError on JDK 8 runner (exact JVM semantics).
                java8 = os.environ.get("JOLINK_TEST_JAVA8_HOME")
                if java8:
                    _write_build_config(project, system, source=8, target=8, release=None)
                    _write(app_file, _app_source(jdk9_provider_v1))
                    _write(test_file, _test_source("v1:52"))
                    on_17 = await call("java_fast_test", dict(common, java_home=java17, tests=["example.AppTest"]))
                    assert on_17.get("passed"), on_17
                    on_8 = await call("java_fast_test", dict(common, java_home=java8, tests=["example.AppTest"]))
                    assert on_8.get("ok") is True and on_8.get("passed") is False, on_8
                    assert "NoSuchMethodError" in json.dumps(on_8), on_8

    anyio.run(scenario)


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("system", ["maven", "gradle"])
def test_distinct_source_8_and_target_11_under_jdk17(tmp_path, system):
    require_real_mcp_java_e2e()
    java17 = os.environ.get("JOLINK_TEST_JAVA17_HOME")
    if not java17 or (system == "maven" and not shutil.which("mvn")):
        pytest.skip(f"requires {system} and JOLINK_TEST_JAVA17_HOME")

    project = tmp_path / "project"
    app_file = project / "src/main/java/example/App.java"
    test_file = project / "src/test/java/example/AppTest.java"
    _write_build_config(project, system, source=8, target=11, release=None)
    _write(app_file, _app_source('new Provider("dilithium", "1.0", "s8t11") {}'))
    _write(test_file, _test_source("s8t11:55"))

    env, settings = _isolated_env(tmp_path, java17)

    native = tmp_path / "native"
    shutil.copytree(project, native)
    native_class = _run_native(native, system, env, settings)
    assert int.from_bytes(native_class.read_bytes()[6:8], "big") == 55

    common = dict(project_path=str(project), build_system=system, build_java_home=java17, java_home=java17, timeout=30)
    if system == "maven":
        common["maven_settings"] = str(settings)
    port = reserve_local_port()

    def http_body() -> str:
        with urlopen(f"http://127.0.0.1:{port}/", timeout=5) as resp:
            return resp.read().decode("utf-8")

    async def scenario():
        with (tmp_path / "mcp.log").open("w") as log:
            async with open_mcp_session(log, environment=env) as session:
                async def call(tool, args):
                    res = await call_workflow(session, tool, args, tmp_path / "calls.jsonl")
                    if tool == "java_fast_test" and not res.get("passed") and res.get("test_run_id"):
                        return await call_workflow(
                            session, tool, dict(action="result", test_run_id=res["test_run_id"]), tmp_path / "calls.jsonl"
                        )
                    return res

                try:
                    cold = await call("java_fast_test", dict(common, tests=["example.AppTest"]))
                    assert cold.get("passed"), cold
                    assert cold.get("compile_backend") not in {"maven_native", "gradle_native"}, cold

                    # source=8 syntax still rejected even though target=11 emits major 55.
                    saved = app_file.read_text(encoding="utf-8")
                    app_file.write_text(saved.replace("Provider p =", "var p ="), encoding="utf-8")
                    bad = await call("java_fast_test", dict(common, tests=["example.AppTest"]))
                    assert bad.get("ok") is False, bad
                    app_file.write_text(saved, encoding="utf-8")
                    assert (await call("java_fast_test", dict(common, tests=["example.AppTest"]))).get("passed")

                    launched = await call(
                        "java_application",
                        dict(
                            common,
                            action="launch",
                            main_class="example.App",
                            app_args=[str(port)],
                            ready_port=port,
                            jdwp_port=reserve_local_port(),
                        ),
                    )
                    assert launched.get("startup_state") == "ready", launched
                    assert http_body() == "s8t11:55"

                    _write(app_file, _app_source('new Provider("dilithium", "2.0", "updated") {}'))
                    _write(test_file, _test_source("updated:55"))
                    assert (await call("java_fast_test", dict(common, tests=["example.AppTest"]))).get("passed")
                    assert http_body() == "s8t11:55"

                    reloaded = await call("java_application", dict(action="restart", timeout=30))
                    assert reloaded.get("ok") and reloaded.get("apply_method") == "hotswap", reloaded
                    assert http_body() == "updated:55"
                finally:
                    await session.call_tool("java_application", {"action": "stop"})

    anyio.run(scenario)
