"""Project TestNG API signatures must preserve ordering and live/test isolation."""
import os
from pathlib import Path
import shutil
import subprocess
from urllib.request import urlopen

import anyio
import pytest
from java_support import call_workflow, open_mcp_session, require_real_mcp_java_e2e, reserve_local_port


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("testng,surefire", [("6.5.1","2.14"), ("7.5","3.2.5")])
def test_testng_ordering_across_old_and_new_xml_apis(tmp_path, testng, surefire):
    require_real_mcp_java_e2e()
    java=os.environ.get("JOLINK_TEST_JAVA8_HOME")
    if not java or not shutil.which("mvn"):pytest.skip("requires Maven and JDK8")
    root=tmp_path/"project"
    def write(name,text):
        p=root/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_text(text);return p
    write("pom.xml",f"""<project><modelVersion>4.0.0</modelVersion>
<groupId>example</groupId><artifactId>testng-order</artifactId><version>1</version>
<properties><maven.compiler.source>8</maven.compiler.source><maven.compiler.target>8</maven.compiler.target><project.build.sourceEncoding>UTF-8</project.build.sourceEncoding></properties>
<dependencies><dependency><groupId>org.testng</groupId><artifactId>testng</artifactId><version>{testng}</version><scope>test</scope></dependency></dependencies>
<build><plugins><plugin><artifactId>maven-compiler-plugin</artifactId><version>3.11.0</version></plugin>
<plugin><artifactId>maven-surefire-plugin</artifactId><version>{surefire}</version><configuration><runOrder>reversealphabetical</runOrder></configuration></plugin></plugins></build></project>""")
    app=write("src/main/java/example/App.java","""package example;
public class App {
 public static int value(){return 1;}
 public static void main(String[] a) throws Exception{
  com.sun.net.httpserver.HttpServer s=com.sun.net.httpserver.HttpServer.create(new java.net.InetSocketAddress("127.0.0.1",Integer.parseInt(a[0])),0);
  s.createContext("/",e->{byte[] b=String.valueOf(value()).getBytes("UTF-8");e.sendResponseHeaders(200,b.length);e.getResponseBody().write(b);e.close();});s.start();
 }
}""")
    write("src/test/java/example/ZFirst.java",'package example; public class ZFirst {@org.testng.annotations.Test public void first(){System.out.println("order-Z");}}')
    test=write("src/test/java/example/ASecond.java",'package example; public class ASecond {@org.testng.annotations.Test public void second(){System.out.println("order-A");org.testng.Assert.assertEquals(App.value(),1);}}')
    env={**os.environ,"JAVA_HOME":java,"PATH":java+"/bin"+os.pathsep+os.environ["PATH"],
         "XDG_CACHE_HOME":str(tmp_path/"cache")}
    native=tmp_path/"native";shutil.copytree(root,native)
    baseline=subprocess.run(["mvn","-B","-ntp","-Dtest=ASecond,ZFirst","test"],cwd=native,env=env,capture_output=True,text=True,timeout=180)
    (tmp_path/"native.log").write_text(baseline.stdout+baseline.stderr)
    assert baseline.returncode==0,baseline.stdout+baseline.stderr
    port=reserve_local_port()
    def value():
        with urlopen(f"http://127.0.0.1:{port}/",timeout=5) as r:return r.read().decode()
    common=dict(project_path=str(root),java_home=java,build_java_home=java,timeout=30)
    async def run():
        for reopen in (False,True):
            with (tmp_path/"mcp.log").open("a") as log:
                async with open_mcp_session(log,environment=env) as client:
                    async def call(tool,args):return await call_workflow(client,tool,args,tmp_path/"calls.jsonl")
                    async def tests():return await call("java_fast_test",dict(common,tests=["example.ASecond","example.ZFirst"]))
                    first=await tests();assert first.get("passed") and first.get("tests")==2,repr(first)
                    detail=dict((await client.call_tool("java_fast_test",dict(action="result",test_run_id=first["test_run_id"]))).structuredContent)
                    assert detail["output"].index("order-Z") < detail["output"].index("order-A"),detail
                    assert (await tests()).get("compiled_source_count")==0
                    if reopen:assert first.get("compiled_source_count")==0
                    try:
                        launch=await call("java_application",dict(common,action="launch",main_class="example.App",
                                            ready_port=port,jdwp_port=reserve_local_port(),app_args=[str(port)]))
                        assert launch.get("startup_state")=="ready",repr(launch)
                        assert value()==("2" if reopen else "1")
                        if not reopen:
                            app.write_text(app.read_text().replace("return 1;","return 2;"))
                            red=await tests();assert red.get("failed_count")==1 and not red.get("passed"),repr(red)
                            test.write_text(test.read_text().replace("value(),1","value(),2"))
                            assert (await tests()).get("passed")
                            assert value()=="1"
                            restart=await call("java_application",dict(action="restart",timeout=30))
                            assert restart.get("ok") and value()=="2",repr(restart)
                    finally:await client.call_tool("java_application",dict(action="stop"))
    anyio.run(run)
