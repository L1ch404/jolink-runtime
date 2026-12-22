package io.jolink.maven;

import java.io.BufferedReader;
import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;
import java.nio.file.AtomicMoveNotSupportedException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Properties;
import java.util.Set;
import java.util.jar.JarEntry;
import java.util.jar.JarFile;

import org.apache.maven.artifact.DependencyResolutionRequiredException;
import org.apache.maven.artifact.Artifact;
import org.apache.maven.artifact.resolver.ArtifactResolutionRequest;
import org.apache.maven.artifact.resolver.ArtifactResolutionResult;
import org.apache.maven.execution.MavenSession;
import org.apache.maven.plugin.AbstractMojo;
import org.apache.maven.plugin.MojoExecutionException;
import org.apache.maven.plugins.annotations.LifecyclePhase;
import org.apache.maven.plugins.annotations.Mojo;
import org.apache.maven.plugins.annotations.Parameter;
import org.apache.maven.plugins.annotations.ResolutionScope;
import org.apache.maven.plugins.annotations.Component;
import org.apache.maven.model.Resource;
import org.apache.maven.project.MavenProject;
import org.apache.maven.repository.RepositorySystem;
import org.codehaus.plexus.util.xml.Xpp3Dom;

/** Export facts already resolved by the active Maven session. */
@Mojo(
    name = "export-build-world",
    defaultPhase = LifecyclePhase.TEST_COMPILE,
    requiresDependencyResolution = ResolutionScope.TEST,
    requiresProject = true,
    threadSafe = true
)
public final class ExportBuildWorldMojo extends AbstractMojo {
    private static final String SCHEMA = "jolink.maven-build-world-probe.v2";
    private static final String PROBE_VERSION = "0.1.0-fasttest105";
    private static final String IMPLEMENTATION_ID_RESOURCE =
        "/META-INF/jolink/probe-implementation-id.txt";
    private static final String PROCESSOR_SERVICE =
        "META-INF/services/javax.annotation.processing.Processor";
    private static final long MAX_PROCESSOR_SERVICE_BYTES = 64L * 1024L;
    private static final String JUNIT_PLATFORM_LAUNCHER_FACTORY =
        "org/junit/platform/launcher/core/LauncherFactory.class";

    @Component
    private RepositorySystem repositorySystem;
    @Component
    private org.eclipse.aether.RepositorySystem artifactResolver;
    @Component
    private org.apache.maven.lifecycle.internal.LifecycleExecutionPlanCalculator executionPlans;
    private org.eclipse.aether.RepositorySystemSession processorRepositorySession;
    private CompilerExecutions compilerExecutions;
    private ConfigurationSnapshot configurationSnapshot;
    @Component
    private org.apache.maven.model.building.ModelProcessor modelProcessor;
    @Component
    private org.apache.maven.plugin.BuildPluginManager buildPluginManager;

    private static final class ProcessorFacts {
        final String processingMode;
        final String discoveryMode;
        final boolean compileClasspathDiscovery;
        final List<String> providerArtifactPaths;
        List<String> processorPath;
        final List<String> providers;
        final List<String> options;
        final List<String> explicitProcessorNames;
        final int explicitPathDeclarationCount;
        final boolean executionProcessorConfigurationDetected;
        final boolean legacyProcessorOptionsDetected;
        final int legacyProcessorOptionCount;
        final boolean procPropertyDetected;
        final int procPropertySourceCount;
        final boolean unmodeledProcessorCompilerArgsDetected;
        final int unmodeledProcessorCompilerArgCount;

        ProcessorFacts(
            String processingMode,
            String discoveryMode,
            boolean compileClasspathDiscovery,
            List<String> providerArtifactPaths,
            List<String> providers,
            List<String> options,
            List<String> explicitProcessorNames,
            int explicitPathDeclarationCount,
            boolean executionProcessorConfigurationDetected,
            boolean legacyProcessorOptionsDetected,
            int legacyProcessorOptionCount,
            boolean procPropertyDetected,
            int procPropertySourceCount,
            boolean unmodeledProcessorCompilerArgsDetected,
            int unmodeledProcessorCompilerArgCount
        ) {
            this.processingMode = processingMode;
            this.discoveryMode = discoveryMode;
            this.compileClasspathDiscovery = compileClasspathDiscovery;
            this.providerArtifactPaths = providerArtifactPaths;
            this.processorPath = providerArtifactPaths;
            this.providers = providers;
            this.options = options;
            this.explicitProcessorNames = explicitProcessorNames;
            this.explicitPathDeclarationCount = explicitPathDeclarationCount;
            this.executionProcessorConfigurationDetected =
                executionProcessorConfigurationDetected;
            this.legacyProcessorOptionsDetected = legacyProcessorOptionsDetected;
            this.legacyProcessorOptionCount = legacyProcessorOptionCount;
            this.procPropertyDetected = procPropertyDetected;
            this.procPropertySourceCount = procPropertySourceCount;
            this.unmodeledProcessorCompilerArgsDetected =
                unmodeledProcessorCompilerArgsDetected;
            this.unmodeledProcessorCompilerArgCount =
                unmodeledProcessorCompilerArgCount;
        }
    }

    private static final class RunnerSupportFacts {
        final List<String> classpathElements;
        final String selectedVersion;
        final String selectionSource;
        final boolean fallbackUsed;
        final String fallbackReason;

        RunnerSupportFacts(
            List<String> classpathElements,
            String selectedVersion,
            String selectionSource,
            boolean fallbackUsed,
            String fallbackReason
        ) {
            this.classpathElements = classpathElements;
            this.selectedVersion = selectedVersion;
            this.selectionSource = selectionSource;
            this.fallbackUsed = fallbackUsed;
            this.fallbackReason = fallbackReason;
        }
    }

    @Parameter(defaultValue = "${project}", readonly = true, required = true)
    private MavenProject project;

