"""Record the managed agent's Jackson difference without overriding lombok.config."""
import shutil
import subprocess
from pathlib import Path

import anyio
import pytest

from java_support import call_workflow, open_mcp_session
from test_lombok_configuration import _environment, _project, _write


@pytest.mark.mcp_java_e2e
def test_explicit_jackson_copy_setting_and_original_project_semantics(tmp_path):
    env, java, lombok = _environment(tmp_path)
    jackson = "2.21.9"
    if not (Path.home() / f".m2/repository/com/fasterxml/jackson/core/jackson-databind/{jackson}/jackson-databind-{jackson}.jar").is_file():
        pytest.skip("cached Jackson 2.21.9 required")
    root = _project(tmp_path, "maven", lombok)
    pom = root / "pom.xml"
    pom.write_text(pom.read_text().replace("1.18.48", "1.18.30").replace("<dependencies>",
        f"""<dependencies><dependency><groupId>com.fasterxml.jackson.core</groupId>
<artifactId>jackson-databind</artifactId><version>{jackson}</version></dependency>"""))
    original = pom.read_bytes()
    _write(root / "src/main/java/example/Menu.java", """package example;
@lombok.Getter @lombok.Setter public class Menu {
 @com.fasterxml.jackson.annotation.JsonProperty("iFrame") private Boolean iFrame;
}""")
    _write(root / "src/test/java/example/MenuTest.java", """package example;
import com.fasterxml.jackson.annotation.JsonProperty;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.Test;
import static org.junit.Assert.*;
public class MenuTest {
 @Test public void check() throws Exception {
  Menu menu=new Menu(); menu.setIFrame(true);
  ObjectMapper mapper=new ObjectMapper();
  String behavior=Menu.class.getMethod("getIFrame").isAnnotationPresent(JsonProperty.class)+":"+
   Menu.class.getMethod("setIFrame",Boolean.class).isAnnotationPresent(JsonProperty.class)+":"+
   mapper.readTree(mapper.writeValueAsString(menu)).has("iframe");
  System.out.println("JACKSON="+behavior);
  assertTrue(mapper.readTree(mapper.writeValueAsString(menu)).get("iFrame").asBoolean());
 }
}""")
    native = tmp_path / "native"
    shutil.copytree(root, native)
    result = subprocess.run(["mvn", "-o", "-B", "test"], env=env, cwd=native,
                            text=True, capture_output=True, timeout=100)
    assert result.returncode == 0 and "JACKSON=false:true:false" in result.stdout, result.stdout[-1800:]

    async def scenario():
        with (tmp_path / "mcp.log").open("w") as log:
            async with open_mcp_session(log, environment=env) as session:
                async def check(expected):
                    r = await call_workflow(session, "java_fast_test", dict(project_path=str(root),
                        tests=["example.MenuTest"], java_home=str(java), timeout=30))
                    assert r.get("passed"), r
                    detail = await call_workflow(session, "java_fast_test", dict(action="result", test_run_id=r["test_run_id"]))
                    assert detail["compile_details"]["lombok"]["project_versions"] == ["1.18.30"]
                    assert "JACKSON=" + expected in str(detail["output"]), detail["output"]
                config = root / "lombok.config"
                await check("false:false:true")
                assert not config.exists()
                config.write_text("lombok.copyJacksonAnnotationsToAccessors = true\n")
                await check("true:true:false")
                config.unlink()
                await check("false:false:true")
                assert pom.read_bytes() == original

    anyio.run(scenario)
