"""A local Maven plugin or a plugin dependency must exist before planning the consumer."""
import os
from pathlib import Path
import shutil
import subprocess
from urllib.request import urlopen

import anyio
import pytest

from java_support import call_workflow, open_mcp_session, require_real_mcp_java_e2e, reserve_local_port


def _reactor(root, dependency):
    def write(name, text):
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p

    coords = "<groupId>example.local</groupId><artifactId>parent</artifactId><version>1-SNAPSHOT</version>"
    header = '<project><modelVersion>4.0.0</modelVersion>'
    child = header + '<parent>' + coords + '</parent>'
    lib = '<groupId>example.local</groupId><artifactId>helper</artifactId><version>1-SNAPSHOT</version>'
    tool = '<groupId>example.local</groupId><artifactId>code-maven-plugin</artifactId><version>1-SNAPSHOT</version>'
    write("pom.xml", header + coords + """<packaging>pom</packaging>
<modules><module>helper</module><module>plugin</module><module>app</module><module>unused</module></modules>
<properties><maven.compiler.release>11</maven.compiler.release><project.build.sourceEncoding>UTF-8</project.build.sourceEncoding></properties>
<build><pluginManagement><plugins>
<plugin><artifactId>maven-compiler-plugin</artifactId><version>3.13.0</version></plugin>
<plugin><artifactId>maven-plugin-plugin</artifactId><version>3.11.0</version></plugin>
<plugin><artifactId>maven-resources-plugin</artifactId><version>3.3.1</version></plugin>
<plugin><artifactId>maven-jar-plugin</artifactId><version>3.3.0</version></plugin>
<plugin><artifactId>maven-surefire-plugin</artifactId><version>3.2.5</version></plugin>
<plugin><artifactId>maven-install-plugin</artifactId><version>3.1.2</version></plugin>
<plugin><groupId>example.local</groupId><artifactId>unused-maven-plugin</artifactId><version>1-SNAPSHOT</version></plugin>
</plugins></pluginManagement></build></project>""")
    write("unused/pom.xml", child + "<artifactId>unused-maven-plugin</artifactId><packaging>maven-plugin</packaging></project>")
    write("unused/src/main/java/Missing.java", "not java")
    write("helper/pom.xml", child + """<artifactId>helper</artifactId>
<build><resources><resource><directory>definitions</directory></resource></resources></build></project>""")
    write("helper/definitions/increment", "0")
    helper = write("helper/src/main/java/tools/Helper.java", """package tools;
import java.nio.file.*;
public class Helper {
 public static void main(String[] args) throws Exception {
  Path file = Paths.get(args[0], "fixture", "Generated.java");
  Files.createDirectories(file.getParent());
  try (java.io.InputStream in = Helper.class.getResourceAsStream("/increment")) {
   int n = Integer.parseInt(new String(in.readAllBytes(), "UTF-8"));
   Files.writeString(file, "package fixture; public class Generated { public static int get(){return 10+"+args[1]+"+"+n+";} }");
  }
 }
}""")
    write("plugin/pom.xml", child + """<artifactId>code-maven-plugin</artifactId><packaging>maven-plugin</packaging>
<dependencies><dependency>""" + lib + """</dependency>
<dependency><groupId>org.apache.maven</groupId><artifactId>maven-plugin-api</artifactId><version>3.3.9</version><scope>provided</scope></dependency>
<dependency><groupId>org.apache.maven.plugin-tools</groupId><artifactId>maven-plugin-annotations</artifactId><version>3.11.0</version><scope>provided</scope></dependency>
</dependencies></project>""")
    plugin = write("plugin/src/main/java/tools/Generate.java", """package tools;
import org.apache.maven.plugin.AbstractMojo;
import org.apache.maven.plugin.MojoExecutionException;
import org.apache.maven.plugins.annotations.*;
@Mojo(name="emit",defaultPhase=LifecyclePhase.GENERATE_SOURCES)
public class Generate extends AbstractMojo {
 @Parameter(defaultValue="${project.build.directory}/generated") java.io.File output;
 public void execute() throws MojoExecutionException {
  try { Helper.main(new String[]{output.getPath(), "1"}); }
  catch(Exception e){ throw new MojoExecutionException("failed", e); }
 }
}""")
    if dependency:
        goal = """<groupId>org.codehaus.mojo</groupId><artifactId>exec-maven-plugin</artifactId><version>3.8.0</version>
<dependencies><dependency>""" + lib + """</dependency></dependencies>
<executions><execution><phase>generate-sources</phase><goals><goal>java</goal></goals>
<configuration><mainClass>tools.Helper</mainClass><includePluginDependencies>true</includePluginDependencies>
<includeProjectDependencies>false</includeProjectDependencies>
<arguments><argument>${project.build.directory}/generated</argument><argument>1</argument></arguments>
</configuration></execution></executions>"""
    else:
        goal = tool + '<executions><execution><goals><goal>emit</goal></goals></execution></executions>'
    write("app/pom.xml", child + """<artifactId>app</artifactId>
<dependencies><dependency><groupId>junit</groupId><artifactId>junit</artifactId><version>4.13.2</version><scope>test</scope></dependency></dependencies>
<build><plugins><plugin>""" + goal + """</plugin>
<plugin><groupId>org.codehaus.mojo</groupId><artifactId>build-helper-maven-plugin</artifactId><version>3.6.1</version>
<executions><execution><phase>generate-sources</phase><goals><goal>add-source</goal></goals>
<configuration><sources><source>${project.build.directory}/generated</source></sources></configuration>
</execution></executions></plugin></plugins></build></project>""")
    app = write("app/src/main/java/fixture/App.java", """package fixture;
public class App {
 public static int value() { return Generated.get() + 0; }
 public static void main(String[] args) throws Exception {
  try { Class.forName("tools.Helper"); throw new AssertionError("plugin class leaked"); }
  catch (ClassNotFoundException expected) {}
  com.sun.net.httpserver.HttpServer server = com.sun.net.httpserver.HttpServer.create(
      new java.net.InetSocketAddress("127.0.0.1",Integer.parseInt(args[0])),0);
  server.createContext("/", e->{byte[] b=String.valueOf(value()).getBytes("UTF-8");
   e.sendResponseHeaders(200,b.length); e.getResponseBody().write(b); e.close();});
  server.start();
 }
}""")
    if not dependency:
        # The separate post-processing JVM also needs the local plugin to plan the build.
        pom = root / "app/pom.xml"
        pom.write_text(pom.read_text().replace("</plugins>", """<plugin>
<artifactId>maven-resources-plugin</artifactId><executions>
<execution><id>stage</id><phase>process-test-classes</phase><goals><goal>copy-resources</goal></goals>
<configuration><outputDirectory>${project.build.testOutputDirectory}/copy</outputDirectory>
<resources><resource><directory>${project.build.outputDirectory}</directory></resource></resources></configuration>
</execution></executions></plugin></plugins>"""))
    expected = write("app/expected", "11")
    write("app/src/test/java/fixture/AppTest.java", """package fixture;
public class AppTest {
 @org.junit.Test public void current() throws Exception {
  org.junit.Assert.assertEquals(java.nio.file.Files.readString(java.nio.file.Paths.get("expected")), String.valueOf(App.value()));
  try { Class.forName("tools.Helper"); org.junit.Assert.fail(); } catch(ClassNotFoundException expected) {}
 }
}""")
    return helper, plugin, app, expected


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("dependency", [False, True], ids=["plugin", "plugin-dependency"])
def test_build_plugin_is_prepared_once_and_refreshed_by_source(tmp_path, dependency):
    require_real_mcp_java_e2e()
    home = os.environ.get("JOLINK_TEST_JAVA17_HOME")
    if not home:
        pytest.skip("JDK 17 required")
    root = tmp_path / "local reactor"
    helper, plugin, app, expected = _reactor(root, dependency)
    env = dict(os.environ, JAVA_HOME=home, PATH=str(Path(home)/"bin")+os.pathsep+os.environ["PATH"],
               MAVEN_ARGS="--offline", JOLINK_LOG_LEVEL="INFO", XDG_CACHE_HOME=str(tmp_path / "cache"))
    if os.name == "nt":
        env["LOCALAPPDATA"] = env["XDG_CACHE_HOME"]
    oracle = tmp_path / "native"
    shutil.copytree(root, oracle)
    native = subprocess.run(["mvn", "-B", "-pl", "app", "-am", "test"], cwd=oracle, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=180)
    assert native.returncode == 0 and "Tests run: 1, Failures: 0" in native.stdout, native.stdout[-3000:]
    common = dict(project_path=str(root), build_java_home=home, java_home=home, timeout=30)
    port = reserve_local_port()

    def live():
        with urlopen(f"http://127.0.0.1:{port}/", timeout=5) as response:
            return response.read().decode()

    def builds():
        return (tmp_path / "log").read_text().count("maven.plugin.build projects=")

    async def run():
        for reopen in (False, True):
            with (tmp_path / "log").open("a") as log:
                async with open_mcp_session(log, environment=env) as session:
                    async def call(tool, **args):
                        return await call_workflow(session, tool, args, tmp_path / "calls.jsonl")

                    async def test():
                        r = await call("java_fast_test", **common, tests=["fixture.AppTest"])
                        assert r.get("passed") and not r.get("compile_backend"), r
                        return r

                    if reopen:
                        assert (await test())["compiled_source_count"] == 0
                        assert builds() == (3 if dependency else 4)
                        continue
                    try:
                        if not dependency:
                            assert "post_test_ms" in await test()
                        started = await call("java_application", **common, action="launch", main_class="fixture.App",
                                             app_args=[str(port)], ready_port=port, jdwp_port=reserve_local_port())
                        assert started.get("ok") and live() == "11", started
                        await test()
                        assert builds() == 1
                        assert not (root / "plugin/target").exists()
                        app.write_text(app.read_text().replace("+ 0", "+ 1"))
                        expected.write_text("12")
                        edited = await test()
                        assert edited["compiled_source_count"] == 1 and "bootstrap_ms" not in edited
                        assert live() == "11"
                        updated = await call("java_application", action="restart", timeout=30)
                        assert updated.get("apply_method") == "hotswap" and live() == "12", updated
                        assert builds() == 1
                        helper.write_text(helper.read_text().replace("10+", "20+"))
                        expected.write_text("22")
                        await test()
                        assert live() == "12"
                        updated = await call("java_application", action="restart", hotswap=False, timeout=30)
                        assert updated.get("ok") and live() == "22", updated
                        assert builds() == 2
                        if dependency:
                            (root / "helper/definitions/increment").write_text("5")
                            expected.write_text("27")
                            await test()
                            assert live() == "22"
                            await call("java_application", action="restart", hotswap=False, timeout=30)
                            assert live() == "27" and builds() == 3
                        else:
                            original = plugin.read_text()
                            plugin.write_text("not Java")
                            broken = await call("java_fast_test", **common, tests=["fixture.AppTest"])
                            assert broken.get("error_code") == "MAVEN_PLUGIN_BOOTSTRAP_FAILED", broken
                            assert "runner_ms" not in broken and live() == "22"
                            plugin.write_text(original.replace('"1"', '"2"'))
                            expected.write_text("23")
                            updated = await call("java_application", action="restart", hotswap=False, timeout=30)
                            assert updated.get("ok") and live() == "23", updated
                            await test()
                            assert builds() == 4
                    finally:
                        await session.call_tool("java_application", {"action":"stop"})

    anyio.run(run)