    @Parameter(defaultValue = "${session}", readonly = true, required = true)
    private MavenSession session;

    @Parameter(property = "jolink.probe.outputDirectory", required = true)
    private File outputDirectory;

    void exportProject(MavenProject selected, MavenSession activeSession,
            RepositorySystem repositories, org.eclipse.aether.RepositorySystem resolver,
            org.eclipse.aether.RepositorySystemSession repositorySession,
            org.apache.maven.lifecycle.internal.LifecycleExecutionPlanCalculator plans,
            org.apache.maven.plugin.BuildPluginManager plugins,
            File destination, ConfigurationSnapshot configuration) throws MojoExecutionException {
        project = selected;
        session = activeSession;
        repositorySystem = repositories;
        artifactResolver = resolver;
        processorRepositorySession = repositorySession;
        executionPlans = plans;
        buildPluginManager = plugins;
        outputDirectory = destination;
        configurationSnapshot = configuration;
        execute();
    }

    @Override
    public void execute() throws MojoExecutionException {
        if (outputDirectory == null) {
            throw new MojoExecutionException("jolink.probe.outputDirectory is required");
        }
        if (configurationSnapshot == null) {
            try {
                configurationSnapshot = ConfigurationSnapshot.capture(session.getProjects(), modelProcessor);
            } catch (IOException error) {
                throw new MojoExecutionException("Unable to capture Maven configuration", error);
            }
        }
        final List<String> classpath;
        final List<String> testClasspath;
        try {
            classpath = project.getCompileClasspathElements();
            testClasspath = project.getTestClasspathElements();
        } catch (DependencyResolutionRequiredException error) {
            throw new MojoExecutionException("Compile/test classpath is unresolved", error);
        }
        compilerExecutions = CompilerExecutions.resolve(session, project, executionPlans, buildPluginManager, configurationSnapshot);
        String json = render(
            classpath,
            testClasspath,
            processorFacts(classpath, "compile"),
            processorFacts(testClasspath, "testCompile")
        );
        try {
            Path directory = outputDirectory.getCanonicalFile().toPath();
            Files.createDirectories(directory);
            String identity = value(project.getGroupId()) + ":"
                + value(project.getArtifactId()) + ":"
                + value(project.getVersion()) + ":"
                + canonical(project.getBasedir());
            Path destination = directory.resolve(sha256(identity) + ".json");
            Path temporary = directory.resolve("." + destination.getFileName() + ".tmp");
            Files.write(temporary, json.getBytes(StandardCharsets.UTF_8));
            try {
                Files.move(
                    temporary,
                    destination,
                    StandardCopyOption.ATOMIC_MOVE,
                    StandardCopyOption.REPLACE_EXISTING
                );
            } catch (AtomicMoveNotSupportedException ignored) {
                Files.move(
                    temporary,
                    destination,
                    StandardCopyOption.REPLACE_EXISTING
                );
            }
            getLog().info("joLink Build World facts exported for " + project.getId());
        } catch (IOException error) {
            throw new MojoExecutionException("Unable to write joLink Build World facts", error);
        }
    }

