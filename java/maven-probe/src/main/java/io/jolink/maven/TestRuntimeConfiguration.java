package io.jolink.maven;

import java.io.File;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.util.ArrayList;
import java.util.Collection;
import java.util.List;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Properties;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import org.apache.maven.artifact.Artifact;
import org.apache.maven.artifact.resolver.filter.ArtifactFilter;
import org.apache.maven.artifact.resolver.filter.IncludesArtifactFilter;
import org.apache.maven.artifact.resolver.filter.ScopeArtifactFilter;
import org.apache.maven.execution.MavenSession;
import org.apache.maven.model.Plugin;
import org.apache.maven.model.PluginExecution;
import org.apache.maven.plugin.MojoExecution;
import org.apache.maven.plugin.MojoExecutionException;
import org.apache.maven.plugin.BuildPluginManager;
import org.apache.maven.plugin.descriptor.MojoDescriptor;
import org.apache.maven.lifecycle.internal.LifecycleExecutionPlanCalculator;
import org.apache.maven.lifecycle.internal.LifecycleTask;
import org.apache.maven.plugin.PluginParameterExpressionEvaluator;
import org.apache.maven.project.MavenProject;
import org.apache.maven.toolchain.Toolchain;
import org.apache.maven.toolchain.ToolchainManager;
import org.codehaus.plexus.util.xml.Xpp3Dom;

/** Resolve each test execution independently; selecting tests never changes the compiler world. */
final class TestRuntimeConfiguration {
    String workingDirectory;
    boolean enableAssertions;
    final Map<String, String> environment = new LinkedHashMap<>();

    static void appendExecutions(StringBuilder out, MavenProject project, MavenSession session,
            BuildPluginManager plugins, LifecycleExecutionPlanCalculator plans, boolean modular,
            org.eclipse.aether.RepositorySystem resolver, org.eclipse.aether.RepositorySystemSession repositorySession,
            ConfigurationSnapshot snapshot) throws MojoExecutionException {
        MavenProject previous = session.getCurrentProject();
        try {
            session.setCurrentProject(project);
            out.append("[ ");
            boolean comma = false;
            for (String kind : new String[] {"surefire", "failsafe"}) {
                String artifactId = "maven-" + kind + "-plugin";
                String goal = "surefire".equals(kind) ? "test" : "integration-test";
                Plugin plugin = project.getPlugin("org.apache.maven.plugins:" + artifactId);
                if (plugin == null && "failsafe".equals(kind)) continue;
                if (plugin == null) {
                    plugin = new Plugin();
                    plugin.setGroupId("org.apache.maven.plugins");
                    plugin.setArtifactId(artifactId);
                }
                List<String> ids = new ArrayList<>();
                for (PluginExecution execution : plugin.getExecutions())
                    if (execution.getGoals().contains(goal)) ids.add(execution.getId());
                if (ids.isEmpty() && "surefire".equals(kind)) ids.add("default-test");
                for (String id : ids) {
                    if (comma) out.append(',');
                    comma = true;
                    out.append('{');
                    ExportBuildWorldMojo.field(out, "id", artifactId + ":" + id, false);
                    ExportBuildWorldMojo.field(out, "kind", kind, true);
                    try {
                        String selected = System.getProperty("jolink.probe.testPlugins");
                        boolean resolveRuntime = snapshot != null && (selected == null || java.util.Arrays.asList(selected.split(",")).contains(kind))
                                && !"runtime".equals(System.getProperty("jolink.probe.scope"))
                                && Boolean.parseBoolean(project.getProperties().getProperty("jolink.probe.testSourcesRequired", "true"));
                        Xpp3Dom config = append(out, project, session, plugin, id, goal, kind, plugins, plans, modular);
                        if (resolveRuntime) {
                            testJvm(out, config, session, snapshot, new MojoExecution(plugin, goal, id));
                            Xpp3Dom extra = child(config, "additionalClasspathDependencies");
                            if (extra != null && extra.getChildCount() > 0)
                                ExportBuildWorldMojo.stringList(out, "additionalTestClasspath",
                                        RuntimePathResolver.testDependencies(project, resolver, repositorySession, extra), true);
                            TestProviderDependencies provider = TestProviderDependencies.resolve(plugin, project, resolver, repositorySession);
                            if (provider != null) {
                                ExportBuildWorldMojo.stringList(out, "providerRuntimeClasspath", new ArrayList<>(provider.extra), true);
                                if (provider.framework != null) ExportBuildWorldMojo.field(out, "providerFramework", provider.framework, true);
                            }
                        }
                    } catch (Exception error) {
                        // An unrelated execution's invalid runtime setup must not block other tests or launch.
                        ExportBuildWorldMojo.field(out, "configurationError", error.getClass().getSimpleName(), true);
                    }
                    out.append('}');
                }
            }
            out.append(']');
        } finally {
            session.setCurrentProject(previous);
        }
    }

