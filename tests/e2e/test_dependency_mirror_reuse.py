"""Real stdio MCP E2E: external JAR swaps reuse source mirrors without stale classes."""

from __future__ import annotations

import os
import subprocess
import uuid
import zipfile
from pathlib import Path
from urllib.request import urlopen

import anyio
import pytest

from java_support import call_workflow, open_mcp_session, require_real_mcp_java_e2e, reserve_local_port


def _build_jar(jdk_home: Path, work: Path, name: str, sources: dict[str, str]) -> Path:
    src_dir = work / f"jar-src-{name}"
    cls_dir = work / f"jar-cls-{name}"
    cls_dir.mkdir(parents=True, exist_ok=True)
    files = []
    for rel, content in sources.items():
        path = src_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        files.append(str(path))
    javac = jdk_home / "bin" / ("javac.exe" if os.name == "nt" else "javac")
    subprocess.run([str(javac), "-source", "8", "-target", "8", "-d", str(cls_dir), *files], check=True, capture_output=True)
    jar_path = work / f"{name}.jar"
    with zipfile.ZipFile(jar_path, "w") as zf:
        for cls in sorted(cls_dir.rglob("*.class")):
            zf.write(cls, cls.relative_to(cls_dir).as_posix())
    return jar_path


def _install_local_maven_artifact(repo: Path, artifact: str, version: str, jar_path: Path) -> None:
    target_dir = repo / "com" / "dep" / artifact / version
    target_dir.mkdir(parents=True, exist_ok=True)
    (target_dir / f"{artifact}-{version}.jar").write_bytes(jar_path.read_bytes())
    (target_dir / f"{artifact}-{version}.pom").write_text(
        "<project><modelVersion>4.0.0</modelVersion>"
        "<groupId>com.dep</groupId>"
        f"<artifactId>{artifact}</artifactId>"
        f"<version>{version}</version></project>",
        encoding="utf-8",
    )


