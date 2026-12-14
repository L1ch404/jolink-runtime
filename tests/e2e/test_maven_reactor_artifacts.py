"""Consumer compilation and Runtime must use the producer's transformed artifact."""
import json
import os
import subprocess
import shutil
from pathlib import Path
from urllib.request import build_opener, ProxyHandler

import anyio
import pytest
from java_support import open_mcp_session, call_workflow, require_real_mcp_java_e2e, reserve_local_port


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("mode", ["shade", "shade-native", "plugin-library", "package-resource"])
def test_reactor_artifact_producers_and_plugin_dependency_scope(tmp_path, mode):
    require_real_mcp_java_e2e()
    home = os.environ.get("JOLINK_TEST_JAVA17_HOME")
    native_consumer = mode == "shade-native"
    if native_consumer:
        mode = "shade"
    if not home: pytest.skip("JDK17 required")
    root=tmp_path/"project";root.mkdir()
    def write(path,text):
        p=root/path;p.parent.mkdir(parents=True,exist_ok=True);p.write_text(text);return p
    write("pom.xml", '''<project><modelVersion>4.0.0</modelVersion><groupId>example</groupId><artifactId>parent</artifactId><version>1</version><packaging>pom</packaging>
<modules><module>raw</module><module>packed</module><module>app</module><module>unused</module></modules>
<properties><maven.compiler.release>17</maven.compiler.release><project.build.sourceEncoding>UTF-8</project.build.sourceEncoding></properties>
<build><pluginManagement><plugins>
<plugin><artifactId>maven-compiler-plugin</artifactId><version>3.13.0</version></plugin>
<plugin><artifactId>maven-resources-plugin</artifactId><version>3.3.1</version></plugin>
<plugin><artifactId>maven-jar-plugin</artifactId><version>3.3.0</version></plugin>
<plugin><artifactId>maven-surefire-plugin</artifactId><version>3.2.5</version></plugin>
</plugins></pluginManagement></build></project>''')
    parent='<parent><groupId>example</groupId><artifactId>parent</artifactId><version>1</version></parent>'
    def pom(module,content): write(module+"/pom.xml",'<project><modelVersion>4.0.0</modelVersion>'+parent+'<artifactId>'+module+'</artifactId>'+content+'</project>')
    def dep(name): return '<dependency><groupId>example</groupId><artifactId>'+name+'</artifactId><version>1</version></dependency>'
    junit='<dependency><groupId>junit</groupId><artifactId>junit</artifactId><version>4.13.2</version><scope>test</scope></dependency>'
    pom("raw",'<dependencies>'+junit+'</dependencies>')
    producer=write("raw/src/main/java/original/Value.java",'package original; public class Value { public static String value(){return "A";} }')
    # Ensure a test execution is never pulled in by artifact production.
    write("raw/src/test/java/ForbiddenTest.java", 'public class ForbiddenTest { @org.junit.Test public void forbidden(){org.junit.Assert.fail("unselected test ran");} }')
    shade='''<build><plugins><plugin><artifactId>maven-shade-plugin</artifactId><version>3.6.0</version><executions><execution>
<phase>package</phase><goals><goal>shade</goal></goals><configuration><relocations><relocation><pattern>original</pattern><shadedPattern>relocated</shadedPattern></relocation></relocations></configuration>
</execution></executions></plugin></plugins></build>'''
    if mode=="package-resource":
        token=write('packed/assembly-value.txt','A')
        extra='''<build><plugins><plugin><artifactId>maven-antrun-plugin</artifactId><version>3.2.0</version><executions><execution>
<phase>prepare-package</phase><goals><goal>run</goal></goals><configuration><target>
<available classname="org.junit.Test" classpathref="maven.test.classpath" property="has.test.tool"/>
<fail unless="has.test.tool" message="Producer Mojo cannot resolve test scope"/>
<copy file="${project.basedir}/assembly-value.txt" tofile="${project.build.outputDirectory}/artifact-value.txt" overwrite="true"/></target></configuration>
</execution></executions></plugin></plugins></build>'''
    else:
        extra=shade if mode=='shade' else '''<build><plugins><plugin><artifactId>maven-source-plugin</artifactId><version>3.3.1</version><executions><execution><phase>package</phase><goals><goal>jar</goal></goals></execution></executions></plugin></plugins></build>'''
    if mode == "shade":
        # Count real packaging passes, even when javac would report "up to date".
        extra = extra.replace('</plugins>', '''<plugin><artifactId>maven-antrun-plugin</artifactId><version>3.2.0</version>
<executions><execution><phase>prepare-package</phase><goals><goal>run</goal></goals><configuration><target>
<echo file="${project.build.directory}/package-count" append="true" message="x"/>
</target></configuration></execution></executions></plugin></plugins>''')
    pom("packed",'<dependencies>'+dep("raw")+(junit if mode=="package-resource" else "")+'</dependencies>'+extra)
    write("packed/src/main/java/pluginonly/Marker.java",'package pluginonly; public class Marker {}')
    pom("unused","");write("unused/src/main/java/Broken.java","not java")
    junit='<dependency><groupId>junit</groupId><artifactId>junit</artifactId><version>4.13.2</version><scope>test</scope></dependency>'
    plugin='<build><plugins><plugin><artifactId>maven-surefire-plugin</artifactId><configuration><useSystemClassLoader>false</useSystemClassLoader></configuration><dependencies>'+dep("packed")+'</dependencies></plugin></plugins></build>'
    native_options = ('<build><plugins><plugin><artifactId>maven-compiler-plugin</artifactId>'
                      '<configuration><implicit>none</implicit></configuration></plugin></plugins></build>')
    pom("app",'<dependencies>'+junit+(dep("packed") if mode!="plugin-library" else "")+'</dependencies>'
        +(plugin if mode=="plugin-library" else native_options if native_consumer else ""))
    port=reserve_local_port()
    source=write("app/src/main/java/example/App.java",'''package example; public class App {
 public static String value()throws Exception{return VALUE;}
 public static void main(String[] args)throws Exception {
  try { Class.forName("org.junit.Test"); throw new AssertionError("Test dependency leaked into application"); }
  catch (ClassNotFoundException expected) {}
  com.sun.net.httpserver.HttpServer server=com.sun.net.httpserver.HttpServer.create(new java.net.InetSocketAddress("127.0.0.1",PORT),0);
  server.createContext("/",e->{try{byte[] b=value().getBytes("UTF-8");e.sendResponseHeaders(200,b.length);e.getResponseBody().write(b);e.close();}catch(Exception x){throw new RuntimeException(x);}});server.start();
 }
}'''.replace('PORT',str(port)).replace('VALUE','relocated.Value.value()' if mode=="shade" else
    'new String(pluginonly.Marker.class.getResourceAsStream("/artifact-value.txt").readAllBytes(),"UTF-8")' if mode=='package-resource' else '"A"'))
    expected=tmp_path/"expected.txt";expected.write_text("A")
    write("app/src/test/java/example/AppTest.java",'''package example; public class AppTest { @org.junit.Test public void value()throws Exception {
 org.junit.Assert.assertEquals(new String(java.nio.file.Files.readAllBytes(java.nio.file.Paths.get(EXPECTED)),"UTF-8"),App.value());
 CHECK
}}'''.replace('EXPECTED',json.dumps(str(expected))).replace('CHECK','''try {Class.forName("pluginonly.Marker");org.junit.Assert.fail("plugin library leaked into test classpath");}catch(ClassNotFoundException expected){}
 org.junit.Assert.assertSame(ClassLoader.getSystemClassLoader(),getClass().getClassLoader());
 org.junit.Assert.assertSame(Thread.currentThread().getContextClassLoader(),getClass().getClassLoader());
 org.junit.Assert.assertSame(getClass(),ClassLoader.getSystemClassLoader().loadClass("example.AppTest"));
 org.junit.Assert.assertNotNull(Class.forName("java.sql.Connection"));''' if mode=="plugin-library" else
    'org.junit.Assert.assertTrue(TYPE.class.getProtectionDomain().getCodeSource().getLocation().getPath().endsWith(".jar"));'.replace('TYPE','relocated.Value' if mode=='shade' else 'pluginonly.Marker')))
    env={**os.environ,'JAVA_HOME':home,'PATH':home+'/bin'+os.pathsep+os.environ['PATH'], 'XDG_CACHE_HOME':str(tmp_path/'cache')}
    if os.name=="nt":env['LOCALAPPDATA']=env['XDG_CACHE_HOME']
    oracle=tmp_path/'native';shutil.copytree(root,oracle)
    native=subprocess.run(['mvn','-B','-pl','app','-am','-Dtest=example.AppTest','-Dsurefire.failIfNoSpecifiedTests=false','package'],
                          cwd=oracle,env=env,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,timeout=300)
    (tmp_path/'native.log').write_text(native.stdout)
    assert native.returncode==0,native.stdout[-10000:]
    if mode=='plugin-library':
        # An unrelated Failsafe environment must not add its producer to a Surefire run.
        p=root/'app/pom.xml'
        p.write_text(p.read_text().replace('</plugins>', '<plugin><artifactId>maven-failsafe-plugin</artifactId><version>3.2.5</version><dependencies>'+dep('unused')+'</dependencies><executions><execution><goals><goal>integration-test</goal></goals></execution></executions></plugin></plugins>'))
        write('app/src/test/java/example/AppIT.java','package example; public class AppIT extends AppTest {}')
    common=dict(project_path=str(root/'app'),java_home=home,build_java_home=home,timeout=30)
    def http():
        with build_opener(ProxyHandler({})).open(f"http://127.0.0.1:{port}/",timeout=5) as r:return r.read().decode()
    async def scenario():
        for reopen in (False,True):
            with (tmp_path/f'mcp-{reopen}.log').open('w') as log:
                async with open_mcp_session(log,environment=env) as session:
                    async def call(tool,**args):return await call_workflow(session,tool,args,tmp_path/'calls.jsonl')
                    async def test():
                        r=await call('java_fast_test',**common,tests=['example.AppTest'])
                        if not r.get('passed') and r.get('test_run_id'):r=await call('java_fast_test',action='result',test_run_id=r['test_run_id'])
                        assert r.get('passed'),r
                        return r
                    try:
                        first = await test()
                        assert first.get("compile_backend") == ("maven_native" if native_consumer else None), first
                        assert 'compile_ms' not in await test()
                        r=await call('java_application',**common,action='launch',main_class='example.App',ready_port=port,jdwp_port=reserve_local_port())
                        assert r.get('ok') and http()==('B' if reopen else 'A'),r
                        assert r["fast_update"]["strategy"] == ("maven_native" if native_consumer else "jdt_incremental")
                        count = root / "packed/target/package-count"
                        if mode == "shade":
                            assert count.read_text() == (before_reopen if reopen else "x")
                            if reopen and not native_consumer:
                                await call("java_application", action="stop")
                                # Only remove the current test input after its JVM has stopped.
                                world = next((tmp_path/"cache/jolink-runtime/fast-test").glob("*/build-world.json"))
                                paths = json.loads(world.read_text())["world"]["main_dependencies"]
                                jar = next(Path(p) for p in paths if Path(p).name == "packed-1.jar")
                                assert jar.is_relative_to(tmp_path / "cache")
                                jar.unlink()
                                await test()
                                assert jar.is_file() and count.read_text() == before_reopen + "x"
                        if reopen:continue
                        if mode == "shade":
                            original = source.read_text()
                            for suffix in ("!", ""):
                                source.write_text(original.replace("return relocated.Value.value()", f'return relocated.Value.value() + "{suffix}"'))
                                expected.write_text("A" + suffix)
                                changed_test = await test()
                                if not native_consumer:
                                    assert changed_test["compiled_source_count"] == 1
                                assert http() != expected.read_text()
                                changed = await call("java_application", action="restart", timeout=30)
                                assert changed.get("apply_method") == "hotswap" and http() == expected.read_text(), changed
                            assert count.read_text() == "x"
                        edited=producer if mode=='shade' else token if mode=='package-resource' else source
                        edited.write_text('B' if mode=='package-resource' else edited.read_text().replace('"A"','"B"'));expected.write_text('B')
                        await test();assert http()=='A'
                        r=await call('java_application',action='restart',timeout=30)
                        assert r.get('ok') and http()=='B',r
                        assert 'compile_ms' not in await test()
                        r=await call('java_application',action='restart',hotswap=False,timeout=30)
                        assert r.get('ok') and http()=='B',r
                        saved=edited.read_text()
                        if mode == "shade":
                            assert count.read_text() == "xx"
                        if mode == "shade" and not native_consumer:
                            producer.unlink()
                            failed = await call("java_fast_test", **common, tests=["example.AppTest"])
                            assert not failed["ok"] and http() == "B", failed
                            producer.write_text(saved)
                            await test()
                        if mode=='package-resource':edited.unlink()
                        else:edited.write_text('not java')
                        bad=await call('java_fast_test',**common,tests=['example.AppTest'])
                        assert bad.get('ok') is False,bad
                        assert http()=='B'
                        edited.write_text(saved);await test()
                        if mode == "shade":
                            before_reopen = count.read_text()
                        if mode=='plugin-library':
                            assert not (root/'unused/target/classes').exists()
                            bad=await call('java_fast_test',**common,tests=['example.AppIT'])
                            assert bad.get('ok') is False,bad
                            await test()
                    finally:await call('java_application',action='stop')
        if mode!='plugin-library':assert not (root/'unused/target/classes').exists()
        assert not (root/'raw/target/test-classes').exists()
    anyio.run(scenario)