    private String render(
        List<String> classpath,
        List<String> testClasspath,
        ProcessorFacts processors,
        ProcessorFacts testProcessors
    ) throws MojoExecutionException {
        RunnerSupportFacts runnerSupport =
            junitPlatformRunnerSupport(testClasspath);
        StringBuilder out = new StringBuilder(4096);
        out.append('{');
        field(out, "schema", SCHEMA, false);
        field(out, "probeVersion", PROBE_VERSION, true);
        field(out, "mavenJavaHome", System.getProperty("java.home"), true);
        field(out, "mavenJavaVersion", System.getProperty("java.version"), true);
        field(out, "defaultSourceEncoding", java.nio.charset.Charset.defaultCharset().name(), true);
        field(out, "probeImplementationId", implementationId(), true);
        out.append(",\"project\":{");
        field(out, "groupId", project.getGroupId(), false);
        field(out, "artifactId", project.getArtifactId(), true);
        field(out, "version", project.getVersion(), true);
        field(out, "packaging", project.getPackaging(), true);
        field(out, "baseDirectory", canonical(project.getBasedir()), true);
        out.append('}');
        stringList(out, "requestedGoals", session.getGoals(), true);
        stringList(out, "compileSourceRoots", project.getCompileSourceRoots(), true);
        booleanField(out, "testSourcesRequired", Boolean.parseBoolean(project.getProperties().getProperty("jolink.probe.testSourcesRequired", "false")), true);
        stringList(out, "compileClasspathElements", classpath, true);
        try { ModuleConfiguration.append(out, session, project, compilerExecutions, buildPluginManager); }
        catch (Exception error) { throw new MojoExecutionException("Unable to resolve module configuration", error); }
        field(out, "compilerConfiguration", compilerExecutions.main.configuration.toString(), true);
        field(out, "testCompilerConfiguration", compilerExecutions.test.configuration.toString(), true);
        field(out, "compilerExecutable", compilerExecutions.main.executable, true);
        field(out, "testCompilerExecutable", compilerExecutions.test.executable, true);
        field(out, "compilerJdkSource", compilerExecutions.main.jdkSource, true);
        field(out, "testCompilerJdkSource", compilerExecutions.test.jdkSource, true);
        field(out, "generatedSourceOutputDirectory", compilerExecutions.main.generatedSourceDirectory == null
            ? null : canonical(compilerExecutions.main.generatedSourceDirectory), true);
        field(out, "generatedTestSourceOutputDirectory", compilerExecutions.test.generatedSourceDirectory == null
            ? null : canonical(compilerExecutions.test.generatedSourceDirectory), true);
        stringList(out, "compilerExecutionIds", compilerExecutions.main.ids, true);
        stringList(out, "testCompilerExecutionIds", compilerExecutions.test.ids, true);
        // The representative configuration alone can miss a policy on a later equivalent execution.
        stringList(out, "compilerWarningPolicies", new ArrayList<>(compilerExecutions.main.warningPolicies), true);
        stringList(out, "testCompilerWarningPolicies", new ArrayList<>(compilerExecutions.test.warningPolicies), true);
        booleanField(out, "compilerConfigurationAmbiguous", compilerExecutions.main.ambiguous, true);
        booleanField(out, "testCompilerConfigurationAmbiguous", compilerExecutions.test.ambiguous, true);
        booleanField(out, "compilerNativeSourcePasses", compilerExecutions.main.nativeSourcePasses(), true);
        booleanField(out, "testCompilerNativeSourcePasses", compilerExecutions.test.nativeSourcePasses(), true);
        if (compilerExecutions.main.nativeSourcePasses()) numberField(out, "compilerHighestTarget", compilerExecutions.main.highestTarget, true);
        if (compilerExecutions.test.nativeSourcePasses()) numberField(out, "testCompilerHighestTarget", compilerExecutions.test.highestTarget, true);
        try {
            stringList(out, "runtimeClasspathElements", project.getRuntimeClasspathElements(), true);
        } catch (DependencyResolutionRequiredException error) {
            throw new MojoExecutionException("Runtime classpath is unresolved", error);
        }
        out.append(",\"annotationProcessing\":{");
        field(out, "processingMode", processors.processingMode, false);
        field(out, "discoveryMode", processors.discoveryMode, true);
        booleanField(
            out,
            "compileClasspathDiscovery",
            processors.compileClasspathDiscovery,
            true
        );
        booleanField(
            out,
            "legacyProcessorOptionsDetected",
            processors.legacyProcessorOptionsDetected,
            true
        );
        numberField(
            out,
            "legacyProcessorOptionCount",
            processors.legacyProcessorOptionCount,
            true
        );
        booleanField(
            out,
            "procPropertyDetected",
            processors.procPropertyDetected,
            true
        );
        numberField(
            out,
            "procPropertySourceCount",
            processors.procPropertySourceCount,
            true
        );
        booleanField(
            out,
            "unmodeledProcessorCompilerArgsDetected",
            processors.unmodeledProcessorCompilerArgsDetected,
            true
        );
        numberField(
            out,
            "unmodeledProcessorCompilerArgCount",
            processors.unmodeledProcessorCompilerArgCount,
            true
        );
        stringList(
            out,
            "processorProviderArtifactPaths",
            processors.providerArtifactPaths,
            true
        );
        stringList(out, "providers", processors.providers, true);
        stringList(out, "processorPath", processors.processorPath, true);
        stringList(out, "options", processors.options, true);
        stringList(
            out,
            "explicitProcessorNames",
            processors.explicitProcessorNames,
            true
        );
        numberField(
            out,
            "explicitPathDeclarationCount",
            processors.explicitPathDeclarationCount,
            true
        );
        booleanField(
            out,
            "executionProcessorConfigurationDetected",
            processors.executionProcessorConfigurationDetected,
            true
        );
        out.append('}');
        stringList(
            out,
            "testCompileSourceRoots",
            project.getTestCompileSourceRoots(),
            true
        );
        stringList(out, "testClasspathElements", testClasspath, true);
        stringList(out, "preparationInputs", contextPaths(SourcePreparation.INPUTS), true);
        out.append(",\"preparedSourceFiles\":{");
        Object sourceFiles = project.getContextValue(PreparedSourceFile.KEY);
        if (sourceFiles instanceof Map) {
            boolean comma = false;
            for (Map.Entry<?, ?> entry : ((Map<?, ?>) sourceFiles).entrySet()) {
                field(out, (String) entry.getKey(), (String) entry.getValue(), comma);
                comma = true;
            }
        }
        out.append('}');
        stringList(out, "preparationNamedOutputs", contextPaths(SourcePreparation.NAMED_OUTPUTS), true);
        stringList(out, "postTestExecutions", contextPaths(SourcePreparation.POST_TEST), true);
        stringList(out, "postTestKinds", contextPaths(SourcePreparation.POST_KINDS), true);
        stringList(out, "postTestOutputs", contextPaths(SourcePreparation.POST_OUTPUTS), true);
        field(out, "buildDirectory", project.getBuild().getDirectory(), true);
        stringList(out, "postTestInputs", contextPaths(SourcePreparation.POST_INPUTS), true);
        stringList(out, "postTestProducts", contextPaths(SourcePreparation.POST_PRODUCTS), true);
        if (System.getProperty("jolink.probe.testPlugins") != null)
            stringList(out, "selectedTestPlugins", java.util.Arrays.asList(System.getProperty("jolink.probe.testPlugins").split(",")), true);
        booleanField(out, "nativeArtifactCompile", Boolean.TRUE.equals(project.getContextValue(ReactorArtifacts.COMPILE)), true);
        stringList(out, "artifactInputs", contextPaths(ReactorArtifacts.INPUTS), true);
        stringList(out, "artifactProducts", contextPaths(ReactorArtifacts.PRODUCTS), true);
        Object producedArtifact = project.getContextValue(ReactorArtifacts.KEY);
        booleanField(out, "sharedArtifact", Boolean.TRUE.equals(project.getContextValue(ReactorArtifactCache.SHARED)), true);
        if (producedArtifact instanceof File) field(out, "producedArtifact", canonical((File) producedArtifact), true);
        if (project.getContextValue(ReactorArtifacts.TESTS) != null)
            field(out, "preparedTestOutput", canonical(ReactorArtifacts.tests(project)), true);
        Object patch = project.getContextValue(ReactorArtifacts.PATCH);
        if (patch instanceof File) field(out, "preparedTestModule", canonical((File) patch), true);
        Object testJar = project.getContextValue(ReactorArtifacts.TEST_JAR);
        if (testJar instanceof File) {
            field(out, "preparedTestJar", canonical((File) testJar), true);
            field(out, "testJarSource", canonical((File) project.getContextValue(ReactorArtifacts.TEST_JAR_SOURCE)), true);
        }
        stringList(out, "preparationRoots", contextPaths(SourcePreparation.ROOTS), true);
        resourceInputs(out);
        stringList(out, "preparationExecutions", contextPaths(SourcePreparation.EXECUTIONS), true);
        out.append(",\"testAnnotationProcessing\":{");
        field(out, "processingMode", testProcessors.processingMode, false);
        field(out, "discoveryMode", testProcessors.discoveryMode, true);
        booleanField(
            out,
            "compileClasspathDiscovery",
            testProcessors.compileClasspathDiscovery,
            true
        );
        stringList(
            out,
            "processorProviderArtifactPaths",
            testProcessors.providerArtifactPaths,
            true
        );
        stringList(out, "providers", testProcessors.providers, true);
        stringList(out, "processorPath", testProcessors.processorPath, true);
        stringList(out, "options", testProcessors.options, true);
        stringList(out, "explicitProcessorNames", testProcessors.explicitProcessorNames, true);
        out.append('}');
        field(
            out,
            "outputDirectory",
            project.getBuild() == null ? null : canonical(new File(project.getBuild().getOutputDirectory())),
            true
        );
        field(
            out,
            "testOutputDirectory",
            project.getBuild() == null
                ? null
                : canonical(new File(project.getBuild().getTestOutputDirectory())),
            true
        );
        stringList(out, "resourceDirectories", resourceDirectories(false), true);
        stringList(out, "testResourceDirectories", resourceDirectories(true), true);
        stringList(out, "preparedResourceDirectories", contextPaths(ResourcePreparation.MAIN), true);
        stringList(out, "preparedTestResourceDirectories", contextPaths(ResourcePreparation.TEST), true);
        stringList(out, "skippedPreparationExecutions", contextPaths(SourcePreparation.SKIPPED), true);
        out.append(",\"testRuntime\":{");
        stringList(
            out,
            "runnerSupportClasspathElements",
            runnerSupport.classpathElements,
            false
        );
        out.append(",\"executions\":");
        TestRuntimeConfiguration.appendExecutions(out, project, session, buildPluginManager, executionPlans,
                compilerExecutions.main.moduleName != null || compilerExecutions.test.moduleName != null,
                artifactResolver, processorRepositorySession == null ? session.getRepositorySession() : processorRepositorySession,
                configurationSnapshot);
        field(
            out,
            "runnerSupportSelectedVersion",
            runnerSupport.selectedVersion,
            true
        );
        field(
            out,
            "runnerSupportSelectionSource",
            runnerSupport.selectionSource,
            true
        );
        booleanField(
            out,
            "runnerSupportFallbackUsed",
            runnerSupport.fallbackUsed,
            true
        );
        field(
            out,
            "runnerSupportFallbackReason",
            runnerSupport.fallbackReason,
            true
        );
        stringList(
            out,
            "unsupportedTestCompilerConfigurationNames",
            unsupportedTestCompilerConfigurationNames(),
            true
        );
        out.append('}');
        configurationSnapshot.appendTo(out);
        out.append(",\"reactorProjects\":[");
        List<MavenProject> projects = session.getProjects();
        if (projects == null) {
            projects = Collections.emptyList();
        }
        boolean first = true;
        for (MavenProject item : projects) {
            if (!first) {
                out.append(',');
            }
            first = false;
            out.append('{');
            field(out, "groupId", item.getGroupId(), false);
            field(out, "artifactId", item.getArtifactId(), true);
            field(out, "version", item.getVersion(), true);
            field(out, "packaging", item.getPackaging(), true);
            field(out, "baseDirectory", canonical(item.getBasedir()), true);
            field(
                out,
                "outputDirectory",
                item.getBuild() == null ? null : canonical(new File(item.getBuild().getOutputDirectory())),
                true
            );
            out.append('}');
        }
        out.append(']');
        out.append('}').append('\n');
        return out.toString();
    }

