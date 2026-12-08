package io.jolink.maven;

import java.io.File;
import java.util.*;
import java.util.jar.JarFile;
import org.apache.maven.RepositoryUtils;
import org.apache.maven.model.Plugin;
import org.apache.maven.project.MavenProject;
import org.eclipse.aether.RepositorySystem;
import org.eclipse.aether.RepositorySystemSession;
import org.eclipse.aether.artifact.Artifact;
import org.eclipse.aether.artifact.DefaultArtifact;
import org.eclipse.aether.collection.CollectRequest;
import org.eclipse.aether.graph.Dependency;
import org.eclipse.aether.resolution.ArtifactResult;
import org.eclipse.aether.resolution.ArtifactRequest;
import org.eclipse.aether.resolution.DependencyRequest;

/** Identify the provider and runtime libraries that a standalone Runner can actually use. */
final class TestProviderDependencies {
    final Set<String> extra = new LinkedHashSet<>();
    String framework;
    private boolean select(String name) {
        if (framework != null && !name.equals(framework)) return false;
        framework = name;
        return true;
    }
    private static String key(Artifact a) {
        return a.getGroupId() + ":" + a.getArtifactId() + ":" + a.getExtension() + ":" + a.getClassifier();
    }
    static TestProviderDependencies resolve(Plugin plugin, MavenProject project, RepositorySystem resolver,
            RepositorySystemSession session) throws Exception {
        TestProviderDependencies result = new TestProviderDependencies();
        Map<String,File> projectFiles = new HashMap<>();
        for (org.apache.maven.artifact.Artifact a : project.getArtifacts())
            if (a.getFile() != null) projectFiles.put(key(RepositoryUtils.toArtifact(a)), a.getFile().getCanonicalFile());
        Map<String,File> runtime = new HashMap<>(projectFiles);
        Map<String,File> pluginRuntime = new LinkedHashMap<>();
        boolean pluginEngine = false;
        String platformVersion = null;
        for (org.apache.maven.model.Dependency d : plugin.getDependencies()) {
            Dependency dep = RepositoryUtils.toDependency(d, session.getArtifactTypeRegistry());
            Artifact root = dep.getArtifact();
            File rootFile = resolver.resolveArtifact(session, new ArtifactRequest(root,
                    project.getRemotePluginRepositories(), "plugin")).getArtifact().getFile();
            String builtin = builtinProvider(rootFile);
            if (builtin != null) {
                if (!result.select(builtin)) return null;
                continue;
            }
            if ("org.apache.maven.surefire".equals(root.getGroupId())
                    && ("surefire-junit47".equals(root.getArtifactId()) || "surefire-junit4".equals(root.getArtifactId()))
                    && "jar".equals(root.getExtension()) && root.getClassifier().isEmpty()
                    && root.getVersion().equals(plugin.getVersion())) {
                // This dependency selects Surefire's JUnit 4 provider; its Maven implementation
                // libraries do not belong on the test application's classpath.
                if (!result.select("junit4")) return null;
                continue;
            }
            boolean seenRoot = false;
            for (ArtifactResult r : closure(d, project, resolver, session)) {
                Artifact artifact = r.getArtifact();
                String id = key(artifact);
                if ("org.junit.platform:junit-platform-engine:jar:".equals(id))
                    platformVersion = artifact.getVersion();
                File file = artifact.getFile().getCanonicalFile();
                pluginRuntime.put(id, file);
                if (id.equals(key(root))) seenRoot = true;
                if ("jar".equals(artifact.getExtension())) {
                    if (service(file, "org.apache.maven.surefire.api.provider.SurefireProvider")
                            || service(file, "org.apache.maven.surefire.providerapi.SurefireProvider")) return null;
                    pluginEngine |= service(file, "org.junit.platform.engine.TestEngine");
                }
            }
            if (!seenRoot) return null;
        }
        // Surefire puts plugin dependencies on the provider side when they supply
        // a Platform engine. Ordinary plugin libraries are NOT test dependencies.
        if (pluginEngine) {
            if (!result.select("junit5")) return null;
            for (Map.Entry<String,File> entry : pluginRuntime.entrySet()) {
                File previous = runtime.put(entry.getKey(), entry.getValue());
                if (previous != null && !previous.equals(entry.getValue())) return null;
                if (!projectFiles.containsKey(entry.getKey())) result.extra.add(entry.getValue().getPath());
            }
        }
        // Surefire's smart engine resolution: plugin-side engine selection wins;
        // otherwise an API-only project uses that API's exact engine version.
        // Do not choose versions from whatever jars happen to be cached locally.
        if (!pluginEngine && (result.framework == null || "junit5".equals(result.framework)) && !projectFiles.containsKey("org.junit.jupiter:junit-jupiter-engine:jar:")) {
            org.apache.maven.artifact.Artifact api = project.getArtifactMap().get("org.junit.jupiter:junit-jupiter-api");
            if (api != null) {
                platformVersion = addEngine("org.junit.jupiter", "junit-jupiter-engine", api.getBaseVersion(),
                        project, resolver, session, runtime, result);
                if ((project.getArtifactMap().containsKey("junit:junit") || project.getArtifactMap().containsKey("junit:junit-dep"))
                        && !projectFiles.containsKey("org.junit.vintage:junit-vintage-engine:jar:"))
                    addEngine("org.junit.vintage", "junit-vintage-engine", api.getBaseVersion(),
                            project, resolver, session, runtime, result);
                result.select("junit5");
            }
        }
        if ("junit5".equals(result.framework) && platformVersion != null
                && !projectFiles.containsKey("org.junit.platform:junit-platform-engine:jar:")
                && !runtime.containsKey("org.junit.platform:junit-platform-launcher:jar:")) {
            // The normal project launcher companion resolver cannot see an engine
            // that exists solely on the plugin side. Resolve its exact companion,
            // not whichever launcher happens to be present in the local cache.
            Artifact launcher = new DefaultArtifact("org.junit.platform", "junit-platform-launcher", "jar", platformVersion);
            result.extra.add(resolver.resolveArtifact(session, new ArtifactRequest(launcher,
                    project.getRemotePluginRepositories(), "plugin")).getArtifact().getFile().getCanonicalPath());
        }
        return result;
    }

