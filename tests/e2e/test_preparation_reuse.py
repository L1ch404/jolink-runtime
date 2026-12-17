"""Preparation outputs must not invalidate their own warm compiler/launch model."""
import json
import os
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

import anyio
import pytest

from java_support import call_workflow, open_mcp_session, require_real_mcp_java_e2e, reserve_local_port
from test_build_configuration_mcp import project_fixture


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("mode", ["maven", "maven-custom-build", "gradle-side-effect", "gradle-resource-first",
                                  "gradle-native-resources", "gradle-included-generator", "gradle-source-tree",
                                  "gradle-task-only"])
def test_preparation_reuse_edits_recovery_and_restart_arguments(tmp_path, mode):
    require_real_mcp_java_e2e()
    home = os.environ.get("JOLINK_TEST_JAVA17_HOME")
    if not home:
        pytest.skip("JDK 17 is required")
    system = "maven" if mode.startswith("maven") else "gradle"
    root, _, config, source, port = project_fixture(tmp_path, system, False)
    expected = tmp_path / "expected.txt"
    expected.write_text("A")
    expected_revision = tmp_path / "revision.txt"
    expected_revision.write_text("1")
    source.write_text('''package example;
public class App {
 public static String value() throws Exception {
  try (java.io.InputStream in=App.class.getResourceAsStream("/value.txt")) {
   String text=new String(in.readAllBytes(),java.nio.charset.StandardCharsets.UTF_8).trim();
   return GENERATOR + "/" + text;
  }
 }
 public static int revision(){return 1;}
 public static void main(String[] args)throws Exception {
  final String label=args.length==0?"empty":args[0];
  com.sun.net.httpserver.HttpServer s=com.sun.net.httpserver.HttpServer.create(new java.net.InetSocketAddress("127.0.0.1",PORT),0);
  s.createContext("/",e->{try {byte[] b=(value()+"|"+label+"|"+System.getProperty("diag","none")+"|"+revision()).getBytes("UTF-8");
   e.sendResponseHeaders(200,b.length);e.getResponseBody().write(b);e.close();}catch(Exception x){throw new RuntimeException(x);}});s.start();
 }
}'''.replace("PORT", str(port)).replace("GENERATOR", "text" if system == "maven" else "Generated.value()"))
    test = root / "src/test/java/example/ReadyTest.java"
    test.write_text('''package example;
public class ReadyTest { @org.junit.Test public void value() throws Exception {
 String expected=new String(java.nio.file.Files.readAllBytes(java.nio.file.Paths.get(EXPECTED)),"UTF-8").trim();
 org.junit.Assert.assertEquals(expected+"/"+expected,App.value());
 org.junit.Assert.assertEquals(Integer.parseInt(new String(java.nio.file.Files.readAllBytes(java.nio.file.Paths.get(REVISION)),"UTF-8")),App.revision());
}}'''.replace("EXPECTED", json.dumps(str(expected))).replace("REVISION", json.dumps(str(expected_revision))))

    if system == "maven":
        build = root / ("build outputs" if mode == "maven-custom-build" else "target")
        input_file = build / "schema/value.txt"
        input_file.parent.mkdir(parents=True)
        input_file.write_text("A")
        config.write_text(config.read_text().replace("<properties>","<properties><maven.compiler.release>17</maven.compiler.release>")
            .replace("<version>3.13.0</version>", "<version>3.16.0</version><configuration><implicit>none</implicit></configuration>")
            .replace("<directory>${resource.folder}</directory>","<directory>${project.build.directory}/prepared</directory>")
            .replace("</plugins>", '''<plugin><artifactId>maven-dependency-plugin</artifactId><version>3.6.1</version>
<executions><execution><id>copy-into-build-root</id><phase>generate-resources</phase><goals><goal>copy</goal></goals><configuration>
<artifactItems><artifactItem><groupId>junit</groupId><artifactId>junit</artifactId><version>4.13.2</version></artifactItem></artifactItems>
<outputDirectory>${project.build.directory}</outputDirectory></configuration></execution></executions></plugin>
<plugin><artifactId>maven-antrun-plugin</artifactId><version>3.2.0</version><executions><execution><id>prepare-data</id>
<phase>generate-resources</phase><goals><goal>run</goal></goals><configuration><target>
<copy file="${project.build.directory}/schema/value.txt" tofile="${project.build.directory}/prepared/value.txt" overwrite="true"/>
</target></configuration></execution></executions></plugin></plugins>'''))
        if mode == "maven-custom-build":
            config.write_text(config.read_text().replace("<build>", "<build><directory>build outputs</directory>"))
    else:
        resource_first = mode in {"gradle-resource-first", "gradle-native-resources"}
        included = mode == "gradle-included-generator"
        producer = tmp_path/"producer" if included else root
        producer.mkdir(exist_ok=True)
        input_file = producer / ("src/main/resources/value.txt" if resource_first else "schema/value.txt")
        input_file.parent.mkdir(parents=True, exist_ok=True)
        input_file.write_text("A")
        (producer/"src/main/resources").mkdir(parents=True, exist_ok=True)
        consumer = config.read_text().replace("sourceCompatibility='8'; targetCompatibility='8'", "sourceCompatibility='17'; targetCompatibility='17'")\
            .replace("sourceSets.main.resources.srcDirs=['resourcesA']", "sourceSets.main.resources.srcDirs=['src/main/resources']")
        generator = ('''
def generated=layout.buildDirectory.dir('generated/source')
sourceSets.main.java.srcDir(generated)
def generate=tasks.register('prepareTypes') {
 INPUT
 outputs.dir(generated)
 doFirst { logger.lifecycle('GENERATOR_EXECUTED') }
 doLast {
  def value=ORIGIN.text.trim()
  if(value=='broken') throw new GradleException('invalid schema')
  def output=generated.get().file('example/Generated.java').asFile
  output.parentFile.mkdirs()
  output.text='package example; public class Generated { public static String value(){return "'+value+'";} }'
  SIDE_EFFECT
 }
}
compileJava.dependsOn(generate)
'''.replace("INPUT", "dependsOn processResources; inputs.file(layout.buildDirectory.file('resources/main/value.txt'))"
            if resource_first else "inputs.files(fileTree('schema') { include '**/*.txt'; exclude 'ignored/**' })")
            .replace("ORIGIN", "layout.buildDirectory.file('resources/main/value.txt').get().asFile" if resource_first else "file('schema/value.txt')")
            .replace("SIDE_EFFECT", "" if resource_first else "file('src/main/resources/value.txt').text=value"))
        if mode == "gradle-task-only":
            generator = generator.replace("sourceSets.main.java.srcDir(generated)", "").replace(
                "output.parentFile.mkdirs()", """output.parentFile.mkdirs()
  new File(output.parentFile, 'Input.jj').text='not a Java source'
  new File(output.parentFile, 'Unused.java').text='excluded by both tasks'""")
            generator += """
def shared = fileTree(generated) { exclude '**/Unused.java' }
compileJava.source(shared)
compileTestJava.source(shared)
compileTestJava.dependsOn(generate)
"""
        if mode == "gradle-native-resources":
            # A native classes task can publish metadata after processResources.
            # Record every Gradle invocation, including probes and UP-TO-DATE builds.
            generator += """
compileJava.doLast { logger.lifecycle('custom compiler action') }
classes.doLast {
 def receipt = layout.buildDirectory.file('resources/main/META-INF/receipt.txt').get().asFile
 receipt.parentFile.mkdirs()
 receipt.text = UUID.randomUUID().toString()
}
gradle.taskGraph.whenReady { graph -> file(EVENTS).append(graph.allTasks*.name.join(',') + '\\n') }
""".replace("EVENTS", json.dumps((tmp_path / "gradle-tasks.log").as_posix()))
        if mode == "gradle-source-tree":
            generator = generator.replace("layout.buildDirectory.dir('generated/source')", "layout.projectDirectory.dir('src/main/java')")\
                .replace("outputs.dir(generated)", "outputs.file(generated.file('example/Generated.java'))")\
                .replace("generated.get().file", "generated.file")
        if included:
            settings = root/"settings.gradle"
            settings.write_text(settings.read_text()+"\nincludeBuild('../producer') { name='generated-library' }\n")
            (producer/"settings.gradle").write_text("rootProject.name='producer'\n")
            (producer/"build.gradle").write_text("plugins { id 'java-library' }; group='fixture'; version='1'\nsourceCompatibility='17'; targetCompatibility='17'\n"+generator)
            config.write_text(consumer+"\ndependencies { implementation 'fixture:producer:1' }\n")
        else:
            config.write_text(consumer+generator)

    env = {**os.environ, "JAVA_HOME":home, "PATH":home+"/bin"+os.pathsep+os.environ["PATH"],
           "XDG_CACHE_HOME":str(tmp_path/"cache"), "MAVEN_ARGS":"--offline", "GRADLE_ARGS":"--offline"}
    if os.name == "nt": env["LOCALAPPDATA"] = env["XDG_CACHE_HOME"]
    common = dict(project_path=str(root), java_home=home, build_java_home=home, timeout=30)
    def http():
        with build_opener(ProxyHandler({})).open(f"http://127.0.0.1:{port}/",timeout=5) as response:
            return response.read().decode()
    def compiler_records():
        records = {str(p):p.stat().st_mtime_ns for p in (tmp_path/"cache").rglob("native-state.json")}
        if mode == "gradle-native-resources":
            records["gradle"] = (tmp_path / "gradle-tasks.log").read_text()
        return records

    async def scenario():
        for reopen in (False, True):
            with (tmp_path/f"mcp-{reopen}.log").open("w") as log:
                async with open_mcp_session(log,environment=env) as session:
                    async def call(tool, **args):
                        return await call_workflow(session,tool,args,tmp_path/"calls.jsonl")
                    async def run_test():
                        result = await call("java_fast_test",**common,tests=["example.ReadyTest"])
                        assert result.get("passed") is True,result
                        return result
                    async def warm():
                        before = compiler_records()
                        result = await run_test()
                        assert result.get("compiled_source_count") == 0 and "compile_ms" not in result,result
                        assert compiler_records() == before
                    try:
                        if reopen:
                            before = compiler_records()
                            await warm()
                            r = await call("java_application",**common,action="launch",main_class="example.App",ready_port=port,jdwp_port=reserve_local_port())
                            assert r.get("ok") and http()=="B/B|empty|none|2",r
                            if mode == "gradle-native-resources":
                                assert compiler_records() == before
                            continue
                        launch_first = system == "gradle"
                        if not launch_first:
                            await run_test()
                            await warm()
                        r = await call("java_application",**common,action="launch",main_class="example.App",ready_port=port,
                                       jdwp_port=reserve_local_port(),app_args=["A"],vm_args=["-Ddiag=A"])
                        assert r.get("ok") and http()=="A/A|A|A|1",r
                        if launch_first: await run_test()
                        if mode == "gradle-task-only":
                            assert r["fast_update"]["strategy"] == "jdt_incremental"
                            copies = list((tmp_path / "cache").rglob("generated-src/example/Generated.java"))
                            assert len(copies) == 3  # launch, Fast Test main, Fast Test test
                            assert not list((tmp_path / "cache").rglob("generated-src/example/Unused.java"))
                            assert all(b'return "A"' in p.read_bytes() for p in copies)
                        await warm()  # Another consumer's build must not invalidate this test session.
                        if mode == "gradle-native-resources":
                            assert (root / "build/resources/main/META-INF/receipt.txt").is_file()
                        if system == "gradle" and not resource_first:
                            ignored = producer/"schema/ignored/notes.txt"
                            ignored.parent.mkdir(parents=True)
                            ignored.write_text("not selected by the generator")
                            await warm()

                        # Actual generator input under target (Maven), outside the
                        # resources folder (Gradle), or through processResources.
                        input_file.write_text("B");expected.write_text("B")
                        if system == "maven":
                            await run_test();await warm()
                            assert http()=="A/A|A|A|1"
                        r = await call("java_application",action="restart",hotswap=False,app_args=["B"],vm_args=["-Ddiag=B"],timeout=30)
                        assert r.get("ok") and http()=="B/B|B|B|1",r
                        before = compiler_records()
                        r = await call("java_application",action="restart",hotswap=False,timeout=30)
                        assert r.get("ok") and http()=="B/B|B|B|1",r
                        assert compiler_records() == before
                        if system == "gradle": await run_test()
                        if mode == "gradle-task-only":
                            assert all(b'return "B"' in p.read_bytes() for p in copies)
                        await warm()
                        # Config refresh after a previous override must retain it.
                        config.write_text(config.read_text()+ ("\n<!-- change -->" if system=="maven" else "\n// change\n"))
                        r = await call("java_application",action="restart",hotswap=False,timeout=30)
                        assert r.get("ok") and http()=="B/B|B|B|1",r
                        r = await call("java_application",action="restart",hotswap=False,app_args=[],vm_args=[],timeout=30)
                        assert r.get("ok") and http()=="B/B|empty|none|1",r
                        config.write_text(config.read_text()+ ("\n<!-- another change -->" if system=="maven" else "\n// another change\n"))
                        r = await call("java_application",action="restart",hotswap=False,timeout=30)
                        assert r.get("ok") and http()=="B/B|empty|none|1",r

                        await run_test();await warm()
                        if system == "gradle":
                            input_file.write_text("broken")
                            bad = await call("java_fast_test",**common,tests=["example.ReadyTest"])
                            assert bad.get("ok") is False,bad
                            assert http()=="B/B|empty|none|1"
                            input_file.write_text("B")
                            await run_test();await warm()
                        good = source.read_text()
                        source.write_text(good.replace("return 1;", "return missingName;"))
                        bad = await call("java_fast_test",**common,tests=["example.ReadyTest"])
                        assert bad.get("ok") is False,bad
                        assert http()=="B/B|empty|none|1"
                        source.write_text(good.replace("return 1;", "return 2;"))
                        expected_revision.write_text("2")
                        await run_test();await warm()
                        assert http()=="B/B|empty|none|1"
                        r = await call("java_application",action="restart",hotswap=False,timeout=30)
                        assert r.get("ok") and http()=="B/B|empty|none|2",r
                        # Removing a concrete output still refreshes preparation.
                        product = (build/"prepared/value.txt" if system=="maven" else
                                   producer/("src/main/java/example/Generated.java" if mode=="gradle-source-tree" else "build/generated/source/example/Generated.java"))
                        product.unlink();await run_test();await warm()
                        assert product.exists()
                        for native_init in (tmp_path/"cache").rglob("gradle-init"):
                            assert not (native_init/"gradle-configuration-inputs").exists()
                            assert not (native_init/"gradle-build-world.private.json").exists()
                    finally:
                        await call("java_application",action="stop")
    anyio.run(scenario)


