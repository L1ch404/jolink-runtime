package io.jolink.maven;

import java.io.File;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.*;
import org.apache.maven.execution.MavenSession;
import org.apache.maven.lifecycle.DefaultLifecycles;
import org.apache.maven.model.Dependency;
import org.apache.maven.model.Plugin;
import org.apache.maven.model.PluginExecution;
import org.apache.maven.model.Resource;
import org.apache.maven.project.MavenProject;

/** Discover tools from Maven's effective models before constructing a plan:
 * even looking up a goal's default phase can require the plugin's binary. */
final class ReactorPluginBootstrap {
    static boolean request(MavenSession session, MavenProject target, Map<String, MavenProject> reactor,
                           Path output) throws Exception {
        if (reactor.size() < 2 || Boolean.getBoolean("jolink.probe.pluginsReady")) return false;
        Set<MavenProject> consumers = new LinkedHashSet<>();
        consumers.add(target);
        consumers.addAll(session.getProjectDependencyGraph().getUpstreamProjects(target, true));
        Set<MavenProject> tools = new LinkedHashSet<>();
        List<String> phases = session.getContainer().lookup(DefaultLifecycles.class).get("package").getPhases();
        for (MavenProject consumer : consumers) {
            // An upstream producer can require packaging; a selected module
            // only needs the stages used by its launch or test preparation.
            String end = consumer != target ? "package" : "runtime".equals(System.getProperty("jolink.probe.scope"))
                    ? "compile" : "process-test-classes";
            List<String> active = phases.subList(0, phases.indexOf(end) + 1);
            for (Plugin plugin : consumer.getBuildPlugins()) {
                if (!used(plugin, active)) continue;
                MavenProject local = reactor.get(plugin.getKey() + ":" + plugin.getVersion());
                if (local != null && local != consumer) tools.add(local);
                for (Dependency dep : plugin.getDependencies()) {
                    local = reactor.get(dep.getGroupId() + ":" + dep.getArtifactId() + ":" + dep.getVersion());
                    if (local != null && local != consumer) tools.add(local);
                }
            }
        }
        if (tools.isEmpty()) return false;

        Set<MavenProject> producers = new LinkedHashSet<>(tools);
        List<String> selectors = new ArrayList<>();
        for (MavenProject project : tools) {
            selectors.add(project.getGroupId() + ":" + project.getArtifactId());
            producers.addAll(session.getProjectDependencyGraph().getUpstreamProjects(project, true));
        }
        Set<String> files = new TreeSet<>(), inputs = new TreeSet<>(), artifacts = new TreeSet<>();
        for (MavenProject p : reactor.values()) {
            File pom = ConfigurationSnapshot.sourcePom(p);
            if (pom != null) files.add(pom.getCanonicalPath());
            if (!producers.contains(p)) continue;
            if (pom != null) inputs.add(pom.getCanonicalPath());
            String prefix = p.getGroupId().replace('.', '/') + "/" + p.getArtifactId() + "/" + p.getVersion()
                    + "/" + p.getArtifactId() + "-" + p.getVersion();
            artifacts.add(prefix + ".pom");
            if ("pom".equals(p.getPackaging())) continue;
            artifacts.add(prefix + "." + p.getArtifact().getArtifactHandler().getExtension());
            for (String source : p.getCompileSourceRoots()) input(inputs, p, source);
            for (String source : p.getTestCompileSourceRoots()) input(inputs, p, source);
            for (Resource r : p.getResources()) input(inputs, p, r.getDirectory());
            for (Resource r : p.getTestResources()) input(inputs, p, r.getDirectory());
            input(inputs, p, "src");
        }
        StringBuilder json = new StringBuilder("{");
        ExportBuildWorldMojo.stringList(json, "projects", selectors, false);
        org.apache.maven.rtinfo.RuntimeInformation runtime =
                session.getContainer().lookup(org.apache.maven.rtinfo.RuntimeInformation.class);
        ExportBuildWorldMojo.field(json, "mavenVersion", runtime.getMavenVersion(), true);
        ExportBuildWorldMojo.booleanField(json, "chainedRepository", runtime.isMavenVersion("[3.9.0,)"), true);
        ExportBuildWorldMojo.stringList(json, "poms", new ArrayList<>(files), true);
        ExportBuildWorldMojo.stringList(json, "inputs", new ArrayList<>(inputs), true);
        ExportBuildWorldMojo.stringList(json, "artifacts", new ArrayList<>(artifacts), true);
        Files.write(output.resolve("reactor-plugins.json"), json.append('}').toString().getBytes(StandardCharsets.UTF_8));
        return true;
    }

    private static void input(Set<String> inputs, MavenProject p, String path) throws IOException {
        File file = new File(path);
        if (!file.isAbsolute()) file = new File(p.getBasedir(), path);
        if (!file.getCanonicalFile().equals(p.getBasedir().getCanonicalFile())) inputs.add(file.getCanonicalPath());
    }

    private static boolean used(Plugin plugin, List<String> active) {
        // Providers are selected separately for the requested Surefire/Failsafe execution.
        if ("org.apache.maven.plugins".equals(plugin.getGroupId())
                && ("maven-surefire-plugin".equals(plugin.getArtifactId()) || "maven-failsafe-plugin".equals(plugin.getArtifactId())))
            return false;
        for (PluginExecution e : plugin.getExecutions())
            if (!e.getGoals().isEmpty() && (e.getPhase() == null || active.contains(e.getPhase()))) return true;
        return false;
    }
}
