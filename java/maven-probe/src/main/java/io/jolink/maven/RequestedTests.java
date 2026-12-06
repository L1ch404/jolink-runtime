package io.jolink.maven;

import org.apache.maven.plugin.MojoExecution;
import org.apache.maven.project.MavenProject;
import org.codehaus.plexus.util.xml.Xpp3Dom;

/** Explicit test selection needs compiled tests/resources, even when the batch build skips them. */
final class RequestedTests {
    static void configure(MavenProject project, MojoExecution execution, Xpp3Dom configuration) {
        if (!Boolean.parseBoolean(project.getProperties().getProperty("jolink.probe.testSourcesRequired", "false"))) return;
        if (!"org.apache.maven.plugins".equals(execution.getGroupId())) return;
        boolean compiler = "maven-compiler-plugin".equals(execution.getArtifactId()) && "testCompile".equals(execution.getGoal());
        boolean resources = "maven-resources-plugin".equals(execution.getArtifactId()) && "testResources".equals(execution.getGoal());
        if (!(compiler || resources) || !execution.getMojoDescriptor().getParameterMap().containsKey("skip")) return;
        Xpp3Dom skip = configuration.getChild("skip");
        if (skip == null) { skip = new Xpp3Dom("skip"); configuration.addChild(skip); }
        skip.setValue("false");
    }
}
