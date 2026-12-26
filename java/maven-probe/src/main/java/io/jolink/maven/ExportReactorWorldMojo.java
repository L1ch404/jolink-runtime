package io.jolink.maven;

import java.io.File;
import java.io.IOException;
import io.jolink.compiler.ErrorPronePatching;
import java.util.*;
import org.apache.maven.RepositoryUtils;
import org.apache.maven.execution.MavenSession;
import org.apache.maven.model.io.xpp3.MavenXpp3Writer;
import org.apache.maven.plugin.AbstractMojo;
import org.apache.maven.plugin.MojoExecutionException;
import org.apache.maven.plugins.annotations.*;
import org.apache.maven.project.*;
import org.apache.maven.repository.RepositorySystem;
import org.eclipse.aether.DefaultRepositorySystemSession;
import org.eclipse.aether.artifact.Artifact;
import org.eclipse.aether.graph.Dependency;
import org.eclipse.aether.repository.*;

/** Resolve Maven dependencies against local module outputs without a compile lifecycle. */
@Mojo(name="export-reactor-world", aggregator=true, requiresProject=true, threadSafe=true)
public final class ExportReactorWorldMojo extends AbstractMojo {
    @Parameter(defaultValue="${session}", readonly=true) private MavenSession session;
    @Parameter(property="jolink.probe.outputDirectory", required=true) private File output;
    @Parameter(property="jolink.probe.targetDirectory", required=true) private File target;
    @Parameter(property="jolink.probe.scope", defaultValue="test") private String scope;
    @Parameter(property="jolink.probe.testClasses") private String testClasses;
    @Parameter(property="jolink.probe.mainClass") private String mainClass;
    @Parameter(property="jolink.probe.sourceFiles") private String sourceFiles;
    @Component private ProjectDependenciesResolver resolver;
    @Component private org.apache.maven.artifact.factory.ArtifactFactory artifactFactory;
    @Component private RepositorySystem repositories;
    @Component private org.eclipse.aether.RepositorySystem artifactResolver;
    @Component private org.apache.maven.lifecycle.internal.LifecycleExecutionPlanCalculator executionPlans;
    @Component private org.apache.maven.plugin.BuildPluginManager pluginManager;
    @Component private org.apache.maven.model.building.ModelProcessor modelProcessor;
    @Component private org.apache.maven.lifecycle.internal.MojoExecutor mojoExecutor;