    private RunnerSupportFacts junitPlatformRunnerSupport(
        List<String> testClasspath
    )
        throws MojoExecutionException {
        for (String raw : testClasspath) {
            if (containsClass(new File(raw), JUNIT_PLATFORM_LAUNCHER_FACTORY)) {
                return new RunnerSupportFacts(
                    Collections.<String>emptyList(),
                    artifactVersion("junit-platform-launcher"),
                    "project_test_classpath",
                    false,
                    null
                );
            }
        }
        Artifact engine = null;
        if (project.getArtifacts() != null) {
            for (Artifact artifact : project.getArtifacts()) {
                if ("org.junit.platform".equals(artifact.getGroupId())
                        && "junit-platform-engine".equals(
                            artifact.getArtifactId())) {
                    engine = artifact;
                    break;
                }
            }
        }
        if (engine == null || repositorySystem == null) {
            return new RunnerSupportFacts(
                Collections.<String>emptyList(),
                null,
                engine == null ? "not_required" : "unavailable",
                false,
                engine == null ? null : "repository_system_unavailable"
            );
        }
        File exact = localExactLauncher(engine.getVersion());
        if (exact != null) {
            return new RunnerSupportFacts(
                Collections.singletonList(canonical(exact)),
                engine.getVersion(),
                "local_exact",
                false,
                null
            );
        }
        boolean offline = session.getRequest().isOffline();
        if (!offline) {
            Artifact launcher = repositorySystem.createArtifact(
                "org.junit.platform",
                "junit-platform-launcher",
                engine.getVersion(),
                Artifact.SCOPE_TEST,
                "jar"
            );
            ArtifactResolutionRequest request = new ArtifactResolutionRequest()
                .setArtifact(launcher)
                .setResolveRoot(true)
                .setResolveTransitively(false)
                .setLocalRepository(session.getLocalRepository())
                .setRemoteRepositories(project.getRemoteArtifactRepositories())
                .setOffline(false);
            ArtifactResolutionResult result = repositorySystem.resolve(request);
            File file = launcher.getFile();
            if (result.isSuccess() && file != null
                    && containsClass(file, JUNIT_PLATFORM_LAUNCHER_FACTORY)) {
                return new RunnerSupportFacts(
                    Collections.singletonList(canonical(file)),
                    engine.getVersion(),
                    "maven_resolved_exact",
                    false,
                    null
                );
            }
        }
        File compatible = localCompatibleLauncher(engine.getVersion());
        if (compatible != null) {
            return new RunnerSupportFacts(
                Collections.singletonList(canonical(compatible)),
                compatible.getParentFile().getName(),
                "local_compatible_fallback",
                true,
                offline ? "exact_unavailable_offline"
                    : "exact_resolution_failed"
            );
        }
        return new RunnerSupportFacts(
            Collections.<String>emptyList(),
            null,
            "unavailable",
            false,
            offline ? "exact_unavailable_offline"
                : "exact_resolution_failed"
        );
    }

