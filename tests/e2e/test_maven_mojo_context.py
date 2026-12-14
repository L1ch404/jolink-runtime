"""A non-Javadoc Mojo exercises native direct/transitive dependencies and parameter defaults."""
import json
import os
from pathlib import Path
import shutil
import subprocess
from urllib.request import ProxyHandler, build_opener
import uuid
import zipfile

import anyio
import pytest

from java_support import call_workflow, open_mcp_session, require_real_mcp_java_e2e, reserve_local_port
from test_build_configuration_mcp import project_fixture


def context_plugin(tmp_path, java, maven):
    group="io.jolink.context.p"+uuid.uuid4().hex
    source=tmp_path/"ContextMojo.java"
    source.write_text('''package fixture;
public class ContextMojo extends org.apache.maven.plugin.AbstractMojo {
 public org.apache.maven.project.MavenProject project;
 public java.io.File input;
 public java.io.File outputDirectory;
 public String mode;
 public String classifier;
 public void execute()throws org.apache.maven.plugin.MojoExecutionException {
  try {
   if("quality".equals(mode))throw new IllegalStateException("mapped check must not execute");
   java.util.Set<org.apache.maven.artifact.Artifact> direct=project.getDependencyArtifacts();
   if(direct==null || direct.size()!=1)throw new IllegalStateException("wrong direct dependency set: "+direct);
   java.util.Set<String> all=new java.util.TreeSet<String>();
   for(org.apache.maven.artifact.Artifact a:project.getArtifacts())all.add(a.getArtifactId());
   if(!all.equals(new java.util.TreeSet<String>(java.util.Arrays.asList("junit","hamcrest-core"))))throw new IllegalStateException("wrong resolved set: "+all);
   for(org.apache.maven.artifact.Artifact a:direct) {
    if(!"junit".equals(a.getArtifactId()) || !"compile".equals(a.getScope()) || !a.isResolved()
     || a.getFile()==null || !a.getFile().isFile() || a.getDependencyTrail()==null || a.getDependencyTrail().size()<2)
     throw new IllegalStateException("direct dependency lacks native metadata: "+a);
   }
   if("package".equals(mode)) {
    write(new java.io.File(project.getBuild().getOutputDirectory(),"context.txt"),"context-ready");return;
   }
   String value=new String(java.nio.file.Files.readAllBytes(input.toPath()),"UTF-8").trim();
   if("broken".equals(value))throw new IllegalStateException("invalid generator input");
   String quote=Character.toString((char)34);
   write(new java.io.File(outputDirectory,"generated/Value.java"),"package generated; public class Value { public static String value(){return "+quote+value+quote+";} }");
   project.addCompileSourceRoot(outputDirectory.toString());
  }catch(Exception e){throw new org.apache.maven.plugin.MojoExecutionException("fixture context/default failure",e);}
 }
 private static void write(java.io.File file,String text)throws Exception {
  file.getParentFile().mkdirs();byte[] bytes=text.getBytes("UTF-8");
  if(!file.isFile() || !java.util.Arrays.equals(bytes,java.nio.file.Files.readAllBytes(file.toPath())))java.nio.file.Files.write(file.toPath(),bytes);
 }
}''')
    classes=tmp_path/"plugin-classes";classes.mkdir()
    subprocess.run([str(java/"bin/javac"),"-source","8","-target","8","-cp",
                    os.pathsep.join(str(p) for p in (maven/"lib").glob("*.jar")),"-d",str(classes),str(source)],check=True,capture_output=True)
    mojos=[]
    for goal,mode in [("generate","generate"),("check","quality"),("pack","package"),("attachment","quality")]:
        parameter='<parameter><name>classifier</name><type>java.lang.String</type><required>false</required><editable>true</editable></parameter>' if goal=="attachment" else ''
        configuration='<classifier implementation="java.lang.String" default-value="sidecar">${fixture.classifier}</classifier>' if goal=="attachment" else ''
        mojos.append(f'''<mojo><goal>{goal}</goal><implementation>fixture.ContextMojo</implementation><language>java</language>
<requiresProject>true</requiresProject><requiresDependencyResolution>compile</requiresDependencyResolution>
<instantiationStrategy>per-lookup</instantiationStrategy><parameters>
<parameter><name>project</name><type>org.apache.maven.project.MavenProject</type><required>true</required><editable>false</editable></parameter>
<parameter><name>input</name><type>java.io.File</type><required>true</required><editable>true</editable></parameter>
<parameter><name>outputDirectory</name><type>java.io.File</type><required>true</required><editable>true</editable></parameter>
<parameter><name>mode</name><type>java.lang.String</type><required>true</required><editable>true</editable></parameter>
{parameter}
</parameters><configuration><project implementation="org.apache.maven.project.MavenProject" default-value="${{project}}"/>
<input implementation="java.io.File" default-value="${{project.basedir}}/spec.txt">${{fixture.input}}</input>
<outputDirectory implementation="java.io.File" default-value="${{project.build.directory}}/context-source">${{fixture.output}}</outputDirectory>
<mode implementation="java.lang.String" default-value="{mode}">${{fixture.{goal}.mode}}</mode>
{configuration}
</configuration></mojo>''')
    jar=tmp_path/"context-plugin.jar"
    with zipfile.ZipFile(jar,"w") as z:
        z.write(classes/"fixture/ContextMojo.class","fixture/ContextMojo.class")
        z.writestr("META-INF/maven/plugin.xml",f'<plugin><name>Context fixture</name><groupId>{group}</groupId><artifactId>context-plugin</artifactId><version>1</version><goalPrefix>context</goalPrefix><mojos>'+''.join(mojos)+'</mojos><dependencies/></plugin>')
        z.writestr("META-INF/m2e/lifecycle-mapping-metadata.xml",'''<lifecycleMappingMetadata><pluginExecutions><pluginExecution>
<pluginExecutionFilter><goals><goal>check</goal></goals><parameters><mode>quality</mode></parameters></pluginExecutionFilter>
<action><ignore/></action></pluginExecution></pluginExecutions></lifecycleMappingMetadata>''')
    env={**os.environ,"JAVA_HOME":str(java),"PATH":str(java/"bin")+os.pathsep+os.environ["PATH"]}
    result=subprocess.run([str(maven/("bin/mvn.cmd" if os.name=="nt" else "bin/mvn")),"-o","-B",
        "org.apache.maven.plugins:maven-install-plugin:2.5.2:install-file",f"-Dfile={jar}",f"-DgroupId={group}",
        "-DartifactId=context-plugin","-Dversion=1","-Dpackaging=jar"],env=env,cwd=tmp_path,capture_output=True,text=True,timeout=120)
    assert result.returncode==0,result.stdout+result.stderr
    return group


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("package_goal",[False,True])
def test_mojo_context_and_default_inputs_across_test_launch_restart(tmp_path,package_goal):
    require_real_mcp_java_e2e()
    home=os.environ.get("JOLINK_TEST_JAVA17_HOME") or os.environ.get("JOLINK_TEST_JAVA8_HOME")
    if not home:pytest.skip("set a test JDK")
    java=Path(home)
    maven=Path(os.environ["JOLINK_TEST_MAVEN_HOME"]) if os.environ.get("JOLINK_TEST_MAVEN_HOME") else Path(shutil.which("mvn")).resolve().parent.parent
    if not (maven/"lib").is_dir() and (maven/"libexec/lib").is_dir():maven/= "libexec"
    group=context_plugin(tmp_path,java,maven)
    root,app,pom,source,port=project_fixture(tmp_path,"maven",True)
    pom.write_text(pom.read_text().replace("<version>3.13.0</version>","<version>3.11.0</version>"))
    lib=root/"lib";spec=lib/"spec.txt";spec.write_text("A")
    lib_pom=lib/"pom.xml"
    packaging='<execution><id>pack</id><phase>prepare-package</phase><goals><goal>pack</goal></goals></execution>' if package_goal else ''
    lib_pom.write_text(lib_pom.read_text().replace('</project>',f'''<dependencies><dependency><groupId>junit</groupId><artifactId>junit</artifactId><version>4.13.2</version><scope>compile</scope></dependency></dependencies>
<build><plugins><plugin><groupId>{group}</groupId><artifactId>context-plugin</artifactId><version>1</version><executions>
<execution><id>generate</id><phase>generate-sources</phase><goals><goal>generate</goal><goal>check</goal></goals></execution>
<execution><id>auxiliary</id><phase>package</phase><goals><goal>attachment</goal></goals></execution>
{packaging}</executions></plugin></plugins></build></project>'''))
    expected=tmp_path/"expected.txt";expected.write_text("A")
    source.write_text('''package example; public class App {
 public static String value()throws Exception {CHECK return generated.Value.value();}
 public static void main(String[] args)throws Exception {
 com.sun.net.httpserver.HttpServer s=com.sun.net.httpserver.HttpServer.create(new java.net.InetSocketAddress("127.0.0.1",PORT),0);
 s.createContext("/",e->{try{byte[] b=value().getBytes("UTF-8");e.sendResponseHeaders(200,b.length);e.getResponseBody().write(b);e.close();}catch(Exception x){throw new RuntimeException(x);}});s.start();}}
'''.replace('PORT',str(port)).replace('CHECK','if(generated.Value.class.getResourceAsStream("/context.txt")==null)throw new AssertionError("missing package output");' if package_goal else ''))
    (app/'src/test/java/example/ReadyTest.java').write_text('''package example;public class ReadyTest {
 @org.junit.Test public void value()throws Exception {org.junit.Assert.assertEquals(new String(java.nio.file.Files.readAllBytes(java.nio.file.Paths.get(EXPECTED)),"UTF-8"),App.value());}}
'''.replace('EXPECTED',json.dumps(str(expected))))
    env={**os.environ,'JAVA_HOME':home,'PATH':str(java/'bin')+os.pathsep+os.environ['PATH'],'MAVEN_ARGS':'-o',
         'XDG_CACHE_HOME':str(tmp_path/'cache'),'JOLINK_LOG_LEVEL':'INFO'}
    if os.name=='nt':env['LOCALAPPDATA']=env['XDG_CACHE_HOME']
    common=dict(project_path=str(root),java_home=home,build_java_home=home,maven_home=str(maven),timeout=30)
    def http():
        with build_opener(ProxyHandler({})).open(f'http://127.0.0.1:{port}/',timeout=5) as r:return r.read().decode()
    async def scenario():
        for reopened in (False,True):
            with (tmp_path/f'mcp-{reopened}.log').open('w') as log:
                async with open_mcp_session(log,environment=env) as s:
                    async def call(tool,**args):
                        result=await call_workflow(s,tool,args,tmp_path/'calls.jsonl')
                        if tool=='java_fast_test' and result.get('test_run_id'):
                            result=dict((await s.call_tool(tool,{'action':'result','test_run_id':result['test_run_id']})).structuredContent)
                        return result
                    async def test(ok=True):
                        result=await call('java_fast_test',**common,tests=['example.ReadyTest'])
                        assert result.get('passed') is ok,result
                        return result
                    try:
                        first=await test()
                        # Maven packages only the producer; the app stays on JDT.
                        assert not first.get('compile_backend'), first
                        world = next((tmp_path / "cache/jolink-runtime/fast-test").glob("*/build-world.json"))
                        modules = json.loads(world.read_text())["world"]["modules"]
                        artifacts = next(m for m in modules if Path(m["module_root"]) == app).get("prepared_artifacts", {})
                        assert (str(lib) in artifacts) == package_goal
                        if package_goal:
                            with zipfile.ZipFile(artifacts[str(lib)]) as jar:
                                assert "context.txt" in jar.namelist()
                        warm=await test();assert warm.get('compiled_source_count')==0,warm
                        launch=await call('java_application',**common,action='launch',main_class='example.App',ready_port=port,jdwp_port=reserve_local_port())
                        assert launch.get('ok') and http()==('B' if reopened else 'A'),launch
                        if not reopened:
                            # Only the file reached via a missing property's default changes.
                            spec.write_text('B');expected.write_text('B')
                            await test();assert http()=='A'
                            r=await call('java_application',action='restart',timeout=30)
                            assert r.get('ok') and http()=='B',r
                            spec.write_text('broken');await test(False);assert http()=='B'
                            spec.write_text('B');await test()
                        r=await call('java_application',action='restart',hotswap=False,timeout=30)
                        assert r.get('ok') and http()=='B',r
                    finally:await s.call_tool('java_application',{'action':'stop'})
    anyio.run(scenario)
