package io.jolink.gradle;

import java.io.File;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.AtomicMoveNotSupportedException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.nio.file.attribute.PosixFilePermission;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collection;
import java.util.Collections;
import java.util.Comparator;
import java.util.EnumSet;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Set;

import org.gradle.api.Action;
import org.gradle.api.GradleException;
import org.gradle.api.Plugin;
import org.gradle.api.Project;
import org.gradle.api.Task;
import org.gradle.api.invocation.Gradle;
import org.gradle.api.tasks.SourceSet;
import org.gradle.api.tasks.SourceSetContainer;
import org.gradle.api.tasks.compile.JavaCompile;
import org.gradle.api.tasks.testing.Test;
import org.gradle.api.tasks.testing.junit.JUnitOptions;
import org.gradle.api.tasks.testing.junitplatform.JUnitPlatformOptions;
import org.gradle.api.tasks.testing.testng.TestNGOptions;
import org.gradle.api.artifacts.component.ModuleComponentIdentifier;
import org.gradle.api.artifacts.result.ResolvedComponentResult;

/** Private init-plugin spike that exports facts from evaluated Gradle tasks. */
public final class JoLinkGradleInitPlugin implements Plugin<Gradle> {
    private static final String SCHEMA = "jolink.gradle-build-world-probe.v1";
    private static final String VERSION = "0.1.0-modules18";
    private Map<String, String> invocationProperties;
    private final JavaCompileActions compileActions = new JavaCompileActions();
    private String requestId;
    private String probeSha256;
    private String exportTaskName;
    private String exportScope;
    private GradleConfigurationInputs.ObservedInputs scriptInputs;

    private static final class BoundaryException extends RuntimeException {
        final String code;

        BoundaryException(String code, String message) {
            super(code + ": " + message);
            this.code = code;
        }
    }

    @Override
    public void apply(final Gradle gradle) {
        // In older single-use daemons CLI -D flags are already on the
        // StartParameter, but not necessarily on the JVM during init.
        invocationProperties = gradle.getStartParameter().getSystemPropertiesArgs();
        requestId = requiredIdentity("jolink.gradle.requestId", 8, 128);
        probeSha256 = requiredIdentity("jolink.gradle.probeSha256", 64, 64);
        if (!probeSha256.matches("[0-9a-f]{64}")) {
            throw new GradleException("GRADLE_PROBE_IDENTITY_INVALID: probe SHA");
        }
        exportTaskName = "jolinkExportBuildWorld_"
                + probeSha256.substring(0, 12);
        exportScope = property("jolink.gradle.scope", "test");
        if (!exportScope.equals("test") && !exportScope.equals("runtime")) {
            throw new GradleException(
                    "GRADLE_PROBE_SCOPE_INVALID: " + exportScope);
        }
        boolean nativeCompilation = Boolean.parseBoolean(property("jolink.gradle.nativeCompile", "false"));
        // Native compilation shares task setup, but does not collect another
        // Build World or hash build-logic inputs solely for an unused export.
        if (!nativeCompilation) scriptInputs = GradleConfigurationInputs.observeScripts(gradle, outputPath());
        gradle.beforeProject(new Action<Project>() {
            @Override
            public void execute(final Project project) {
                if (project.getParent() == null) registerExportTask(project);
                project.getPluginManager().withPlugin(
                        "java",
                        ignored -> configureProject(project));
            }
        });
        if (!nativeCompilation)
            gradle.projectsEvaluated(build -> GradleConfigurationInputs.capture(build, outputPath(), scriptInputs));
    }

    private void configureProject(final Project project) {
        if (exportScope.equals("test")) {
            // Observe a task when Gradle realizes it. Eagerly realizing every
            // Test task changes when the project's own configuration closures run.
            project.getTasks().withType(Test.class).configureEach(task ->
                    task.getExtensions().getExtraProperties().set(
                            exportTaskName + ".environment", stringify(task.getEnvironment())));
        }
        registerSlowCompileGate(project);
    }