@pytest.mark.mcp_java_e2e
def test_inactive_plugin_does_not_bootstrap(tmp_path):
    require_real_mcp_java_e2e()
    home = os.environ.get("JOLINK_TEST_JAVA17_HOME")
    if not home:
        pytest.skip("JDK 17 required")
    root = tmp_path / "unused"
    _, plugin, _, _ = _reactor(root, False)
    plugin.write_text("must not be compiled")
    pom = root / "app/pom.xml"
    pom.write_text(pom.read_text().replace("<goals><goal>emit", "<phase>verify</phase><goals><goal>emit"))
    (root / "app/src/main/java/fixture/Generated.java").write_text(
        "package fixture; class Generated {static int get(){return 11;}}")
    env = dict(os.environ, JAVA_HOME=home, PATH=str(Path(home)/"bin")+os.pathsep+os.environ["PATH"],
               MAVEN_ARGS="--offline", JOLINK_LOG_LEVEL="INFO", XDG_CACHE_HOME=str(tmp_path / "cache"))
    if os.name == "nt":
        env["LOCALAPPDATA"] = env["XDG_CACHE_HOME"]

    async def run():
        with (tmp_path / "log").open("w") as log:
            async with open_mcp_session(log, environment=env) as session:
                result = await call_workflow(session, "java_fast_test", dict(
                    project_path=str(root / "app"), tests=["fixture.AppTest"], timeout=30))
                assert result.get("passed"), result
        assert "maven.plugin.build" not in (tmp_path / "log").read_text()

    anyio.run(run)