@pytest.mark.mcp_java_e2e
def test_restart_overrides_survive_completed_cli_and_explicit_clear(tmp_path):
    require_real_mcp_java_e2e()
    home = os.environ.get("JOLINK_TEST_JAVA17_HOME")
    if not home:
        pytest.skip("JDK 17 is required")
    root, _, _, source, _ = project_fixture(tmp_path, "maven", False)
    source.write_text('''package example; public class App {
 public static void main(String[] args) {System.out.println("ARGS=["+String.join("|",args)+"];PROP="+System.getProperty("diag","none"));}
}''')
    env = {**os.environ,"JAVA_HOME":home,"PATH":home+"/bin"+os.pathsep+os.environ["PATH"],
           "XDG_CACHE_HOME":str(tmp_path/"cache"),"MAVEN_ARGS":"--offline"}
    if os.name == "nt": env["LOCALAPPDATA"] = env["XDG_CACHE_HOME"]
    async def scenario():
        with (tmp_path/"mcp.log").open("w") as log:
            async with open_mcp_session(log, environment=env) as session:
                try:
                    for index, (options, expected) in enumerate([
                        ({"app_args":["A"],"vm_args":["-Ddiag=A"]}, "ARGS=[A];PROP=A"),
                        ({"app_args":["B with space"],"vm_args":["-Ddiag=B"]}, "ARGS=[B with space];PROP=B"),
                        ({}, "ARGS=[B with space];PROP=B"),
                        ({"app_args":[],"vm_args":[]}, "ARGS=[];PROP=none"),
                        ({}, "ARGS=[];PROP=none"),
                    ]):
                        arguments = dict(action="restart",hotswap=False,timeout=30) if index else dict(
                            action="launch",project_path=str(root),main_class="example.App",java_home=home,build_java_home=home,
                            jdwp_port=reserve_local_port(),timeout=30)
                        result = await call_workflow(session,"java_application",{**arguments,**options},tmp_path/"calls.jsonl")
                        if result.get("process_state") != "exited":
                            with anyio.fail_after(15):
                                while True:
                                    result = dict((await session.call_tool("java_status",{"action":"status","details":True})).structuredContent)
                                    if result.get("process_state")=="exited":break
                                    await anyio.sleep(.1)
                        assert result.get("exit_code")==0 and expected in result.get("output",""),result
                finally:
                    await session.call_tool("java_application",{"action":"stop"})
    anyio.run(scenario)
