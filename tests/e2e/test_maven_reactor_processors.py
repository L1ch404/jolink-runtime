"""Reactor-only APT dependencies work without prebuilt/installed producer JARs."""
import json
import os
from pathlib import Path
import socket

import anyio
import pytest
from java_support import call_workflow, open_mcp_session, reserve_local_port
from test_fast_test_scopes import environment


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize(("launch_first", "test_only"), [(False, False), (True, False), (True, True)])
def test_reactor_processor_closure_updates_and_reopen(tmp_path, launch_first, test_only):
    env = environment(tmp_path)
    root = tmp_path / "project"

    def write(path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value, encoding="utf-8")
        return path

    parent = "<groupId>example.reactor.apt</groupId><artifactId>parent</artifactId><version>1</version>"
    prefix = "<project><modelVersion>4.0.0</modelVersion>"
    write(root / "pom.xml", prefix + parent + """<packaging>pom</packaging>
<modules><module>app</module><module>processor</module><module>helper</module><module>core</module></modules>
<properties><maven.compiler.source>8</maven.compiler.source><maven.compiler.target>8</maven.compiler.target>
<project.build.sourceEncoding>UTF-8</project.build.sourceEncoding></properties>
<build><pluginManagement><plugins><plugin><artifactId>maven-compiler-plugin</artifactId><version>3.13.0</version></plugin>
<plugin><artifactId>maven-surefire-plugin</artifactId><version>3.2.5</version></plugin></plugins></pluginManagement></build></project>""")
    child = prefix + "<parent>" + parent + "</parent>"
    disabled = "<build><plugins><plugin><artifactId>maven-compiler-plugin</artifactId><configuration><proc>none</proc></configuration></plugin></plugins></build>"
    write(root / "core/pom.xml", child + "<artifactId>core</artifactId>" + disabled + "</project>")
    # No resources: preparation must not need to create this module's classes directory.
    write(root / "core/src/main/java/auxiliary/Marker.java", "package auxiliary; public @interface Marker {}")
    write(root / "helper/pom.xml", child + """<artifactId>helper</artifactId><dependencies>
<dependency><groupId>example.reactor.apt</groupId><artifactId>core</artifactId><version>1</version></dependency>
</dependencies>""" + disabled + "</project>")
    write(root / "processor/pom.xml", child + """<artifactId>processor</artifactId><dependencies>
<dependency><groupId>example.reactor.apt</groupId><artifactId>helper</artifactId><version>1</version></dependency>
</dependencies>""" + disabled + "</project>")
    apt = """<configuration><annotationProcessorPaths>
<path><groupId>example.reactor.apt</groupId><artifactId>processor</artifactId><version>1</version></path>
</annotationProcessorPaths></configuration>"""
    if test_only:
        apt = "<executions><execution><id>default-testCompile</id><goals><goal>testCompile</goal></goals>" + apt + "</execution></executions>"
    write(root / "app/pom.xml", child + """<artifactId>app</artifactId><dependencies>
<dependency><groupId>junit</groupId><artifactId>junit</artifactId><version>4.13.2</version><scope>test</scope></dependency></dependencies>
<build><plugins><plugin><artifactId>maven-compiler-plugin</artifactId>""" + apt + "</plugin></plugins></build></project>")
    helper = write(root / "helper/src/main/java/auxiliary/Helper.java", """package auxiliary;
@Marker public class Helper { public static int value() throws Exception {
 try(java.io.InputStream in=Helper.class.getResourceAsStream("/offset.txt")){return 10+in.read()-'0';}
}}""")
    resource = write(root / "helper/src/main/resources/offset.txt", "1")
    write(root / "processor/src/main/resources/META-INF/services/javax.annotation.processing.Processor", "custom.Generator\n")
    processor_source = """package custom;
import javax.annotation.processing.*; import javax.lang.model.*; import javax.lang.model.element.*;
@SupportedAnnotationTypes("*") @SupportedSourceVersion(SourceVersion.RELEASE_8)
public class Generator extends AbstractProcessor {
 public boolean process(java.util.Set<? extends TypeElement> annotations, RoundEnvironment round) {
  for(Element e : round.getRootElements()) if(e.getSimpleName().contentEquals("App")) try {
   int value=auxiliary.Helper.value();
   try(java.io.Writer w=processingEnv.getFiler().createSourceFile("generated.Value",e).openWriter()) {
    w.write("package generated; public class Value {public static int get(){return "+value+";}}");
   }
   try(java.io.Writer w=processingEnv.getFiler().createResource(javax.tools.StandardLocation.CLASS_OUTPUT,
       "", "generated-value.txt",e).openWriter()){w.write(String.valueOf(value));}
  } catch(Exception ex) {throw new RuntimeException(ex);}
  return false;
 }
}"""
    if test_only:
        processor_source = processor_source.replace('contentEquals("App")', 'contentEquals("GeneratedTest")')
    processor = write(root / "processor/src/main/java/custom/Generator.java", processor_source)
    main_source = """package example; public class App {
 public static int value(){return generated.Value.get();}
 public static int reply(){return value();}
 public static void main(String[] args) throws Exception {
  try(java.net.ServerSocket s=new java.net.ServerSocket(Integer.parseInt(args[0]))) {
   for(;;) try(java.net.Socket c=s.accept()){c.getOutputStream().write(String.valueOf(reply()).getBytes("UTF-8"));}
  }
 }
}"""
    if test_only:
        main_source = main_source.replace("return generated.Value.get();", """
  if(App.class.getResource("/generated-value.txt") != null) throw new AssertionError("test resource leaked");
  for(String name : new String[]{"generated.Value", "custom.Generator", "auxiliary.Helper"})
   try {Class.forName(name); throw new AssertionError("test processor leaked: "+name);}
   catch(ClassNotFoundException expected) {}
  return 99;""")
    app = write(root / "app/src/main/java/example/App.java", main_source)
    expected = write(root / "app/expected.txt", "11")
    test_source = """package example; public class GeneratedTest {
 @org.junit.Test public void generated() throws Exception {
  String expected=new String(java.nio.file.Files.readAllBytes(java.nio.file.Paths.get("expected.txt")),"UTF-8");
  org.junit.Assert.assertEquals(Integer.parseInt(expected), App.value());
  try(java.io.InputStream in=App.class.getResourceAsStream("/generated-value.txt")) {
   byte[] bytes=new byte[32]; int n=in.read(bytes);
   org.junit.Assert.assertEquals(expected,new String(bytes,0,n,"UTF-8"));
  }
 }
}"""
    if test_only:
        test_source = test_source.replace("App.value()", "generated.Value.get()").replace("App.class.getResourceAsStream", "GeneratedTest.class.getResourceAsStream")
    write(root / "app/src/test/java/example/GeneratedTest.java", test_source)

    def processor_jars():
        path = next((tmp_path / "cache/jolink-runtime/fast-test").glob("*/build-world.json"))
        module, = json.loads(path.read_text())["world"]["modules"]
        assert module["processor_entries"] == ([] if test_only else module["test_compiler"]["processor_entries"])
        jars = [Path(p) for p in module["test_compiler"]["processor_entries"]]
        assert [p.name for p in jars] == ["processor-1.jar", "helper-1.jar", "core-1.jar"]
        assert all(p.is_file() and p.is_relative_to(tmp_path / "cache") for p in jars)
        return jars

    def outputs():
        return {path: path.stat().st_mtime_ns for path in root.glob("*/target/*.jar")}
    args = {"project_path": str(root / "app"), "java_home": env["JAVA_HOME"], "build_java_home": env["JAVA_HOME"]}
    settings = os.environ.get("JOLINK_TEST_MAVEN_SETTINGS")
    if settings:
        args["maven_settings"] = settings
    port = reserve_local_port()

    def live():
        with socket.create_connection(("127.0.0.1", port), timeout=8) as client:
            return client.makefile("rb").read().decode()

    async def scenario():
        for reopen in (False, True):
            with (tmp_path / "mcp.log").open("a") as stderr:
                async with open_mcp_session(stderr, environment=env) as session:
                    async def test():
                        result = await call_workflow(session, "java_fast_test", dict(args, tests=["example.GeneratedTest"]), tmp_path / "calls.jsonl")
                        if not result.get("passed") and result.get("test_run_id"):
                            result = dict((await session.call_tool("java_fast_test", {
                                "action": "result", "test_run_id": result["test_run_id"]})).structuredContent)
                            print(result)
                        return result
                    async def launch():
                        launched = await call_workflow(session, "java_application", dict(args, action="launch", main_class="example.App",
                            ready_port=port, jdwp_port=reserve_local_port(), app_args=[str(port)], timeout=0), tmp_path / "calls.jsonl")
                        assert launched.get("startup_state") == "ready" and live() == ("99" if test_only else expected.read_text()), launched
                        assert launched["fast_update"]["strategy"] == "jdt_incremental"
                        if test_only and not reopen:
                            assert not (root / "processor/target/classes/custom/Generator.class").exists()
                    try:
                        if launch_first:
                            await launch()
                        initial_outputs = outputs()
                        result = await test()
                        assert result.get("passed") and not result.get("compile_backend"), result
                        jars = processor_jars()
                        if launch_first and not test_only:
                            assert initial_outputs == outputs()
                        if reopen:
                            assert result["compiled_source_count"] == 0, result
                        assert (await test())["compiled_source_count"] == 0
                        if not launch_first:
                            initial_outputs = outputs()
                            await launch()
                            assert initial_outputs == outputs()
                        launch_plan = next((tmp_path / "cache/jolink-runtime/project-launch").glob("*/build-world.json"))
                        entries = json.loads(launch_plan.read_text())["jdt_plan"]["processor_entries"]
                        assert entries == ([] if test_only else list(map(str, jars)))
                        if not reopen:
                            before_edit = outputs()
                            # Ordinary edits must not invoke Maven, nor replace the running code through tests.
                            # The accept loop stays on its original frame after HotSwap;
                            # enter a fresh method for each request.
                            changed = main_source.replace("return value();", "return value()+30;")
                            for body, current in ((changed, "129" if test_only else "41"), (main_source, "99" if test_only else "11")):
                                write(app, body)
                                edited = await test()
                                assert edited["compiled_source_count"] == 1 and "bootstrap_ms" not in edited, edited
                                assert live() != current
                                hot = await call_workflow(session, "java_application", {"action":"restart","timeout":30})
                                assert hot.get("apply_method") == "hotswap" and live() == current, hot
                            assert before_edit == outputs()
                            # No consumer source changes: processor implementation, helper and resources are inputs.
                            for path, old, new, answer in ((processor, "auxiliary.Helper.value()", "auxiliary.Helper.value()+1", "12"),
                                    (helper, "return 10+", "return 20+", "22"), (resource, "1", "2", "23")):
                                write(path, path.read_text().replace(old, new))
                                write(expected, answer)
                                result = await test()
                                assert result.get("passed"), result
                                newer = processor_jars()
                                assert newer[0] != jars[0] and newer[2] == jars[2]
                                assert (newer[1] == jars[1]) == (path == processor)
                                jars = newer
                                before_restart = outputs()
                                restarted = await call_workflow(session, "java_application", {"action":"restart", "hotswap":False,"timeout":0}, tmp_path / "calls.jsonl")
                                assert restarted.get("startup_state") == "ready" and live() == ("99" if test_only else answer), restarted
                                assert before_restart == outputs()
                            valid = processor.read_text()
                            write(processor, valid + "\ninvalid Java\n")
                            failed = await test()
                            assert failed.get("error_code") == "MAVEN_NATIVE_COMPILE_FAILED", failed
                            assert ":processor:" in failed["module"] and failed["diagnostics"]
                            rejected = await call_workflow(session, "java_application", {"action":"restart", "timeout":0}, tmp_path / "calls.jsonl")
                            if test_only:
                                assert rejected.get("startup_state") == "ready" and live() == "99", rejected
                            else:
                                assert not rejected.get("ok") and live() == "23", rejected
                            write(processor, valid)
                            assert (await test()).get("passed")
                            restarted = await call_workflow(session, "java_application", {"action":"restart", "hotswap":False,"timeout":0}, tmp_path / "calls.jsonl")
                            assert restarted.get("startup_state") == "ready" and live() == ("99" if test_only else "23"), restarted
                    finally:
                        await session.call_tool("java_application", {"action":"stop"})
    anyio.run(scenario)
