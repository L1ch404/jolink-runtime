package io.jolink.maven;

import java.io.File;
import java.util.*;
import org.apache.maven.execution.MavenSession;
import org.apache.maven.lifecycle.internal.LifecycleExecutionPlanCalculator;
import org.apache.maven.lifecycle.internal.LifecycleTask;
import org.apache.maven.plugin.*;
import org.apache.maven.plugin.logging.Log;
import org.apache.maven.project.MavenProject;

/** A transformed reactor artifact is not interchangeable with its classes directory. */
final class ReactorArtifacts {
    static final String KEY = "jolink.reactor.artifact";
    static final String TESTS = "jolink.reactor.testOutput";
    static final String PATCH = "jolink.reactor.testModule";
    static final String TEST_JAR = "jolink.reactor.testJar";
    static final String TEST_JAR_SOURCE = "jolink.reactor.testJarSource";
    static final String COMPILE = "jolink.reactor.artifact.compile";
    static final String INPUTS = "jolink.reactor.artifact.inputs";
    static final String PRODUCTS = "jolink.reactor.artifact.products";
    private static final Set<String> PHASES = new HashSet<>(Arrays.asList("process-classes", "prepare-package", "package"));
    private final MavenSession session;
    private final LifecycleExecutionPlanCalculator plans;
    private final BuildPluginManager plugins;
    private final org.apache.maven.lifecycle.internal.MojoExecutor executor;
    private final Map<MavenProject, List<MojoExecution>> stages = new HashMap<>();
    private final Map<MavenProject, MojoExecution> testJars = new HashMap<>();

    ReactorArtifacts(MavenSession session, LifecycleExecutionPlanCalculator plans, BuildPluginManager plugins,
            org.apache.maven.lifecycle.internal.MojoExecutor executor) {
        this.session = session; this.plans = plans; this.plugins = plugins; this.executor = executor;
    }

    List<MojoExecution> stages(MavenProject project) throws Exception {
        if (stages.containsKey(project)) return stages.get(project);
        MavenProject previous = session.getCurrentProject();
        List<MojoExecution> result = new ArrayList<>();
        try {
            session.setCurrentProject(project);
            PreparationMapping mapping = new PreparationMapping();
            for (MojoExecution e : plans.calculateExecutionPlan(session, project,
                    Collections.<Object>singletonList(new LifecycleTask("package")), false).getMojoExecutions()) {
                if (!PHASES.contains(e.getLifecyclePhase())) continue;
                plans.setupMojoExecution(session, project, e);
                if ("org.apache.maven.plugins".equals(e.getGroupId()) && "maven-jar-plugin".equals(e.getArtifactId())
                        && "test-jar".equals(e.getGoal())) {
                    PluginParameterExpressionEvaluator evaluator = new PluginParameterExpressionEvaluator(session, e);
                    Object label = MojoParameters.value(e.getConfiguration().getChild("classifier"), evaluator);
                    if (label == null || "tests".equals(label.toString())) {
                        Object directory = MojoParameters.value(e.getConfiguration().getChild("outputDirectory"), evaluator);
                        Object name = MojoParameters.value(e.getConfiguration().getChild("finalName"), evaluator);
                        File path = new File(directory == null ? project.getBuild().getDirectory() : directory.toString(),
                                (name == null ? project.getBuild().getFinalName() : name.toString()) + "-tests.jar");
                        testJars.put(project, e);
                        project.setContextValue(TEST_JAR_SOURCE, evaluator.alignToBaseDirectory(path).getCanonicalFile());
                    }
                    continue;
                }
                org.codehaus.plexus.util.xml.Xpp3Dom classifier = e.getConfiguration().getChild("classifier");
                if (classifier != null) {
                    Object value = MojoParameters.value(classifier, new PluginParameterExpressionEvaluator(session, e));
                    // The selected dependency is the main artifact, not optional
                    // source/javadoc/classified attachments of the same project.
                    if (value != null && !value.toString().isEmpty()) continue;
                }
                if (mapping.skipReason(session, project, e) == null) result.add(e);
            }
            stages.put(project, result);
            return result;
        } finally { session.setCurrentProject(previous); }
    }

    static boolean needsTestDependencies(List<MojoExecution> stages) {
        for (MojoExecution e : stages)
            if ("test".equals(e.getMojoDescriptor().getDependencyResolutionRequired())) return true;
        return false;
    }

    MojoExecution testJar(MavenProject project, Set<File> requested) {
        return requested.contains(project.getContextValue(TEST_JAR_SOURCE)) ? testJars.get(project) : null;
    }

