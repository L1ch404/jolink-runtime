"""Test real Maven post goals, including restoring an empty index after edits."""
import os
from pathlib import Path
from urllib.request import urlopen

import anyio
import pytest
from java_support import call_workflow, open_mcp_session, require_real_mcp_java_e2e, reserve_local_port
from test_mcp_runtime_preparation import make_test_project


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("sisu", [True, False], ids=["sisu", "plexus"])
def test_post_metadata_is_visible_and_reused_across_edits(tmp_path, sisu):
    require_real_mcp_java_e2e()
    java = os.environ.get("JOLINK_TEST_JAVA17_HOME")
    if not java:
        pytest.skip("JDK 17 required")
    group, artifact, version, goal = (
        ("org.eclipse.sisu", "sisu-maven-plugin", "1.1.0", "test-index") if sisu else
        ("org.codehaus.plexus", "plexus-component-metadata", "2.2.0", "generate-test-metadata")
    )
    if not (Path.home() / ".m2/repository" / group.replace(".", "/") / artifact / version /
            f"{artifact}-{version}.jar").is_file():
        pytest.skip(f"Local {artifact} required for offline test")
    port = reserve_local_port()
    root = make_test_project(tmp_path, port)
    pom = root / "pom.xml"
    pom.write_text(pom.read_text().replace("</dependencies>", """
<dependency><groupId>javax.inject</groupId><artifactId>javax.inject</artifactId><version>1</version></dependency>
</dependencies>""").replace("</plugins>", f"""
<plugin><groupId>{group}</groupId><artifactId>{artifact}</artifactId><version>{version}</version>
<executions><execution><id>discover</id><goals><goal>{goal}</goal></goals></execution></executions>
</plugin></plugins>"""))
    cache = tmp_path / "cache"
    env = {**os.environ, "JAVA_HOME": java, "MAVEN_ARGS": "--offline",
           "XDG_CACHE_HOME": str(cache), "JOLINK_LOG_LEVEL": "INFO"}
    if os.name == "nt":
        env["LOCALAPPDATA"] = str(cache)
    common = dict(project_path=str(root), java_home=java, build_java_home=java, timeout=30)
    main = root / "src/main/java/example/App.java"
    test = root / "src/test/java/example/ReadyTest.java"
    component = test.with_name("Demo.java")
    expectation = root / "expected"
    resource = "META-INF/sisu/javax.inject.Named" if sisu else "META-INF/plexus/components.xml"
    metadata = ('@javax.inject.Named("demo")' if sisu else
                '/** @plexus.component role="java.lang.Runnable" role-hint="example" */')
    plain = """package example;
 /** No component */
 public class Demo implements Runnable {
    public void run() {}
    public String value(){return "alpha";}
 }"""
    annotated = plain.replace("/** No component */", metadata)
    test.write_text("""package example;
import java.io.*;
import java.net.URL;
import java.nio.file.*;
import java.util.*;
public class ReadyTest {
 @org.junit.Test public void check() throws Exception {
  List<String> expected=Files.readAllLines(Paths.get("expected"));
  List<URL> entries=Collections.list(getClass().getClassLoader().getResources("RESOURCE"));
  org.junit.Assert.assertEquals(entries.toString(),expected.isEmpty()?0:1, entries.size());
  if(entries.isEmpty()) return;
  try(Scanner in = new Scanner(entries.get(0).openStream(),"UTF-8").useDelimiter("\\\\A")){
   String text=in.next();
   for(String value:expected) org.junit.Assert.assertTrue(text,text.contains(value));
  }
 }
}""".replace("RESOURCE",resource))

    def http():
        with urlopen(f"http://127.0.0.1:{port}/",timeout=5) as response:
            return response.read()

    async def scenario(reopen):
        with (tmp_path / "mcp.log").open("a") as log:
            async with open_mcp_session(log, environment=env) as session:
                async def call(tool, **args):
                    return await call_workflow(session, tool, args, tmp_path / "calls.jsonl")

                async def check(run_post, *names):
                    expectation.write_text("\n".join(names))
                    result = await call("java_fast_test", tests=["example.ReadyTest"], **common)
                    assert result.get("passed") and not result.get("compile_backend"), result
                    assert ("post_test_ms" in result) == run_post, result
                    return result

                async def move_plexus_tags():
                    # Same comments in the same order, same class / field names.
                    # Only the declaration owning each tag changes.
                    def write(owner, field):
                        tag = '/** @plexus.requirement role="java.lang.Runnable" */'
                        lines = ["package example;"]
                        for name in ("First", "Second"):
                            lines.append(metadata if name == owner else "")
                            lines.append(f"class {name} implements Runnable {{")
                            for member in ("left", "right"):
                                lines.append(tag if (name, member) == (owner, field) else "")
                                lines.append(f"  Runnable {member};")
                            lines.append("  public void run() {} }")
                        component.write_text("\n".join(lines))

                    for owner, field in (("First", "left"), ("Second", "left"), ("Second", "right")):
                        write(owner, field)
                        expected = (f"<implementation>example.{owner}</implementation>",
                                    f"<field-name>{field}</field-name>")
                        result = await check(True, *expected)
                        assert result["compiled_source_count"] == 1
                        assert (await check(False, *expected))["compiled_source_count"] == 0

                if reopen:
                    names = () if sisu else ("example.Second", "<field-name>right</field-name>")
                    assert (await check(False, *names))["compiled_source_count"] == 0
                    return
                component.write_text(plain)
                await check(True)
                await check(False)
                component.write_text(annotated)
                await check(True, "example.Demo")
                component.write_text(annotated.replace("alpha", "beta"))
                await check(False, "example.Demo")
                other = root / "src/test/resources/unrelated.txt"
                other.parent.mkdir(parents=True, exist_ok=True)
                other.write_text("unrelated")
                await check(False, "example.Demo")
                try:
                    app = await call("java_application", action="launch", main_class="example.App",
                                     ready_port=port, jdwp_port=reserve_local_port(), **common)
                    assert app.get("startup_state") == "ready" and http() == b"42", app
                    main.write_text(main.read_text().replace('"42"', '"43"'))
                    await check(False, "example.Demo")
                    assert http() == b"42"
                    updated = await call("java_application", action="restart", timeout=30)
                    assert updated.get("ok") and http() == b"43", updated
                    if not sisu:
                        await move_plexus_tags()
                        assert http() == b"43"
                        main.write_text(main.read_text().replace('"43"', '"44"'))
                        await check(False, "example.Second", "<field-name>right</field-name>")
                        assert http() == b"43"
                        updated = await call("java_application", action="restart", hotswap=False, timeout=30)
                        assert updated.get("apply_method") == "restart" and http() == b"44", updated
                        component.write_text(annotated)
                        await check(True, "example.Demo")
                finally:
                    await session.call_tool("java_application", {"action": "stop"})

                output = next(cache.rglob("post-test/*/resources/" + resource))
                output.unlink()
                assert (await check(True, "example.Demo"))["compiled_source_count"] == 0
                hand = root / "src/test/resources" / (resource if sisu else "META-INF/plexus/extra.xml")
                hand.parent.mkdir(parents=True, exist_ok=True)
                hand.write_text("example.Other\n" if sisu else
                                "<component-set><components><component><role>other</role>"
                                "<implementation>example.Other</implementation></component></components></component-set>")
                await check(True, "example.Demo", "example.Other")
                hand.unlink()
                await check(True, "example.Demo")
                component.write_text(plain)
                await check(True)
                if sisu:
                    # A qualifier can change without recompiling the annotated class.
                    marker = component.with_name("Marker.java")
                    marker.write_text("package example; public @interface Marker {}")
                    component.write_text(plain.replace("/** No component */", "@Marker"))
                    await check(True)
                    marker.write_text("package example; @javax.inject.Qualifier public @interface Marker {}")
                    await check(True, "example.Demo")
                    component.write_text(annotated.replace("public class", "public abstract class"))
                    await check(True)
                component.write_text(annotated)
                await check(True, "example.Demo")
                component.unlink()
                await check(True)
                await check(False)
                if not sisu:
                    await move_plexus_tags()
    anyio.run(scenario, False)
    anyio.run(scenario, True)
