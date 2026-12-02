"""Composite dependencies: real native oracle, MCP tests, and live JVM isolation."""
import json
import os
from pathlib import Path
import shutil
import subprocess
from urllib.request import urlopen

import anyio
import pytest
from java_support import call_workflow, open_mcp_session, require_real_mcp_java_e2e, reserve_local_port


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("nested,test_only,aggregator", [(False, False, False), (True, False, False), (True, True, False), (True, False, True)])
def test_composite_artifacts_follow_edits_without_mutating_live_runtime(tmp_path, nested, test_only, aggregator):
    require_real_mcp_java_e2e()
    gradle = os.environ.get("JOLINK_FAST_TEST_GRADLE")
    java = os.environ.get("JOLINK_TEST_JAVA17_HOME")
    if not gradle or not java:
        pytest.skip("set JOLINK_FAST_TEST_GRADLE and JOLINK_TEST_JAVA17_HOME")
    work = tmp_path / "workspace 中文"
    root, foreign, leaf = (work / name for name in ("consumer", "foreign", "nested"))
    def write(path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value, encoding="utf-8")
        return path
    wrapper = root / ("gradlew.bat" if os.name == "nt" else "gradlew")
    write(wrapper, f'@call "{gradle}" %*\r\n' if os.name == "nt" else f'#!/bin/sh\nexec "{gradle}" "$@"\n')
    wrapper.chmod(0o755)
    write(root / "gradle/wrapper/gradle-wrapper.properties",
          "distributionUrl=https\\://services.gradle.org/distributions/gradle-"
          + os.environ.get("JOLINK_FAST_TEST_GRADLE_VERSION", "8.14") + "-bin.zip\n")
    write(root / "settings.gradle", """rootProject.name='consumer'; include 'app','lib'
includeBuild('../foreign') { name='renamed-library' }
""")
    write(root / "build.gradle", "subprojects { apply plugin:'java-library'; java { sourceCompatibility=JavaVersion.VERSION_11; targetCompatibility=JavaVersion.VERSION_11 } }")
    write(root / "lib/src/main/java/local/Local.java", 'package local; public class Local { public static String value(){return "local";} }')
    junit = (Path.home()/".m2/repository/junit/junit/4.13.2/junit-4.13.2.jar").as_posix()
    hamcrest = (Path.home()/".m2/repository/org/hamcrest/hamcrest-core/1.3/hamcrest-core-1.3.jar").as_posix()
    write(root / "app/build.gradle", f"""dependencies {{
 implementation project(':lib')
 {"testImplementation" if test_only else "implementation"} 'included:lib:1'
 {"testAnnotationProcessor" if test_only else "annotationProcessor"} 'included:processor:1'
 testImplementation testFixtures('included:lib:1')
 testImplementation files('{junit}','{hamcrest}')
}}""")
    write(foreign / "settings.gradle", "rootProject.name='original-name'; include 'lib','helper','processor','unused'\n"
          + ("includeBuild('../nested') { name='renamed-transitive' }\n" if nested else ""))
    write(foreign / "build.gradle", """subprojects { apply plugin:'java-library'; group='included'; version='1'
 java {sourceCompatibility=JavaVersion.VERSION_11; targetCompatibility=JavaVersion.VERSION_11} }""")
    write(foreign / "lib/build.gradle", "apply plugin:'java-test-fixtures'; dependencies { api project(':helper') }")
    helper = write(foreign / "helper/src/main/java/up/Helper.java",
                   'package up; public class Helper {public static String value(){return "A";}}')
    if nested:
        write(leaf / "settings.gradle", "rootProject.name='third'; include 'lib'")
        write(leaf / "build.gradle", "subprojects {apply plugin:'java-library'; group='transitive'; version='1'; java {sourceCompatibility=JavaVersion.VERSION_11;targetCompatibility=JavaVersion.VERSION_11}}")
        write(foreign / "helper/build.gradle", "dependencies {api 'transitive:lib:1'}")
        helper.write_text('package up; public class Helper {public static String value(){return third.Value.value();}}')
        helper = write(leaf / "lib/src/main/java/third/Value.java",
                       'package third; public class Value {public static String value(){return "A";}}')
    write(foreign / "unused/src/main/java/unneeded/Broken.java", "NOT JAVA: this unrelated module must never compile")
    lib = write(foreign / "lib/src/main/java/up/Library.java", """package up;
public class Library {public static String value() throws Exception {
 return Helper.value()+":"+new String(Library.class.getResourceAsStream("/tag.txt").readAllBytes(), java.nio.charset.StandardCharsets.UTF_8);
}}""")
    resource = write(foreign / "lib/src/main/resources/tag.txt", "R")
    lazy = write(foreign / "lib/src/main/java/up/Lazy.java", 'package up; public class Lazy {public static String value(){return "old";}}')
    fixture = write(foreign / "lib/src/testFixtures/java/up/Fixture.java", 'package up; public class Fixture {public static String value(){return "fixture";}}')
    write(foreign / "processor/build.gradle", "dependencies {implementation project(':helper')}")
    write(foreign / "processor/src/main/resources/META-INF/services/javax.annotation.processing.Processor", "proc.Generator")
    processor = write(foreign / "processor/src/main/java/proc/Generator.java", r"""package proc;
@javax.annotation.processing.SupportedAnnotationTypes("*")
public class Generator extends javax.annotation.processing.AbstractProcessor {
 boolean done;
 public javax.lang.model.SourceVersion getSupportedSourceVersion(){return javax.lang.model.SourceVersion.latestSupported();}
 public boolean process(java.util.Set<? extends javax.lang.model.element.TypeElement> annotations, javax.annotation.processing.RoundEnvironment round){
  if(!done&&!round.processingOver()){done=true;try(java.io.Writer w=processingEnv.getFiler().createSourceFile("example.Generated").openWriter()){
   w.write("package example; public class Generated {public static String value(){return \"apt:"+up.Helper.value()+"\";}}");
  }catch(java.io.IOException e){throw new RuntimeException(e);}}
  return false;
 }
}""")
    app = root / "app"
    app_source = """package example;
public class App {
 public static String value() throws Exception {return local.Local.value()+":"+up.Library.value()+":"+Generated.value();}
 public static String lazy() {return up.Lazy.value();}
 public static void main(String[] args) throws Exception {
  com.sun.net.httpserver.HttpServer s=com.sun.net.httpserver.HttpServer.create(new java.net.InetSocketAddress("127.0.0.1",Integer.parseInt(args[0])),0);
  s.createContext("/",e->{try{String v=e.getRequestURI().getPath().equals("/lazy")?lazy():value();byte[] b=v.getBytes("UTF-8");e.sendResponseHeaders(200,b.length);e.getResponseBody().write(b);e.close();}catch(Exception x){throw new RuntimeException(x);}});s.start();
 }
}"""
    if test_only:
        app_source = app_source.replace('local.Local.value()+":"+up.Library.value()+":"+Generated.value()', 'local.Local.value()')
        app_source = app_source.replace('return up.Lazy.value();', 'try {Class.forName("up.Library");return "leaked";}catch(ClassNotFoundException e){return "absent";}')
    write(app / "src/main/java/example/App.java", app_source)
    test_source = """package example;
public class AppTest {@org.junit.Test public void value() throws Exception {
 String expected=new String(java.nio.file.Files.readAllBytes(java.nio.file.Paths.get("expected.txt")),"UTF-8");
 org.junit.Assert.assertEquals(expected,App.value()+":"+up.Fixture.value());
}}"""
    if test_only:
        test_source = test_source.replace('App.value()', 'App.value()+":"+up.Library.value()+":"+Generated.value()')
    write(app / "src/test/java/example/AppTest.java", test_source)
    expected = write(app / "expected.txt", "local:A:R:apt:A:fixture")
    build_script = root / "build.gradle"
    build_script.write_text(build_script.read_text() + """
tasks.configureEach { if (name.startsWith('jolinkExportBuildWorld_')) {
 doLast { file('probe-events.txt').append('export\\n') }
} }
""")
    entry = app
    if aggregator:
        entry = work / "aggregate"
        write(entry / "settings.gradle", "rootProject.name='aggregate'; includeBuild('../consumer') { name='consumer-alias' }")
        copy = write(entry / wrapper.name, wrapper.read_text())
        copy.chmod(0o755)
        write(entry / "gradle/wrapper/gradle-wrapper.properties", (root / "gradle/wrapper/gradle-wrapper.properties").read_text())
    env = {**os.environ, "JAVA_HOME":java, "PATH":java+"/bin"+os.pathsep+os.environ["PATH"],
           "GRADLE_ARGS":"--offline", "XDG_CACHE_HOME":str(tmp_path/"cache"), "JOLINK_LOG_LEVEL":"INFO"}
    native = tmp_path / "native"
    shutil.copytree(work, native)
    oracle = subprocess.run([gradle,"--offline","--no-daemon",(":consumer-alias" if aggregator else "")+":app:test","--tests","example.AppTest"],
                            cwd=native/("aggregate" if aggregator else "consumer"),env=env,capture_output=True,text=True,timeout=180)
    (tmp_path/"native.log").write_text(oracle.stdout+oracle.stderr)
    assert oracle.returncode == 0, oracle.stdout+oracle.stderr
    assert not list(work.rglob("*.class"))
    port = reserve_local_port()
    def http(path=""):
        with urlopen(f"http://127.0.0.1:{port}/{path}",timeout=5) as response: return response.read().decode()
    def live_value():
        return "local" if test_only else expected.read_text().rsplit(":",1)[0]
    base = dict(project_path=str(entry), build_system="gradle", java_home=java,build_java_home=java,timeout=30)
    async def run():
        for reopened in (False, True):
            with (tmp_path/"mcp.log").open("a") as stderr:
                async with open_mcp_session(stderr,environment=env) as session:
                    async def call(tool, args):
                        result=await call_workflow(session,tool,args,tmp_path/"calls.jsonl")
                        if tool=="java_fast_test" and not result.get("passed"):
                            result=dict((await session.call_tool(tool,{"action":"result","test_run_id":result["test_run_id"]})).structuredContent)
                        return result
                    async def tests(): return await call("java_fast_test",dict(base,tests=["example.AppTest"]))
                    async def launch():
                        result=await call("java_application",dict(base,action="launch",main_class="example.App",ready_port=port,
                                                                 jdwp_port=reserve_local_port(),app_args=[str(port)]))
                        assert result.get("startup_state")=="ready",repr(result)
                        assert http()==live_value()
                    async def restart():
                        result=await call("java_application",dict(action="restart",hotswap=False,timeout=30))
                        assert result.get("startup_state")=="ready",result
                        assert http()==live_value()
                    try:
                        if test_only and not reopened:
                            await launch()
                            assert not list(foreign.rglob("*.class"))
                        cold=await tests()
                        assert cold.get("passed"),repr(cold)
                        assert cold.get("compile_backend")=="gradle_native",cold
                        assert (await tests()).get("compiled_source_count")==0
                        if reopened: assert cold.get("compiled_source_count")==0,cold
                        if not test_only or reopened: await launch()
                        if reopened: continue
                        old=http()
                        helper.write_text(helper.read_text().replace('"A"','"B"'))
                        lazy.write_text(lazy.read_text().replace('"old"','"new"'))
                        expected.write_text("local:B:R:apt:B:fixture")
                        assert (await tests()).get("passed")
                        assert http()==old and http("lazy")==("absent" if test_only else "old")
                        probe_events = (root/"probe-events.txt").read_bytes() if test_only else None
                        await restart()
                        if test_only:
                            assert (root/"probe-events.txt").read_bytes() == probe_events, "Test-only Java edits are not build configuration"
                        assert http("lazy")==("absent" if test_only else "new")
                        resource.write_text("S"); expected.write_text("local:B:S:apt:B:fixture")
                        assert (await tests()).get("passed")
                        assert http()==("local" if test_only else "local:B:R:apt:B")
                        await restart()
                        fixture.write_text(fixture.read_text().replace('"fixture"','"updated"'))
                        expected.write_text("local:B:S:apt:B:updated")
                        assert (await tests()).get("passed")
                        assert http()==live_value()
                        original=lib.read_text(); lib.write_text(original+" broken java")
                        failed=await tests(); assert failed.get("error_code")=="GRADLE_NATIVE_COMPILE_FAILED",repr(failed)
                        failed=await call("java_application",dict(action="restart",hotswap=False,timeout=30))
                        assert failed.get("ok") is test_only,failed
                        assert http()==live_value()
                        lib.write_text(original)
                        assert (await tests()).get("passed")
                        await restart()
                        assert (await tests()).get("compiled_source_count")==0
                        # Configuration of another build must invalidate the
                        # model, not just its Java/source input baseline.
                        build = foreign / "lib/build.gradle"
                        write(foreign / "lib/alternate-resources/tag.txt", "T")
                        build.write_text(build.read_text() + "\nsourceSets.main.resources.setSrcDirs(['alternate-resources'])\n")
                        old = http()
                        expected.write_text("local:B:T:apt:B:updated")
                        assert (await tests()).get("passed")
                        assert http()==old
                        await restart()
                    finally: await session.call_tool("java_application",{"action":"stop"})
    anyio.run(run)