def _http_body(port: int) -> str:
    with urlopen(f"http://127.0.0.1:{port}/", timeout=5) as reply:
        return reply.read().decode("utf-8")


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("system", ["maven", "gradle"])
def test_dependency_swap_reuses_source_mirror_across_fast_test_and_application(tmp_path: Path, system: str) -> None:
    require_real_mcp_java_e2e()
    home = os.environ.get("JOLINK_TEST_JAVA17_HOME")
    if not home:
        pytest.skip("Set JOLINK_TEST_JAVA17_HOME")
    gradle = os.environ.get("JOLINK_FAST_TEST_GRADLE")
    if system == "gradle" and not gradle:
        pytest.skip("Set JOLINK_FAST_TEST_GRADLE")

    jdk = Path(home)
    work = tmp_path.resolve()
    jar_a = _build_jar(jdk, work, "dep-a", {
        "com/dep/Marker.java": 'package com.dep; public class Marker { public static String value() { return "A"; } }',
        "com/dep/OnlyInA.java": 'package com.dep; public class OnlyInA { public static String tag() { return "onlyA"; } }',
    })
    jar_b = _build_jar(jdk, work, "dep-b", {
        "com/dep/Marker.java": 'package com.dep; public class Marker { public static String value() { return "B"; } }',
    })

    port = reserve_local_port()
    project = work / f"project-{system}"
    src = project / "src/main/java/example"
    test_src = project / "src/test/java/example"
    src.mkdir(parents=True)
    test_src.mkdir(parents=True)

    # Several untouched classes to verify rewritten_sources stays 0 (or minimal on edits).
    for i in range(6):
        (src / f"Keep{i}.java").write_text(
            f"package example; public class Keep{i} {{ public static int id() {{ return {i}; }} }}",
            encoding="utf-8",
        )
    helper = src / "Helper.java"
    helper.write_text(
        'package example; public class Helper { public static String format(String s) { return s + ":1"; } }',
        encoding="utf-8",
    )
    removable = src / "Removable.java"
    removable.write_text(
        'package example; public class Removable { public static String name() { return "old"; } }',
        encoding="utf-8",
    )
    movable = src / "Movable.java"
    movable.write_text(
        'package example; public class Movable { public static String where() { return "orig"; } }',
        encoding="utf-8",
    )
    app_file = src / "App.java"

    def write_app(body: str) -> None:
        app_file.write_text(
            "package example;\n"
            "public class App {\n"
            f"  public static String reply() {{ {body} }}\n"
            "  public static void main(String[] args) throws Exception {\n"
            f'    com.sun.net.httpserver.HttpServer s = com.sun.net.httpserver.HttpServer.create(new java.net.InetSocketAddress("127.0.0.1", {port}), 0);\n'
            '    s.createContext("/", e -> { byte[] b = reply().getBytes("UTF-8"); e.sendResponseHeaders(200, b.length); e.getResponseBody().write(b); e.close(); });\n'
            "    s.start();\n"
            "  }\n"
            "}\n",
            encoding="utf-8",
        )

    write_app("return Helper.format(com.dep.Marker.value());")

    test_file = test_src / "ReadyTest.java"
    test_file.write_text(
        "package example;\n"
        "public class ReadyTest {\n"
        "  @org.junit.Test\n"
        "  public void checksMarker() {\n"
        '    System.out.println("REPLY=" + App.reply());\n'
        '    org.junit.Assert.assertNotNull(App.reply());\n'
        "  }\n"
        "}\n",
        encoding="utf-8",
    )

    repo = work / "local-repo"
    run_tag = uuid.uuid4().hex[:10]
    artifact_a = f"marker-a-{run_tag}"
    artifact_b = f"marker-b-{run_tag}"
    if system == "maven":
        _install_local_maven_artifact(repo, artifact_a, "1.0", jar_a)
        _install_local_maven_artifact(repo, artifact_b, "2.0", jar_b)
        config = project / "pom.xml"

        def write_build(artifact: str, version: str, comment: str = "") -> None:
            config.write_text(
                f"<project>{comment}<modelVersion>4.0.0</modelVersion>"
                "<groupId>example</groupId><artifactId>mirror-e2e</artifactId><version>1</version>"
                "<properties>"
                "<maven.compiler.source>8</maven.compiler.source>"
                "<maven.compiler.target>8</maven.compiler.target>"
                "<project.build.sourceEncoding>UTF-8</project.build.sourceEncoding>"
                "</properties>"
                "<repositories><repository><id>local-deps</id>"
                f"<url>{repo.as_uri()}</url>"
                "</repository></repositories>"
                "<dependencies>"
                f"<dependency><groupId>com.dep</groupId><artifactId>{artifact}</artifactId><version>{version}</version></dependency>"
                "<dependency><groupId>junit</groupId><artifactId>junit</artifactId><version>4.13.2</version><scope>test</scope></dependency>"
                "</dependencies>"
                "<build><plugins><plugin><artifactId>maven-compiler-plugin</artifactId><version>3.13.0</version></plugin></plugins></build>"
                "</project>",
                encoding="utf-8",
            )

        write_build(artifact_a, "1.0")
    else:
        junit_jar = Path.home() / ".m2/repository/junit/junit/4.13.2/junit-4.13.2.jar"
        hamcrest_jar = Path.home() / ".m2/repository/org/hamcrest/hamcrest-core/1.3/hamcrest-core-1.3.jar"
        assert junit_jar.is_file() and hamcrest_jar.is_file(), "JUnit 4.13.2 required in ~/.m2 for offline Gradle test"
        (project / "settings.gradle").write_text("rootProject.name = 'mirror-e2e'\n", encoding="utf-8")
        wrapper = project / ("gradlew.bat" if os.name == "nt" else "gradlew")
        wrapper.write_text(
            f'@echo off\r\ncall "{gradle}" %*\r\n'
            if os.name == "nt"
            else f'#!/bin/sh\nexec "{gradle}" "$@"\n',
            encoding="utf-8",
        )
        wrapper.chmod(0o755)
        props = project / "gradle/wrapper/gradle-wrapper.properties"
        props.parent.mkdir(parents=True, exist_ok=True)
        props.write_text(
            "distributionUrl=https\\://services.gradle.org/distributions/gradle-8.4-bin.zip\n",
            encoding="utf-8",
        )
        config = project / "build.gradle"

        def write_build(dep_jar: Path, _unused: str = "", comment: str = "") -> None:
            config.write_text(
                f"{comment}plugins {{ id 'java' }}\n"
                "java { sourceCompatibility = JavaVersion.VERSION_1_8; targetCompatibility = JavaVersion.VERSION_1_8 }\n"
                "tasks.withType(JavaCompile).configureEach { options.encoding = 'UTF-8' }\n"
                "dependencies {\n"
                f"  implementation files('{dep_jar.as_posix()}')\n"
                f"  testImplementation files('{junit_jar.as_posix()}', '{hamcrest_jar.as_posix()}')\n"
                "}\n",
                encoding="utf-8",
            )

        write_build(jar_a)

    cache = work / "cache"
    env = dict(
        os.environ,
        JAVA_HOME=home,
        XDG_CACHE_HOME=str(cache),
        LOCALAPPDATA=str(cache),
        JOLINK_LOG_LEVEL="INFO",
    )
    if system == "gradle":
        env["GRADLE_ARGS"] = "--offline"
    common = dict(project_path=str(project), build_java_home=home, java_home=home)

    async def open_and_run(fn):
        with (work / f"stderr-{system}.log").open("a", encoding="utf-8") as log:
            async with open_mcp_session(log, environment=env) as session:
                async def call(tool, **args):
                    return await call_workflow(session, tool, args, work / f"calls-{system}.jsonl")

                async def run_ft():
                    run = await call("java_fast_test", **common, tests=["example.ReadyTest"], timeout=90)
                    if run.get("test_run_id"):
                        detail = await call("java_fast_test", action="result", test_run_id=run["test_run_id"])
                        return {**run, **detail}
                    return run

                return await fn(call, run_ft)

    async def scenario():
        # 1. Cold start with dep A (Fast Test + App Launch)
        async def step_cold(call, run_ft):
            ft = await run_ft()
            assert ft["passed"] and "REPLY=A:1" in ft["output"], ft
            launch = await call(
                "java_application", action="launch", **common,
                main_class="example.App", ready_port=port, jdwp_port=reserve_local_port(), timeout=90,
            )
            try:
                assert launch["startup_state"] == "ready", launch
                assert _http_body(port) == "A:1"
            finally:
                await call("java_application", action="stop")

        await open_and_run(step_cold)

        # 2. Reopen without edits + harmless build-file comment -> workspace reused
        async def step_reopen_and_comment(call, run_ft):
            ft = await run_ft()
            assert ft["passed"] and "REPLY=A:1" in ft["output"], ft
            assert ft["compile_details"]["workspace_reused"] is True, ft["compile_details"]
            assert ft["compiled_source_count"] == 0, ft

        await open_and_run(step_reopen_and_comment)

        if system == "maven":
            write_build(artifact_a, "1.0", comment="<!-- harmless comment -->")
        else:
            write_build(jar_a, comment="// harmless comment\n")

        async def step_comment_reuses_workspace(call, run_ft):
            ft = await run_ft()
            assert ft["passed"] and "REPLY=A:1" in ft["output"], ft
            assert ft["compile_details"]["probe_cache_reused"] is False, ft["compile_details"]
            assert ft["compile_details"]["workspace_reused"] is True, ft["compile_details"]

        await open_and_run(step_comment_reuses_workspace)

        # 3. Swap A -> B with ZERO Java edits -> source mirror reused (0 rewrites), FULL build sees B
        stderr_log = work / f"stderr-{system}.log"
        swap_log_offset = stderr_log.stat().st_size if stderr_log.is_file() else 0
        if system == "maven":
            write_build(artifact_b, "2.0")
        else:
            write_build(jar_b)

        async def step_swap_ab(call, run_ft):
            ft = await run_ft()
            assert ft["passed"] and "REPLY=B:1" in ft["output"], ft
            details = ft["compile_details"]
            assert details["workspace_reused"] is False, details
            assert details.get("source_mirror_reused") is True, details
            assert details.get("source_mirror_rewritten") == 0, details
            assert ft["compiled_source_count"] == 11, ft

            launch = await call(
                "java_application", action="launch", **common,
                main_class="example.App", ready_port=port, jdwp_port=reserve_local_port(), timeout=90,
            )
            try:
                assert launch["startup_state"] == "ready", launch
                assert _http_body(port) == "B:1"
                status = await call("java_status", action="status", details=True)
                app_details = status["compile_details"]
                assert app_details.get("source_mirror_reused") is True, app_details
                assert app_details.get("source_mirror_rewritten") == 0, app_details
                # Same-Worker incremental method-body edit after mirror-reused swap
                helper.write_text(
                    'package example; public class Helper { public static String format(String s) { return s + ":2"; } }',
                    encoding="utf-8",
                )
                restarted = await call("java_application", action="restart", timeout=60)
                assert restarted["ok"] and restarted["applied"], restarted
                assert restarted["build_kind"] == "INCREMENTAL", restarted
                assert _http_body(port) == "B:2"
            finally:
                await call("java_application", action="stop")

        await open_and_run(step_swap_ab)
        swap_log = stderr_log.read_text(encoding="utf-8")[swap_log_offset:]
        assert "jdt.sources.mirror_synced" in swap_log and "rewritten=0" in swap_log
        assert "classpath_diff=" in swap_log
        assert "requested=FULL actual=FULL" in swap_log

        # 4. Dependency swap B -> A + simultaneous add/delete/package-move + OnlyInA usage -> then swap A -> B fails -> fix recovers
        removable.unlink()
        movable.write_text(
            'package moved; public class Movable { public static String where() { return "moved"; } }',
            encoding="utf-8",
        )
        added = src / "Added.java"
        added.write_text(
            'package example; public class Added { public static String tag() { return "added"; } }',
            encoding="utf-8",
        )
        write_app('return Helper.format(com.dep.Marker.value() + "+" + com.dep.OnlyInA.tag() + "+" + Added.tag() + "+" + moved.Movable.where());')
        if system == "maven":
            write_build(artifact_a, "1.0")
        else:
            write_build(jar_a)

        async def step_swap_with_source_ops(call, run_ft):
            ft = await run_ft()
            assert ft["passed"] and "REPLY=A+onlyA+added+moved:2" in ft["output"], ft
            details = ft["compile_details"]
            assert details.get("source_mirror_reused") is True, details
            # Only edited/added/moved files rewritten, not the 6 Keep*.java or ReadyTest.java!
            assert 1 <= details.get("source_mirror_rewritten", 99) <= 5, details

            launch = await call(
                "java_application", action="launch", **common,
                main_class="example.App", ready_port=port, jdwp_port=reserve_local_port(), timeout=90,
            )
            try:
                assert launch["startup_state"] == "ready", launch
                assert _http_body(port) == "A+onlyA+added+moved:2"
                status = await call("java_status", action="status", details=True)
                app_details = status["compile_details"]
                assert app_details.get("source_mirror_reused") is True, app_details
                assert 1 <= app_details.get("source_mirror_rewritten", 99) <= 5, app_details
            finally:
                await call("java_application", action="stop")

            # Verify deleted Removable.class and Removable.java are gone from BOTH Fast Test and App workspaces!
            assert not list(cache.rglob("Removable.class"))
            assert not list(cache.rglob("Removable.java"))

        await open_and_run(step_swap_with_source_ops)

        # Now switch A -> B while still referencing OnlyInA -> must fail compilation cleanly
        if system == "maven":
            write_build(artifact_b, "2.0")
        else:
            write_build(jar_b)

        async def step_removed_type_fails_then_recovers(call, run_ft):
            failed_ft = await run_ft()
            assert not failed_ft["ok"] and not failed_ft["passed"], failed_ft
            assert "OnlyInA" in str(failed_ft), failed_ft

            failed_launch = await call(
                "java_application", action="launch", **common,
                main_class="example.App", ready_port=port, jdwp_port=reserve_local_port(), timeout=90,
            )
            assert not failed_launch["ok"], failed_launch
            assert "OnlyInA" in str(failed_launch), failed_launch

            # Fix by removing OnlyInA reference -> both Fast Test and Application recover cleanly
            write_app('return Helper.format(com.dep.Marker.value() + "+" + Added.tag() + "+" + moved.Movable.where());')
            fixed_ft = await run_ft()
            assert fixed_ft["passed"] and "REPLY=B+added+moved:2" in fixed_ft["output"], fixed_ft

            fixed_launch = await call(
                "java_application", action="launch", **common,
                main_class="example.App", ready_port=port, jdwp_port=reserve_local_port(), timeout=90,
            )
            try:
                assert fixed_launch["startup_state"] == "ready", fixed_launch
                assert _http_body(port) == "B+added+moved:2"
            finally:
                await call("java_application", action="stop")

        await open_and_run(step_removed_type_fails_then_recovers)

        # 5. Reopen after recovery -> workspace reused + signature change incremental build works
        incr_log_offset = stderr_log.stat().st_size
        helper.write_text(
            'package example; public class Helper { public static String format(String s, int n) { return s + ":" + n; } }',
            encoding="utf-8",
        )
        write_app('return Helper.format(com.dep.Marker.value() + "+" + Added.tag() + "+" + moved.Movable.where(), 3);')

        async def step_reopen_signature_incremental(call, run_ft):
            ft = await run_ft()
            assert ft["passed"] and "REPLY=B+added+moved:3" in ft["output"], ft
            assert ft["compile_details"]["workspace_reused"] is True, ft["compile_details"]
            assert 1 <= ft["compiled_source_count"] <= 3, ft

            launch = await call(
                "java_application", action="launch", **common,
                main_class="example.App", ready_port=port, jdwp_port=reserve_local_port(), timeout=90,
            )
            try:
                assert launch["startup_state"] == "ready", launch
                assert _http_body(port) == "B+added+moved:3"
                status = await call("java_status", action="status", details=True)
                assert status["compile_details"]["workspace_reused"] is True, status["compile_details"]
            finally:
                await call("java_application", action="stop")

        await open_and_run(step_reopen_signature_incremental)
        incr_log = stderr_log.read_text(encoding="utf-8")[incr_log_offset:]
        assert "requested=INCREMENTAL actual=INCREMENTAL" in incr_log

        # 6. Dependency swap B -> A + same-mtime & same-size source edit (3 -> 4) must compile fresh code
        orig_app_stat = app_file.stat()
        write_app('return Helper.format(com.dep.Marker.value() + "+" + Added.tag() + "+" + moved.Movable.where(), 4);')
        os.utime(app_file, ns=(orig_app_stat.st_atime_ns, orig_app_stat.st_mtime_ns))
        assert app_file.stat().st_size == orig_app_stat.st_size
        assert app_file.stat().st_mtime_ns == orig_app_stat.st_mtime_ns
        if system == "maven":
            write_build(artifact_a, "1.0")
        else:
            write_build(jar_a)

        async def step_same_mtime_edit_during_swap(call, run_ft):
            ft = await run_ft()
            assert ft["passed"] and "REPLY=A+added+moved:4" in ft["output"], ft
            details = ft["compile_details"]
            assert details.get("source_mirror_reused") is True, details
            assert details.get("source_mirror_rewritten") == 1, details

            launch = await call(
                "java_application", action="launch", **common,
                main_class="example.App", ready_port=port, jdwp_port=reserve_local_port(), timeout=90,
            )
            try:
                assert launch["startup_state"] == "ready", launch
                assert _http_body(port) == "A+added+moved:4"
            finally:
                await call("java_application", action="stop")

        await open_and_run(step_same_mtime_edit_during_swap)

    anyio.run(scenario)
