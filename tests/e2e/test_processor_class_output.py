"""Compare actual CLASS_OUTPUT reads with the native build, including split main/test."""
import os
import shutil
from pathlib import Path

import anyio
import pytest

import test_processor_auxiliary_inputs as auxiliary
from java_support import open_mcp_session, require_real_mcp_java_e2e, reserve_local_port
from test_generated_lombok_configuration import APP, _command, _maven_arguments
from test_lombok_configuration import _write

pytestmark = pytest.mark.mcp_java_e2e

PROCESSOR = r'''package processor;
import java.io.*;
import java.util.Set;
import javax.annotation.processing.*;
import javax.lang.model.SourceVersion;
import javax.lang.model.element.*;
import javax.tools.*;
@SupportedAnnotationTypes("*") @SupportedSourceVersion(SourceVersion.RELEASE_8)
public class Generator extends AbstractProcessor {
 public boolean process(Set<? extends TypeElement> annotations, RoundEnvironment round) {
  for (Element root : round.getRootElements()) {
   String name = root.getSimpleName().toString();
   if (name.equals("Produce") || name.equals("Consume")) {
    Filer filer = processingEnv.getFiler();
    try {
     if (name.equals("Produce")) {
      try (Writer w = filer.createResource(StandardLocation.CLASS_OUTPUT, "example", "owned.txt", root).openWriter()) {
       w.write("generated");
      }
     } else {
      FileObject input = filer.getResource(StandardLocation.CLASS_OUTPUT, "example", "owned.txt");
      if (!"generated".contentEquals(input.getCharContent(true))) throw new IOException("prepared resource hid JDT output");
     }
    } catch (IOException error) {
     processingEnv.getMessager().printMessage(Diagnostic.Kind.ERROR, "AUX_INPUT_FAILED " + error, root);
    }
   }
   String generated = name.equals("Input") ? "Aux" : name.equals("TestInput") ? "TestAux" : null;
   if (generated == null) continue;
   try {
    Filer filer = processingEnv.getFiler();
    String value;
    try {
     FileObject resource = filer.getResource(StandardLocation.CLASS_OUTPUT, "example", "value.txt");
     value = resource.getCharContent(true).toString().trim();
     try (InputStream in = resource.openInputStream()) {
      if (in.read() != value.charAt(0)) throw new IllegalStateException("byte and character reads differ");
     }
    } catch (IOException missing) { value = "missing"; }
    try (Writer out = filer.createSourceFile("generated." + generated, root).openWriter()) {
     out.write("package generated; public class " + generated + " { public static String value() {return \"" + value + "\";} }");
    }
   } catch (Exception error) {
    processingEnv.getMessager().printMessage(Diagnostic.Kind.ERROR, "AUX_INPUT_FAILED " + error, root);
   }
  }
  return false;
 }
}
'''


def _fixture(tmp_path, monkeypatch, system, *, shared=True):
    monkeypatch.setattr(auxiliary, "PROCESSOR", PROCESSOR)
    project, env, java, old_main, old_test, expected = auxiliary._fixture(tmp_path, system)
    main = _write(project / "src/main/resources/example/value.txt", "alpha\n")
    test = _write(project / "src/test/resources/example/value.txt", "test-alpha\n")
    build = project / ("pom.xml" if system == "maven" else "build.gradle")
    text = build.read_text()
    for path in (old_main, old_test):
        arg = f"-Ainput={path.as_posix()}"
        text = text.replace(f"<arg>{arg}</arg>" if system == "maven" else f"'{arg}'", "")
    if system == "maven":
        main.write_text("${content}\n")
        text = text.replace("<properties>", "<properties><content>alpha</content>").replace(
            "<build>", "<build><resources><resource><directory>src/main/resources</directory>"
            "<filtering>true</filtering></resource></resources>")
    elif shared:
        text += """
sourceSets.main.output.resourcesDir = compileJava.destinationDirectory.get().asFile
sourceSets.test.output.resourcesDir = compileTestJava.destinationDirectory.get().asFile
compileJava.dependsOn processResources
compileTestJava.dependsOn processTestResources
"""
    build.write_text(text)
    return project, env, java, main, test, expected