    private static void testJvm(StringBuilder out, Xpp3Dom config, MavenSession session,
            ConfigurationSnapshot snapshot, MojoExecution execution) throws Exception {
        if (!value(config, "jvm", "").trim().isEmpty()) return;
        ToolchainManager manager = session.getContainer().lookup(ToolchainManager.class);
        Xpp3Dom requested = config.getChild("jdkToolchain");
        Toolchain jdk = requested == null ? manager.getToolchainFromBuildContext("jdk", session)
                : CompilerExecutions.requestedJdk(session, manager, requested,
                        new PluginParameterExpressionEvaluator(session, execution), snapshot);
        if (jdk != null || requested != null)
            ExportBuildWorldMojo.field(out, "testJavaExecutable", jdk == null ? null : jdk.findTool("java"), true);
    }

    private static Xpp3Dom append(StringBuilder out, MavenProject project, MavenSession session,
            Plugin plugin, String id, String goal, String kind, BuildPluginManager plugins,
            LifecycleExecutionPlanCalculator plans, boolean modular) throws Exception {
            Xpp3Dom raw = project.getGoalConfiguration(plugin.getGroupId(), plugin.getArtifactId(), id, goal);
            Xpp3Dom config = raw == null ? new Xpp3Dom("configuration") : new Xpp3Dom(raw);
            PluginParameterExpressionEvaluator evaluator = new PluginParameterExpressionEvaluator(session, new MojoExecution(plugin, goal, id));
            // Ordinary application startup does not need to resolve/download test plugins.
            MojoDescriptor descriptor = modular || !"runtime".equals(System.getProperty("jolink.probe.scope"))
                    ? descriptor(project, session, plugin, goal, kind, plugins, plans) : null;
            if (descriptor != null) bindProperties(config, descriptor, evaluator, project, session);
            resolve(config, evaluator);
            if (descriptor != null && !"runtime".equals(System.getProperty("jolink.probe.scope"))) {
                excludeTestDependencies(out, project, config, session, plugins, descriptor);
                projectPaths(config, project, evaluator);
                // Older providers promote user properties without exposing an opt-out.
                boolean canDisable = descriptor.getParameterMap().containsKey("promoteUserPropertiesToSystemProperties");
                testProperties(out, session.getUserProperties(), !canDisable ||
                        Boolean.parseBoolean(value(config, "promoteUserPropertiesToSystemProperties", "true").trim()));
            }
            TestRuntimeConfiguration result = new TestRuntimeConfiguration();
            Object directory = evaluator.evaluate(value(config, "workingDirectory", "${basedir}"));
            if (directory != null) {
                File file = directory instanceof File ? (File) directory : new File(String.valueOf(directory));
                result.workingDirectory = evaluator.alignToBaseDirectory(file).getCanonicalPath();
            }
            Object assertions = evaluator.evaluate(value(config, "enableAssertions", "${enableAssertions}"));
            result.enableAssertions = assertions == null || Boolean.parseBoolean(String.valueOf(assertions));
            Xpp3Dom excluded = child(config, "excludedEnvironmentVariables");
            if (excluded != null && excluded.getChildCount() > 0) {
                for (Xpp3Dom item : excluded.getChildren()) exclude(result, evaluator.evaluate(item.getValue()));
            } else {
                exclude(result, evaluator.evaluate(value(config, "excludedEnvironmentVariables", "${surefire.excludedEnvironmentVariables}")));
            }
            Xpp3Dom variables = child(config, "environmentVariables");
            if (variables != null) {
                for (Xpp3Dom item : variables.getChildren()) {
                    Object resolved = evaluator.evaluate(item.getValue());
                    // Surefire removes inherited names first, then applies explicit values.
                    result.environment.put(item.getName(), resolved == null ? "" : String.valueOf(resolved));
                }
            }
            List<String> files = new ArrayList<>();
            patterns(config, "includes", "include", "surefire".equals(kind)
                ? new String[] {"**/Test*.java", "**/*Test.java", "**/*Tests.java", "**/*TestCase.java"}
                : new String[] {"**/IT*.java", "**/*IT.java", "**/*ITCase.java"}, evaluator, files);
            patterns(config, "excludes", "exclude", new String[] {"**/*$*"}, evaluator, files);
            ExportBuildWorldMojo.field(out, "configurationPrivate", config.toString(), true);
            Object modulePath = evaluator.evaluate(value(config, "useModulePath", "${surefire.useModulePath}"));
            boolean useModulePath = modulePath == null || Boolean.parseBoolean(modulePath.toString().trim());
            if (modular) useModulePath = modulePathEnabled(descriptor, config, evaluator);
            ExportBuildWorldMojo.booleanField(out, "useModulePath", useModulePath, true);
            Map<String, String> properties = new LinkedHashMap<>();
            String propertyFile = value(config, "systemPropertiesFile", null);
            if (propertyFile != null) files.add(evaluator.alignToBaseDirectory(new File(propertyFile)).getCanonicalPath());
            ExportBuildWorldMojo.stringList(out, "configurationFiles", files, true);
            if (propertyFile != null) {
                File file = evaluator.alignToBaseDirectory(new File(propertyFile));
                Properties loaded = new Properties();
                try (InputStream input = Files.newInputStream(file.toPath())) { loaded.load(input); }
                for (String name : loaded.stringPropertyNames()) properties.put(name, loaded.getProperty(name));
            }
            ExportBuildWorldMojo.field(out, "workingDirectory", result.workingDirectory, true);
            ExportBuildWorldMojo.booleanField(out, "enableAssertions", result.enableAssertions, true);
            map(out, "environmentOverridesPrivate", result.environment);
            map(out, "fileSystemPropertiesPrivate", properties);
            ExportBuildWorldMojo.booleanField(out, "pluginDependencies", !plugin.getDependencies().isEmpty(), true);
            return config;
    }

