"""An IDEA-registered target platform is independent of build/runtime JDK selection."""
import os
from pathlib import Path
import shutil
import sys
from urllib.request import urlopen

import anyio
import pytest

from java_support import call_workflow, open_mcp_session, require_real_mcp_java_e2e, reserve_local_port
from jolink_runtime.launch.jdt_compile_session import JdtCandidate


@pytest.mark.mcp_java_e2e
def test_registered_target_jdk_crosses_test_launch_and_reopen(tmp_path):
    require_real_mcp_java_e2e()
    target = os.environ.get("JOLINK_TEST_JAVA17_HOME")
    build = os.environ.get("JOLINK_TEST_JAVA21_HOME")
    if not target or not build or not shutil.which("mvn"):
        pytest.skip("requires Maven, JOLINK_TEST_JAVA17_HOME and JOLINK_TEST_JAVA21_HOME")
    project = tmp_path / "project"
    def write(path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    write(project / "pom.xml", '''<project><modelVersion>4.0.0</modelVersion>
<groupId>example</groupId><artifactId>target-jdk</artifactId><version>1</version>
<properties><maven.compiler.source>17</maven.compiler.source><maven.compiler.target>17</maven.compiler.target></properties>
<dependencies><dependency><groupId>junit</groupId><artifactId>junit</artifactId><version>4.13.2</version><scope>test</scope></dependency></dependencies>
<build><plugins><plugin><artifactId>maven-compiler-plugin</artifactId><version>3.11.0</version></plugin></plugins></build></project>''')
    write(project / "src/main/java/example/App.java", '''package example;
public class App {
 public static void main(String[] args) throws Exception {
  var s=com.sun.net.httpserver.HttpServer.create(new java.net.InetSocketAddress("127.0.0.1",Integer.parseInt(args[0])),0);
  s.createContext("/",e->{byte[] b="ok".getBytes();e.sendResponseHeaders(200,b.length);e.getResponseBody().write(b);e.close();});s.start();
 }
}''')
    write(project / "src/test/java/example/AppTest.java", 'package example; public class AppTest {@org.junit.Test public void exists(){org.junit.Assert.assertNotNull(App.class);}}')
    home = tmp_path / "home"
    # Reuse only immutable installed compiler artifacts in this isolated HOME;
    # the project/model/workspace caches below remain fresh.
    candidate = JdtCandidate.load_product()
    destination = home / candidate.root.relative_to(Path.home())
    shutil.copytree(candidate.root, destination)
    idea = home / ("Library/Application Support/JetBrains" if sys.platform == "darwin" else ".config/JetBrains")
    write(idea / "Idea/options/jdk.table.xml", f'<application><component name="ProjectJdkTable"><jdk><name value="registered-target"/><type value="JavaSDK"/><homePath value="{target}"/></jdk></component></application>')
    env = {**os.environ, "HOME":str(home), "JAVA_HOME":build, "PATH":str(Path(build)/"bin")+os.pathsep+os.environ["PATH"],
           "JOLINK_WORKER_JAVA_HOME": build,
           "XDG_CACHE_HOME":str(tmp_path/"cache")}
    # Isolate SDK discovery without copying the user's Maven cache or changing settings.
    settings = tmp_path / "settings.xml"
    write(settings, f'<settings><localRepository>{Path.home()/".m2/repository"}</localRepository></settings>')
    common = dict(project_path=str(project),build_java_home=build,java_home=build,maven_settings=str(settings),timeout=30)
    port = reserve_local_port()
    async def scenario():
        for reopen in (False,True):
            with (tmp_path/f"mcp-{reopen}.log").open("w") as log:
                async with open_mcp_session(log,environment=env) as session:
                    test = await call_workflow(session,"java_fast_test",dict(common,tests=["example.AppTest"]))
                    assert test.get("passed"),test
                    if reopen: assert test.get("compiled_source_count") == 0,test
                    try:
                        launch = await call_workflow(session,"java_application",dict(common,action="launch",main_class="example.App",app_args=[str(port)],ready_port=port,jdwp_port=reserve_local_port()))
                        assert launch.get("startup_state") == "ready",launch
                        restart = await call_workflow(session,"java_application",dict(action="restart",timeout=30))
                        assert restart.get("ok"),restart
                        with urlopen(f"http://127.0.0.1:{port}/",timeout=5) as response:
                            assert response.read() == b"ok"
                    finally:
                        await session.call_tool("java_application",{"action":"stop"})
    anyio.run(scenario)
