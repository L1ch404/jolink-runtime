package io.jolink.maven;

import java.io.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.nio.file.attribute.FileTime;
import javax.xml.parsers.DocumentBuilderFactory;
import java.util.*;
import org.apache.maven.execution.MavenSession;
import org.apache.maven.lifecycle.internal.*;
import org.apache.maven.plugin.*;
import org.apache.maven.plugin.logging.Log;
import org.apache.maven.project.MavenProject;
import org.codehaus.plexus.util.xml.Xpp3Dom;
import org.w3c.dom.Element;
import org.w3c.dom.NodeList;

/** Execute only the compiler and the selected post-test executions. The Probe already
 * ran source/resource preparation; do not replay unrelated lifecycle side effects. */
final class NativeCompilation {
    static boolean compilerGoal(MojoExecution execution, String goal) {
        return goal.equals(execution.getGoal()) && "maven-compiler-plugin".equals(execution.getArtifactId())
                && "org.apache.maven.plugins".equals(execution.getGroupId());
    }

    private static NodeList modules(File directory) throws Exception {
        DocumentBuilderFactory xml = DocumentBuilderFactory.newInstance();
        xml.setFeature("http://apache.org/xml/features/disallow-doctype-decl", true);
        return xml.newDocumentBuilder().parse(new File(directory, "compile-inputs.xml")).getElementsByTagName("module");
    }

    // Set these before resolving reactor dependencies: the workspace reader
    // and the plugins must see the same JDT outputs, including upstream ones.
    static Set<MavenProject> usePreparedOutputs(List<MavenProject> projects, File directory, boolean postOnly) throws Exception {
        Set<MavenProject> compile = new LinkedHashSet<>();
        Map<File, MavenProject> byRoot = new HashMap<>();
        for (MavenProject project : projects) byRoot.put(project.getBasedir().getCanonicalFile(), project);
        NodeList modules = modules(directory);
        for (int i=0; i<modules.getLength(); i++) {
            Element item = (Element) modules.item(i);
            MavenProject project = byRoot.get(new File(item.getAttribute("root")).getCanonicalFile());
            if (item.hasAttribute("artifact")) {
                File jar = new File(item.getAttribute("artifact"));
                if (!jar.isFile()) throw new MojoExecutionException("Missing prepared reactor artifact: " + jar);
                project.setContextValue(ReactorArtifacts.KEY, jar);
                if (item.hasAttribute("testClasses"))
                    project.setContextValue(ReactorArtifacts.TESTS, new File(item.getAttribute("testClasses")));
                if (item.hasAttribute("testJar")) {
                    project.setContextValue(ReactorArtifacts.TEST_JAR, new File(item.getAttribute("testJar")));
                    project.setContextValue(ReactorArtifacts.TEST_JAR_SOURCE, new File(item.getAttribute("testJarSource")));
                }
                continue;
            }
            compile.add(project);
            if (!postOnly) continue;
            project.setContextValue("jolink.original.build", project.getBuild().getDirectory());
            project.getBuild().setOutputDirectory(item.getAttribute("classes"));
            project.getBuild().setTestOutputDirectory(item.getAttribute("testClasses"));
            project.getBuild().setDirectory(item.getAttribute("build"));
        }
        return compile;
    }

    static void execute(MavenSession session, MavenProject project, LifecycleExecutionPlanCalculator plans,
            BuildPluginManager plugins, File directory, boolean tests, Log log) throws MojoExecutionException {
        execute(session, project, plans, plugins, directory, tests, log, false, null);
    }

