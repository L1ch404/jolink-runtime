"""Named-module compile/test/runtime evidence, not classpath-only lookalikes."""

from __future__ import annotations

import json
import hashlib
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from urllib.request import urlopen

import anyio
import pytest

from java_support import open_mcp_session, require_real_mcp_java_e2e, reserve_local_port
from test_lombok_configuration import _write


pytestmark = pytest.mark.mcp_java_e2e

APP = '''package example;
import com.sun.net.httpserver.HttpServer;
import java.net.InetSocketAddress;
public class App {
 public static void main(String[] args) throws Exception {
  HttpServer server=HttpServer.create(new InetSocketAddress("127.0.0.1",Integer.parseInt(args[0])),0);
  server.createContext("/", exchange -> {
   try { byte[] body=Service.describe().getBytes("UTF-8"); exchange.sendResponseHeaders(200,body.length);
    exchange.getResponseBody().write(body); exchange.close();
   } catch(Exception failure) {throw new RuntimeException(failure);}
  }); server.start();
 }
}
'''


def _fixture(tmp_path, system, reactor, patch_tests, *, legacy_surefire=False):
    require_real_mcp_java_e2e()
    java_home = os.environ.get("JOLINK_TEST_JAVA17_HOME") or os.environ.get("JAVA_HOME")
    if not java_home or not shutil.which("mvn"):
        pytest.skip("JDK17 and Maven are required")
    java = Path(java_home)
    project = tmp_path / "project"
    app = project / "app" if reactor else project
    env = {**os.environ, "JAVA_HOME": str(java), "MAVEN_ARGS": "--offline", "GRADLE_ARGS": "--offline",
           "PATH": str(java / "bin") + os.pathsep + os.environ.get("PATH", ""),
           "XDG_CACHE_HOME": str(tmp_path / "cache"), "JOLINK_LOG_LEVEL": "INFO"}
    if os.name == "nt":
        env["LOCALAPPDATA"] = str(tmp_path / "cache")
    module = "module example.app { requires jdk.httpserver; exports example;"
    if reactor:
        module += " requires example.lib;"
        _write(project / "lib/src/main/java/module-info.java", "module example.lib { exports library; }")
        _write(project / "lib/src/main/java/library/Library.java",
               "package library; public class Library {public static int value(){return 40;}}")
        _write(project / "lib/src/main/java/internal/Hidden.java",
               "package internal; public class Hidden {public static String value(){return \"not-exported\";}}")
    _write(app / "src/main/java/module-info.java", module + " }")
    upstream = 'String.valueOf(library.Library.class.getModule().getName())+":"+library.Library.value()' if reactor else '"none"'
    source = _write(app / "src/main/java/example/Service.java", '''package example;
public class Service {
 static String hidden(){return "v1";}
 public static String upstream(){return UPSTREAM;}
 public static String resource() throws Exception {
  try(java.io.InputStream in=Service.class.getResourceAsStream("message.txt")) {
   if(in==null) throw new AssertionError("module resource unavailable");
   return new String(in.readAllBytes(),java.nio.charset.StandardCharsets.UTF_8).trim();
  }
 }
 public static String describe() throws Exception {
  return String.valueOf(Service.class.getModule().getName())+"|"+upstream()+"|"+hidden()+"|"+resource();
 }
}
'''.replace("UPSTREAM", upstream))
    _write(app / "src/main/java/example/App.java", APP)
    _write(app / "src/main/resources/example/message.txt", "resource-v1\n")
    expected = _write(project / "expected.txt", "v1")
    module_name = '"example.app"' if patch_tests else "null"
    test = _write(app / "src/test/java/example/ModuleTest.java", '''package example;
public class ModuleTest {
 @org.junit.Test public void whiteBoxModuleAndResources() throws Exception {
  String expected=java.nio.file.Files.readString(java.nio.file.Paths.get(EXPECTED)).trim();
  org.junit.Assert.assertEquals(expected,Service.hidden());
  org.junit.Assert.assertEquals(MODULE,Service.class.getModule().getName());
  org.junit.Assert.assertEquals(MODULE,ModuleTest.class.getModule().getName());
  org.junit.Assert.assertEquals(NAMED,Service.class.getModule().isNamed());
  org.junit.Assert.assertEquals(NAMED,ModuleTest.class.getModule().isNamed());
  org.junit.Assert.assertEquals("resource-v1",Service.resource());
  org.junit.Assert.assertEquals(1,1); // test edit anchor
 }
}
'''.replace("EXPECTED", json.dumps(expected.as_posix())).replace("MODULE", module_name)
             .replace("NAMED", str(patch_tests).lower()))
    if system == "maven":
        plugins = '''<build><plugins><plugin><artifactId>maven-resources-plugin</artifactId><version>3.3.0</version></plugin>
<plugin><artifactId>maven-compiler-plugin</artifactId><version>3.11.0</version></plugin>
<plugin><artifactId>maven-surefire-plugin</artifactId><version>3.2.5</version></plugin></plugins></build>'''
        if legacy_surefire:
            plugins = plugins.replace('<version>3.2.5</version>', '<version>2.12.4</version>')
            assert "useModulePath" not in plugins
        elif not patch_tests:
            # Surefire's runtime policy is independent of the compiler's native
            # white-box patch-module setup.
            plugins = plugins.replace('<version>3.2.5</version>',
                '<version>3.2.5</version><configuration><useModulePath>false</useModulePath></configuration>')
        props = "<properties><maven.compiler.release>17</maven.compiler.release><project.build.sourceEncoding>UTF-8</project.build.sourceEncoding></properties>"
        junit = "<dependency><groupId>junit</groupId><artifactId>junit</artifactId><version>4.13.2</version><scope>test</scope></dependency>"
        if reactor:
            _write(project / "pom.xml", '<project><modelVersion>4.0.0</modelVersion><groupId>example</groupId><artifactId>reactor</artifactId><version>1</version><packaging>pom</packaging><modules><module>lib</module><module>app</module></modules>' + props + plugins + '</project>')
            parent = '<project><modelVersion>4.0.0</modelVersion><parent><groupId>example</groupId><artifactId>reactor</artifactId><version>1</version></parent>'
            _write(project / "lib/pom.xml", parent + '<artifactId>lib</artifactId></project>')
            _write(app / "pom.xml", parent + '<artifactId>app</artifactId><dependencies><dependency><groupId>example</groupId><artifactId>lib</artifactId><version>1</version></dependency>' + junit + '</dependencies></project>')
        else:
            _write(project / "pom.xml", '<project><modelVersion>4.0.0</modelVersion><groupId>example</groupId><artifactId>app</artifactId><version>1</version>' + props + '<dependencies>' + junit + '</dependencies>' + plugins + '</project>')
    else:
        gradle = os.environ.get("JOLINK_FAST_TEST_GRADLE")
        if not gradle:
            pytest.skip("JOLINK_FAST_TEST_GRADLE is required")
        wrapper = _write(project / ("gradlew.bat" if os.name == "nt" else "gradlew"),
                         f'@call "{gradle}" %*\r\n' if os.name == "nt" else f'#!/bin/sh\nexec "{gradle}" "$@"\n')
        wrapper.chmod(0o755)
        _write(project / "gradle/wrapper/gradle-wrapper.properties", "distributionUrl=https\\://services.gradle.org/distributions/gradle-" + os.environ.get("JOLINK_FAST_TEST_GRADLE_VERSION", "8.14") + "-bin.zip\n")
        _write(project / "settings.gradle", "rootProject.name='named-app'\n" + ("include 'lib','app'\n" if reactor else ""))
        junit = Path.home() / ".m2/repository/junit/junit/4.13.2/junit-4.13.2.jar"
        hamcrest = Path.home() / ".m2/repository/org/hamcrest/hamcrest-core/1.3/hamcrest-core-1.3.jar"
        assert junit.is_file() and hamcrest.is_file()
        common = "apply plugin:'java'\njava {sourceCompatibility='17';targetCompatibility='17';modularity.inferModulePath=true}\ntasks.withType(JavaCompile).configureEach {options.encoding='UTF-8'}\n"
        test_config = f"dependencies {{testImplementation files('{junit.as_posix()}','{hamcrest.as_posix()}')}}\ntest {{useJUnit()}}\n"
        if reactor:
            test_config += "dependencies {implementation project(':lib')}\n"
        if patch_tests:
            test_config += '''tasks.named('compileTestJava') {
 options.compilerArgs += ['--module-path',files(sourceSets.main.output.classesDirs,configurations.compileClasspath).asPath,
  '--patch-module','example.app='+sourceSets.main.output.classesDirs.asPath+File.pathSeparator+sourceSets.test.java.srcDirs.join(File.pathSeparator),
  '--add-reads','example.app=ALL-UNNAMED']
}
test {
 jvmArgs '--module-path',files(sourceSets.main.output.classesDirs,configurations.compileClasspath).asPath,
  '--patch-module','example.app='+files(sourceSets.test.output.classesDirs,sourceSets.main.output.resourcesDir,sourceSets.test.output.resourcesDir).asPath,
  '--add-modules','example.app','--add-reads','example.app=ALL-UNNAMED','--add-opens','example.app/example=ALL-UNNAMED'
}
'''
        if reactor:
            _write(project / "build.gradle", "subprojects {\n" + common + "}\nproject(':app') {\n" + test_config + "}\n")
            _write(project / "lib/build.gradle", "")
            _write(app / "build.gradle", "")
        else:
            _write(project / "build.gradle", common + test_config)
    return project, app, source, test, expected, java, env


