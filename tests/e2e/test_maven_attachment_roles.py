"""Attachments must not turn a plain reactor library into a native artifact producer."""
import json
import os
from pathlib import Path
import shutil
import subprocess
from urllib.request import ProxyHandler, build_opener
import xml.etree.ElementTree as ET

import anyio
import pytest

from java_support import call_workflow, open_mcp_session, require_real_mcp_java_e2e, reserve_local_port
from test_build_configuration_mcp import project_fixture


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("kind,version,execute", [
    ("javadoc","2.9.1",False), ("javadoc","2.10.4",False), ("javadoc","3.3.0",False),
    ("source","2.2.1",False), ("source","3.3.1",False), ("javadoc","2.9.1",True),
    ("javadoc-test","2.9.1",False), ("source-test","3.3.1",False),
])
def test_attachment_defaults_and_mapping_override_through_mcp(tmp_path, kind, version, execute):
    require_real_mcp_java_e2e()
    home=os.environ.get("JOLINK_TEST_JAVA8_HOME")
    if not home: pytest.skip("JDK 8 is needed for native old Javadoc comparison")
    root,app,pom,source,port=project_fixture(tmp_path,"maven",True)
    plugin_kind=kind.removesuffix("-test")
    goal="test-jar" if kind.endswith("-test") else "jar"
    pom.write_text(pom.read_text().replace("<version>3.13.0</version>","<version>3.11.0</version>"))
    lib=root/"lib";lib_pom=lib/"pom.xml"
    lib_pom.write_text(lib_pom.read_text().replace("</project>",f'''<build><plugins><plugin>
<groupId>org.apache.maven.plugins</groupId><artifactId>maven-{plugin_kind}-plugin</artifactId><version>{version}</version>
<executions><execution><id>attachment</id><phase>package</phase><goals><goal>{goal}</goal></goals></execution></executions>
</plugin></plugins></build></project>'''))
    producer=lib/"src/main/java/example/Library.java"
    producer.write_text('''package example;
/** Library used by another module. */
public class Library {
 /** Returns the message.
  * @return message
  */
 public static String value(){return "A";}
}''')
    if kind.endswith("-test"):
        helper=lib/"src/test/java/example/TestHelper.java"
        helper.parent.mkdir(parents=True)
        helper.write_text("package example; /** An upstream test helper. */ public class TestHelper {}")
    # Preserve a real JAR-required path too: an explicit m2e execute overrides
    # our legacy documentation mapping, and must receive native dependency context.
    if execute:
        pom.write_text(pom.read_text().replace("<build>",'''<build><pluginManagement><plugins><plugin>
<groupId>org.eclipse.m2e</groupId><artifactId>lifecycle-mapping</artifactId><version>1.0.0</version>
<configuration><lifecycleMappingMetadata><pluginExecutions><pluginExecution><pluginExecutionFilter>
<groupId>org.apache.maven.plugins</groupId><artifactId>maven-javadoc-plugin</artifactId><versionRange>[0,)</versionRange>
<goals><goal>jar</goal></goals></pluginExecutionFilter><action><execute/></action></pluginExecution></pluginExecutions>
</lifecycleMappingMetadata></configuration></plugin></plugins></pluginManagement>''',1))
    source.write_text('''package example; public class App {
 public static String value(){return Library.value();}
 public static void main(String[] args)throws Exception {
 com.sun.net.httpserver.HttpServer s=com.sun.net.httpserver.HttpServer.create(new java.net.InetSocketAddress("127.0.0.1",PORT),0);
 s.createContext("/",e->{byte[] b=value().getBytes("UTF-8");e.sendResponseHeaders(200,b.length);e.getResponseBody().write(b);e.close();});s.start();}}
'''.replace("PORT",str(port)))
    expected=tmp_path/"expected.txt";expected.write_text("A")
    (app/"src/test/java/example/ReadyTest.java").write_text('''package example; public class ReadyTest {
 @org.junit.Test public void value()throws Exception {org.junit.Assert.assertEquals(new String(java.nio.file.Files.readAllBytes(java.nio.file.Paths.get(EXPECTED)),"UTF-8"),App.value());}}
'''.replace("EXPECTED",json.dumps(str(expected))))
    env={**os.environ,"JAVA_HOME":home,"PATH":home+"/bin"+os.pathsep+os.environ["PATH"],
         "MAVEN_ARGS":"--offline","XDG_CACHE_HOME":str(tmp_path/"cache"),"JOLINK_LOG_LEVEL":"INFO"}
    if os.name=="nt":env["LOCALAPPDATA"]=env["XDG_CACHE_HOME"]
    maven_home=os.environ.get("JOLINK_TEST_MAVEN_HOME")
    mvn=str(Path(maven_home)/("bin/mvn.cmd" if os.name=="nt" else "bin/mvn")) if maven_home else shutil.which("mvn.cmd" if os.name=="nt" else "mvn")
    oracle=tmp_path/"native";shutil.copytree(root,oracle)
    native=subprocess.run([mvn,"-o","-B","-pl","app","-am","-Dtest=example.ReadyTest",
                           "-Dsurefire.failIfNoSpecifiedTests=false","package"],cwd=oracle,env=env,
                          stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,timeout=180)
    (tmp_path/"native.log").write_text(native.stdout)
    assert native.returncode==0,native.stdout[-10000:]
    report=ET.parse(oracle/"app/target/surefire-reports/TEST-example.ReadyTest.xml").getroot()
    assert report.get("tests")=="1" and report.get("failures")=="0"

    def http():
        with build_opener(ProxyHandler({})).open(f"http://127.0.0.1:{port}/",timeout=5) as r:return r.read().decode()
    common=dict(project_path=str(root),java_home=home,build_java_home=home,timeout=30)
    if maven_home:common["maven_home"]=maven_home
    async def scenario():
        for reopened in (False,True):
            with (tmp_path/f"mcp-{reopened}.log").open("w") as log:
                async with open_mcp_session(log,environment=env) as s:
                    async def call(tool,**args):
                        result=await call_workflow(s,tool,args,tmp_path/"calls.jsonl")
                        if tool=="java_fast_test" and result.get("test_run_id"):
                            result=dict((await s.call_tool(tool,{"action":"result","test_run_id":result["test_run_id"]})).structuredContent)
                        return result
                    async def test():
                        result=await call("java_fast_test",**common,tests=["example.ReadyTest"])
                        assert result.get("passed") and result["tests"]==1,result
                        # The upstream attachment can need Maven without
                        # forcing the consumer off the incremental JDT path.
                        assert result.get("compile_backend") is None,result
                        return result
                    try:
                        first=await test()
                        if not reopened: assert first["compiled_source_count"]>0,first
                        warm=await test()
                        assert warm.get("compiled_source_count")==0 and "bootstrap_ms" not in warm,warm
                        archives=list((lib/"target").glob("*-javadoc.jar"))+list((lib/"target").glob("*-sources.jar"))
                        assert bool(archives) is execute,archives
                        if execute:
                            cache = tmp_path / "cache/jolink-runtime"
                            world = next((cache / "fast-test").glob("*/build-world.json"))
                            deps = json.loads(world.read_text())["world"]["main_dependencies"]
                            assert any(Path(p).name == "lib-1.jar" and Path(p).is_relative_to(cache)
                                       and Path(p).is_file() for p in deps), deps
                        launch=await call("java_application",**common,action="launch",main_class="example.App",ready_port=port,jdwp_port=reserve_local_port())
                        assert launch.get("ok") and http()==("B" if reopened else "A"),launch
                        assert launch["fast_update"]["strategy"]=="jdt_incremental",launch
                        if not reopened:
                            producer.write_text(producer.read_text().replace('return "A";','return "B";'));expected.write_text("B")
                            await test();assert http()=="A"
                            restarted=await call("java_application",action="restart",timeout=30)
                            assert restarted.get("ok") and http()=="B",restarted
                        restarted=await call("java_application",action="restart",hotswap=False,timeout=30)
                        assert restarted.get("ok") and http()=="B",restarted
                    finally:await s.call_tool("java_application",{"action":"stop"})
    anyio.run(scenario)
