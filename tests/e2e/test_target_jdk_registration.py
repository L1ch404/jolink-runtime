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
@pytest.mark.parametrize("location,level", [("idea", 17), ("jdks", 8)])
def test_registered_target_jdk_crosses_test_launch_and_reopen(tmp_path, location, level):
    require_real_mcp_java_e2e()
    target = os.environ.get(f"JOLINK_TEST_JAVA{level}_HOME")
    build = os.environ.get("JOLINK_TEST_JAVA21_HOME")
    if not target or not build or not shutil.which("mvn"):
        pytest.skip(f"requires Maven, JOLINK_TEST_JAVA{level}_HOME and JOLINK_TEST_JAVA21_HOME")
    project = tmp_path / "project"
    def write(path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    write(project / "pom.xml", f'''<project><modelVersion>4.0.0</modelVersion>
<groupId>example</groupId><artifactId>target-jdk</artifactId><version>1</version>
<properties><maven.compiler.source>{level}</maven.compiler.source><maven.compiler.target>{level}</maven.compiler.target></properties>
<dependencies><dependency><groupId>junit</groupId><artifactId>junit</artifactId><version>4.13.2</version><scope>test</scope></dependency></dependencies>
<build><plugins><plugin><artifactId>maven-compiler-plugin</artifactId><version>3.11.0</version></plugin></plugins></build></project>''')
    write(project / "src/main/java/example/App.java", '''package example;
public class App {
 public static String value(){return "ok";}
 public static void main(String[] args) throws Exception {
  com.sun.net.httpserver.HttpServer s=com.sun.net.httpserver.HttpServer.create(new java.net.InetSocketAddress("127.0.0.1",Integer.parseInt(args[0])),0);
  s.createContext("/",e->{byte[] b=value().getBytes();e.sendResponseHeaders(200,b.length);e.getResponseBody().write(b);e.close();});s.start();
 }
}''')
    write(project / "src/test/java/example/AppTest.java", 'package example; public class AppTest {@org.junit.Test public void exists(){org.junit.Assert.assertEquals("ok",App.value());}}')
    home = tmp_path / "home"
    # Reuse only immutable installed compiler artifacts in this isolated HOME;
    # the project/model/workspace caches below remain fresh.
    candidate = JdtCandidate.load_product()
    destination = home / candidate.root.relative_to(Path.home())
    shutil.copytree(candidate.root, destination)
    idea = home / ("Library/Application Support/JetBrains" if sys.platform == "darwin" else ".config/JetBrains")
    if location == "idea":
        write(idea / "Idea/options/jdk.table.xml", f'<application><component name="ProjectJdkTable"><jdk><name value="registered-target"/><type value="JavaSDK"/><homePath value="{target}"/></jdk></component></application>')
    else:
        # No IDEA registration or JAVA_HOME change. The installed target and
        # the JDK used to run Maven/tests/application are independent.
        shutil.copytree(target, home / ".jdks/target", symlinks=True)
    env = {**os.environ, "HOME":str(home), "JAVA_HOME":build, "PATH":str(Path(build)/"bin")+os.pathsep+os.environ["PATH"],
           "JOLINK_WORKER_JAVA_HOME": build,
           "XDG_CACHE_HOME":str(tmp_path/"cache")}
    # Isolate SDK discovery without copying the user's Maven cache or changing settings.
    settings = tmp_path / "settings.xml"
    write(settings, f'<settings><localRepository>{Path.home()/".m2/repository"}</localRepository></settings>')
    common = dict(project_path=str(project),build_java_home=build,java_home=build,maven_settings=str(settings),timeout=30)
    port = reserve_local_port()
    def response():
        with urlopen(f"http://127.0.0.1:{port}/",timeout=5) as r:return r.read().decode()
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
                        if not reopen:
                            source = project / "src/main/java/example/App.java"
                            tests = project / "src/test/java/example/AppTest.java"
                            source.write_text(source.read_text().replace('"ok"','"changed"'))
                            tests.write_text(tests.read_text().replace('"ok"','"changed"'))
                            changed = await call_workflow(session,"java_fast_test",dict(common,tests=["example.AppTest"]))
                            assert changed.get("passed"),changed
                            assert response() == "ok"
                        restart = await call_workflow(session,"java_application",dict(action="restart",timeout=30))
                        assert restart.get("ok"),restart
                        assert response() == "changed"
                        if level == 8 and not reopen:
                            original = source.read_text()
                            source.write_text(original.replace('return "changed";', 'return java.util.List.of("changed").get(0);'))
                            invalid = await call_workflow(session,"java_fast_test",dict(common,tests=["example.AppTest"]))
                            assert not invalid.get("passed"),invalid
                            assert response() == "changed"
                            source.write_text(original)
                            assert (await call_workflow(session,"java_fast_test",dict(common,tests=["example.AppTest"]))).get("passed")
                    finally:
                        await session.call_tool("java_application",{"action":"stop"})
    anyio.run(scenario)