    private String artifactVersion(String artifactId) {
        if (project.getArtifacts() == null) {
            return null;
        }
        for (Artifact artifact : project.getArtifacts()) {
            if ("org.junit.platform".equals(artifact.getGroupId())
                    && artifactId.equals(artifact.getArtifactId())) {
                return artifact.getVersion();
            }
        }
        return null;
    }

    private File localExactLauncher(String version) {
        if (session.getLocalRepository() == null || version == null) {
            return null;
        }
        File candidate = new File(
            session.getLocalRepository().getBasedir(),
            "org/junit/platform/junit-platform-launcher/" + version
                + "/junit-platform-launcher-" + version + ".jar"
        );
        return containsClass(candidate, JUNIT_PLATFORM_LAUNCHER_FACTORY)
            ? candidate : null;
    }

    private File localCompatibleLauncher(String engineVersion) {
        int[] required = numericVersion(engineVersion);
        if (required == null || session.getLocalRepository() == null) {
            return null;
        }
        File root = new File(
            session.getLocalRepository().getBasedir(),
            "org/junit/platform/junit-platform-launcher"
        );
        File[] versions = root.listFiles();
        if (versions == null) {
            return null;
        }
        File selected = null;
        int[] selectedVersion = null;
        for (File directory : versions) {
            int[] candidateVersion = numericVersion(directory.getName());
            if (candidateVersion == null
                    || candidateVersion[0] != required[0]
                    || compareVersion(candidateVersion, required) < 0) {
                continue;
            }
            File candidate = new File(
                directory,
                "junit-platform-launcher-" + directory.getName() + ".jar"
            );
            if (!containsClass(candidate, JUNIT_PLATFORM_LAUNCHER_FACTORY)) {
                continue;
            }
            if (selectedVersion == null
                    || compareVersion(candidateVersion, selectedVersion) < 0) {
                selected = candidate;
                selectedVersion = candidateVersion;
            }
        }
        return selected;
    }

    private int[] numericVersion(String value) {
        if (value == null) {
            return null;
        }
        String[] parts = value.split("\\.");
        if (parts.length < 2) {
            return null;
        }
        int[] result = new int[] {0, 0, 0};
        try {
            for (int index = 0; index < result.length && index < parts.length;
                    index++) {
                String digits = parts[index].replaceFirst("[^0-9].*$", "");
                if (digits.isEmpty()) {
                    return null;
                }
                result[index] = Integer.parseInt(digits);
            }
            return result;
        } catch (NumberFormatException ignored) {
            return null;
        }
    }

    private int compareVersion(int[] left, int[] right) {
        for (int index = 0; index < Math.min(left.length, right.length); index++) {
            int compared = Integer.compare(left[index], right[index]);
            if (compared != 0) {
                return compared;
            }
        }
        return Integer.compare(left.length, right.length);
    }

    private boolean containsClass(File entry, String classFile) {
        if (entry == null || !entry.isFile()) {
            return false;
        }
        try (JarFile archive = new JarFile(entry)) {
            return archive.getJarEntry(classFile) != null;
        } catch (IOException ignored) {
            return false;
        }
    }

    private List<String> resourceDirectories(boolean test)
        throws MojoExecutionException {
        if (project.getBuild() == null) {
            return Collections.emptyList();
        }
        List<Resource> resources = test
            ? project.getBuild().getTestResources()
            : project.getBuild().getResources();
        if (resources == null) {
            return Collections.emptyList();
        }
        List<String> result = new ArrayList<String>();
        for (Resource resource : resources) {
            if (resource != null && resource.getDirectory() != null) {
                result.add(canonical(new File(resource.getDirectory())));
            }
        }
        return result;
    }

