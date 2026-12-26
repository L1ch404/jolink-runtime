"""Preparation refresh keeps a live compiler, including generated-source/error deltas."""
from java_support import fixture_call
import json
import os
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

import anyio
import psutil
import pytest

from java_support import call_workflow, open_mcp_session, require_real_mcp_java_e2e, reserve_local_port
from test_build_configuration_mcp import project_fixture


@pytest.mark.mcp_java_e2e
def test_preparation_preserves_workers_for_test_and_restart(tmp_path):
    require_real_mcp_java_e2e()
    home = os.environ.get("JOLINK_TEST_JAVA17_HOME")
    if not home: pytest.skip("set JOLINK_TEST_JAVA17_HOME")
    root, _, config, source, port = project_fixture(tmp_path, "maven", False)
    origin = root/"schema/value.txt"
    origin.parent.mkdir()
    origin.write_text("G1")
    expected = tmp_path/"expected.txt"
    expected.write_text("G1/A")
    source.write_text('''package example; public class App {
 public static String revision(){return "A";}
 public static String value(){return Generated.value()+"/"+revision();}
 public static void main(String[] args)throws Exception {
 com.sun.net.httpserver.HttpServer s=com.sun.net.httpserver.HttpServer.create(new java.net.InetSocketAddress("127.0.0.1",PORT),0);
 s.createContext("/",e->{byte[] b=value().getBytes("UTF-8");e.sendResponseHeaders(200,b.length);e.getResponseBody().write(b);e.close();});s.start();}
}'''.replace("PORT",str(port)))
    (root/"src/test/java/example/ReadyTest.java").write_text('''package example;
public class ReadyTest {@org.junit.Test public void verify()throws Exception {
 org.junit.Assert.assertEquals(new String(java.nio.file.Files.readAllBytes(java.nio.file.Paths.get(EXPECTED)),"UTF-8"),App.value());}}
'''.replace("EXPECTED",json.dumps(str(expected))))
    config.write_text(config.read_text().replace("</plugins>", '''
<plugin><artifactId>maven-antrun-plugin</artifactId><version>3.2.0</version><executions><execution>
<id>generate-value</id><phase>generate-sources</phase><goals><goal>run</goal></goals><configuration><target>
<loadfile property="value" srcFile="${project.basedir}/schema/value.txt"/>
<loadfile property="sourceInput" srcFile="${project.basedir}/src/main/java/example/App.java"/>
<condition property="bad"><equals arg1="${value}" arg2="broken"/></condition><fail if="bad" message="invalid generator input"/>
<property name="generated" value='package example; public class Generated {public static String value(){return "${value}";}}'/>
<loadfile property="existing" srcFile="${project.basedir}/src/main/java/example/Generated.java" failonerror="false"/>
<condition property="changed"><not><equals arg1="${existing}" arg2="${generated}"/></not></condition>
<echo xmlns:if="ant:if" if:set="changed" file="${project.basedir}/src/main/java/example/Generated.java">${generated}</echo>
</target></configuration></execution></executions></plugin></plugins>'''))
    env = {**os.environ,"JAVA_HOME":home,"PATH":home+"/bin"+os.pathsep+os.environ["PATH"],
           "XDG_CACHE_HOME":str(tmp_path/"cache"),"MAVEN_ARGS":"--offline","GRADLE_ARGS":"--offline","JOLINK_LOG_LEVEL":"INFO"}
    if os.name == "nt": env["LOCALAPPDATA"] = env["XDG_CACHE_HOME"]
    common = dict(project_path=str(root),java_home=home,build_java_home=home,timeout=30)
    def http():
        with build_opener(ProxyHandler({})).open(f"http://127.0.0.1:{port}/",timeout=5) as r: return r.read().decode()
    def workers():
        result=set()
        for p in psutil.process_iter():
            try:
                cmd=p.cmdline()
                if any('equinox.launcher' in a for a in cmd) and str(tmp_path) in ' '.join(cmd): result.add(p.pid)
            except (psutil.Error,SystemError): pass
        return result

    async def scenario():
        for reopened in (False,True):
            with (tmp_path/f"mcp-{reopened}.log").open("w") as log:
                async with open_mcp_session(log,environment=env) as session:
                    async def call(tool,**args): return await call_workflow(session,tool,args,tmp_path/"calls.jsonl")
                    async def test(ok=True):
                        result=await call("tests",**common,tests=["example.ReadyTest"])
                        assert result.get("passed") is ok,result
                        return result
                    async def restart(value=None,ok=True,**args):
                        result=await call("app",action="restart",timeout=30,**args)
                        assert result.get("ok") is ok,result
                        if ok: assert http()==value,result
                        return result
                    try:
                        initial=await test()
                        if reopened: assert initial["compiled"]==0,initial
                        pids = workers()
                        assert len(pids) == 1, pids
                        launch=await call("app",**common,action="launch",main_class="example.App",
                                          ready_port=port,jdwp_port=reserve_local_port())
                        assert launch.get("ok") and http()==("G3/C" if reopened else "G1/A"),launch
                        assert workers() == pids and launch["environment"]["workspace_reason"] == "shared_main", launch
                        warm=await test();assert warm["compiled"]==0 and "bootstrap" not in warm.get("timing_ms", {}),warm
                        if reopened:
                            await restart("G3/C",hotswap=False)
                            assert workers()==pids
                            continue
                        source.write_text(source.read_text().replace('return "A";','return "B";'))
                        expected.write_text("G1/B")
                        result=await test();assert result["compiled"]==1,result
                        assert workers()==pids and http()=="G1/A"
                        result=await restart("G1/B")
                        status=dict((await fixture_call(session, "java_status",{"action":"status"})).structuredContent)
                        assert result["method"]=="hotswap" and status["app"]["pid"]==launch["pid"],result
                        assert result["compiled"] == 0, result
                        assert workers()==pids

                        origin.write_text("G2");expected.write_text("G2/B")
                        await test();assert workers()==pids and http()=="G1/B"
                        await restart("G2/B");assert workers()==pids

                        origin.write_text("broken")
                        await test(False);assert workers()==pids and http()=="G2/B"
                        await restart(ok=False);assert workers()==pids and http()=="G2/B"
                        origin.write_text("G3");expected.write_text("G3/B")
                        await test();await restart("G3/B");assert workers()==pids

                        good=source.read_text()
                        source.write_text(good.replace('return "B";','return missingName;'))
                        await test(False);await restart(ok=False)
                        assert workers()==pids and http()=="G3/B"
                        source.write_text(good.replace('return "B";','return "C";'))
                        expected.write_text("G3/C")
                        await test();await restart("G3/C");assert workers()==pids
                        await restart("G3/C",hotswap=False);assert workers()==pids
                        warm=await test();assert warm["compiled"]==0 and "bootstrap" not in warm.get("timing_ms", {}),warm
                    finally:
                        await fixture_call(session, "app",{"action":"stop"})
    anyio.run(scenario)