    // An explicit reference to the Maven output has the same meaning as the
    // default. The Runner substitutes its private output, not stale target files.
    private static void projectPaths(Xpp3Dom config, MavenProject project,
            PluginParameterExpressionEvaluator evaluator) throws Exception {
        for (int i = config.getChildCount() - 1; i >= 0; i--) {
            Xpp3Dom item = config.getChild(i);
            String path;
            switch (item.getName()) {
                case "basedir": path = project.getBasedir().getPath(); break;
                case "classesDirectory": path = project.getBuild().getOutputDirectory(); break;
                case "testClassesDirectory": path = project.getBuild().getTestOutputDirectory(); break;
                case "testSourceDirectory": path = project.getBuild().getTestSourceDirectory(); break;
                default: continue;
            }
            if (path != null && item.getValue() != null &&
                    evaluator.alignToBaseDirectory(new File(item.getValue())).getCanonicalFile().equals(new File(path).getCanonicalFile()))
                config.removeChild(i);
        }
    }

    private static void testProperties(StringBuilder out, Properties user, boolean promote) {
        Map<String,String> values = new LinkedHashMap<>();
        if (promote) {
            for (String name : user.stringPropertyNames()) {
                // Probing adds private -D options for the build, not the test JVM.
                if (name.startsWith("jolink.probe.") || name.startsWith("maven.repo.local")
                        || name.equals("style.color") || name.equals("aether.offline.protocols")
                        || name.equals("maven.test.skip") || name.equals("skipTests")) continue;
                values.put(name, user.getProperty(name));
            }
        }
        map(out, "userPropertiesPrivate", values);
    }

