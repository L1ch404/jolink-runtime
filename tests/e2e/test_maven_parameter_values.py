"""Exercise the packaged helper with Plexus nodes, including null vs empty/false."""
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from java_support import require_real_mcp_java_e2e
from jolink_runtime.launch.maven_probe import ProductMavenProbe


@pytest.mark.mcp_java_e2e
def test_packaged_mojo_parameter_fallback_semantics(tmp_path):
    require_real_mcp_java_e2e()
    home=os.environ.get("JOLINK_TEST_JAVA8_HOME") or os.environ.get("JAVA_HOME")
    if not home:pytest.skip("set a test JDK")
    java=Path(home)
    maven=Path(os.environ["JOLINK_TEST_MAVEN_HOME"]) if os.environ.get("JOLINK_TEST_MAVEN_HOME") else Path(shutil.which("mvn")).resolve().parent.parent
    if not (maven/"lib").is_dir() and (maven/"libexec/lib").is_dir():maven/="libexec"
    jar=tmp_path/"probe.jar";jar.write_bytes(ProductMavenProbe.load().jar)
    source=tmp_path/"ParameterValues.java"
    source.write_text('''package io.jolink.maven;
import java.io.File;
import java.util.*;
import org.codehaus.plexus.util.xml.Xpp3Dom;
import org.codehaus.plexus.configuration.xml.XmlPlexusConfiguration;
import org.codehaus.plexus.component.configurator.expression.*;
public class ParameterValues {
 static final Map<String,Object> variables=new HashMap<String,Object>();
 static final List<String> evaluated=new ArrayList<String>();
 static final ExpressionEvaluator evaluator=new ExpressionEvaluator(){
  public Object evaluate(String text)throws ExpressionEvaluationException {
   evaluated.add(text);if("${bad}".equals(text))throw new ExpressionEvaluationException("invalid expression");
   return text.startsWith("${") ? variables.get(text) : text;
  }
  public File alignToBaseDirectory(File file){return file;}
 };
 static void check(String value,String fallback,Object expected,String... calls)throws Exception {
  Xpp3Dom node=new Xpp3Dom("parameter");if(value!=null)node.setValue(value);
  if(fallback!=null)node.setAttribute("default-value",fallback);
  for(boolean plexus:new boolean[]{false,true}) {
   evaluated.clear();Object actual=plexus ? MojoParameters.value(new XmlPlexusConfiguration(node),evaluator) : MojoParameters.value(node,evaluator);
   if(!Objects.equals(expected,actual) || !evaluated.equals(Arrays.asList(calls)))throw new AssertionError(value+" -> "+actual+" via "+evaluated);
  }
 }
 public static void main(String[] args)throws Exception {
  variables.put("${empty}","");variables.put("${false}",Boolean.FALSE);variables.put("${zero}",Integer.valueOf(0));
  File base=new File(args[0]);variables.put("${base}",base);variables.put("${present}","chosen");
  check(null,"default","default","default");
  check("${missing}","default","default","${missing}","default");
  check("${present}","${bad}","chosen","${present}");
  check("${missing}","${base}",base,"${missing}","${base}");
  check("${empty}","default","","${empty}");
  check("${false}","true",Boolean.FALSE,"${false}");
  check("${zero}","1",Integer.valueOf(0),"${zero}");
  check("${missing}",null,null,"${missing}");
  evaluated.clear();if(MojoParameters.value((Xpp3Dom)null,evaluator)!=null || !evaluated.isEmpty())throw new AssertionError();
  try {check("${bad}","default","default");throw new AssertionError("error swallowed");}
  catch(ExpressionEvaluationException expected) { }
  System.out.println("parameter-values-ok");
 }
}''')
    cp=os.pathsep.join([str(jar),*(str(p) for p in (maven/"lib").glob("*.jar"))])
    compiled=subprocess.run([str(java/"bin/javac"),"-source","8","-target","8","-cp",cp,"-d",str(tmp_path),str(source)],capture_output=True,text=True)
    assert compiled.returncode==0,compiled.stdout+compiled.stderr
    result=subprocess.run([str(java/"bin/java"),"-cp",str(tmp_path)+os.pathsep+cp,"io.jolink.maven.ParameterValues",str(tmp_path)],capture_output=True,text=True,timeout=30)
    assert result.returncode==0,result.stdout+result.stderr
    assert result.stdout.strip()=="parameter-values-ok"