@pytest.mark.mcp_java_e2e
def test_preparation_changing_compiler_configuration_replaces_worker(tmp_path):
    require_real_mcp_java_e2e()
    home = os.environ.get("JOLINK_TEST_JAVA17_HOME")
    if not home: pytest.skip("set JOLINK_TEST_JAVA17_HOME")
    root, _, config, _, port = project_fixture(tmp_path,"maven",False)
    flag = root/"parameters.txt"
    flag.write_text("maven.compiler.parameters=false\n")
    config.write_text(config.read_text().replace("</plugins>",'''<plugin><groupId>org.codehaus.mojo</groupId>
<artifactId>properties-maven-plugin</artifactId><version>1.2.1</version><executions><execution>
<phase>generate-sources</phase><goals><goal>read-project-properties</goal></goals><configuration>
<files><file>${project.basedir}/parameters.txt</file></files></configuration></execution></executions></plugin></plugins>'''))
    env={**os.environ,"JAVA_HOME":home,"PATH":home+"/bin"+os.pathsep+os.environ["PATH"],
         "XDG_CACHE_HOME":str(tmp_path/"cache"),"MAVEN_ARGS":"--offline","JOLINK_LOG_LEVEL":"INFO"}
    if os.name=="nt":env["LOCALAPPDATA"]=env["XDG_CACHE_HOME"]
    common=dict(project_path=str(root),java_home=home,build_java_home=home,timeout=30)
    def http():
        with build_opener(ProxyHandler({})).open(f"http://127.0.0.1:{port}/",timeout=5) as r:return r.read().decode()
    async def scenario():
        with (tmp_path/"mcp.log").open("w") as log:
            async with open_mcp_session(log,environment=env) as s:
                async def call(tool,**args):
                    result=await call_workflow(s,tool,args,tmp_path/"calls.jsonl")
                    if tool=="tests" and result.get("test_run_id"):
                        result=dict((await fixture_call(s, tool,{"action":"result","test_run_id":result["test_run_id"]})).structuredContent)
                    return result
                try:
                    tested=await call("tests",**common,tests=["example.ReadyTest"])
                    assert tested.get("passed"),tested
                    launched=await call("app",**common,action="launch",main_class="example.App",
                                        ready_port=port,jdwp_port=reserve_local_port())
                    assert launched.get("ok") and http()=="A",launched
                    flag.write_text("maven.compiler.parameters=true\n")
                    started=dict((await fixture_call(s, "app",{"action":"restart","timeout":0})).structuredContent)
                    assert started.get("status")=="updating",started
                    deadline=anyio.current_time()+25
                    while True:
                        status=dict((await fixture_call(s, "java_status",{"action":"status","details":True})).structuredContent)
                        restarted=status.get("last_reload") or {}
                        if restarted.get("reload_id")==started["reload_id"] and restarted.get("stage") in {"succeeded","failed"}: break
                        assert anyio.current_time()<deadline,status
                        await anyio.sleep(.1)
                    assert restarted.get("ok") and http()=="A",restarted
                    assert restarted["method"]=="restart" and restarted["pid"]!=launched["pid"],restarted
                    assert restarted.get("restart_reason")=="BUILD_WORLD_CHANGED",restarted
                    assert restarted["timing_ms"]["publish_main"] >= 0, restarted
                    assert restarted["timing_ms"]["bootstrap"] > 0, restarted
                    assert restarted["environment"]["build_kind"] == "FULL", restarted
                    tested=await call("tests",**common,tests=["example.ReadyTest"])
                    assert tested.get("passed") and tested["compiled"]>0,tested
                    warm=await call("tests",**common,tests=["example.ReadyTest"])
                    assert warm["compiled"]==0 and "bootstrap" not in warm.get("timing_ms", {}),warm
                finally:await fixture_call(s, "app",{"action":"stop"})
    anyio.run(scenario)
