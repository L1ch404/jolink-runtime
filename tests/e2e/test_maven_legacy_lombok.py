"""Legacy Lombok annotations retain their project configuration under the Worker agent."""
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
@pytest.mark.parametrize("version,compiler", [
    ("1.16.16", "2.5.1"), ("1.16.20", "2.3.2"),
    ("1.16.16", "3.1"), ("1.16.16", "3.11.0"), ("1.16.20", "3.11.0"),
])
def test_legacy_lombok_config_test_launch_restart_and_reopen(tmp_path, version, compiler):
    require_real_mcp_java_e2e()
    jdk = os.environ.get("JOLINK_TEST_JAVA8_HOME")
    if not jdk or not shutil.which("mvn"):
        pytest.skip("requires Maven and JOLINK_TEST_JAVA8_HOME")
    project = tmp_path / "project"
    def write(relative, text):
        path = project / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path
    write("pom.xml", f'''<project><modelVersion>4.0.0</modelVersion>
<groupId>example</groupId><artifactId>legacy-lombok</artifactId><version>1</version>
<properties><maven.compiler.source>8</maven.compiler.source><maven.compiler.target>8</maven.compiler.target>
<project.build.sourceEncoding>UTF-8</project.build.sourceEncoding></properties>
<dependencies><dependency><groupId>org.projectlombok</groupId><artifactId>lombok</artifactId><version>{version}</version><scope>provided</scope></dependency>
<dependency><groupId>junit</groupId><artifactId>junit</artifactId><version>4.13.2</version><scope>test</scope></dependency></dependencies>
<build><plugins><plugin><artifactId>maven-compiler-plugin</artifactId><version>{compiler}</version></plugin>
<plugin><artifactId>maven-surefire-plugin</artifactId><version>3.2.5</version></plugin></plugins></build></project>''')
    config = write("src/main/java/example/lombok.config", "lombok.accessors.chain = false\n")
    write("lombok.config", "config.stopBubbling = true\nlombok.accessors.chain = true\n")
    bean = write("src/main/java/example/Bean.java", "package example; @lombok.Data public class Bean { private String name; }\n")
    write("src/main/java/example/App.java", '''package example;
import com.sun.net.httpserver.HttpServer; import java.net.InetSocketAddress;
public class App {
 public static String value() throws Exception {return Bean.class.getMethod("setName",String.class).getReturnType().getName();}
 public static void main(String[] args) throws Exception {
  HttpServer s=HttpServer.create(new InetSocketAddress("127.0.0.1",Integer.parseInt(args[0])),0);
  s.createContext("/", e -> {try {byte[] b=value().getBytes("UTF-8");e.sendResponseHeaders(200,b.length);e.getResponseBody().write(b);e.close();}
  catch(Exception ex){throw new RuntimeException(ex);}});s.start();
 }
}''')
    test_source = 'package example; public class AppTest {@org.junit.Test public void config() throws Exception {org.junit.Assert.assertEquals("void",App.value());}}'
    test = write("src/test/java/example/AppTest.java", test_source)
    native = tmp_path / "native"
    shutil.copytree(project, native)
    env = {**os.environ, "JAVA_HOME": jdk, "PATH": str(Path(jdk)/"bin")+os.pathsep+os.environ["PATH"],
           "XDG_CACHE_HOME": str(tmp_path / "cache")}
    native_result = subprocess.run(["mvn", "-B", "-ntp", "-Dtest=AppTest", "test"], cwd=native, env=env,
                                   text=True, capture_output=True, timeout=120)
    (tmp_path/"native.log").write_text(native_result.stdout+native_result.stderr)
    assert native_result.returncode == 0, native_result.stdout
    port = reserve_local_port()
    common = dict(project_path=str(project), java_home=jdk, build_java_home=jdk, timeout=30)
    def value():
        with urlopen(f"http://127.0.0.1:{port}/",timeout=5) as response:
            return response.read().decode()
    async def scenario():
        for reopened in (False, True):
            with (tmp_path/f"mcp-{reopened}.log").open("w") as log:
                async with open_mcp_session(log, environment=env) as session:
                    async def call(tool,args):
                        result = await call_workflow(session,tool,args)
                        with (tmp_path/"calls.jsonl").open("a") as output:
                            output.write(json.dumps(dict(tool=tool,result=result))+"\n")
                        return result
                    async def run():
                        return await call("java_fast_test",dict(common,tests=["example.AppTest"]))
                    first = await run()
                    assert first.get("passed") and not first.get("compile_backend"), first
                    details = await call("java_fast_test",dict(action="result",test_run_id=first["test_run_id"]))
                    assert details["compile_details"]["lombok"]["project_versions"] == [version]
                    if reopened:
                        assert first.get("compiled_source_count") == 0, first
                    assert (await run()).get("compiled_source_count") == 0
                    try:
                        launched = await call("java_application",dict(common,action="launch",main_class="example.App",
                                             app_args=[str(port)],jdwp_port=reserve_local_port(),ready_port=port))
                        assert launched.get("startup_state") == "ready", launched
                        assert value() == ("example.Bean" if reopened else "void")
                        if not reopened:
                            source_before = (bean.read_bytes(), bean.stat().st_mtime_ns)
                            config.write_text("lombok.accessors.chain = true\n")
                            failed = await run()
                            assert failed.get("tests") == failed.get("failed_count") == 1, failed
                            assert (bean.read_bytes(), bean.stat().st_mtime_ns) == source_before
                            test.write_text(test_source.replace('"void"','"example.Bean"'))
                            assert (await run()).get("passed")
                            assert value() == "void"
                        restarted = await call("java_application",dict(action="restart",timeout=30))
                        assert restarted.get("ok") and value() == "example.Bean", restarted
                        if not reopened:
                            original = bean.read_text()
                            bean.write_text(original + "not valid java")
                            broken = await run()
                            assert broken.get("error_code") == "JDT_TEST_COMPILE_FAILED", broken
                            bean.write_text(original)
                            assert (await run()).get("passed")
                    finally:
                        await session.call_tool("java_application",{"action":"stop"})
    anyio.run(scenario)