    private ProcessorFacts processorFacts(List<String> classpath, String goal)
        throws MojoExecutionException {
        CompilerExecutions.Scope selected = "compile".equals(goal)
            ? compilerExecutions.main : compilerExecutions.test;
        Xpp3Dom configuration = selected.configuration;
        String proc = childValue(configuration, "proc");
        List<String> arguments = compilerArguments(configuration);
        for (String argument : arguments)
            if (java.util.Arrays.asList("-proc:none", "-proc:full", "-proc:only").contains(argument))
                proc = argument.substring("-proc:".length());
        String processingMode = processingMode(proc);
        List<String> options = compilerOptions(configuration);
        List<String> explicitNames = childValues(
            child(configuration, "annotationProcessors"),
            "annotationProcessor"
        );
        Xpp3Dom explicitPaths = child(configuration, "annotationProcessorPaths");
        for (int i = 0; i + 1 < arguments.size(); i++) {
            if ("-processor".equals(arguments.get(i))) {
                explicitNames = new ArrayList<>(java.util.Arrays.asList(arguments.get(++i).split(",")));
            }
        }
        int explicitPathCount = explicitPaths == null
            ? 0 : explicitPaths.getChildCount();
        int legacyOptionCount = legacyProcessorOptionCount(configuration);
        int procPropertyCount = procPropertySourceCount();
        int unmodeledCompilerArgCount =
            unmodeledProcessorCompilerArgCount(configuration);
        boolean executionConfiguration = hasProcessorConfiguration(configuration);
        if (proc.contains("${")) {
            return new ProcessorFacts(
                processingMode,
                "PROC_PROPERTY_UNRESOLVED",
                false,
                Collections.<String>emptyList(),
                Collections.<String>emptyList(),
                options,
                explicitNames,
                explicitPathCount,
                executionConfiguration,
                legacyOptionCount > 0,
                legacyOptionCount,
                true,
                procPropertyCount,
                unmodeledCompilerArgCount > 0,
                unmodeledCompilerArgCount
            );
        }
        if (unmodeledCompilerArgCount > 0) {
            return new ProcessorFacts(
                processingMode,
                "COMPILER_ARGS_UNRESOLVED",
                false,
                Collections.<String>emptyList(),
                Collections.<String>emptyList(),
                options,
                explicitNames,
                explicitPathCount,
                executionConfiguration,
                legacyOptionCount > 0,
                legacyOptionCount,
                false,
                0,
                true,
                unmodeledCompilerArgCount
            );
        }
        if (selected.ambiguous) {
            // One JDT scope cannot silently stand in for differing active
            // compiler runs. Equivalent repetitions need no special treatment.
            return new ProcessorFacts(processingMode, "EXECUTION_CONFIG_UNRESOLVED", false,
                Collections.<String>emptyList(), Collections.<String>emptyList(), options,
                explicitNames, explicitPathCount, true, legacyOptionCount > 0,
                legacyOptionCount, false, 0, false, 0);
        }
        if (selected.ids.isEmpty() || "none".equalsIgnoreCase(proc)) {
            return new ProcessorFacts(
                "NONE",
                "DISABLED",
                false,
                Collections.<String>emptyList(),
                Collections.<String>emptyList(),
                options,
                explicitNames,
                explicitPathCount,
                false,
                legacyOptionCount > 0,
                legacyOptionCount,
                false,
                0,
                false,
                0
            );
        }
        if (explicitPathCount > 0) {
            List<String> resolvedProcessorPath = RuntimePathResolver.processors(project, artifactResolver,
                    processorRepositorySession == null ? session.getRepositorySession() : processorRepositorySession,
                    explicitPaths, Boolean.parseBoolean(childValue(configuration, "annotationProcessorPathsUseDepMgmt")));
            List<String> artifacts = new ArrayList<>();
            Set<String> providers = new LinkedHashSet<>();
            for (String path : resolvedProcessorPath) {
                List<String> discovered = processorProviders(new File(path));
                if (!discovered.isEmpty()) {
                    artifacts.add(path);
                    providers.addAll(discovered);
                }
            }
            ProcessorFacts facts = new ProcessorFacts(processingMode, "EXPLICIT_PROCESSOR_PATH", false,
                artifacts, new ArrayList<>(providers), options, explicitNames, explicitPathCount,
                executionConfiguration, legacyOptionCount > 0, legacyOptionCount, false, 0, false, 0);
            facts.processorPath = resolvedProcessorPath;
            return facts;
        }

        List<String> artifacts = new ArrayList<String>();
        Set<String> providers = new LinkedHashSet<String>();
        for (String raw : classpath) {
            File entry = new File(raw);
            List<String> discovered = processorProviders(entry);
            if (!discovered.isEmpty()) {
                artifacts.add(canonical(entry));
                providers.addAll(discovered);
            }
        }
        List<String> sortedProviders = new ArrayList<String>(providers);
        Collections.sort(sortedProviders);
        ProcessorFacts facts = new ProcessorFacts(
            processingMode,
            "IMPLICIT_COMPILE_CLASSPATH",
            true,
            artifacts,
            sortedProviders,
            options,
            explicitNames,
            0,
            false,
            legacyOptionCount > 0,
            legacyOptionCount,
            false,
            0,
            false,
            0
        );
        if (!explicitNames.isEmpty()) {
            facts.processorPath = new ArrayList<>();
            // Explicit names do not require META-INF/services; keep helper
            // dependencies on javac's default processor loading path as well.
            for (String path : classpath) if (new File(path).exists()) facts.processorPath.add(path);
        }
        return facts;
    }

    @SuppressWarnings("unchecked")
    private void resourceInputs(StringBuilder out) {
        out.append(",\"preparationResourceSets\":[");
        Object value = project.getContextValue(ResourcePreparation.INPUTS);
        List<org.apache.maven.model.Resource> inputs = value == null
            ? Collections.<org.apache.maven.model.Resource>emptyList()
            : (List<org.apache.maven.model.Resource>) value;
        boolean comma = false;
        for (org.apache.maven.model.Resource input : inputs) {
            if (comma) out.append(',');
            out.append('{');
            field(out, "directory", input.getDirectory(), false);
            stringList(out, "includes", input.getIncludes(), true);
            stringList(out, "excludes", input.getExcludes(), true);
            out.append('}');
            comma = true;
        }
        out.append(']');
    }

    private List<String> contextPaths(String key) {
        return contextPaths(project, key);
    }

    @SuppressWarnings("unchecked")
    static List<String> contextPaths(MavenProject project, String key) {
        Object value = project.getContextValue(key);
        return value instanceof List ? (List<String>) value : Collections.emptyList();
    }