def _native_test(project, tmp_path, system, env):
    native = tmp_path / "native"
    shutil.copytree(project, native)
    args = ([*_maven_arguments(), "-Dtest=AuxTest", "clean", "test"] if system == "maven" else
            [str(native / ("gradlew.bat" if os.name == "nt" else "gradlew")),
             "--offline", "--no-scan", "--no-daemon", "clean", "test", "--tests", "example.AuxTest"])
    _command(args, native, env, tmp_path / "native.log")


@pytest.mark.parametrize("system", ["maven", "gradle"])
def test_class_output_resources(tmp_path, monkeypatch, system):
    project, env, java, main, test, expected = _fixture(tmp_path, monkeypatch, system)
    _native_test(project, tmp_path, system, env)
    port = reserve_local_port()

    async def scenario():
        with (tmp_path / "mcp.log").open("w", encoding="utf-8") as log:
            async with open_mcp_session(log, environment=env) as session:
                client = auxiliary.Calls(session, project, java, tmp_path / "calls.jsonl", system)
                try:
                    cold = await client.tests()
                    assert not cold.get("compile_backend") and cold["compiled_source_count"] > 0
                    assert (await client.tests())["compiled_source_count"] == 0
                    launched = await client.application(client.launch_args(port))
                    assert launched["fast_update"]["strategy"] == "jdt_incremental"
                    assert auxiliary._http(port) == "alpha"
                    test.write_text("test-bravo")
                    expected.write_text("alpha\ntest-bravo")
                    assert (await client.tests())["compiled_source_count"] > 0
                    assert auxiliary._http(port) == "alpha"
                    previous = "alpha"
                    for value in ("bravo", "missing", "charlie"):
                        if value == "missing":
                            main.unlink()
                        else:
                            main.write_text(value)
                        expected.write_text(value + "\ntest-bravo")
                        updated = await client.tests()
                        assert not updated.get("compile_backend") and updated["compiled_source_count"] > 0
                        assert auxiliary._http(port) == previous
                        restart = await client.application(dict(action="restart", hotswap=False, timeout=30))
                        assert auxiliary._http(port) == value, restart
                        assert (await client.tests())["compiled_source_count"] == 0
                        previous = value
                finally:
                    await session.call_tool("java_application", {"action": "stop"})
        with (tmp_path / "reopen.log").open("w", encoding="utf-8") as log:
            async with open_mcp_session(log, environment=env) as session:
                client = auxiliary.Calls(session, project, java, tmp_path / "calls.jsonl", system)
                assert (await client.tests())["compiled_source_count"] == 0
                main.write_text("delta")
                expected.write_text("delta\ntest-bravo")
                assert (await client.tests())["compiled_source_count"] > 0
                try:
                    await client.application(client.launch_args(port))
                    assert auxiliary._http(port) == "delta"
                finally:
                    await session.call_tool("java_application", {"action": "stop"})

    anyio.run(scenario)


def test_processor_output_wins_over_same_named_prepared_resource(tmp_path, monkeypatch):
    project, env, java, _, _, _ = _fixture(tmp_path, monkeypatch, "maven")
    _write(project / "src/main/resources/example/owned.txt", "prepared")
    package = project / "src/main/java/example"
    _write(package / "Produce.java", "package example; public class Produce {}")

    async def scenario():
        with (tmp_path / "mcp.log").open("w", encoding="utf-8") as log:
            async with open_mcp_session(log, environment=env) as session:
                client = auxiliary.Calls(session, project, java, tmp_path / "calls.jsonl", "maven")
                assert not (await client.tests()).get("compile_backend")
                assert (await client.tests())["compiled_source_count"] == 0
                _write(package / "Consume.java", "package example; public class Consume {}")
                assert (await client.tests())["compiled_source_count"] > 0

    anyio.run(scenario)


def test_gradle_separate_runtime_resources_are_not_class_output(tmp_path, monkeypatch):
    project, env, java, main, _, expected = _fixture(tmp_path, monkeypatch, "gradle", shared=False)
    expected.write_text("missing\nmissing")
    _native_test(project, tmp_path, "gradle", env)
    port = reserve_local_port()

    async def scenario():
        with (tmp_path / "mcp.log").open("w", encoding="utf-8") as log:
            async with open_mcp_session(log, environment=env) as session:
                client = auxiliary.Calls(session, project, java, tmp_path / "calls.jsonl", "gradle")
                try:
                    assert not (await client.tests()).get("compile_backend")
                    await client.application(client.launch_args(port))
                    assert auxiliary._http(port) == "missing"
                    main.write_text("bravo")
                    assert (await client.tests())["compiled_source_count"] == 0
                    await client.application(dict(action="restart", hotswap=False, timeout=30))
                    assert auxiliary._http(port) == "missing"
                finally:
                    await session.call_tool("java_application", {"action": "stop"})

    anyio.run(scenario)


