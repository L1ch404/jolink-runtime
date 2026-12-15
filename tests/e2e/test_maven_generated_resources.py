"""Run a Maven plugin's own tests and app against JDT classes + fresh Maven metadata."""
import os
import shutil
import subprocess
from pathlib import Path
from urllib.request import urlopen

import anyio
import pytest

from java_support import call_workflow, open_mcp_session, require_real_mcp_java_e2e, reserve_local_port
from test_mcp_runtime_preparation import make_test_project


@pytest.mark.mcp_java_e2e
def test_plugin_resources_descriptor_and_settings_survive_restart(tmp_path):
    require_real_mcp_java_e2e()
    home = os.environ.get("JOLINK_TEST_JAVA17_HOME")
    if not home:
        pytest.skip("JDK 17 required")
    port = reserve_local_port()
    root = make_test_project(tmp_path, port)
    settings = tmp_path / "custom settings.xml"
    settings.write_text("<settings/>")
    pom = root / "pom.xml"
    pom.write_text(pom.read_text().replace("<artifactId>preparation</artifactId>",
        "<artifactId>fixture-maven-plugin</artifactId><packaging>maven-plugin</packaging>")
        .replace("</dependencies>", """
<dependency><groupId>org.apache.maven</groupId><artifactId>maven-plugin-api</artifactId>
<version>3.3.9</version><scope>provided</scope></dependency>
<dependency><groupId>org.apache.maven.plugin-tools</groupId><artifactId>maven-plugin-annotations</artifactId>
<version>3.11.0</version><scope>provided</scope></dependency></dependencies>""")
        .replace("</plugins>", """
<plugin><artifactId>maven-plugin-plugin</artifactId><version>3.11.0</version></plugin>
<plugin><artifactId>maven-antrun-plugin</artifactId><version>3.2.0</version>
<executions>
<execution><id>main-info</id><phase>process-resources</phase><goals><goal>run</goal></goals>
<configuration><target><copy file="${project.basedir}/message" tofile="${project.build.outputDirectory}/generated/name.txt"/></target></configuration></execution>
<execution><id>test-info</id><phase>process-test-resources</phase><goals><goal>run</goal></goals>
<configuration><target><echo file="${project.build.testOutputDirectory}/generated/check.txt">test</echo></target></configuration></execution>
</executions></plugin>
<plugin><groupId>io.takari.maven.plugins</groupId><artifactId>takari-lifecycle-plugin</artifactId><version>2.0.7</version>
<executions><execution><phase>process-test-resources</phase><goals><goal>testProperties</goal></goals></execution></executions></plugin>
</plugins>"""))
    main = root / "src/main/java/example/App.java"
    mojo = main.with_name("Emit.java")
    original = '''package example;
import org.apache.maven.plugin.AbstractMojo;
import org.apache.maven.plugins.annotations.Mojo;
/** Initial description */
@Mojo(name="alpha")
public class Emit extends AbstractMojo { public void execute(){getLog().info("body");} }
'''
    mojo.write_text(original)
    main.write_text(main.read_text().replace("public static void main", """
 static String resource(String name) throws Exception {
   try(java.io.InputStream input=App.class.getResourceAsStream("/"+name)){
     return new java.util.Scanner(input,"UTF-8").useDelimiter("\\\\A").next().trim();
   }
 }
 public static String evidence() throws Exception {
   String xml=resource("META-INF/maven/plugin.xml");
   String goal=xml.contains("<goal>alpha</goal>")?"A":xml.contains("<goal>beta</goal>")?"B":"?";
   return resource("generated/name.txt")+goal+(xml.contains("New description")?"2":"1");
 }
 public static void main""").replace('byte[] b="42".getBytes("UTF-8");',
    'byte[] b;try{b=evidence().getBytes("UTF-8");}catch(Exception x){throw new java.io.IOException(x);}'))
    test = root / "src/test/java/example/ReadyTest.java"
    test.write_text('''package example;
import static org.junit.Assert.*;
public class ReadyTest {
 @org.junit.Test public void ready() throws Exception {
    java.util.Properties props=new java.util.Properties();
    try(java.io.InputStream in=getClass().getResourceAsStream("/test.properties")) { props.load(in); }
    assertEquals(new java.io.File("..","custom settings.xml").getCanonicalFile(),
                 new java.io.File(props.getProperty("userSettingsFile")).getCanonicalFile());
    assertEquals("test",App.resource("generated/check.txt"));
    assertEquals(new java.util.Scanner(new java.io.File("expected")).next(), App.evidence());
    assertNull(getClass().getResource("/stale.txt"));
 }
}''')
    expected = root / "expected"
    expected.write_text("helloA1")
    # Ant skips copying this file if a different consumer has already prepared it.
    (root / "message").write_text("hello")
    env = dict(os.environ, JAVA_HOME=home, PATH=str(Path(home)/"bin")+os.pathsep+os.environ["PATH"],
               MAVEN_ARGS="--offline", XDG_CACHE_HOME=str(tmp_path/"cache"), JOLINK_LOG_LEVEL="INFO")
    if os.name == "nt":
        env["LOCALAPPDATA"] = env["XDG_CACHE_HOME"]
    oracle = tmp_path / "oracle"
    shutil.copytree(root, oracle)
    native = subprocess.run(["mvn", "-B", "-s", str(settings), "test"], env=env, cwd=oracle,
                            text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=150)
    assert native.returncode == 0 and "Tests run: 1, Failures: 0" in native.stdout, native.stdout[-2500:]
    stale = root / "target/classes/stale.txt"
    stale.parent.mkdir(parents=True)
    stale.write_text("old")
    common = dict(project_path=str(root), maven_settings=str(settings), build_java_home=home,
                  java_home=home, timeout=30)

    def http():
        with urlopen(f"http://127.0.0.1:{port}/", timeout=5) as response:
            return response.read().decode()

    async def scenario():
        for reopened in (False, True):
            with (tmp_path / "mcp.log").open("a") as log:
                async with open_mcp_session(log, environment=env) as session:
                    async def check(post):
                        result = await call_workflow(session, "java_fast_test", dict(common, tests=["example.ReadyTest"]))
                        assert result.get("passed") and not result.get("compile_backend"), result
                        assert ("post_test_ms" in result) == post, result
                        return result

                    await check(not reopened)
                    assert (await check(False))["compiled_source_count"] == 0
                    try:
                        app = await call_workflow(session, "java_application", dict(
                            common, action="launch", main_class="example.App", jdwp_port=reserve_local_port(), ready_port=port))
                        assert app.get("startup_state") == "ready", app
                        assert http() == expected.read_text()
                        if reopened:
                            # A lost descriptor must be regenerated even without source edits.
                            metadata = next((tmp_path / "cache/").rglob("fast-test/*/workspace/*/post-test/*/main-resources/META-INF/maven/plugin.xml"))
                            metadata.unlink()
                            assert (await check(True))["compiled_source_count"] == 0
                            prior = http()
                            valid = mojo.read_text()
                            mojo.write_text(valid.replace('@Mojo(name="beta")', ''))
                            for action in ("run", "run", "restart"):
                                if action == "run":
                                    failed = await call_workflow(session, "java_fast_test",
                                        dict(common, tests=["example.ReadyTest"]))
                                else:
                                    failed = await call_workflow(session, "java_application",
                                        dict(action=action, hotswap=False, timeout=30))
                                assert not failed.get("ok") and failed.get("error_code") == "MAVEN_PLUGIN_DESCRIPTOR_FAILED", failed
                                assert http() == prior
                            mojo.write_text(valid)
                            await check(True)
                            restored = await call_workflow(session, "java_application",
                                dict(action="restart", hotswap=False, timeout=30))
                            assert restored.get("ok") and http() == prior, restored
                            # Removing the goal must retire its old file, not the unrelated native output.
                            pom.write_text(pom.read_text().replace(
                                '<echo file="${project.build.testOutputDirectory}/generated/check.txt">test</echo>', ''))
                            test.write_text(test.read_text().replace(
                                'assertEquals("test",App.resource("generated/check.txt"));',
                                'assertNull(getClass().getResource("/generated/check.txt"));'))
                            await check(True)
                            assert http() == prior
                            continue
                        mojo.write_text(original.replace("body", "new body"))
                        assert (await check(False))["compiled_source_count"] == 1
                        test.write_text(test.read_text().replace("public class ReadyTest {", "public class ReadyTest { int extra;"))
                        assert (await check(False))["compiled_source_count"] == 1
                        for text, value in ((original.replace("alpha", "beta"), "helloB1"),
                                            (original.replace("alpha", "beta").replace("Initial", "New"), "helloB2")):
                            prior = http()
                            mojo.write_text(text)
                            expected.write_text(value)
                            await check(True)
                            assert http() == prior
                            updated = await call_workflow(session, "java_application",
                                dict(action="restart", hotswap=False, timeout=30))
                            assert updated.get("ok"), updated
                            assert http() == value
                    finally:
                        await session.call_tool("java_application", {"action":"stop"})
    anyio.run(scenario)
    assert stale.read_text() == "old"
