"""An included build may supply both the application library and its build plugin."""
import os
from pathlib import Path
import subprocess
from urllib.request import urlopen

import anyio
import pytest
from java_support import call_workflow, open_mcp_session, require_real_mcp_java_e2e, reserve_local_port


@pytest.mark.mcp_java_e2e
def test_composite_build_logic_and_business_inputs_remain_distinct(tmp_path):
    require_real_mcp_java_e2e()
    gradle, java = os.environ.get("JOLINK_FAST_TEST_GRADLE"), os.environ.get("JOLINK_TEST_JAVA17_HOME")
    if not gradle or not java:
        pytest.skip("set JOLINK_FAST_TEST_GRADLE and JOLINK_TEST_JAVA17_HOME")
    root, shared = tmp_path/"app", tmp_path/"shared"
    def write(path, value):
        path.parent.mkdir(parents=True, exist_ok=True); path.write_text(value); return path
    wrapper=write(root/("gradlew.bat" if os.name=="nt" else "gradlew"),
                  f'@call "{gradle}" %*\r\n' if os.name=="nt" else f'#!/bin/sh\nexec "{gradle}" "$@"\n')
    wrapper.chmod(0o755)
    write(root/"gradle/wrapper/gradle-wrapper.properties", "distributionUrl=https\\://services.gradle.org/distributions/gradle-"
          +os.environ.get("JOLINK_FAST_TEST_GRADLE_VERSION","8.14")+"-bin.zip")
    write(root/"settings.gradle","rootProject.name='consumer'; includeBuild('../shared')")
    junit=(Path.home()/".m2/repository/junit/junit/4.13.2/junit-4.13.2.jar").as_posix()
    hamcrest=(Path.home()/".m2/repository/org/hamcrest/hamcrest-core/1.3/hamcrest-core-1.3.jar").as_posix()
    write(root/"build.gradle", f"""plugins {{ id 'java'; id 'fixture.composite' }}
dependencies {{implementation 'shared:lib:1'; testImplementation files('{junit}','{hamcrest}')}}
""")
    write(shared/"settings.gradle","rootProject.name='shared'; include 'plugin','lib'")
    write(shared/"build.gradle","subprojects { apply plugin:'java-library'; group='shared'; version='1' }")
    write(shared/"plugin/build.gradle","""apply plugin:'java-gradle-plugin'
gradlePlugin { plugins { demo { id='fixture.composite'; implementationClass='logic.Convention' } } }""")
    plugin=write(shared/"plugin/src/main/java/logic/Convention.java", """package logic;
public class Convention implements org.gradle.api.Plugin<org.gradle.api.Project> {
 public void apply(org.gradle.api.Project p) {
  p.getExtensions().getByType(org.gradle.api.tasks.SourceSetContainer.class).getByName("main").getResources().setSrcDirs(java.util.Collections.singletonList("resourcesA"));
 }
}""")
    lib=write(shared/"lib/src/main/java/business/Value.java",'package business; public class Value {public static String value(){return "1";}}')
    write(root/"resourcesA/value.txt","A"); write(root/"resourcesB/value.txt","B")
    write(root/"src/main/java/example/App.java", """package example;
public class App {
 public static String value() throws Exception { return business.Value.value()+new String(App.class.getResourceAsStream("/value.txt").readAllBytes(),"UTF-8"); }
 public static void main(String[] args) throws Exception {
  com.sun.net.httpserver.HttpServer s=com.sun.net.httpserver.HttpServer.create(new java.net.InetSocketAddress("127.0.0.1",Integer.parseInt(args[0])),0);
  s.createContext("/",e->{try{byte[] b=value().getBytes("UTF-8");e.sendResponseHeaders(200,b.length);e.getResponseBody().write(b);e.close();}catch(Exception x){throw new RuntimeException(x);}});s.start();
 }
}""")
    write(root/"src/test/java/example/AppTest.java", """package example;
public class AppTest {@org.junit.Test public void value() throws Exception {
 org.junit.Assert.assertEquals(new String(java.nio.file.Files.readAllBytes(java.nio.file.Paths.get("expected.txt")),"UTF-8"),App.value());
}}""")
    expected=write(root/"expected.txt","1A")
    env={**os.environ,"JAVA_HOME":java,"PATH":java+"/bin"+os.pathsep+os.environ["PATH"],
         "XDG_CACHE_HOME":str(tmp_path/"cache"),"GRADLE_ARGS":"--offline"}
    port=reserve_local_port()
    def value():
        with urlopen(f"http://127.0.0.1:{port}",timeout=5) as r:return r.read().decode()
    async def run():
        for reopened in (False, True):
            with (tmp_path/"mcp.log").open("a") as stderr:
                async with open_mcp_session(stderr,environment=env) as client:
                    base=dict(project_path=str(root),java_home=java,build_java_home=java,timeout=30)
                    async def call(tool,args):return await call_workflow(client,tool,args,tmp_path/"calls.jsonl")
                    async def tests():return await call("java_fast_test",dict(base,tests=["example.AppTest"]))
                    try:
                        first=await tests(); assert first.get("passed"),repr(first)
                        if reopened:assert first["compiled_source_count"]==0
                        started=await call("java_application",dict(base,action="launch",main_class="example.App",
                                           ready_port=port,jdwp_port=reserve_local_port(),app_args=[str(port)]))
                        assert started.get("startup_state")=="ready",repr(started)
                        assert value()==expected.read_text()
                        if reopened: continue
                        broken = write(shared/"plugin/src/main/java/logic/Broken.java", "not valid java")
                        failed = await tests()
                        assert not failed.get("ok"), repr(failed)
                        assert value()=="1A"
                        broken.unlink()
                        assert (await tests()).get("passed")
                        plugin.write_text(plugin.read_text().replace("resourcesA","resourcesB")); expected.write_text("1B")
                        changed=await tests(); assert changed.get("passed"),repr(changed)
                        assert value()=="1A"
                        restarted=await call("java_application",dict(action="restart",hotswap=False,timeout=30))
                        assert restarted.get("ok") and value()=="1B",repr(restarted)
                        lib.write_text(lib.read_text().replace('"1"','"2"')); expected.write_text("2B")
                        changed=await tests(); assert changed.get("passed"),repr(changed)
                        assert "bootstrap_ms" not in changed
                        assert value()=="1B"
                        restarted=await call("java_application",dict(action="restart",hotswap=False,timeout=30))
                        assert restarted.get("ok") and value()=="2B",repr(restarted)
                        assert (await tests()).get("compiled_source_count")==0
                    finally:await client.call_tool("java_application",dict(action="stop"))
    anyio.run(run)