    /** Use the selected Surefire/Failsafe plugin's matcher and Maven's resolved
     * scopes. Filter individual artifacts, never their entire dependency trees. */
    private static void excludeTestDependencies(StringBuilder out, MavenProject project, Xpp3Dom config,
            MavenSession session, BuildPluginManager plugins, MojoDescriptor descriptor) throws Exception {
        String scope = value(config, "classpathDependencyScopeExclude", "");
        Xpp3Dom excludes = child(config, "classpathDependencyExcludes");
        if (excludes == null && scope.isEmpty()) return;
        List<String> patterns = new ArrayList<>();
        if (excludes != null) {
            if (excludes.getChildCount() == 0) {
                for (String item : value(config, "classpathDependencyExcludes", "").split(","))
                    if (!item.trim().isEmpty()) patterns.add(item.trim());
            } else {
                for (Xpp3Dom item : excludes.getChildren())
                    if (item.getValue() != null) patterns.add(item.getValue().trim());
            }
        }
        ArtifactFilter byScope = scope.isEmpty() ? null : new ScopeArtifactFilter(scope);
        ArtifactFilter byPattern = null;
        // Exact group:artifact is already supported by Maven core. Do not
        // resolve the entire test-plugin realm on this common offline path.
        if (patterns.stream().allMatch(p -> p.matches("[^:*?]+:[^:*?]+"))) {
            byPattern = new IncludesArtifactFilter(patterns);
        } else {
            ClassLoader loader = plugins.getPluginRealm(session, descriptor.getPluginDescriptor());
            byPattern = (ArtifactFilter) loader.loadClass("org.apache.maven.shared.artifact.filter.PatternIncludesArtifactFilter")
                    .getConstructor(Collection.class).newInstance(patterns);
        }
        List<String> excluded = new ArrayList<>();
        for (Artifact artifact : project.getArtifacts()) {
            if (artifact.getFile() != null && ((byScope != null && byScope.include(artifact))
                    || (byPattern != null && byPattern.include(artifact)))) {
                excluded.add(artifact.getFile().getCanonicalPath());
            }
        }
        ExportBuildWorldMojo.stringList(out, "excludedTestClasspath", excluded, true);
    }

    private static void patterns(Xpp3Dom config, String name, String itemName, String[] defaults,
            PluginParameterExpressionEvaluator evaluator, List<String> files) throws Exception {
        Xpp3Dom patterns = child(config, name);
        if (patterns == null) { patterns = new Xpp3Dom(name); config.addChild(patterns); }
        if (patterns.getChildCount() == 0 && patterns.getValue() != null) {
            add(patterns, itemName, patterns.getValue());
            patterns.setValue(null);
        }
        String path = value(config, name + "File", null);
        if (path != null) {
            File file = evaluator.alignToBaseDirectory(new File(path));
            files.add(file.getCanonicalPath());
            for (String line : Files.readAllLines(file.toPath(), StandardCharsets.UTF_8)) {
                if (!line.trim().isEmpty() && !line.trim().startsWith("#")) add(patterns, itemName, line.trim());
            }
        }
        if (patterns.getChildCount() == 0) for (String pattern : defaults) add(patterns, itemName, pattern);
    }

    private static MojoDescriptor descriptor(MavenProject project, MavenSession session, Plugin plugin,
            String goal, String kind,
            BuildPluginManager plugins, LifecycleExecutionPlanCalculator plans) throws Exception {
        MojoDescriptor descriptor = null;
        if (plugin.getVersion() != null) {
            descriptor = plugins.getMojoDescriptor(plugin, goal, project.getRemotePluginRepositories(), session.getRepositorySession());
        } else {
            // An omitted Surefire version comes from Maven's lifecycle binding,
            // not an invented version or the latest plugin in a repository.
            List<Object> tasks = java.util.Collections.singletonList(new LifecycleTask(
                    "surefire".equals(kind) ? "test" : "integration-test"));
            for (MojoExecution execution : plans.calculateExecutionPlan(session, project, tasks, false).getMojoExecutions()) {
                if (plugin.getGroupId().equals(execution.getGroupId()) && plugin.getArtifactId().equals(execution.getArtifactId())
                        && goal.equals(execution.getGoal())) { descriptor = execution.getMojoDescriptor(); break; }
            }
        }
        if (descriptor == null) throw new MojoExecutionException("Maven did not resolve the selected test plugin");
        return descriptor;
    }