    public void execute() throws MojoExecutionException {
        // Maven already loaded the injected repository settings. Downstream
        // Mojos must see the user's original path, never our disposable copy.
        File injected = session.getRequest().getUserSettingsFile();
        try {
            String original = System.getProperty("jolink.probe.userSettings");
            if (original != null) session.getRequest().setUserSettingsFile(new File(original));
            ConfigurationSnapshot configuration = ConfigurationSnapshot.capture(session.getProjects(), modelProcessor);
            Map<String, MavenProject> projects = new LinkedHashMap<>();
            MavenProject selected = null;
            for (MavenProject p : session.getProjects()) {
                projects.put(p.getGroupId()+":"+p.getArtifactId()+":"+p.getVersion(), p);
                if (p.getBasedir().getCanonicalFile().equals(target.getCanonicalFile())) selected = p;
            }
            output.mkdirs();
            boolean postOnly = "post".equals(System.getProperty("jolink.probe.nativeCompile"));
            boolean nativeBuild = System.getProperty("jolink.probe.nativeCompile") != null;
            Set<MavenProject> compile = nativeBuild
                    ? NativeCompilation.usePreparedOutputs(session.getProjects(), output, postOnly) : Collections.emptySet();
            if (!nativeBuild && "test".equals(scope) && testClasses == null && selected != null
                    && "pom".equals(selected.getPackaging())) {
                selected = SourceModuleSelection.select(session.getProjects(), selected, target,
                        "", true, null, output.toPath());
            } else if (testClasses != null && !testClasses.trim().isEmpty()) {
                selected = SourceModuleSelection.select(session.getProjects(), selected, target,
                        testClasses, true, sourceFiles, output.toPath());
            } else if (mainClass != null && !mainClass.trim().isEmpty()) {
                selected = SourceModuleSelection.select(session.getProjects(), selected, target,
                        mainClass, false, null, output.toPath());
            }
            if (selected == null) throw new MojoExecutionException("Target module is not in this reactor");
            if (!nativeBuild && ReactorPluginBootstrap.request(session, selected, projects, output.toPath())) return;
            java.nio.file.Files.write(output.toPath().resolve("selected-module.txt"),
                    selected.getBasedir().getCanonicalPath().getBytes(java.nio.charset.StandardCharsets.UTF_8));
            String selectedPlugins = System.getProperty("jolink.probe.testPlugins");
            if ("test".equals(scope) && selectedPlugins == null && System.getProperty("jolink.probe.nativeCompile") == null) {
                boolean needsSelection = false;
                for (String kind : Arrays.asList("surefire", "failsafe")) {
                    org.apache.maven.model.Plugin plugin = selected.getPlugin("org.apache.maven.plugins:maven-"+kind+"-plugin");
                    needsSelection |= plugin != null && !plugin.getDependencies().isEmpty();
                }
                if (needsSelection) {
                    StringBuilder runtime = new StringBuilder();
                    TestRuntimeConfiguration.appendExecutions(runtime, selected, session, pluginManager,
                            executionPlans, false, artifactResolver, session.getRepositorySession(), null);
                    java.nio.file.Files.write(output.toPath().resolve("test-runtime.selection"), runtime.toString().getBytes(java.nio.charset.StandardCharsets.UTF_8));
                    return; // Python reuses its existing execution selector before preparing plugin producers.
                }
            }
            final WorkspaceReader previous = session.getRepositorySession().getWorkspaceReader();
            Set<MavenProject> packaged = new LinkedHashSet<>();
            for (MavenProject p : projects.values())
                if (p.getContextValue(ReactorArtifacts.KEY) != null) packaged.add(p);
            ReactorArtifacts production = new ReactorArtifacts(session, executionPlans, pluginManager, mojoExecutor);
            DefaultRepositorySystemSession repositorySession = new DefaultRepositorySystemSession(session.getRepositorySession());
            repositorySession.setWorkspaceReader(new WorkspaceReader() {
                public WorkspaceRepository getRepository() { return new WorkspaceRepository("jolink-reactor"); }
                public File findArtifact(Artifact a) {
                    MavenProject p = projects.get(a.getGroupId()+":"+a.getArtifactId()+":"+a.getVersion());
                    if (p != null) {
                        if ("tests".equals(a.getClassifier()) && "jar".equals(a.getExtension())) return ReactorArtifacts.tests(p);
                        if (!a.getClassifier().isEmpty()) return previous == null ? null : previous.findArtifact(a);
                        if (a.getExtension().equals("pom")) return p.getFile();
                        if (a.getExtension().equals("jar")) return packaged.contains(p) ? ReactorArtifacts.file(p) : new File(p.getBuild().getOutputDirectory());
                    }
                    return previous == null ? null : previous.findArtifact(a);
                }
                public List<String> findVersions(Artifact a) {
                    List<String> versions = new ArrayList<>();
                    for (MavenProject p : projects.values())
                        if (p.getGroupId().equals(a.getGroupId()) && p.getArtifactId().equals(a.getArtifactId())) versions.add(p.getVersion());
                    if (previous != null) versions.addAll(previous.findVersions(a));
                    return versions;
                }
            });
            Deque<MavenProject> pending = new ArrayDeque<>();
            if ("upstream".equals(System.getProperty("jolink.probe.nativeCompile"))) pending.addAll(compile);
            else pending.add(selected);
            Set<String> visited = new HashSet<>();
            Set<String> testsRequired = new HashSet<>();
            Map<MavenProject, Set<MavenProject>> required = new LinkedHashMap<>();
            Map<MavenProject, CompilerExecutions> compilersByProject = new HashMap<>();
            Map<MavenProject, Set<MavenProject>> processorInputs = new HashMap<>();
            if ("test".equals(scope)) testsRequired.add(selected.getId());
            while (!pending.isEmpty()) {
                MavenProject p = pending.removeFirst();
                final boolean tests = testsRequired.contains(p.getId());
                if (!visited.add(p.getId()+":"+tests)) continue;
                // A production Mojo may load tools from test scope without
                // compiling or publishing this producer's test sources.
                boolean pluginInputs = !tests && !postOnly && p != selected && p.getContextValue(ReactorArtifacts.KEY) == null
                        && ReactorArtifacts.needsTestDependencies(production.stages(p));
                final boolean testDependencies = tests || pluginInputs;
                Set<MavenProject> upstream = required.computeIfAbsent(p, key -> new LinkedHashSet<>());
                DefaultDependencyResolutionRequest request = new DefaultDependencyResolutionRequest(p, repositorySession);
                org.eclipse.aether.graph.DependencyFilter filter = (node, parents) -> node.getDependency() == null
                        || testDependencies || !"test".equals(node.getDependency().getScope());
                request.setResolutionFilter(filter);
                DependencyResolutionResult resolved = resolver.resolve(request);
                Set<org.apache.maven.artifact.Artifact> artifacts = new LinkedHashSet<>();
                if (resolved.getDependencyGraph() != null)
                    RepositoryUtils.toArtifacts(artifacts, resolved.getDependencyGraph().getChildren(),
                            Collections.singletonList(p.getArtifact().getId()), filter);
                for (Dependency dependency : resolved.getDependencies()) {
                    if (!testDependencies && "test".equals(dependency.getScope())) continue;
                    Artifact a = dependency.getArtifact();
                    MavenProject local = projects.get(a.getGroupId()+":"+a.getArtifactId()+":"+a.getVersion());
                    if (local != null && (a.getClassifier().isEmpty() || "tests".equals(a.getClassifier())) && !"pom".equals(local.getPackaging())) {
                        if ("tests".equals(a.getClassifier())) testsRequired.add(local.getId());
                        upstream.add(local);
                        pending.add(local);
                        if (a.getClassifier().isEmpty() && production.transformed(local)) packaged.add(local);
                    }
                }
                ProjectDependencyContext.populate(p, artifacts, artifactFactory);
                if (tests) for (String name : Arrays.asList("maven-surefire-plugin", "maven-failsafe-plugin")) {
                    String kind = name.equals("maven-surefire-plugin") ? "surefire" : "failsafe";
                    if (selectedPlugins == null || !Arrays.asList(selectedPlugins.split(",")).contains(kind)) continue;
                    org.apache.maven.model.Plugin plugin = p.getPlugin("org.apache.maven.plugins:" + name);
                    if (plugin == null) continue;
                    for (org.apache.maven.model.Dependency dependency : plugin.getDependencies()) {
                        for (org.eclipse.aether.resolution.ArtifactResult resolvedPlugin : TestProviderDependencies.closure(dependency,p,artifactResolver,repositorySession)) {
                            Artifact artifact = resolvedPlugin.getArtifact();
                            MavenProject local = projects.get(artifact.getGroupId()+":"+artifact.getArtifactId()+":"+artifact.getVersion());
                            if (local == null || "pom".equals(local.getPackaging())) continue;
                            packaged.add(local);
                            if ("tests".equals(artifact.getClassifier())) testsRequired.add(local.getId());
                            if (local != p) { upstream.add(local); pending.add(local); }
                        }
                    }
                }
                p.getProperties().setProperty("jolink.probe.testSourcesRequired", Boolean.toString(tests));
                // Check the entire selected closure before even the first upstream
                // compiler runs. Packaging can invoke javac during Probe itself.
                CompilerExecutions compilers = CompilerExecutions.resolve(session, p, executionPlans, pluginManager, configuration);
                compilersByProject.put(p, compilers);
                // Distinct compiler passes cannot share one JDT project. Materialize
                // only an upstream producer and its prerequisites, never the entry.
                if (!nativeBuild && p != selected && "jar".equals(p.getPackaging())
                        && (compilers.main.nativeSourcePasses() || (tests && compilers.test.nativeSourcePasses())))
                    packaged.add(p);
                // Ordinary classpath fixtures stay as live JDT projects. A
                // modular fixture needs a binary patch view for its consumers.
                if (tests && p != selected && ModuleConfiguration.descriptor(p.getCompileSourceRoots()) != null)
                    packaged.add(p);
                if (!postOnly && (compilers.main.patchesSources(false) || (tests && compilers.test.patchesSources(true)))) {
                    ErrorPronePatching.report(output.toPath());
                    throw new MojoExecutionException(ErrorPronePatching.MESSAGE);
                }
                Set<MavenProject> processors = ReactorProcessorDependencies.collect(p,
                        compilers, tests, projects.values(),
                        testsRequired, artifactResolver, repositorySession);
                upstream.addAll(processors);
                processorInputs.put(p, processors);
                pending.addAll(processors);
            }
            // Maven's graph omits annotationProcessorPaths. Include those edges
            // while preserving its order for unrelated modules.
            Set<MavenProject> prepareCompile = new LinkedHashSet<>(packaged);
            // Discover all processor edges against reactor outputs first. Only
            // then switch the workspace reader to the packaged loading paths.
            for (Set<MavenProject> processors : processorInputs.values()) prepareCompile.addAll(processors);
            boolean expanded;
            do { expanded = false;
                for (MavenProject p : new ArrayList<>(prepareCompile)) expanded |= prepareCompile.addAll(required.getOrDefault(p, Collections.emptySet()));
            } while (expanded);
            // Packaging/transform Mojos consume dependency artifacts, not exploded
            // class directories. Materialize their required reactor closure too.
            packaged.addAll(prepareCompile);
            String cacheRoot = System.getProperty("jolink.probe.artifactCache");
            Set<File> requestedTestJars = ReactorTestPatches.requestedArchives(compilersByProject);
            for (MavenProject p : ReactorProcessorDependencies.order(session.getProjects(), required)) {
                ReactorArtifacts.bind(p, projects, packaged);
                if (prepareCompile.contains(p)) p.setContextValue(ReactorArtifacts.COMPILE, true);
                if (nativeBuild) {
                    if (p.getContextValue(ReactorArtifacts.KEY) != null) continue;
                    NativeCompilation.execute(session, p, executionPlans, pluginManager, output, testsRequired.contains(p.getId()), getLog());
                    if (!postOnly && packaged.contains(p)) production.execute(p, getLog());
                    continue;
                }
                new SourcePreparation(executionPlans, pluginManager, getLog()).execute(session, p, testsRequired.contains(p.getId()));
                if (packaged.contains(p)) {
                    boolean tests = testsRequired.contains(p.getId());
                    CompilerExecutions compilers = compilersByProject.get(p);
                    ReactorArtifactCache cache = cacheRoot != null
                            ? new ReactorArtifactCache(p, configuration, new File(cacheRoot).toPath(),
                                    compilers.main, production.stages(p), processorInputs.get(p)) : null;
                    if (cache == null || !cache.reuse(getLog())) {
                        NativeCompilation.execute(session, p, executionPlans, pluginManager, output, tests && cache == null, getLog(), true, null);
                        production.execute(p, getLog());
                        if (cache != null) cache.save(getLog());
                    }
                    if (tests && cache != null) {
                        org.apache.maven.plugin.MojoExecution jar = production.testJar(p, requestedTestJars);
                        cache.prepareTests(compilers.test, getLog(), jar, () -> NativeCompilation.execute(
                                session, p, executionPlans, pluginManager, output, true, getLog(), true, jar));
                    }
                }
                new ExportBuildWorldMojo().exportProject(p, session, repositories, artifactResolver, repositorySession, executionPlans, pluginManager, output, configuration);
                String key = Integer.toHexString(p.getBasedir().getCanonicalPath().hashCode());
                try (java.io.Writer writer = java.nio.file.Files.newBufferedWriter(
                        output.toPath().resolve(key+".pom.xml"), java.nio.charset.StandardCharsets.UTF_8)) {
                    new MavenXpp3Writer().write(writer, p.getModel());
                }
            }
        } catch (Exception error) {
            throw new MojoExecutionException("Unable to resolve reactor Build World", error);
        } finally {
            session.getRequest().setUserSettingsFile(injected);
        }
    }
}