    static void execute(MavenSession session, MavenProject project, LifecycleExecutionPlanCalculator plans,
            BuildPluginManager plugins, File directory, boolean tests, Log log, boolean preparingArtifact,
            MojoExecution testJar) throws MojoExecutionException {
        MavenProject previous = session.getCurrentProject();
        try {
            session.setCurrentProject(project);
            Set<String> post = new HashSet<>();
            Map<String, Element> refresh = new HashMap<>();
            boolean postOnly = "post".equals(System.getProperty("jolink.probe.nativeCompile"));
            boolean testOnly = preparingArtifact && tests && project.getContextValue(ReactorArtifacts.KEY) != null;
            if (testOnly) post.addAll(ExportBuildWorldMojo.contextPaths(project, SourcePreparation.POST_TEST));
            NodeList modules = preparingArtifact ? null : modules(directory);
            for (int i=0; modules != null && i<modules.getLength(); i++) {
                Element module = (Element) modules.item(i);
                if (!new File(module.getAttribute("root")).getCanonicalFile().equals(project.getBasedir().getCanonicalFile())) continue;
                NodeList entries = module.getElementsByTagName("*");
                for (int j=0; j<entries.getLength(); j++) {
                    Element item = (Element) entries.item(j);
                    if (item.hasAttribute("replaces")) {
                        List<String> roots = "main".equals(item.getTagName()) ? project.getCompileSourceRoots() : project.getTestCompileSourceRoots();
                        File old = new File(item.getAttribute("replaces")).getCanonicalFile();
                        for (Iterator<String> it = roots.iterator(); it.hasNext();)
                            if (new File(it.next()).getCanonicalFile().equals(old)) it.remove();
                    }
                    if ("main".equals(item.getTagName())) project.addCompileSourceRoot(item.getTextContent());
                    else if ("test".equals(item.getTagName())) project.addTestCompileSourceRoot(item.getTextContent());
                    else if ("post".equals(item.getTagName())) post.add(item.getTextContent());
                    else if ("refresh".equals(item.getTagName())) refresh.put(item.getAttribute("goal"), item);
                }
            }
            if (postOnly && post.isEmpty()) return;
            String last = tests ? (post.isEmpty() ? "test-compile" : "process-test-classes")
                    : (post.isEmpty() ? "compile" : "process-classes");
            Set<String> compiled = new HashSet<>();
            for (MojoExecution e : plans.calculateExecutionPlan(session, project,
                    Collections.<Object>singletonList(new LifecycleTask(last)), false).getMojoExecutions()) {
                String identity = e.getGroupId() + ":" + e.getArtifactId() + ":" + e.getGoal() + "@" + e.getExecutionId();
                boolean compiler = !postOnly && ((!testOnly && compilerGoal(e, "compile")) || (tests && compilerGoal(e, "testCompile")));
                if (compiler || post.contains(identity)) {
                    plans.setupMojoExecution(session, project, e);
                    if (postOnly || testOnly) PostTestExecution.redirect(e.getConfiguration(),
                            (String) project.getContextValue("jolink.original.build"), project.getBuild().getDirectory());
                    if (compiler && tests) ReactorTestPatches.redirect(session, project, e.getConfiguration());
                    RequestedTests.configure(project, e, e.getConfiguration());
                    if (!e.getForkedExecutions().isEmpty()) throw new MojoExecutionException("Native compilation cannot replay a fork: " + identity);
                    // A later pass can inline constants or load a processor from
                    // an earlier one. Its own source timestamps miss those inputs.
                    if (compiler && (!compiled.add(e.getGoal()) || refresh.containsKey(e.getGoal())))
                        refreshCompilerInputs(session, project, e, refresh.get(e.getGoal()), directory, log);
                    log.info((postOnly ? "joLink test post-processing: " : "joLink native compilation: ") + identity);
                    plugins.executeMojo(session, e);
                    post.remove(identity);
                }
            }
            if (!post.isEmpty()) throw new MojoExecutionException("Missing test post-processing goals: " + post);
            if (testJar != null) {
                PostTestExecution.redirect(testJar.getConfiguration(),
                        (String) project.getContextValue("jolink.original.build"), project.getBuild().getDirectory());
                testJar.getConfiguration().getChild("outputDirectory").setValue(project.getBuild().getDirectory());
                plugins.executeMojo(session, testJar);
            }
        } catch (Exception ex) {
            if (preparingArtifact) {
                try {
                    Files.write(directory.toPath().resolve("upstream-compile-error.txt"),
                            project.getId().getBytes(StandardCharsets.UTF_8));
                } catch (IOException failure) { ex.addSuppressed(failure); }
            }
            throw new MojoExecutionException("Native compilation failed: " + ex.getMessage(), ex);
        } finally { session.setCurrentProject(previous); }
    }