def test_maven_boot_metadata_uses_filtered_output_without_extra_options(tmp_path):
    """Real processor: reads by FileObject.toUri(), not only openInputStream()."""
    require_real_mcp_java_e2e()
    home = os.getenv("JOLINK_TEST_JAVA17_HOME")
    if not home or not shutil.which("mvn"):
        pytest.skip("JDK 17 and Maven required")
    version = "3.5.15"
    for artifact in ("spring-boot", "spring-boot-configuration-processor"):
        jar = Path.home() / ".m2/repository/org/springframework/boot" / artifact / version / f"{artifact}-{version}.jar"
        if not jar.is_file():
            pytest.skip(f"cached {artifact} {version} required")
    env = {**os.environ, "JAVA_HOME": home, "PATH": str(Path(home) / "bin") + os.pathsep + os.environ["PATH"],
           "MAVEN_ARGS": "--offline", "XDG_CACHE_HOME": str(tmp_path / "cache")}
    if os.name == "nt":
        env["LOCALAPPDATA"] = env["XDG_CACHE_HOME"]
    project = tmp_path / "boot"
    _write(project / "pom.xml", f"""<project><modelVersion>4.0.0</modelVersion>
<groupId>example</groupId><artifactId>boot-apt</artifactId><version>1</version>
<properties><maven.compiler.release>17</maven.compiler.release><note>alpha</note></properties>
<dependencies>
<dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot</artifactId><version>{version}</version></dependency>
<dependency><groupId>junit</groupId><artifactId>junit</artifactId><version>4.13.2</version><scope>test</scope></dependency>
</dependencies>
<build><resources><resource><directory>src/main/resources</directory><filtering>true</filtering></resource></resources>
<plugins><plugin><artifactId>maven-compiler-plugin</artifactId><version>3.13.0</version>
<configuration><annotationProcessorPaths><path><groupId>org.springframework.boot</groupId>
<artifactId>spring-boot-configuration-processor</artifactId><version>{version}</version>
</path></annotationProcessorPaths></configuration></plugin>
<plugin><artifactId>maven-surefire-plugin</artifactId><version>3.2.5</version></plugin></plugins></build></project>""")
    metadata = _write(project / "src/main/resources/META-INF/additional-spring-configuration-metadata.json",
                      '{"properties":[{"name":"sample.extra","type":"java.lang.String","description":"${note}"}]}')
    _write(project / "src/main/java/example/App.java", APP)
    _write(project / "src/main/java/example/Input.java", """package example;
@org.springframework.boot.context.properties.ConfigurationProperties("sample")
public class Input {
 public String getName(){return "name";}
 public void setName(String name){}
 public static String value() throws Exception {
  try (var in = Input.class.getResourceAsStream("/META-INF/spring-configuration-metadata.json")) {
   String text = new String(in.readAllBytes(), "UTF-8");
   if (!text.contains("sample.name") || !text.contains("sample.extra")) return "missing";
   return text.contains("alpha") ? "alpha" : text.contains("bravo") ? "bravo" : "unfiltered";
  }
 }
}""")
    _write(project / "src/test/java/example/AuxTest.java", """package example;
public class AuxTest { @org.junit.Test public void merged() throws Exception {
 org.junit.Assert.assertEquals("alpha",Input.value());
}}""")
    _native_test(project, tmp_path, "maven", env)
    port = reserve_local_port()

    async def scenario():
        with (tmp_path / "mcp.log").open("w", encoding="utf-8") as log:
            async with open_mcp_session(log, environment=env) as session:
                client = auxiliary.Calls(session, project, Path(home), tmp_path / "calls.jsonl", "maven")
                try:
                    assert not (await client.tests()).get("compile_backend")
                    await client.application(client.launch_args(port))
                    assert auxiliary._http(port) == "alpha"
                    metadata.write_text(metadata.read_text().replace("${note}", "bravo"))
                    updated = await client.application(dict(action="restart", hotswap=False, timeout=30))
                    assert auxiliary._http(port) == "bravo", updated
                finally:
                    await session.call_tool("java_application", {"action": "stop"})

    anyio.run(scenario)