    private List<String> unsupportedTestCompilerConfigurationNames() {
        Set<String> values = new LinkedHashSet<String>();
        for (Xpp3Dom item : compilerExecutions.test.configuration.getChildren()) {
            if (!value(item).isEmpty() || item.getChildCount() > 0) {
                values.add(item.getName().startsWith("test")
                    ? item.getName() : "testCompile." + item.getName());
            }
        }
        List<String> result = new ArrayList<String>(values);
        Collections.sort(result);
        return result;
    }

    private static boolean hasProcessorConfiguration(Xpp3Dom configuration) {
        if (configuration == null) {
            return false;
        }
        if (
            child(configuration, "annotationProcessorPaths") != null
            || child(configuration, "annotationProcessors") != null
            || !childValue(configuration, "proc").isEmpty()
            || !compilerOptions(configuration).isEmpty()
            || unmodeledProcessorCompilerArgCount(configuration) > 0
        ) {
            return true;
        }
        return legacyProcessorOptionCount(configuration) > 0;
    }

    private static int legacyProcessorOptionCount(Xpp3Dom configuration) {
        Xpp3Dom legacy = child(configuration, "compilerArguments");
        if (legacy == null) {
            return 0;
        }
        int count = 0;
        for (Xpp3Dom item : legacy.getChildren()) {
            if (item.getName().startsWith("A")) {
                count++;
            }
        }
        return count;
    }

    private int procPropertySourceCount() {
        int count = 0;
        if (hasProperty(project.getProperties(), "maven.compiler.proc")) {
            count++;
        }
        if (hasProperty(session.getUserProperties(), "maven.compiler.proc")) {
            count++;
        }
        if (hasProperty(session.getSystemProperties(), "maven.compiler.proc")) {
            count++;
        }
        return count;
    }

    private static boolean hasProperty(Properties values, String name) {
        return values != null && values.containsKey(name);
    }

    private static int unmodeledProcessorCompilerArgCount(
        Xpp3Dom configuration
    ) {
        int count = 0;
        for (String arg : compilerArguments(configuration)) {
            if (java.util.Arrays.asList("-proc:none", "-proc:full", "-proc:only").contains(arg)) continue;
            if (isUnmodeledProcessorCompilerArg(arg)) count++;
        }
        Xpp3Dom legacy = child(configuration, "compilerArguments");
        if (legacy != null) {
            for (Xpp3Dom item : legacy.getChildren()) {
                String name = item.getName().toLowerCase(Locale.ROOT);
                if (
                    "proc".equals(name)
                    || "processorpath".equals(name)
                    || "processor-path".equals(name)
                    || "processor-module-path".equals(name)
                    || "s".equals(name)
                ) {
                    count++;
                }
            }
        }
        return count;
    }

    private static boolean isUnmodeledProcessorCompilerArg(String value) {
        String normalized = value == null
            ? "" : value.trim().toLowerCase(Locale.ROOT);
        for (String token : normalized.split("\\s+")) {
            if (
                token.startsWith("-proc:")
                || isOption(token, "-processorpath")
                || isOption(token, "--processor-path")
                || isOption(token, "--processor-module-path")
                || isOption(token, "-s")
            ) {
                return true;
            }
        }
        return false;
    }

    private static boolean isOption(String value, String option) {
        return value.equals(option)
            || value.startsWith(option + "=")
            || value.startsWith(option + " ");
    }

    private static String processingMode(String proc) {
        if (proc == null || proc.isEmpty()) {
            return "DEFAULT";
        }
        if ("full".equalsIgnoreCase(proc)) return "FULL";
        if ("none".equalsIgnoreCase(proc)) {
            return "NONE";
        }
        if ("only".equalsIgnoreCase(proc)) {
            return "ONLY";
        }
        return "UNKNOWN";
    }

    private static List<String> processorProviders(File entry)
        throws MojoExecutionException {
        try {
            if (entry.isDirectory()) {
                Path service = entry.toPath().resolve(PROCESSOR_SERVICE);
                if (!Files.isRegularFile(service)) {
                    return Collections.emptyList();
                }
                if (Files.size(service) > MAX_PROCESSOR_SERVICE_BYTES) {
                    throw new MojoExecutionException(
                        "Annotation Processor service declaration is too large"
                    );
                }
                return parseProcessorService(Files.readAllBytes(service));
            }
            if (!entry.isFile()) {
                return Collections.emptyList();
            }
            try (JarFile jar = new JarFile(entry)) {
                JarEntry service = jar.getJarEntry(PROCESSOR_SERVICE);
                if (service == null) {
                    return Collections.emptyList();
                }
                if (service.getSize() > MAX_PROCESSOR_SERVICE_BYTES) {
                    throw new MojoExecutionException(
                        "Annotation Processor service declaration is too large"
                    );
                }
                try (InputStream input = jar.getInputStream(service)) {
                    return parseProcessorService(readBounded(input));
                }
            }
        } catch (IOException error) {
            throw new MojoExecutionException(
                "Unable to inspect Annotation Processor service metadata",
                error
            );
        }
    }

    private static byte[] readBounded(InputStream input) throws IOException {
        java.io.ByteArrayOutputStream output = new java.io.ByteArrayOutputStream();
        byte[] buffer = new byte[4096];
        int total = 0;
        for (int count; (count = input.read(buffer)) >= 0;) {
            total += count;
            if (total > MAX_PROCESSOR_SERVICE_BYTES) {
                throw new IOException("Processor service declaration is too large");
            }
            output.write(buffer, 0, count);
        }
        return output.toByteArray();
    }

    private static List<String> parseProcessorService(byte[] data) {
        String text = new String(data, StandardCharsets.UTF_8);
        Set<String> values = new LinkedHashSet<String>();
        for (String line : text.split("\\r?\\n")) {
            String value = line.split("#", 2)[0].trim();
            if (!value.isEmpty()) {
                values.add(value);
            }
        }
        return new ArrayList<String>(values);
    }