    boolean transformed(MavenProject project) throws Exception {
        if (!"jar".equals(project.getArtifact().getArtifactHandler().getExtension())) return false;
        for (MojoExecution e : stages(project))
            if (!("org.apache.maven.plugins".equals(e.getGroupId()) && "maven-jar-plugin".equals(e.getArtifactId()) && "jar".equals(e.getGoal()))) return true;
        return false;
    }

    static File file(MavenProject project) {
        File actual = (File) project.getContextValue(KEY);
        return actual != null ? actual : new File(project.getBuild().getDirectory(),
                project.getBuild().getFinalName() + "." + project.getArtifact().getArtifactHandler().getExtension());
    }

    static File tests(MavenProject project) {
        File cached = (File) project.getContextValue(TESTS);
        return cached != null ? cached : new File(project.getBuild().getTestOutputDirectory());
    }

    static void bind(MavenProject project, Map<String,MavenProject> reactor, Set<MavenProject> packaged) {
        // Direct dependencies are distinct Artifact instances in Maven. Keep
        // their files aligned with the same produced reactor JARs too.
        for (org.apache.maven.artifact.Artifact artifact : project.getArtifacts()) bind(artifact, reactor, packaged);
        if (project.getDependencyArtifacts() != null)
            for (org.apache.maven.artifact.Artifact artifact : project.getDependencyArtifacts()) bind(artifact, reactor, packaged);
    }

    private static void bind(org.apache.maven.artifact.Artifact artifact, Map<String,MavenProject> reactor, Set<MavenProject> packaged) {
        MavenProject producer = reactor.get(artifact.getGroupId()+":"+artifact.getArtifactId()+":"+artifact.getVersion());
        if (producer == null || !packaged.contains(producer)) return;
        if (!artifact.hasClassifier()) artifact.setFile(file(producer));
        else if ("tests".equals(artifact.getClassifier())) artifact.setFile(tests(producer));
    }

    void execute(MavenProject project, Log log) throws Exception {
        MavenProject previous = session.getCurrentProject();
        File pom = project.getFile();
        Set<String> inputs = new LinkedHashSet<>(), products = new LinkedHashSet<>();
        try {
            session.setCurrentProject(project);
            for (MojoExecution e : stages(project)) {
                log.info("joLink reactor artifact: " + e.getGroupId()+":"+e.getArtifactId()+":"+e.getGoal()+"@"+e.getExecutionId());
                // On a cache miss the old JAR may already have been transformed.
                // Recreate the input before reapplying package-stage transformations.
                if ("maven-jar-plugin".equals(e.getArtifactId()) && "jar".equals(e.getGoal())) {
                    org.codehaus.plexus.util.xml.Xpp3Dom force = e.getConfiguration().getChild("forceCreation");
                    if (force == null) {
                        force = new org.codehaus.plexus.util.xml.Xpp3Dom("forceCreation");
                        e.getConfiguration().addChild(force);
                    }
                    force.setValue("true");
                }
                Set<String> paths = new LinkedHashSet<>();
                SourcePreparation.collectPaths(e.getConfiguration(), new PluginParameterExpressionEvaluator(session,e), project, paths, false, true);
                Map<String,Long> before = new HashMap<>();
                for (String path : paths) before.put(path, new File(path).lastModified());
                if (e.getForkedExecutions().isEmpty()) plugins.executeMojo(session, e);
                else executor.execute(session, Collections.singletonList(e), new org.apache.maven.lifecycle.internal.ProjectIndex(session.getProjects()));
                SourcePreparation.collectPaths(e.getConfiguration(), new PluginParameterExpressionEvaluator(session,e), project, paths, false, true);
                for (String path : paths) {
                    File file = new File(path);
                    if (file.isFile() && !Objects.equals(before.get(path), file.lastModified())) products.add(path);
                }
                inputs.addAll(paths);
            }
            File artifact = project.getArtifact().getFile();
            if (artifact == null || !artifact.isFile()) throw new MojoExecutionException("No main artifact produced for " + project.getId());
            project.setContextValue(KEY, artifact.getCanonicalFile());
            inputs.remove(new File(project.getBuild().getDirectory()).getCanonicalPath());
            project.setContextValue(INPUTS, new ArrayList<>(inputs));
            project.setContextValue(PRODUCTS, new ArrayList<>(products));
        } finally {
            // A reduced/deployment POM is not the source project's configuration.
            project.setFile(pom);
            session.setCurrentProject(previous);
        }
    }
}