    private void registerSlowCompileGate(final Project project) {
        long slowMillis = Long.parseLong(property(
                "jolink.gradle.slowCompileMillis", "0"));
        if (slowMillis <= 0) {
            return;
        }
        String taskName = "jolinkSlowCompileGate_"
                + probeSha256.substring(0, 12);
        if (project.getTasks().findByName(taskName) != null) {
            throw new GradleException(
                    "GRADLE_PROBE_TASK_CONFLICT: " + taskName);
        }
        Task gate = project.getTasks().create(taskName);
        gate.doLast(ignored -> {
            try {
                Path marker = outputPath().resolveSibling(
                        outputPath().getFileName() + ".started");
                Files.createDirectories(marker.getParent());
                Files.write(marker, "started\n".getBytes(StandardCharsets.UTF_8));
                restrict(marker);
                Thread.sleep(Math.min(slowMillis, 120_000L));
            } catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
                throw new GradleException("GRADLE_PROBE_SLOW_GATE_INTERRUPTED");
            } catch (IOException error) {
                throw new GradleException("GRADLE_PROBE_SLOW_GATE_FAILED", error);
            }
        });
        project.getTasks().getByName("compileJava").dependsOn(gate);
    }

    private void registerExportTask(final Project project) {
        if (project.getTasks().findByName(exportTaskName) != null) {
            throw new GradleException(
                    "GRADLE_PROBE_TASK_CONFLICT: " + exportTaskName);
        }
        Task task = project.getTasks().create(exportTaskName);
        task.setGroup("joLink");
        task.setDescription("Export a private task-native Java Build World.");
        // Resolve dependencies while Gradle builds this task's graph (under
        // project locking), not from the global projectsEvaluated listener.
        task.dependsOn((java.util.concurrent.Callable<List<Object>>) () -> {
            Project target = selectTarget(project);
            GradleModuleGraph graph = new GradleModuleGraph(target, exportScope.equals("test"));
            List<Object> resources = new ArrayList<>();
            for (Project module : graph.projects.values()) {
                CompositeProjects.read(module, () -> {
                    for (SourceSet s : graph.scopes.get(module)) {
                        Task copy = module.getTasks().getByName(s.getProcessResourcesTaskName());
                        Task compile = module.getTasks().getByName(s.getCompileJavaTaskName());
                        if (compile instanceof JavaCompile) {
                            for (Task producer : JavaCompileActions.sourceProducers((JavaCompile) compile)) {
                                // A generator can write resources too. Prepare it
                                // before Copy and the model snapshot, but preserve
                                // resource -> generator dependencies already in
                                // the native graph (e.g. a filtered schema input).
                                resources.add(CompositeProjects.taskReference(project, producer));
                                if (!JavaCompileActions.dependsOn(producer, copy, new LinkedHashSet<>()))
                                    copy.dependsOn(CompositeProjects.taskReference(module, producer));
                            }
                        }
                        resources.add(CompositeProjects.taskReference(project, copy));
                    }
                    return null;
                });
            }
            return resources;
        });
        task.doLast(ignored -> export(project));
    }

    private void export(Project project) {
        Path output = outputPath();
        Path started = output.resolveSibling(output.getFileName() + ".started");
        try {
            Files.createDirectories(output.getParent());
            Files.write(started, "started\n".getBytes(StandardCharsets.UTF_8));
            restrict(started);
            try {
                writePrivate(output, render(project));
            } catch (BoundaryException boundary) {
                Map<String, Object> failure = new LinkedHashMap<>();
                failure.put("ok", false);
                failure.put("schema", SCHEMA);
                failure.put("probeVersion", VERSION);
                failure.put("requestId", requestId);
                failure.put("probeSha256", probeSha256);
                failure.put("targetProjectPath", project.getPath());
                failure.put("errorCode", boundary.code);
                failure.put("message", boundary.getMessage());
                writePrivate(output, json(failure) + "\n");
                throw boundary;
            }
        } catch (Exception error) {
            throw new RuntimeException("Unable to export joLink Build World.", error);
        }
    }

    private Path outputPath() {
        String rawOutput = property("jolink.gradle.output", null);
        if (rawOutput == null || rawOutput.trim().isEmpty()) {
            throw new IllegalArgumentException("Missing jolink.gradle.output.");
        }
        return new File(rawOutput).toPath().toAbsolutePath().normalize();
    }

    private static void writePrivate(Path output, String content)
            throws IOException {
        Path temporary = output.resolveSibling(
                "." + output.getFileName() + ".tmp");
        Files.write(temporary, content.getBytes(StandardCharsets.UTF_8));
        restrict(temporary);
        try {
            Files.move(
                    temporary,
                    output,
                    StandardCopyOption.ATOMIC_MOVE,
                    StandardCopyOption.REPLACE_EXISTING);
        } catch (AtomicMoveNotSupportedException ignored) {
            Files.move(
                    temporary,
                    output,
                    StandardCopyOption.REPLACE_EXISTING);
        }
        restrict(output);
    }

    private String render(Project rootProject) throws Exception {
        Project project = selectTarget(rootProject.getRootProject());
        GradleModuleGraph graph = new GradleModuleGraph(project, exportScope.equals("test"));
        Map<String, Object> result = CompositeProjects.read(project, () -> exportScope.equals("test")
                ? renderTest(project, project.getExtensions().getByType(SourceSetContainer.class), graph)
                : renderRuntime(project, project.getExtensions().getByType(SourceSetContainer.class), graph));
        result.put("rootDirectory", canonical(rootProject.getRootDir()));
        if (result.containsKey("runtimeLaunch"))
            graph.runtimeArtifacts((Collection<String>) ((Map<String, Object>) result.get("runtimeLaunch")).get("classpath"));
        List<Map<String, Object>> modules = new ArrayList<>();
        for (Project module : graph.projects.values()) {
            modules.add(CompositeProjects.read(module, () -> {
                SourceSetContainer sets = module.getExtensions().getByType(SourceSetContainer.class);
                SourceSet main = sets.getByName("main");
                // An auxiliary-only project dependency must not resolve or compile
                // an unrelated main SourceSet. The launch/test target always has main.
                SourceSet primary = graph.scopes.get(module).contains(main) ? main : graph.scopes.get(module).iterator().next();
                Map<String, Object> facts = commonModel(module);
                facts.put("buildPath", CompositeProjects.buildPath(module));
                facts.put("main", module.equals(project) ? result.get("main") : sourceSet(module, primary));
                if (primary == main && graph.selectedJars.containsKey(main))
                    DeclaredOutputs.describeArchive(graph.selectedJars.get(main), (Map<String,Object>)facts.get("main"));
                facts.put("compileJava", module.equals(project) ? result.get("compileJava")
                        : compileTask((JavaCompile) module.getTasks().getByName(primary.getCompileJavaTaskName()), graph));
                if (module.equals(project) && exportScope.equals("test")) {
                    facts.put("test", result.get("test"));
                    facts.put("compileTestJava", result.get("compileTestJava"));
                }
                Map<String, Object> variants = new LinkedHashMap<>();
                for (SourceSet s : graph.scopes.get(module)) {
                    if (!graph.variants.contains(s)) continue;
                    Map<String, Object> variant = sourceSet(module, s);
                    variant.put("compileTask", compileTask((JavaCompile) module.getTasks().getByName(s.getCompileJavaTaskName()), graph));
                    DeclaredOutputs.describeArchive(graph.selectedJars.get(s), variant);
                    variants.put(s.getName(), variant);
                }
                if (!variants.isEmpty()) facts.put("selectedVariants", variants);
                return facts;
            }));
        }
        result.put("modules", modules);
        result.put("projectArtifacts", graph.artifacts);
        result.put("compositeCompilation", !graph.includedRoots.isEmpty());
        result.putAll(GradleConfigurationInputs.collect(rootProject.getRootProject(), outputPath(), scriptInputs));
        return json(result) + "\n";
    }

    private Project selectTarget(Project root) throws IOException {
        List<Project> matches = matchingProjects(root.getAllprojects());
        if (matches.isEmpty()) matches = matchingProjects(CompositeProjects.includedProjects(root));
        if (matches.size() == 1) return matches.get(0);
        throw boundary("GRADLE_TARGET_PROJECT_UNRESOLVED",
                "Select a main class or test classes belonging to one Java subproject.");
    }

    private List<Project> matchingProjects(Collection<Project> projects) throws IOException {
        String main = property("jolink.gradle.mainClass", "");
        String tests = property("jolink.gradle.testClasses", "");
        String directory = property("jolink.gradle.targetDirectory", "");
        List<Project> matches = new ArrayList<>();
        for (Project project : projects) {
            SourceSetContainer sets = project.getExtensions().findByType(SourceSetContainer.class);
            if (sets == null || sets.findByName("main") == null) continue;
            if (!main.isEmpty() || !tests.isEmpty()) {
                SourceSet sources = sets.findByName(main.isEmpty() ? "test" : "main");
                if (sources == null) continue;
                boolean match = true;
                for (String name : (main.isEmpty() ? tests : main).split(",")) {
                    String file = name.split("#", 2)[0].split("\\$", 2)[0].replace('.', '/');
                    boolean found = false;
                    for (File source : languageRoots(sources)) {
                        for (String ext : Arrays.asList(".java", ".groovy", ".kt", ".scala"))
                            found |= new File(source, file + ext).isFile();
                        if (file.endsWith("Kt"))
                            found |= new File(source, file.substring(0, file.length() - 2) + ".kt").isFile();
                    }
                    match &= found;
                }
                if (!match) continue;
            } else if (!directory.isEmpty() && !canonical(project.getProjectDir()).equals(directory)) continue;
            matches.add(project);
        }
        return matches;
    }

    private Map<String, Object> renderRuntime(
            Project project, SourceSetContainer sourceSets, GradleModuleGraph graph) throws Exception {
        validateRuntimeBoundaries(project, sourceSets);
        SourceSet main = sourceSets.getByName(SourceSet.MAIN_SOURCE_SET_NAME);
        Task rawCompileJava = project.getTasks()
                .getByName(main.getCompileJavaTaskName());
        if (!(rawCompileJava instanceof JavaCompile)) {
            throw boundary(
                    "GRADLE_COMPILE_TASK_UNSUPPORTED",
                    "Expected compileJava to be a JavaCompile task.");
        }
        JavaCompile compileJava = (JavaCompile) rawCompileJava;
        Map<String, Object> root = commonModel(project);
        root.put("main", sourceSet(project, main));
        root.put("compileJava", compileTask(compileJava, graph));
        Map<String, Object> launch = ModuleConfiguration.runtime(project, compileJava, graph);
        if (launch != null) {
            root.put("runtimeLaunch", launch);
            ((Map<String, Object>) root.get("main")).put("runtimeClasspath", launch.get("classpath"));
        }
        root.put("runtimeExecution", runtimeExecution(
                project, main, compileJava));
        return root;
    }

    private Map<String, Object> renderTest(
            Project project, SourceSetContainer sourceSets, GradleModuleGraph graph) throws Exception {
        validateTestBoundaries(project, sourceSets);
        SourceSet main = sourceSets.getByName(SourceSet.MAIN_SOURCE_SET_NAME);
        SourceSet test = sourceSets.getByName(SourceSet.TEST_SOURCE_SET_NAME);
        Task rawCompileJava = project.getTasks()
                .getByName(main.getCompileJavaTaskName());
        Task rawCompileTestJava = project.getTasks()
                .getByName(test.getCompileJavaTaskName());
        if (!(rawCompileJava instanceof JavaCompile)
                || !(rawCompileTestJava instanceof JavaCompile)) {
            throw boundary(
                    "GRADLE_COMPILE_TASK_UNSUPPORTED",
                    "Expected compileJava and compileTestJava to be JavaCompile tasks.");
        }
        JavaCompile compileJava = (JavaCompile) rawCompileJava;
        JavaCompile compileTestJava = (JavaCompile) rawCompileTestJava;
        Test testTask = (Test) project.getTasks().getByName("test");

        Map<String, Object> root = commonModel(project);
        root.put("main", sourceSet(project, main));
        root.put("test", sourceSet(project, test));
        root.put("compileJava", compileTask(compileJava, graph));
        root.put("compileTestJava", compileTask(compileTestJava, graph));
        root.put("testRuntime", testTask(testTask));
        return root;
    }

    private Map<String, Object> commonModel(Project project) throws Exception {
        Map<String, Object> root = new LinkedHashMap<>();
        root.put("ok", true);
        root.put("schema", SCHEMA);
        root.put("probeVersion", VERSION);
        root.put("requestId", requestId);
        root.put("probeSha256", probeSha256);
        root.put("exportTaskName", exportTaskName);
        root.put("targetProjectPath", project.getPath());
        root.put("exportScope", exportScope);
        root.put("gradleVersion", project.getGradle().getGradleVersion());
        root.put("projectPath", project.getPath());
        root.put("projectName", project.getName());
        root.put("projectDirectory", canonical(project.getProjectDir()));
        root.put("rootDirectory", canonical(project.getRootDir()));
        root.put("gradleDaemonJavaHome", canonical(new File(
                System.getProperty("java.home"))));
        root.put("gradleDaemonJavaVersion", System.getProperty(
                "java.specification.version"));
        List<String> pluginClasses = new ArrayList<>();
        for (Plugin<?> plugin : project.getPlugins()) {
            pluginClasses.add(plugin.getClass().getName());
        }
        Collections.sort(pluginClasses);
        root.put("appliedPluginClassNames", pluginClasses);
        return root;
    }

    private static void validateRuntimeBoundaries(
            Project project, SourceSetContainer sourceSets) {
        if (sourceSets.findByName(SourceSet.MAIN_SOURCE_SET_NAME) == null) {
            throw boundary(
                    "GRADLE_SOURCE_SET_UNSUPPORTED",
                    "Runtime scope requires the main SourceSet.");
        }
    }

    private static void validateTestBoundaries(
            Project project, SourceSetContainer sourceSets) {
        if (sourceSets.findByName("main") == null || sourceSets.findByName("test") == null) {
            throw boundary(
                    "GRADLE_SOURCE_SET_UNSUPPORTED",
                    "Fast Test requires main and test SourceSets.");
        }
        // This export models the default test task. Other Test tasks (retry,
        // integration tests, etc.) do not change that task's configuration.
        if (!(project.getTasks().findByName("test") instanceof Test)) {
            throw boundary(
                    "GRADLE_TEST_TASK_UNSUPPORTED",
                    "Fast Test requires a default test Test task.");
        }
    }

    private Map<String, Object> runtimeExecution(
            Project project,
            SourceSet main,
            JavaCompile compileJava) throws IOException {
        Map<String, Object> result = new LinkedHashMap<>();
        Task classes = project.getTasks().getByName(main.getClassesTaskName());
        Task processResources = project.getTasks().getByName(
                main.getProcessResourcesTaskName());
        List<String> executed = new ArrayList<>();
        for (Task task : project.getGradle().getTaskGraph().getAllTasks()) {
            if (task.getProject().equals(project)) {
                executed.add(task.getPath());
            }
        }
        Collections.sort(executed);
        result.put("executedTaskPaths", executed);
        result.put("compileJavaTaskPath", compileJava.getPath());
        result.put("processResourcesTaskPath", processResources.getPath());
        result.put("classesTaskPath", classes.getPath());
        result.put("exportTaskPath", project.getRootProject().getTasks()
                .getByName(exportTaskName).getPath());
        result.put("compileJavaActionCount", compileJava.getActions().size());
        result.put("processResourcesActionCount",
                processResources.getActions().size());
        result.put("classesActionCount", classes.getActions().size());
        Path classOutput = JavaTaskCompatibility.destination(compileJava).toPath().toAbsolutePath().normalize();
        List<String> overlapping = new ArrayList<>();
        for (Task task : project.getTasks()) {
            for (File output : task.getOutputs().getFiles().getFiles()) {
                Path candidate = output.toPath().toAbsolutePath().normalize();
                if (candidate.equals(classOutput)
                        || candidate.startsWith(classOutput)
                        || classOutput.startsWith(candidate)) {
                    overlapping.add(task.getPath());
                    break;
                }
            }
        }
        Collections.sort(overlapping);
        result.put("classOutputOverlappingTaskPaths", overlapping);
        return result;
    }

    private static Set<File> languageRoots(SourceSet source) {
        Set<File> roots = new LinkedHashSet<>(source.getAllSource().getSrcDirs());
        roots.removeAll(source.getResources().getSrcDirs());
        roots.addAll(source.getJava().getSrcDirs());
        return roots;
    }

    private static Map<String, Object> sourceSet(Project project, SourceSet sourceSet)
            throws IOException {
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("name", sourceSet.getName());
        result.put("javaSourceDirectories", orderedFiles(
                sourceSet.getJava().getSrcDirs()));
        result.put("javaIncludes", sorted(
                sourceSet.getJava().getIncludes()));
        result.put("javaExcludes", sorted(
                sourceSet.getJava().getExcludes()));
        result.put("resourceDirectories", orderedFiles(
                sourceSet.getResources().getSrcDirs()));
        GradleResourcePreparation.describe(project, sourceSet, result);
        result.put("resourceIncludes", sorted(
                sourceSet.getResources().getIncludes()));
        result.put("resourceExcludes", sorted(
                sourceSet.getResources().getExcludes()));
        result.put("classesDirectories", orderedFiles(
                sourceSet.getOutput().getClassesDirs().getFiles()));
        result.put("languageRoots", orderedFiles(languageRoots(sourceSet)));
        result.put("classesTask", project.getTasks().getByName(sourceSet.getClassesTaskName()).getPath());
        DeclaredOutputs.describe(project, sourceSet, result);
        result.put("resourcesDirectory", nullableFile(
                sourceSet.getOutput().getResourcesDir()));
        result.put("compileClasspath", orderedFiles(
                sourceSet.getCompileClasspath().getFiles()));
        result.put("runtimeClasspath", orderedFiles(
                sourceSet.getRuntimeClasspath().getFiles()));
        return result;
    }

    private Map<String, Object> compileTask(JavaCompile task, GradleModuleGraph graph)
            throws Exception {
        Map<String, Object> result = new LinkedHashMap<>();
        compileActions.describe(task, result);
        result.put("taskPath", task.getPath());
        result.put("projectDirectory", canonical(task.getProject().getProjectDir()));
        result.put("sourceCompatibility", task.getSourceCompatibility());
        result.put("targetCompatibility", task.getTargetCompatibility());
        result.put("sourceFiles", orderedFiles(task.getSource().getFiles()));
        result.put("sourceIncludes", sorted(task.getIncludes()));
        result.put("sourceExcludes", sorted(task.getExcludes()));
        result.put("sourcePath", task.getOptions().getSourcepath() == null
                ? null : orderedFiles(task.getOptions().getSourcepath().getFiles()));
        result.put("classpath", orderedFiles(task.getClasspath().getFiles()));
        result.put("jpms", ModuleConfiguration.compile(task, graph.projects.values()));
        result.put("destinationDirectory", canonical(JavaTaskCompatibility.destination(task)));
        result.put("encoding", task.getOptions().getEncoding() == null
                ? java.nio.charset.Charset.defaultCharset().name() : task.getOptions().getEncoding());
        result.put("debug", task.getOptions().isDebug());
        result.put("fork", task.getOptions().isFork());
        result.put("incremental", task.getOptions().isIncremental());
        result.put("compilerArgumentProviderCount",
                task.getOptions().getCompilerArgumentProviders().size());
        List<String> compilerArgs = new ArrayList<>(task.getOptions().getCompilerArgs());
        for (org.gradle.process.CommandLineArgumentProvider provider : task.getOptions().getCompilerArgumentProviders()) {
            for (String argument : provider.asArguments()) compilerArgs.add(argument);
        }
        result.put("compilerArgumentProvidersUnmodeled", false);
        result.put("compilerArgsPrivate", compilerArgs);
        result.put("compilerArgsIdentity", identity(compilerArgs));
        result.put("annotationProcessorPath", orderedFiles(
                task.getOptions().getAnnotationProcessorPath() == null
                        ? Collections.<File>emptySet()
                        : task.getOptions().getAnnotationProcessorPath().getFiles()));
        File generated = JavaTaskCompatibility.generated(task);
        result.put("generatedSourceOutputDirectory", generated == null ? null : canonical(generated));
        File fallbackHome = task.getOptions().getForkOptions().getJavaHome();
        if (fallbackHome == null) fallbackHome = currentJavaHome();
        JavaTaskCompatibility.compiler(task, fallbackHome, result);
        return result;
    }

    private Map<String, Object> testTask(Test task) throws Exception {
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("taskPath", task.getPath());
        result.put("framework", framework(task));
        Object compileTest = task.getProject().getTasks().findByName("compileTestJava");
        boolean modularTests = false;
        if (compileTest instanceof JavaCompile && JavaTaskCompatibility.since("6.4") && task.getModularity().getInferModulePath().get())
            for (File source : ((JavaCompile) compileTest).getSource()) if (source.getName().equals("module-info.java")) modularTests = true;
        result.put("useModulePath", modularTests);
        result.put("testClassesDirectories", orderedFiles(
                task.getTestClassesDirs().getFiles()));
        Set<File> runtimeFiles = new LinkedHashSet<>(task.getClasspath().getFiles());
        if (task.getOptions() instanceof JUnitPlatformOptions) {
            // Gradle normally provides the Platform launcher to its own Test worker.
            // The standalone Runner needs the companion of the resolved engine.
            String engineVersion = null;
            boolean launcherPresent = false;
            SourceSet test = task.getProject().getExtensions().getByType(SourceSetContainer.class).getByName("test");
            for (ResolvedComponentResult component : task.getProject().getConfigurations()
                    .getByName(test.getRuntimeClasspathConfigurationName()).getIncoming().getResolutionResult().getAllComponents()) {
                if (!(component.getId() instanceof ModuleComponentIdentifier)) continue;
                ModuleComponentIdentifier id = (ModuleComponentIdentifier) component.getId();
                if (!id.getGroup().equals("org.junit.platform")) continue;
                if (id.getModule().equals("junit-platform-engine")) engineVersion = id.getVersion();
                if (id.getModule().equals("junit-platform-launcher")) launcherPresent = true;
            }
            if (engineVersion != null && !launcherPresent) {
                org.gradle.api.artifacts.Configuration support = task.getProject().getConfigurations().detachedConfiguration(
                        task.getProject().getDependencies().create("org.junit.platform:junit-platform-launcher:" + engineVersion));
                support.setTransitive(false);
                runtimeFiles.addAll(support.getFiles());
            }
        }
        result.put("classpath", orderedFiles(runtimeFiles));
        result.put("workingDirectory", canonical(task.getWorkingDir()));
        result.put("enableAssertions", task.getEnableAssertions());
        result.put("debug", task.getDebug());
        result.put("failFast", task.getFailFast());
        result.put("dryRun", dryRun(task));
        result.put("scanForTestClasses", task.isScanForTestClasses());
        File executable = task.getExecutable() == null
                ? new File(currentJavaHome(), "bin/" + (File.separatorChar == '\\' ? "java.exe" : "java"))
                : new File(task.getExecutable());
        JavaTaskCompatibility.launcher(task, currentJavaHome(), executable, result);
        result.put("minHeapSize", task.getMinHeapSize());
        result.put("maxHeapSize", task.getMaxHeapSize());
        result.put("jvmArgumentProviderCount",
                task.getJvmArgumentProviders().size());
        result.put("jvmArgumentProvidersUnmodeled",
                !task.getJvmArgumentProviders().isEmpty());
        result.put("bootstrapClasspath", orderedFiles(
                task.getBootstrapClasspath().getFiles()));
        result.put("maxParallelForks", task.getMaxParallelForks());
        result.put("forkEvery", task.getForkEvery());
        List<String> jvmArgs = new ArrayList<>(task.getJvmArgs());
        result.put("jvmArgsPrivate", jvmArgs);
        result.put("jvmArgsIdentity", identity(jvmArgs));

        Map<String, String> properties = stringify(task.getSystemProperties());
        result.put("systemPropertiesPrivate", properties);
        result.put("systemPropertyNames", new ArrayList<>(properties.keySet()));
        result.put("systemPropertiesIdentity", identity(properties));

        Map<String, String> environment = stringify(task.getEnvironment());
        Map<String, String> baseline = (Map<String, String>) task.getExtensions().getExtraProperties()
                .get(exportTaskName + ".environment");
        if (baseline == null) {
            throw new IllegalStateException(
                    "Test task environment baseline was not captured.");
        }
        Map<String, String> overrides = environmentDifference(
                environment, baseline);
        result.put("environmentOverridesPrivate", overrides);
        result.put("environmentOverrideNames", new ArrayList<>(overrides.keySet()));
        result.put("environmentOverridesIdentity", identity(overrides));

        result.put("includePatterns", sorted(
                task.getFilter().getIncludePatterns()));
        result.put("excludePatterns", sorted(
                task.getFilter().getExcludePatterns()));
        if (task.getOptions() instanceof JUnitPlatformOptions) {
            JUnitPlatformOptions options =
                    (JUnitPlatformOptions) task.getOptions();
            result.put("includeEngines", sorted(options.getIncludeEngines()));
            result.put("excludeEngines", sorted(options.getExcludeEngines()));
            result.put("includeTags", sorted(options.getIncludeTags()));
            result.put("excludeTags", sorted(options.getExcludeTags()));
        } else {
            result.put("includeEngines", Collections.emptyList());
            result.put("excludeEngines", Collections.emptyList());
            result.put("includeTags", Collections.emptyList());
            result.put("excludeTags", Collections.emptyList());
        }
        return result;
    }

    private static String framework(Test task) {
        if (task.getOptions() instanceof JUnitPlatformOptions) {
            return "junit_platform";
        }
        if (task.getOptions() instanceof TestNGOptions) {
            return "testng";
        }
        if (task.getOptions() instanceof JUnitOptions) {
            return "junit4";
        }
        throw boundary(
                "GRADLE_TEST_FRAMEWORK_UNSUPPORTED",
                "The Test task uses an unsupported framework options type.");
    }

    private static boolean dryRun(Test task) throws Exception {
        // Gradle added Test.dryRun in 8.3; older versions always execute tests.
        try {
            org.gradle.api.provider.Provider<?> value = (org.gradle.api.provider.Provider<?>)
                    Test.class.getMethod("getDryRun").invoke(task);
            return Boolean.TRUE.equals(value.getOrNull());
        } catch (NoSuchMethodException absent) {
            return false;
        }
    }

    private static File currentJavaHome() {
        File home = new File(System.getProperty("java.home"));
        return home.getName().equals("jre") ? home.getParentFile() : home;
    }

    private static BoundaryException boundary(String code, String message) {
        return new BoundaryException(code, message);
    }

    private String property(String name, String fallback) {
        String value = invocationProperties.get(name);
        return value != null ? value : System.getProperty(name, fallback);
    }

    private String requiredIdentity(
            String name, int minimum, int maximum) {
        String value = property(name, null);
        if (value == null || value.length() < minimum
                || value.length() > maximum
                || !value.matches("[A-Za-z0-9_.-]+")) {
            throw new GradleException(
                    "GRADLE_PROBE_IDENTITY_INVALID: " + name);
        }
        return value;
    }

    private static Map<String, String> environmentDifference(
            Map<String, String> effective,
            Map<String, String> baseline) {
        Set<String> names = new LinkedHashSet<>();
        names.addAll(effective.keySet());
        names.addAll(baseline.keySet());
        List<String> ordered = new ArrayList<>(names);
        Collections.sort(ordered);
        Map<String, String> result = new LinkedHashMap<>();
        for (String name : ordered) {
            if (!Objects.equals(effective.get(name), baseline.get(name))) {
                result.put(name, effective.get(name));
            }
        }
        return result;
    }

    private static Map<String, String> stringify(Map<?, ?> values) {
        List<String> names = new ArrayList<>();
        for (Object name : values.keySet()) {
            names.add(String.valueOf(name));
        }
        Collections.sort(names);
        Map<String, String> result = new LinkedHashMap<>();
        for (String name : names) {
            Object value = values.get(name);
            result.put(name, value == null ? null : String.valueOf(value));
        }
        return result;
    }

    private static List<String> orderedFiles(Collection<File> values)
            throws IOException {
        List<String> result = new ArrayList<>();
        for (File value : values) {
            result.add(canonical(value));
        }
        return result;
    }

    private static List<String> sorted(Collection<String> values) {
        List<String> result = new ArrayList<>(values);
        Collections.sort(result);
        return result;
    }

    private static String nullableFile(File value) throws IOException {
        return value == null ? null : canonical(value);
    }

    private static String providerFile(
            org.gradle.api.file.DirectoryProperty value) throws IOException {
        return value.isPresent() ? canonical(value.get().getAsFile()) : null;
    }

    private static String canonical(File value) throws IOException {
        return value.getCanonicalFile().toPath().toString();
    }

    private static String identity(Object value) throws Exception {
        MessageDigest digest = MessageDigest.getInstance("SHA-256");
        digest.update(json(value).getBytes(StandardCharsets.UTF_8));
        return "sha256:" + hex(digest.digest());
    }

    private static String hex(byte[] bytes) {
        char[] alphabet = "0123456789abcdef".toCharArray();
        char[] result = new char[bytes.length * 2];
        for (int index = 0; index < bytes.length; index++) {
            int value = bytes[index] & 0xff;
            result[index * 2] = alphabet[value >>> 4];
            result[index * 2 + 1] = alphabet[value & 0x0f];
        }
        return new String(result);
    }

    private static String json(Object value) {
        if (value == null) {
            return "null";
        }
        if (value instanceof Boolean || value instanceof Number) {
            return String.valueOf(value);
        }
        if (value instanceof Map) {
            StringBuilder out = new StringBuilder("{");
            boolean first = true;
            for (Object raw : ((Map<?, ?>) value).entrySet()) {
                Map.Entry<?, ?> entry = (Map.Entry<?, ?>) raw;
                if (!first) {
                    out.append(',');
                }
                first = false;
                out.append(json(String.valueOf(entry.getKey())))
                        .append(':').append(json(entry.getValue()));
            }
            return out.append('}').toString();
        }
        if (value instanceof Iterable) {
            StringBuilder out = new StringBuilder("[");
            boolean first = true;
            for (Object item : (Iterable<?>) value) {
                if (!first) {
                    out.append(',');
                }
                first = false;
                out.append(json(item));
            }
            return out.append(']').toString();
        }
        String text = String.valueOf(value);
        StringBuilder out = new StringBuilder(text.length() + 2).append('"');
        for (int index = 0; index < text.length(); index++) {
            char current = text.charAt(index);
            switch (current) {
                case '"': out.append("\\\""); break;
                case '\\': out.append("\\\\"); break;
                case '\b': out.append("\\b"); break;
                case '\f': out.append("\\f"); break;
                case '\n': out.append("\\n"); break;
                case '\r': out.append("\\r"); break;
                case '\t': out.append("\\t"); break;
                default:
                    if (current < 0x20) {
                        out.append(String.format("\\u%04x", (int) current));
                    } else {
                        out.append(current);
                    }
            }
        }
        return out.append('"').toString();
    }

    private static void restrict(Path path) {
        try {
            Files.setPosixFilePermissions(
                    path,
                    EnumSet.of(
                            PosixFilePermission.OWNER_READ,
                            PosixFilePermission.OWNER_WRITE));
        } catch (Exception ignored) {
            // Windows ACL inheritance is verified by the product integration.
        }
    }
}