    private static List<String> compilerOptions(Xpp3Dom configuration) {
        List<String> options = new ArrayList<String>();
        for (String argument : compilerArguments(configuration)) {
            if (argument.startsWith("-A")) options.add(argument);
        }
        return options;
    }

    static List<String> compilerArguments(Xpp3Dom configuration) {
        List<String> options = new ArrayList<>();
        Xpp3Dom arguments = child(configuration, "compilerArgs");
        if (arguments != null) {
            for (Xpp3Dom item : arguments.getChildren()) {
                if ("arg".equals(item.getName()) || "compilerArg".equals(item.getName()))
                    options.add(item.getValue() == null ? "" : item.getValue());
            }
        }
        String argument = childValue(configuration, "compilerArgument");
        if (!argument.isEmpty()) {
            options.addAll(java.util.Arrays.asList(MavenPlexus.split(argument)));
        }
        Xpp3Dom legacy = child(configuration, "compilerArguments");
        if (legacy != null) {
            for (Xpp3Dom item : legacy.getChildren()) {
                if (item.getName().startsWith("A")) options.add("-" + item.getName()
                    + (item.getValue() == null ? "" : "=" + item.getValue()));
                if ("processor".equals(item.getName())) {
                    options.add("-processor"); options.add(value(item));
                }
            }
        }
        return options;
    }

    private static Xpp3Dom child(Xpp3Dom parent, String name) {
        return parent == null ? null : parent.getChild(name);
    }

    private static String childValue(Xpp3Dom parent, String name) {
        return value(child(parent, name));
    }

    private static List<String> childValues(Xpp3Dom parent, String name) {
        if (parent == null) {
            return Collections.emptyList();
        }
        List<String> values = new ArrayList<String>();
        for (Xpp3Dom item : parent.getChildren(name)) {
            String value = value(item);
            if (!value.isEmpty()) {
                values.add(value);
            }
        }
        Collections.sort(values);
        return values;
    }

    private static String value(Xpp3Dom value) {
        return value == null || value.getValue() == null
            ? "" : value.getValue().trim();
    }

    private static String implementationId() throws MojoExecutionException {
        try (InputStream stream = ExportBuildWorldMojo.class.getResourceAsStream(
            IMPLEMENTATION_ID_RESOURCE
        ); BufferedReader reader = stream == null ? null : new BufferedReader(
            new InputStreamReader(stream, StandardCharsets.US_ASCII)
        )) {
            if (stream == null) {
                throw new MojoExecutionException(
                    "The joLink Probe implementation identity is unavailable"
                );
            }
            String value = reader.readLine();
            if (value == null || reader.readLine() != null) {
                throw new MojoExecutionException(
                    "The joLink Probe implementation identity is invalid"
                );
            }
            value = value.trim();
            if (!value.matches("[0-9a-f]{64}")) {
                throw new MojoExecutionException(
                    "The joLink Probe implementation identity is invalid"
                );
            }
            return value;
        } catch (IOException error) {
            throw new MojoExecutionException(
                "Unable to read the joLink Probe implementation identity",
                error
            );
        }
    }

    static void field(
        StringBuilder out, String name, String value, boolean comma
    ) {
        if (comma) {
            out.append(',');
        }
        quote(out, name);
        out.append(':');
        if (value == null) {
            out.append("null");
        } else {
            quote(out, value);
        }
    }

    static void stringList(
        StringBuilder out, String name, List<String> values, boolean comma
    ) {
        if (comma) {
            out.append(',');
        }
        quote(out, name);
        out.append(':').append('[');
        boolean first = true;
        if (values != null) {
            for (String value : values) {
                if (!first) {
                    out.append(',');
                }
                first = false;
                quote(out, value);
            }
        }
        out.append(']');
    }

    static void booleanField(
        StringBuilder out, String name, boolean value, boolean comma
    ) {
        if (comma) {
            out.append(',');
        }
        quote(out, name);
        out.append(':').append(value);
    }

    private static void numberField(
        StringBuilder out, String name, int value, boolean comma
    ) {
        if (comma) {
            out.append(',');
        }
        quote(out, name);
        out.append(':').append(value);
    }

    private static void quote(StringBuilder out, String value) {
        out.append('"');
        for (int index = 0; index < value.length(); index++) {
            char character = value.charAt(index);
            switch (character) {
                case '"': out.append("\\\""); break;
                case '\\': out.append("\\\\"); break;
                case '\b': out.append("\\b"); break;
                case '\f': out.append("\\f"); break;
                case '\n': out.append("\\n"); break;
                case '\r': out.append("\\r"); break;
                case '\t': out.append("\\t"); break;
                default:
                    if (character < 0x20) {
                        out.append(String.format("\\u%04x", (int) character));
                    } else {
                        out.append(character);
                    }
            }
        }
        out.append('"');
    }

    private static String canonical(File path) throws MojoExecutionException {
        if (path == null) {
            return null;
        }
        try {
            return path.getCanonicalPath();
        } catch (IOException error) {
            throw new MojoExecutionException("Unable to canonicalize Maven path", error);
        }
    }

    private static String value(String value) {
        return value == null ? "" : value;
    }

    private static String sha256(String value) throws MojoExecutionException {
        try {
            MessageDigest digest = MessageDigest.getInstance("SHA-256");
            byte[] bytes = digest.digest(value.getBytes(StandardCharsets.UTF_8));
            StringBuilder out = new StringBuilder(bytes.length * 2);
            for (byte item : bytes) {
                out.append(String.format("%02x", item & 0xff));
            }
            return out.toString();
        } catch (NoSuchAlgorithmException error) {
            throw new MojoExecutionException("SHA-256 is unavailable", error);
        }
    }
}