    /** Recheck affected goals through the mechanism their compiler Mojo provides.
     * Source selection and class cleanup remain the compiler's responsibility. */
    private static void refreshCompilerInputs(MavenSession session, MavenProject project, MojoExecution e,
            Element change, File directory, Log log) throws Exception {
        Path build = new File(project.getBuild().getDirectory()).getCanonicalFile().toPath();
        Path base = build.resolve("maven-status/maven-compiler-plugin").resolve(e.getGoal());
        Path status = base.resolve(e.getExecutionId()).toFile().getCanonicalFile().toPath();
        if (!base.equals(status.getParent())) throw new MojoExecutionException("Cannot invalidate Maven compiler status outside " + base);
        Path inputs = status.resolve("inputFiles.lst"), outputs = status.resolve("createdFiles.lst");
        Xpp3Dom config = e.getConfiguration();
        Xpp3Dom incremental = config.getChild("useIncrementalCompilation");
        Object setting = incremental == null || incremental.getValue() == null ? null
                : new PluginParameterExpressionEvaluator(session, e).evaluate(incremental.getValue());
        if (change != null && Boolean.parseBoolean(change.getAttribute("removed")) &&
                ("false".equalsIgnoreCase(String.valueOf(setting)) || !Files.isRegularFile(inputs) || !Files.isRegularFile(outputs))) {
            Path classes = compilerOutput(session, project, e);
            if (Files.isDirectory(classes)) try (java.util.stream.Stream<Path> tree = Files.walk(classes)) {
                if (tree.anyMatch(p -> p.toString().endsWith(".class") && Files.isRegularFile(p))) {
                    String reason = "Old classes remain without reliable Maven compiler ownership records for "
                            + project.getId() + " " + e.getGoal() + "@" + e.getExecutionId()
                            + ". Run Maven clean for the affected module, then retry.";
                    Files.write(directory.toPath().resolve("source-removal-requires-clean.txt"), reason.getBytes(StandardCharsets.UTF_8));
                    throw new MojoExecutionException("MAVEN_NATIVE_SOURCE_REMOVAL_REQUIRES_CLEAN: " + reason);
                }
            }
        }
        if (e.getMojoDescriptor().getParameterMap().containsKey("useIncrementalCompilation")) {
            // A module may have sources but this particular pass may have
            // lost its last input. Maven needs that list to remove its classes.
            if (Files.isRegularFile(inputs) && (change == null || Boolean.parseBoolean(change.getAttribute("sources")))) {
                boolean live;
                try (java.util.stream.Stream<String> lines = Files.lines(inputs, java.nio.charset.Charset.defaultCharset())) {
                    live = lines.anyMatch(path -> new File(path).isFile());
                }
                if (live) Files.delete(inputs);
            }
            if (incremental == null) {
                incremental = new Xpp3Dom("useIncrementalCompilation");
                config.addChild(incremental);
            }
            incremental.setValue("true");
        } else {
            // Older compiler Mojos use source/class timestamps, not an input
            // ledger. Expire compiled outputs so the actual compiler selects
            // unchanged sources after a processor/configuration change. Keep
            // source files and the project's compiler configuration untouched.
            Path classes = compilerOutput(session, project, e);
            if (Files.isDirectory(classes)) try (java.util.stream.Stream<Path> tree = Files.walk(classes)) {
                for (Path path : (Iterable<Path>) tree.filter(p -> p.toString().endsWith(".class")
                        && Files.isRegularFile(p))::iterator)
                    Files.setLastModifiedTime(path, FileTime.fromMillis(0));
            }
        }
        log.info("joLink refreshed compiler inputs: " + e.getGoal() + "@" + e.getExecutionId());
    }

    private static Path compilerOutput(MavenSession session, MavenProject project, MojoExecution e) throws Exception {
        Xpp3Dom parameter = e.getConfiguration().getChild("outputDirectory");
        PluginParameterExpressionEvaluator evaluator = new PluginParameterExpressionEvaluator(session, e);
        Object value = MojoParameters.value(parameter, evaluator);
        File directory = value == null ? new File("compile".equals(e.getGoal())
                ? project.getBuild().getOutputDirectory() : project.getBuild().getTestOutputDirectory())
                : evaluator.alignToBaseDirectory(new File(value.toString()));
        return directory.toPath();
    }
}
