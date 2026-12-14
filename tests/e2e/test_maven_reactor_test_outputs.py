"""Exercise both the Maven producer cache and the JDT test consumer over stdio."""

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
@pytest.mark.parametrize("layout", ["classpath", "module-patch", "filtered-jar"])
def test_persistent_producer_tests_are_separate_from_application(tmp_path, layout):
    require_real_mcp_java_e2e()
    modular = layout != "classpath"
    filtered = layout == "filtered-jar"
    home = os.environ.get("JOLINK_TEST_JAVA17_HOME")
    if not home:
        pytest.skip("JDK 17 required")
    root = tmp_path / "reactor 共享"
    def write(path, contents):
        file = root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(contents, encoding="utf-8")
        return file

    coords = "<groupId>example</groupId><artifactId>parent</artifactId><version>1</version>"
    write("pom.xml", f"""<project><modelVersion>4.0.0</modelVersion>{coords}<packaging>pom</packaging>
<modules><module>lib</module><module>app</module></modules>
<properties><maven.compiler.release>11</maven.compiler.release><project.build.sourceEncoding>UTF-8</project.build.sourceEncoding></properties>
<build><pluginManagement><plugins>
<plugin><artifactId>maven-compiler-plugin</artifactId><version>3.13.0</version></plugin>
<plugin><artifactId>maven-resources-plugin</artifactId><version>3.3.1</version></plugin>
<plugin><artifactId>maven-jar-plugin</artifactId><version>3.3.0</version></plugin>
<plugin><artifactId>maven-surefire-plugin</artifactId><version>3.2.5</version></plugin>
</plugins></pluginManagement></build></project>""")
    header = f"<project><modelVersion>4.0.0</modelVersion><parent>{coords}</parent>"
    attachment = """<plugin><artifactId>maven-jar-plugin</artifactId><executions><execution>
<id>fixture-attachment</id><goals><goal>test-jar</goal></goals><configuration>
<outputDirectory>${project.build.directory}/attachments</outputDirectory>
<includes><include>lib/Fixture.class</include><include>fixture.txt</include></includes>
</configuration></execution></executions></plugin>""" if filtered else ""
    write("lib/pom.xml", header + """<artifactId>lib</artifactId>
<build><testSourceDirectory>checks</testSourceDirectory><testOutputDirectory>${project.build.directory}/fixture-classes</testOutputDirectory>
<plugins><plugin><artifactId>maven-antrun-plugin</artifactId><version>3.2.0</version><executions>
<execution><id>count</id><phase>process-classes</phase><goals><goal>run</goal></goals>
<configuration><target><echo file="${project.build.directory}/main-count" append="true" message="x"/></target></configuration></execution>
</executions></plugin>""" + attachment + "</plugins></build></project>")
    extra = ""
    if modular:
        write("lib/src/main/java/module-info.java", "module example.lib {exports lib;}")
        write("app/src/main/java/module-info.java", "module example.app {requires example.lib; requires jdk.httpserver; exports app;}")
        patch = "example.lib=${project.basedir}/../lib/target/fixture-classes"
        if filtered:
            patch = "example.lib=${project.basedir}/../lib/target/attachments/lib-1-tests.jar"
            write("lib/checks/privatefixture/Excluded.java", "package privatefixture; public class Excluded {}")
        extra = f"""<build><plugins><plugin><artifactId>maven-compiler-plugin</artifactId>
<executions><execution><id>default-testCompile</id><configuration>
<compilerArgs><arg>--patch-module={patch}</arg></compilerArgs>
</configuration></execution></executions></plugin>
<plugin><artifactId>maven-surefire-plugin</artifactId><configuration>
<argLine>--patch-module "{patch}"</argLine></configuration></plugin></plugins></build>"""
    dependency = "<groupId>example</groupId><artifactId>lib</artifactId><version>1</version>"
    kind = "<type>test-jar</type>" if modular else "<classifier>tests</classifier>"
    write("app/pom.xml", header + f"""<artifactId>app</artifactId>
<dependencies><dependency>{dependency}</dependency><dependency>{dependency}{kind}<scope>test</scope></dependency>
<dependency><groupId>junit</groupId><artifactId>junit</artifactId><version>4.13.2</version><scope>test</scope></dependency>
</dependencies>{extra}</project>""")
    library = write("lib/src/main/java/lib/Value.java",
                    'package lib; public class Value { public static String get(){return "prod";} }')
    helper = write("lib/checks/lib/Fixture.java", """package lib;
public class Fixture {
 public static String read() throws Exception {
  try (java.io.InputStream in=Fixture.class.getResourceAsStream("/fixture.txt")) {
   return Value.get() + "-one-" + new String(in.readAllBytes(), "UTF-8");
  }
 }
}""")
    resource = write("lib/src/test/resources/fixture.txt", "X")
    expected = write("expected.txt", "prod-one-X")
    app = write("app/src/main/java/app/App.java", """package app;
public class App {
 public static String value(){return lib.Value.get()+"-A";}
 public static void main(String[] args) throws Exception {
  try { Class.forName("lib.Fixture"); throw new AssertionError("fixture leaked"); }
  catch(ClassNotFoundException expected) {}
  com.sun.net.httpserver.HttpServer s = com.sun.net.httpserver.HttpServer.create(
    new java.net.InetSocketAddress("127.0.0.1", Integer.parseInt(args[0])),0);
  s.createContext("/", e->{ byte[] b=value().getBytes("UTF-8"); e.sendResponseHeaders(200,b.length);
    e.getResponseBody().write(b); e.close(); }); s.start();
 }
}""")
    write("app/src/test/java/app/AppTest.java", """package app;
public class AppTest {
 @org.junit.Test public void check() throws Exception {
  org.junit.Assert.assertSame(lib.Value.class.getModule(), lib.Fixture.class.getModule());
  org.junit.Assert.assertEquals(java.nio.file.Files.readString(java.nio.file.Paths.get(EXPECT)),lib.Fixture.read());
  org.junit.Assert.assertNull(ClassLoader.getSystemResource("privatefixture/Excluded.class"));
 }
}""".replace("EXPECT", json.dumps(str(expected))))
    env = dict(os.environ, JAVA_HOME=home, PATH=str(Path(home)/"bin")+os.pathsep+os.environ["PATH"],
               XDG_CACHE_HOME=str(tmp_path/"cache"), MAVEN_ARGS="--offline")
    if os.name == "nt":
        env["LOCALAPPDATA"] = env["XDG_CACHE_HOME"]
    oracle = tmp_path / "native"
    shutil.copytree(root, oracle)
    native = subprocess.run(["mvn", "-o", "-B", "-pl", "app", "-am", "package" if filtered else "test"], cwd=oracle,
                            env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=180)
    assert native.returncode == 0 and "Tests run: 1, Failures: 0" in native.stdout, native.stdout[-4000:]

    count = root / "lib/target/main-count"
    port = reserve_local_port()
    common = dict(project_path=str(root / "app"), build_java_home=home, java_home=home, timeout=30)
    def http():
        with urlopen(f"http://127.0.0.1:{port}/", timeout=5) as response:
            return response.read().decode()

    async def run():
        for reopen in (False, True):
            with (tmp_path / "log").open("a") as log:
                async with open_mcp_session(log, environment=env) as session:
                    async def call(tool, **args):
                        return await call_workflow(session, tool, args, tmp_path / "calls.jsonl")
                    async def test():
                        result = await call("java_fast_test", **common, tests=["app.AppTest"])
                        assert result.get("passed") and not result.get("compile_backend"), result
                        return result
                    first = await test()
                    if reopen:
                        assert first["compiled_source_count"] == 0
                        assert count.read_text() == "xx"
                        return
                    assert (await test())["compiled_source_count"] == 0
                    assert count.read_text() == "x"
                    try:
                        started = await call("java_application", **common, action="launch", main_class="app.App",
                                             app_args=[str(port)], ready_port=port, jdwp_port=reserve_local_port())
                        assert started.get("ok") and http() == "prod-A", started
                        app.write_text(app.read_text().replace("-A", "-B"))
                        edited = await test()
                        assert edited["compiled_source_count"] == 1 and "bootstrap_ms" not in edited
                        assert http() == "prod-A"
                        updated = await call("java_application", action="restart", timeout=30)
                        assert updated.get("apply_method") == "hotswap" and http() == "prod-B", updated
                        helper.write_text(helper.read_text().replace("-one-", "-two-"))
                        expected.write_text("prod-two-X")
                        await test()
                        resource.write_text("Y")
                        expected.write_text("prod-two-Y")
                        await test()
                        saved = helper.read_text()
                        helper.unlink()
                        failed = await call("java_fast_test", **common, tests=["app.AppTest"])
                        assert not failed["ok"] and http() == "prod-B", failed
                        helper.write_text(saved)
                        await test()
                        assert count.read_text() == "x"
                        library.write_text(library.read_text().replace("prod", "next"))
                        expected.write_text("next-two-Y")
                        await test()
                        restarted = await call("java_application", action="restart", hotswap=False, timeout=30)
                        assert restarted.get("ok") and http() == "next-B", restarted
                        assert count.read_text() == "xx"
                        assert (await test())["compiled_source_count"] == 0
                    finally:
                        await session.call_tool("java_application", {"action": "stop"})

    anyio.run(run)