    static List<ArtifactResult> closure(org.apache.maven.model.Dependency dependency, MavenProject project,
            RepositorySystem resolver, RepositorySystemSession session) throws Exception {
        CollectRequest request = new CollectRequest().setRepositories(project.getRemotePluginRepositories());
        for (org.apache.maven.artifact.Artifact artifact : project.getArtifacts())
            request.addManagedDependency(new Dependency(RepositoryUtils.toArtifact(artifact), "runtime"));
        request.addDependency(RepositoryUtils.toDependency(dependency, session.getArtifactTypeRegistry()).setScope("runtime"));
        return resolver.resolveDependencies(session, new DependencyRequest(request,
                (node, parents) -> node.getDependency() == null || Arrays.asList("compile","runtime","").contains(node.getDependency().getScope())))
                .getArtifactResults();
    }

    private static boolean service(File file, String type) throws Exception {
        String name = "META-INF/services/" + type;
        if (file.isDirectory() || !file.exists()) return new File(file, name).isFile();
        try (JarFile jar = new JarFile(file)) { return jar.getJarEntry(name) != null; }
    }

    private static String builtinProvider(File file) throws Exception {
        if (!file.isFile()) return null;
        Map<String,String> names = new HashMap<>();
        for (String prefix : Arrays.asList("org.apache.maven.surefire.", "org.apache.maven.shadefire.surefire.")) {
            names.put(prefix+"junitplatform.JUnitPlatformProvider", "junit5");
            names.put(prefix+"junit4.JUnit4Provider", "junit4");
            names.put(prefix+"junitcore.JUnitCoreProvider", "junit4");
            names.put(prefix+"junit.JUnit3Provider", "junit3");
            names.put(prefix+"testng.TestNGProvider", "testng");
        }
        Set<String> frameworks = new HashSet<>();
        try (JarFile jar = new JarFile(file)) {
            for (String type : Arrays.asList("org.apache.maven.surefire.api.provider.SurefireProvider", "org.apache.maven.surefire.providerapi.SurefireProvider")) {
                java.util.jar.JarEntry entry = jar.getJarEntry("META-INF/services/"+type);
                if (entry == null) continue;
                try (java.io.BufferedReader reader = new java.io.BufferedReader(new java.io.InputStreamReader(jar.getInputStream(entry), java.nio.charset.StandardCharsets.UTF_8))) {
                    for (String line; (line=reader.readLine()) != null;) {
                        String name = line.split("#",2)[0].trim();
                        if (name.isEmpty()) continue;
                        if (!names.containsKey(name)) return null;
                        frameworks.add(names.get(name));
                    }
                }
            }
        }
        return frameworks.size()==1 ? frameworks.iterator().next() : null;
    }

    private static String addEngine(String group, String name, String version, MavenProject project,
            RepositorySystem resolver, RepositorySystemSession session, Map<String,File> runtime,
            TestProviderDependencies result) throws Exception {
        CollectRequest request = new CollectRequest().setRepositories(project.getRemotePluginRepositories());
        request.addDependency(new Dependency(new DefaultArtifact(group, name, "jar", version), "runtime"));
        // Retain the project's dependency mediation, as Surefire narrows provider
        // dependencies against test dependencies before creating its classloader.
        for (org.apache.maven.artifact.Artifact artifact : project.getArtifacts())
            request.addManagedDependency(new Dependency(RepositoryUtils.toArtifact(artifact), "runtime"));
        String platform = null;
        for (ArtifactResult resolved : resolver.resolveDependencies(session, new DependencyRequest(request,
                (node, parents) -> node.getDependency() == null ||
                        Arrays.asList("compile", "runtime", "").contains(node.getDependency().getScope()))).getArtifactResults()) {
            Artifact artifact = resolved.getArtifact();
            String id = key(artifact);
            if ("org.junit.platform:junit-platform-engine:jar:".equals(id)) platform = artifact.getVersion();
            if (!runtime.containsKey(id)) {
                File file = artifact.getFile().getCanonicalFile();
                runtime.put(id, file);
                result.extra.add(file.getPath());
            }
        }
        return platform;
    }
}