    /** Bind explicitly supplied properties through this plugin version's own expressions.
     * Do not export every Mojo default/context field as caller configuration. */
    private static void bindProperties(Xpp3Dom config, MojoDescriptor descriptor,
            PluginParameterExpressionEvaluator evaluator, MavenProject project, MavenSession session) throws Exception {
        for (org.codehaus.plexus.configuration.PlexusConfiguration parameter : descriptor.getMojoConfiguration().getChildren()) {
            if (config.getChild(parameter.getName()) != null || parameter.getValue() == null) continue;
            Matcher names = Pattern.compile("\\$\\{([^}]+)\\}").matcher(parameter.getValue());
            boolean configured = false;
            while (names.find()) {
                String name = names.group(1);
                configured |= project.getProperties().containsKey(name)
                        || session.getUserProperties().containsKey(name)
                        || session.getSystemProperties().containsKey(name);
            }
            if (!configured) continue;
            Object resolved = evaluator.evaluate(parameter.getValue());
            if (resolved instanceof String || resolved instanceof Number || resolved instanceof Boolean || resolved instanceof File)
                add(config, parameter.getName(), resolved.toString());
        }
    }

    private static boolean modulePathEnabled(MojoDescriptor descriptor, Xpp3Dom config,
            PluginParameterExpressionEvaluator evaluator) throws Exception {
        if (!descriptor.getParameterMap().containsKey("useModulePath")) return false;
        org.codehaus.plexus.configuration.PlexusConfiguration parameter = descriptor.getMojoConfiguration().getChild("useModulePath", false);
        Xpp3Dom explicit = config.getChild("useModulePath");
        Object resolved = explicit == null ? null : evaluator.evaluate(explicit.getValue());
        if (resolved == null) resolved = MojoParameters.value(parameter, evaluator);
        return resolved != null && Boolean.parseBoolean(resolved.toString().trim());
    }

    private static void add(Xpp3Dom node, String name, String value) {
        Xpp3Dom child = new Xpp3Dom(name); child.setValue(value); node.addChild(child);
    }

    private static void resolve(Xpp3Dom config, PluginParameterExpressionEvaluator evaluator) throws Exception {
        for (Xpp3Dom node : config.getChildren()) {
            if ("workingDirectory".equals(node.getName())) continue;
            if (node.getChildCount() > 0) { resolve(node, evaluator); continue; }
            if (node.getValue() == null) continue;
            Object resolved = evaluator.evaluate(node.getValue());
            String text = resolved == null ? "" : resolved.toString();
            if ("argLine".equals(node.getName())) {
                Matcher late = Pattern.compile("@\\{([^}]+)\\}").matcher(text);
                StringBuffer output = new StringBuffer();
                while (late.find()) {
                    Object property = evaluator.evaluate("${" + late.group(1) + "}");
                    late.appendReplacement(output, Matcher.quoteReplacement(property == null ? "" : property.toString()));
                }
                late.appendTail(output);
                text = output.toString().replace("${argLine}", "").replace("${surefire.forkNumber}", "1");
            }
            node.setValue(text);
        }
    }

    private static void map(StringBuilder out, String name, Map<String, String> values) {
        out.append(',').append('"').append(name).append("\":{");
        boolean comma = false;
        for (Map.Entry<String, String> entry : values.entrySet()) {
            ExportBuildWorldMojo.field(out, entry.getKey(), entry.getValue(), comma);
            comma = true;
        }
        out.append('}');
    }

    private static void exclude(TestRuntimeConfiguration target, Object resolved) {
        if (resolved == null) return;
        for (String name : String.valueOf(resolved).split(",")) {
            if (!name.trim().isEmpty()) target.environment.put(name.trim(), null);
        }
    }

    private static Xpp3Dom child(Xpp3Dom config, String name) {
        return config == null ? null : config.getChild(name);
    }

    private static String value(Xpp3Dom config, String name, String fallback) {
        Xpp3Dom item = child(config, name);
        return item == null || item.getValue() == null || item.getValue().trim().isEmpty() ? fallback : item.getValue();
    }
}