def _native_command(project, system, *, clean=True):
    if system == "maven":
        args = [shutil.which("mvn"), "--offline", "-B"]
        if os.environ.get("JOLINK_TEST_MAVEN_SETTINGS"):
            args += ["-s", os.environ["JOLINK_TEST_MAVEN_SETTINGS"]]
        return [*args, *(["clean"] if clean else []), "test"]
    return [str(project / ("gradlew.bat" if os.name == "nt" else "gradlew")),
            "--offline", "--no-daemon", *(["clean"] if clean else []), "test", "jar"]


def _native(argv, cwd, env, log, *, succeeds=True):
    result = subprocess.run(argv, cwd=cwd, env=env, text=True, capture_output=True, timeout=180)
    log.write_text(result.stdout + result.stderr, encoding="utf-8")
    assert (result.returncode == 0) is succeeds, (argv, result.stdout, result.stderr)


def _http(port):
    with urlopen(f"http://127.0.0.1:{port}/", timeout=5) as response:
        assert response.status == 200
        return response.read().decode("utf-8")


def _native_launch(native, system, reactor, java, env, expected, log, *, run_task=False):
    app = native / "app" if reactor else native
    outputs = [app / "target/classes"] if system == "maven" else list((app / "build/libs").glob("*.jar"))
    if reactor:
        outputs += [native / "lib/target/classes"] if system == "maven" else list((native / "lib/build/libs").glob("*.jar"))
    port = reserve_local_port()
    command = [str(java / ("bin/java.exe" if os.name == "nt" else "bin/java")), "--module-path",
               os.pathsep.join(map(str, outputs)), "--module", "example.app/example.App", str(port)]
    if run_task:
        command = [str(native / ("gradlew.bat" if os.name == "nt" else "gradlew")),
                   "--offline", "--no-daemon", "run", "--args=" + str(port)]
    with log.open("w", encoding="utf-8") as output:
        child = subprocess.Popen(command, cwd=native, env=env, stdout=output, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + (90 if run_task else 15)
            while True:
                try:
                    assert _http(port) == expected
                    break
                except OSError:
                    if child.poll() is not None or time.monotonic() > deadline:
                        raise
                    time.sleep(.1)
        finally:
            child.terminate()
            try:
                child.wait(5)
            except subprocess.TimeoutExpired:
                child.kill(); child.wait(5)


@pytest.mark.parametrize("system,reactor,patch_tests", [
    ("maven", False, True), ("maven", True, True),
    ("gradle", False, True), ("gradle", True, True),
    ("gradle", False, False),
    ("maven", False, False),
])
def test_jpms_native_test_and_application_lifecycle(tmp_path, system, reactor, patch_tests):
    _run_jpms_lifecycle(tmp_path, system, reactor, patch_tests)


def _run_jpms_lifecycle(tmp_path, system, reactor, patch_tests, *, legacy_surefire=False, run_module=None,
                        runtime_dependencies=False, composite_dependency=None):
    project, app, source, test_source, expected_file, java, env = _fixture(
        tmp_path, system, reactor, patch_tests, legacy_surefire=legacy_surefire)
    if run_module is not None:
        build = project / "build.gradle"
        build.write_text(build.read_text() + "\napply plugin: 'application'\napplication { mainClass='example.App'"
                         + ("; mainModule='example.app'" if run_module else "") + " }\n")
    if runtime_dependencies:
        _runtime_only_module_fixture(project, java)
    if composite_dependency:
        included = project / "included"
        _write(included / "settings.gradle", "rootProject.name='lib'")
        _write(included / "build.gradle", """plugins {id 'java-library'}
group='external'; version='1'
java {sourceCompatibility=JavaVersion.VERSION_17;targetCompatibility=JavaVersion.VERSION_17}
""" + ("jar {manifest {attributes 'Automatic-Module-Name':'external.lib'}}" if composite_dependency=="automatic" else ""))
        _write(included / "src/main/java/ext/External.java",
               'package ext; public class External {public static int value(){return 40;}}')
        if composite_dependency == "named":
            _write(included / "src/main/java/module-info.java", "module external.lib {exports ext;}")
        settings = project / "settings.gradle"
        settings.write_text(settings.read_text() + "\nincludeBuild('included') { name='renamed' }\n")
        build = project / "build.gradle"
        build.write_text(build.read_text() + "\ndependencies {implementation 'external:lib:1'}\n")
        descriptor = project / "src/main/java/module-info.java"
        descriptor.write_text(descriptor.read_text().replace("exports example;", "exports example; requires external.lib;"))
        source.write_text(source.read_text().replace('return "none";',
            'return ext.External.class.getModule().getName()+":"+ext.External.value();'))
    native = tmp_path / "native"
    shutil.copytree(project, native)
    _native(_native_command(native, system), native, env, tmp_path / "native-test.log")
    upstream = "example.lib:40" if reactor else "none"
    if runtime_dependencies:
        upstream = "42:api.lib:runtime.lib:null" if run_module else "42:null:null:null"
    if composite_dependency:
        upstream = "external.lib:40" if run_module else "null:40"

    def expected(value):
        return f"{'null' if run_module is False else 'example.app'}|{upstream}|{value}|resource-v1"

    _native_launch(native, system, reactor, java, env, expected("v1"), tmp_path / "native-launch.log",
                   run_task=run_module is not None)
    port = reserve_local_port()
    launch = dict(action="launch", project_path=str(app), main_class="example.App", java_home=str(java),
                  build_java_home=str(java), ready_port=port, jdwp_port=reserve_local_port(), app_args=[str(port)], timeout=30)
    if system == "maven" and os.environ.get("JOLINK_TEST_MAVEN_SETTINGS"):
        launch["maven_settings"] = os.environ["JOLINK_TEST_MAVEN_SETTINGS"]

    async def call(session, tool, args):
        result = dict((await session.call_tool(tool, args)).structuredContent)
        with (tmp_path / "calls.jsonl").open("a", encoding="utf-8") as output:
            output.write(json.dumps(dict(tool=tool, arguments=args, result=result)) + "\n")
        return result

    async def tests(session, succeeds=True):
        args = dict(project_path=str(app), tests=["example.ModuleTest"], java_home=str(java), build_java_home=str(java), timeout=30)
        if "maven_settings" in launch:
            args["maven_settings"] = launch["maven_settings"]
        result = await call(session, "java_fast_test", args)
        with anyio.fail_after(180):
            while result.get("status") in {"starting", "bootstrapping", "compiling", "running"}:
                await anyio.sleep(.5)
                result = await call(session, "java_fast_test", dict(action="result", test_run_id=result["test_run_id"]))
        if result.get("passed") is not succeeds:
            result = await call(session, "java_fast_test", dict(action="result", test_run_id=result["test_run_id"]))
        assert result.get("passed") is succeeds, result
        if succeeds:
            assert result.get("tests") == result.get("passed_count") == 1, result
        else:
            if result.get("compile_backend") == "gradle_native":
                assert result.get("error_code") == "GRADLE_NATIVE_COMPILE_FAILED" and result.get("diagnostics"), result
            else:
                assert result.get("error_count", 0) > 0, result
        return result

    async def application(session, args, succeeds=True):
        result = await call(session, "java_application", args)
        with anyio.fail_after(180):
            while result.get("ok") and result.get("status") in {
                "project_launch_started", "project_launch_restarted", "restart_started", "reload_started"
            } and result.get("launch_phase") != "runtime_active" and result.get("stage") != "succeeded":
                await anyio.sleep(.5)
                state = await call(session, "java_status", dict(action="status", details=True))
                result = (state.get("last_reload") or result) if result.get("reload_id") else state
        assert result.get("ok") is succeeds, result
        return result

    async def scenario():
        with (tmp_path / "mcp-stderr.log").open("w", encoding="utf-8") as stderr:
            async with open_mcp_session(stderr, environment=env) as session:
                try:
                    def compiled(result):
                        return (result.get("compiled_source_count", 0) > 0
                                or (result.get("compile_backend") == "gradle_native"
                                    and ("bootstrap_ms" in result or result.get("compile_ms", 0) > 0)))
                    if composite_dependency:
                        started = await application(session, launch)
                        assert started.get("startup_state") == "ready", started
                        assert _http(port) == expected("v1")
                    assert compiled(await tests(session))
                    assert (await tests(session))["compiled_source_count"] == 0
                    started = started if composite_dependency else await application(session, launch)
                    assert started.get("startup_state") == "ready", started
                    assert _http(port) == expected("v1")
                    source.write_text(source.read_text().replace('"v1"', '"v2"'), encoding="utf-8")
                    expected_file.write_text("v2")
                    assert compiled(await tests(session))
                    assert _http(port) == expected("v1"), "Fast Test must not publish into the live app"
                    changed = await application(session, dict(action="restart", timeout=30))
                    assert changed.get("apply_method") == "hotswap", changed
                    assert _http(port) == expected("v2")
                    test_source.write_text(test_source.read_text().replace("assertEquals(1,1)", "assertEquals(2,2)"))
                    assert compiled(await tests(session))
                    assert (await tests(session))["compiled_source_count"] == 0
                    assert _http(port) == expected("v2")
                    original = source.read_text()
                    broken = original.replace('return "v2";', 'return internal.Hidden.value();') if reactor else original.replace('return "v2";', 'return missingValue;')
                    source.write_text(broken)
                    if reactor:
                        native_source = native / source.relative_to(project)
                        native_source.write_text(broken)
                        _native(_native_command(native, system, clean=False), native, env,
                                tmp_path / "native-nonexported.log", succeeds=False)
                    failure = await tests(session, succeeds=False)
                    if reactor:
                        assert any("Hidden" in d.get("message", "") or "internal" in d.get("message", "")
                                   for d in failure.get("diagnostics", [])), failure
                    failure = await application(session, dict(action="restart", timeout=30), succeeds=False)
                    assert failure.get("applied") is False
                    assert _http(port) == expected("v2")
                    source.write_text(original)
                    assert (await tests(session))["passed"]
                    await application(session, dict(action="restart", timeout=30))
                    assert _http(port) == expected("v2")
                finally:
                    await application(session, dict(action="stop"))
        with (tmp_path / "reopen-stderr.log").open("w", encoding="utf-8") as stderr:
            async with open_mcp_session(stderr, environment=env) as session:
                try:
                    assert (await tests(session))["compiled_source_count"] == 0
                    started = await application(session, launch)
                    assert started.get("jdt_bootstrap_reused") is True, started
                    assert started.get("jdt_bootstrap_build_kind") is None, started
                    assert _http(port) == expected("v2")
                finally:
                    await application(session, dict(action="stop"))

    anyio.run(scenario)


@pytest.mark.parametrize("run_module", [False, True])
def test_gradle_run_task_controls_module_launch_not_compiler_descriptor(tmp_path, run_module):
    _run_jpms_lifecycle(tmp_path, "gradle", False, False, run_module=run_module)


@pytest.mark.parametrize("dependency,run_module", [("named", True), ("automatic", True), ("automatic", False)])
def test_included_module_artifacts_preserve_native_runtime_policy(tmp_path, dependency, run_module):
    _run_jpms_lifecycle(tmp_path, "gradle", False, False, run_module=run_module, composite_dependency=dependency)


def _runtime_only_module_fixture(project, java):
    # The API module requires a runtime-only named module. A separate plain Jar
    # must remain on the classpath; promoting every runtime Jar is not equivalent.
    artifacts = project / "deps"
    for name, descriptor, source in (
        ("runtime", "module runtime.lib {exports runtimelib;}",
         ("runtimelib/Value.java", "package runtimelib; public class Value {public static int answer(){return 42;}}")),
        ("plain", None, ("plain/Plain.java", "package plain; public class Plain {}")),
        ("api", "module api.lib {requires runtime.lib; exports api;}",
         ("api/Api.java", '''package api; public class Api {public static String describe() {
try {return runtimelib.Value.answer()+":"+Api.class.getModule().getName()+":"
+runtimelib.Value.class.getModule().getName()+":"+Class.forName("plain.Plain").getModule().getName();}
catch(Exception failure){throw new RuntimeException(failure);}}}''')),
    ):
        sources = [_write(artifacts / name / source[0], source[1])]
        if descriptor:
            sources.append(_write(artifacts / name / "module-info.java", descriptor))
        output = artifacts / (name + "-classes")
        command = [str(java / "bin/javac"), "-d", str(output)]
        if name == "api":
            command += ["--module-path", str(artifacts / "runtime.jar")]
        subprocess.run([*command, *map(str, sources)], check=True, capture_output=True)
        subprocess.run([str(java / "bin/jar"), "--create", "--file", str(artifacts / (name + ".jar")),
                        "-C", str(output), "."], check=True, capture_output=True)
    build = project / "build.gradle"
    build.write_text(build.read_text() + "\ndependencies {implementation files('deps/api.jar'); runtimeOnly files('deps/runtime.jar','deps/plain.jar')}\n")
    descriptor = project / "src/main/java/module-info.java"
    descriptor.write_text(descriptor.read_text().replace("exports example;", "exports example; requires api.lib;"))
    source = project / "src/main/java/example/Service.java"
    source.write_text(source.read_text().replace('return "none";', 'return api.Api.describe();'))


@pytest.mark.parametrize("run_module", [False, True])
def test_gradle_runtime_only_modules_and_plain_jars_keep_native_placement(tmp_path, run_module):
    _run_jpms_lifecycle(tmp_path, "gradle", False, False, run_module=run_module, runtime_dependencies=True)


@pytest.mark.parametrize("application_task", [False, True])
def test_gradle_nonstandard_javaexec_must_own_main_output(tmp_path, monkeypatch, application_task):
    original = _fixture

    def fixture(*args, **kwargs):
        result = original(*args, **kwargs)
        build = result[0] / "build.gradle"
        classpath = "sourceSets.main.runtimeClasspath" if application_task else "files()"
        build.write_text(build.read_text() + """
def mainProducer = tasks.register('deriveEntryPoint') {
 outputs.file(layout.buildDirectory.file('entry-point.txt'))
 doLast {throw new GradleException('entry-point producer must not execute')}
}
tasks.register('customExecution', JavaExec) {
 mainClass = mainProducer.map {it.outputs.files.singleFile.text}
 mainModule = 'example.app'
 classpath = CLASSPATH
}
""".replace("CLASSPATH", classpath))
        return result

    monkeypatch.setitem(globals(), "_fixture", fixture)
    _run_jpms_lifecycle(tmp_path, "gradle", False, False)


def test_native_full_rebuild_can_hotswap_unchanged_module_descriptor(tmp_path):
    project, app, source, _, _, java, env = _fixture(tmp_path, "maven", False, True)
    port = reserve_local_port()
    launch = dict(action="launch", project_path=str(app), main_class="example.App", java_home=str(java),
                  build_java_home=str(java), ready_port=port, jdwp_port=reserve_local_port(), app_args=[str(port)], timeout=30)
    if os.environ.get("JOLINK_TEST_MAVEN_SETTINGS"):
        launch["maven_settings"] = os.environ["JOLINK_TEST_MAVEN_SETTINGS"]
    observations = {}

    async def application(session, args):
        async def call(tool, request):
            result = dict((await session.call_tool(tool, request)).structuredContent)
            with (tmp_path / "calls.jsonl").open("a", encoding="utf-8") as log:
                log.write(json.dumps(dict(tool=tool, arguments=request, result=result)) + "\n")
            return result
        result = await call("java_application", args)
        with anyio.fail_after(180):
            while result.get("ok") and result.get("status") in {
                "project_launch_started", "project_launch_restarted", "restart_started", "reload_started"
            } and result.get("launch_phase") != "runtime_active" and result.get("stage") != "succeeded":
                await anyio.sleep(.5)
                state = await call("java_status", dict(action="status", details=True))
                result = (state.get("last_reload") or result) if result.get("reload_id") else state
        assert result.get("ok"), result
        return result

    async def scenario():
        with (tmp_path / "initial-stderr.log").open("w", encoding="utf-8") as log:
            async with open_mcp_session(log, environment=env) as session:
                try:
                    observations["initial"] = await application(session, launch)
                    assert _http(port) == "example.app|none|v1|resource-v1"
                finally:
                    await application(session, dict(action="stop"))
        cache = tmp_path / "cache"
        descriptors = list(cache.rglob("bin/module-info.class"))
        assert len(descriptors) == 1, descriptors
        descriptor = descriptors[0]
        before_digest = hashlib.sha256(descriptor.read_bytes()).hexdigest()
        before_stamp = descriptor.stat().st_mtime_ns
        persisted = {path: path.read_bytes() for path in cache.rglob("*")
                     if path.is_file() and path.name in {"state.json", "source-index.json"}}
        native_states = [path for path in cache.rglob("state.dat") if path.parent.name == "org.eclipse.jdt.core"]
        assert len(native_states) == 1, native_states
        native_states[0].unlink()  # Only this isolated test's native JDT build state.
        assert {path: path.read_bytes() for path in persisted} == persisted
        assert hashlib.sha256(descriptor.read_bytes()).hexdigest() == before_digest
        with (tmp_path / "reopen-stderr.log").open("w", encoding="utf-8") as log:
            async with open_mcp_session(log, environment=env) as session:
                try:
                    observations["reopen"] = started = await application(session, launch)
                    assert started.get("jdt_bootstrap_reused") is True, started
                    assert started.get("jdt_bootstrap_build_kind") is None, started
                    assert _http(port) == "example.app|none|v1|resource-v1"
                    source.write_text(source.read_text().replace('"v1"', '"v2"'))
                    observations["method_edit"] = updated = await application(session, dict(action="restart", timeout=30))
                    assert updated.get("build_kind") == "FULL", updated
                    assert updated.get("apply_method") == "hotswap", updated
                    assert "module-info" not in updated.get("redefined_classes", [])
                    state = dict((await session.call_tool("java_status", dict(action="status"))).structuredContent)
                    assert state.get("pid") == started["pid"], (started, state)
                    assert _http(port) == "example.app|none|v2|resource-v1"
                    assert hashlib.sha256(descriptor.read_bytes()).hexdigest() == before_digest
                    assert descriptor.stat().st_mtime_ns != before_stamp, "FULL must actually rewrite the descriptor"
                finally:
                    await application(session, dict(action="stop"))
        observations["descriptor_sha256"] = before_digest
        observations["build_finished_events"] = [line for line in (tmp_path / "reopen-stderr.log").read_text().splitlines()
                                                 if "jdt.build.finished" in line]
        (tmp_path / "full-rebuild-hotswap.json").write_text(json.dumps(observations, indent=2))

    anyio.run(scenario)


def test_legacy_surefire_default_keeps_classpath_tests(tmp_path):
    # Older Surefire has no useModulePath parameter. No explicit false override
    # is supplied: native plugin capability determines the default runtime mode.
    _run_jpms_lifecycle(tmp_path, "maven", False, False, legacy_surefire=True)


def test_module_descriptor_edit_refreshes_test_and_restarts_runtime(tmp_path):
    project, app, source, test_source, expected_file, java, env = _fixture(tmp_path, "maven", False, True)
    old = 'return String.valueOf(Service.class.getModule().getName())+"|"+upstream()+"|"+hidden()+"|"+resource();'
    new = '''java.lang.Module logging=ModuleLayer.boot().findModule("java.logging").orElse(null);
  return String.valueOf(Service.class.getModule().getName())+"|"+(logging!=null && Service.class.getModule().canRead(logging));'''
    assert old in source.read_text()
    source.write_text(source.read_text().replace(old, new))
    module = app / "src/main/java/module-info.java"
    expected_graph = _write(project / "expected-graph.txt", "example.app|false")
    test_source.write_text(test_source.read_text().replace('org.junit.Assert.assertEquals(1,1);',
        'org.junit.Assert.assertEquals(java.nio.file.Files.readString(java.nio.file.Paths.get('
        + json.dumps(expected_graph.as_posix()) + ')).trim(),Service.describe());'))
    native = tmp_path / "native"
    shutil.copytree(project, native)
    _native(_native_command(native, "maven"), native, env, tmp_path / "native-before.log")
    _native_launch(native, "maven", False, java, env, "example.app|false", tmp_path / "native-before-launch.log")
    unchanged_java = {path: path.read_bytes() for path in (app / "src").rglob("*.java") if path != module}
    port = reserve_local_port()
    launch = dict(action="launch", project_path=str(app), main_class="example.App", java_home=str(java),
                  build_java_home=str(java), ready_port=port, jdwp_port=reserve_local_port(), app_args=[str(port)], timeout=30)
    test_args = dict(project_path=str(app), tests=["example.ModuleTest"], java_home=str(java), build_java_home=str(java), timeout=30)
    if os.environ.get("JOLINK_TEST_MAVEN_SETTINGS"):
        launch["maven_settings"] = test_args["maven_settings"] = os.environ["JOLINK_TEST_MAVEN_SETTINGS"]

    async def call(session, tool, args):
        result = dict((await session.call_tool(tool, args)).structuredContent)
        with (tmp_path / "calls.jsonl").open("a", encoding="utf-8") as log:
            log.write(json.dumps(dict(tool=tool, arguments=args, result=result)) + "\n")
        return result

    async def application(session, args):
        result = await call(session, "java_application", args)
        with anyio.fail_after(180):
            while result.get("ok") and result.get("status") in {
                "project_launch_started", "project_launch_restarted", "restart_started", "reload_started"
            } and result.get("launch_phase") != "runtime_active" and result.get("stage") != "succeeded":
                await anyio.sleep(.5)
                status = await call(session, "java_status", dict(action="status", details=True))
                result = (status.get("last_reload") or result) if result.get("reload_id") else status
        assert result.get("ok"), result
        return result

    async def tests(session):
        result = await call(session, "java_fast_test", test_args)
        with anyio.fail_after(180):
            while result.get("status") in {"starting", "bootstrapping", "compiling", "running"}:
                await anyio.sleep(.5)
                result = await call(session, "java_fast_test", dict(action="result", test_run_id=result["test_run_id"]))
        if not result.get("passed"):
            result = await call(session, "java_fast_test", dict(action="result", test_run_id=result["test_run_id"]))
        assert result.get("passed") and result.get("tests") == 1, result
        return result

    async def scenario():
        with (tmp_path / "mcp-stderr.log").open("w", encoding="utf-8") as log:
            async with open_mcp_session(log, environment=env) as session:
                try:
                    await tests(session)
                    await application(session, launch)
                    assert _http(port) == "example.app|false"
                    module.write_text(module.read_text().replace(" }", " requires java.logging; }"))
                    expected_graph.write_text("example.app|true")
                    (native / module.relative_to(project)).write_bytes(module.read_bytes())
                    _native(_native_command(native, "maven", clean=False), native, env, tmp_path / "native-after.log")
                    _native_launch(native, "maven", False, java, env, "example.app|true", tmp_path / "native-after-launch.log")
                    updated = await tests(session)
                    assert updated["compiled_source_count"] > 0, updated
                    assert _http(port) == "example.app|false", "Test compile must not change the running module graph"
                    restarted = await application(session, dict(action="restart", timeout=30))
                    assert restarted.get("apply_method") == "restart", restarted
                    assert _http(port) == "example.app|true"
                    # Native JavaBuilder may require FULL on module descriptor
                    # changes. Record its actual kind, do not call it incremental.
                    (tmp_path / "descriptor-update.json").write_text(json.dumps(
                        dict(test=updated, application=restarted), indent=2))
                    assert (await tests(session))["compiled_source_count"] == 0
                    assert {path: path.read_bytes() for path in unchanged_java} == unchanged_java
                finally:
                    await application(session, dict(action="stop"))
        with (tmp_path / "reopen-stderr.log").open("w", encoding="utf-8") as log:
            async with open_mcp_session(log, environment=env) as session:
                try:
                    assert (await tests(session))["compiled_source_count"] == 0
                    await application(session, launch)
                    assert _http(port) == "example.app|true"
                finally:
                    await application(session, dict(action="stop"))
    anyio.run(scenario)


@pytest.mark.parametrize("reactor", [False, True])
def test_method_only_edit_after_reopen_is_incremental(tmp_path, reactor):
    project, app, source, test_source, expected_file, java, env = _fixture(tmp_path, "maven", reactor, True)
    before_build_files = {path: path.read_bytes() for path in project.rglob("*")
                          if path.is_file() and path.name in {"pom.xml", "module-info.java"}}
    port = reserve_local_port()
    launch = dict(action="launch", project_path=str(app), main_class="example.App", java_home=str(java),
                  build_java_home=str(java), ready_port=port, jdwp_port=reserve_local_port(), app_args=[str(port)], timeout=30)
    test_args = dict(project_path=str(app), tests=["example.ModuleTest"], java_home=str(java), build_java_home=str(java), timeout=30)
    if os.environ.get("JOLINK_TEST_MAVEN_SETTINGS"):
        launch["maven_settings"] = test_args["maven_settings"] = os.environ["JOLINK_TEST_MAVEN_SETTINGS"]
    observations = {}
    upstream = "example.lib:40" if reactor else "none"

    def expected(value):
        return f"example.app|{upstream}|{value}|resource-v1"

    def build_events(log_path):
        return [line for line in log_path.read_text().splitlines() if "jdt.build.finished" in line]

    def assert_incremental_one(log_path, previous_events):
        events = build_events(log_path)[len(previous_events):]
        assert len(events) == 1, events
        event = events[0]
        assert re.search(r"\brequested=INCREMENTAL actual=INCREMENTAL\b", event), event
        assert re.search(r"\bcompiled_sources=1\b", event), event
        return event

    async def call(session, tool, args):
        result = dict((await session.call_tool(tool, args)).structuredContent)
        with (tmp_path / "calls.jsonl").open("a", encoding="utf-8") as log:
            log.write(json.dumps(dict(tool=tool, arguments=args, result=result)) + "\n")
        return result

    async def tests(session):
        result = await call(session, "java_fast_test", test_args)
        with anyio.fail_after(180):
            while result.get("status") in {"starting", "bootstrapping", "compiling", "running"}:
                await anyio.sleep(.5)
                result = await call(session, "java_fast_test", dict(action="result", test_run_id=result["test_run_id"]))
        if not result.get("passed"):
            result = await call(session, "java_fast_test", dict(action="result", test_run_id=result["test_run_id"]))
        assert result.get("ok") and result.get("passed") and result.get("tests") == 1, result
        return result

    async def application(session, args):
        result = await call(session, "java_application", args)
        with anyio.fail_after(180):
            while result.get("ok") and result.get("status") in {
                "project_launch_started", "project_launch_restarted", "restart_started", "reload_started"
            } and result.get("launch_phase") != "runtime_active" and result.get("stage") != "succeeded":
                await anyio.sleep(.5)
                status = await call(session, "java_status", dict(action="status", details=True))
                result = (status.get("last_reload") or result) if result.get("reload_id") else status
        assert result.get("ok"), result
        return result

    async def scenario():
        with (tmp_path / "initial-stderr.log").open("w", encoding="utf-8") as log:
            async with open_mcp_session(log, environment=env) as session:
                try:
                    observations["initial_test"] = await tests(session)
                    observations["initial_application"] = await application(session, launch)
                    assert _http(port) == expected("v1")
                finally:
                    await application(session, dict(action="stop"))
        current_value = "v1"
        # First reopen is deliberately build-free before close, then two fresh
        # Worker lifetimes must both retain their distinct main/test build state.
        for cycle in (1, 2, 3):
            log_path = tmp_path / f"reopen-{cycle}-stderr.log"
            with log_path.open("w", encoding="utf-8") as log:
                async with open_mcp_session(log, environment=env) as session:
                    try:
                        key = f"reopen_{cycle}"
                        observations[key + "_test"] = await tests(session)
                        assert observations[key + "_test"]["compiled_source_count"] == 0
                        observations[key + "_application"] = started = await application(session, launch)
                        assert started.get("jdt_bootstrap_reused") is True, started
                        assert started.get("jdt_bootstrap_build_kind") is None, started
                        assert _http(port) == expected(current_value)
                        assert not build_events(log_path), "No-op reopening must not build"
                        if cycle == 1:
                            continue

                        value = f"v{cycle}"
                        source.write_text(source.read_text().replace(json.dumps(current_value), json.dumps(value)))
                        expected_file.write_text(value)
                        assert {path: path.read_bytes() for path in before_build_files} == before_build_files
                        previous = build_events(log_path)
                        observations[key + "_method_test"] = compiled = await tests(session)
                        assert compiled["compiled_source_count"] == 1, compiled
                        assert "bootstrap_ms" not in compiled, compiled
                        observations[key + "_test_build"] = assert_incremental_one(log_path, previous)
                        assert _http(port) == expected(current_value), "Fast Test must not update the live application"

                        previous = build_events(log_path)
                        observations[key + "_method_application"] = applied = await application(session, dict(action="restart", timeout=30))
                        assert applied.get("compiled_source_count") == 1, applied
                        assert applied.get("build_kind") == "INCREMENTAL", applied
                        assert applied.get("apply_method") == "hotswap", applied
                        observations[key + "_application_build"] = assert_incremental_one(log_path, previous)
                        status = await call(session, "java_status", dict(action="status"))
                        assert status.get("pid") == started["pid"], (started, status)
                        assert _http(port) == expected(value)
                        current_value = value

                        if cycle == 3:
                            # Patched tests have ALL-UNNAMED reads unlike main.
                            # Their first own edit must also remain incremental.
                            test_source.write_text(test_source.read_text().replace("assertEquals(1,1)", "assertEquals(2,2)"))
                            previous = build_events(log_path)
                            observations[key + "_test_only"] = test_only = await tests(session)
                            assert test_only["compiled_source_count"] == 1, test_only
                            assert "bootstrap_ms" not in test_only, test_only
                            observations[key + "_test_only_build"] = assert_incremental_one(log_path, previous)
                            assert _http(port) == expected(value)
                        observations[key + "_next_test"] = await tests(session)
                        assert observations[key + "_next_test"]["compiled_source_count"] == 0
                    finally:
                        await application(session, dict(action="stop"))
        observations["build_finished_events"] = [line for name in ("initial-stderr.log", *(f"reopen-{n}-stderr.log" for n in (1, 2, 3)))
            for line in (tmp_path / name).read_text().splitlines() if "jdt.build.finished" in line]
        (tmp_path / "post-reopen-method-edit.json").write_text(json.dumps(observations, indent=2))

    anyio.run(scenario)
