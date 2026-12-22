package io.jolink.maven;

import java.io.File;
import java.util.*;
import io.jolink.compiler.ErrorPronePatching;
import javax.tools.JavaCompiler;
import javax.tools.ToolProvider;
import org.apache.maven.execution.MavenSession;
import org.apache.maven.lifecycle.internal.LifecycleExecutionPlanCalculator;
import org.apache.maven.lifecycle.internal.LifecycleTask;
import org.apache.maven.plugin.BuildPluginManager;
import org.apache.maven.plugin.MojoExecution;
import org.apache.maven.plugin.MojoExecutionException;
import org.apache.maven.plugin.PluginParameterExpressionEvaluator;
import org.apache.maven.project.MavenProject;
import org.apache.maven.toolchain.Toolchain;
import org.apache.maven.toolchain.ToolchainManager;
import org.codehaus.plexus.util.xml.Xpp3Dom;

/** Select compiler inputs from Maven's lifecycle plan without running a compiler. */
final class CompilerExecutions {
    static final class Scope {
        final List<String> ids = new ArrayList<>();
        final List<Xpp3Dom> configurations = new ArrayList<>();
        Xpp3Dom configuration = new Xpp3Dom("configuration");
        boolean ambiguous;
        File generatedSourceDirectory;
        String executable;
        String jdkSource;
        MojoExecution execution;
        String moduleName;
        boolean strictComparison;
        final Set<String> warningPolicies = new LinkedHashSet<>();
        private final Set<Set<String>> selections = new HashSet<>();
        boolean standardOutputs = true;
        int highestTarget;

        boolean nativeSourcePasses() {
            return ambiguous && standardOutputs && selections.size() == ids.size();
        }

        boolean patchesSources(boolean tests) {
            for (Xpp3Dom config : configurations) {
                if (ErrorPronePatching.inPlace(ExportBuildWorldMojo.compilerArguments(config))) return true;
                Xpp3Dom extra = tests ? config.getChild("testCompilerArgument") : null;
                if (extra != null && extra.getValue() != null
                        && ErrorPronePatching.inPlace(Arrays.asList(MavenPlexus.split(extra.getValue())))) return true;
            }
            return false;
        }

        void add(String id, Xpp3Dom selected, File generatedDirectory, boolean strict) {
            if (ids.isEmpty()) {
                configuration = selected;
                generatedSourceDirectory = generatedDirectory;
                strictComparison = strict;
            } else if (!Objects.equals(generatedSourceDirectory, generatedDirectory)
                    || !equivalent(configuration, selected, strictComparison || strict, warningPolicies)) ambiguous = true;
            ids.add(id);
            configurations.add(selected);
        }
    }

    final Scope main = new Scope();
    final Scope test = new Scope();

    static CompilerExecutions resolve(MavenSession session, MavenProject project,
            LifecycleExecutionPlanCalculator plans, BuildPluginManager plugins,
            ConfigurationSnapshot snapshot) throws MojoExecutionException {
        CompilerExecutions result = new CompilerExecutions();
        MavenProject previous = session.getCurrentProject();
        try {
            session.setCurrentProject(project);
            List<Object> tasks = Collections.singletonList(new LifecycleTask("test-compile"));
            ToolchainManager toolchains = session.getContainer().lookup(ToolchainManager.class);
            for (MojoExecution execution : plans.calculateExecutionPlan(session, project, tasks, false).getMojoExecutions()) {
                if ("org.apache.maven.plugins".equals(execution.getGroupId())
                        && "maven-toolchains-plugin".equals(execution.getArtifactId())
                        && ("toolchain".equals(execution.getGoal()) || "select-jdk-toolchain".equals(execution.getGoal()))) {
                    // The Probe calls a goal directly, so validate hasn't run. Let Maven
                    // select (including discovery), once across preflight and export.
                    snapshot.observeToolchains(session);
                    String key = "jolink.toolchain." + execution.getGoal() + ":" + execution.getExecutionId();
                    if (project.getContextValue(key) == null) {
                        plans.setupMojoExecution(session, project, execution);
                        plugins.executeMojo(session, execution);
                        project.setContextValue(key, true);
                    }
                }
                if (!"org.apache.maven.plugins".equals(execution.getGroupId())
                        || !"maven-compiler-plugin".equals(execution.getArtifactId())) continue;
                String goal = execution.getGoal();
                if (!"compile".equals(goal) && !"testCompile".equals(goal)) continue;
                // The native plan excludes phase=none and inactive executions.
                // Maven also owns plugin/execution configuration inheritance.
                Xpp3Dom selected = project.getGoalConfiguration(execution.getGroupId(),
                        execution.getArtifactId(), execution.getExecutionId(), goal);
                selected = selected == null ? new Xpp3Dom("configuration") : new Xpp3Dom(selected);
                evaluate(selected, new PluginParameterExpressionEvaluator(session, execution));
                // Obtain the plugin's actual parameter defaults as well as user
                // overrides, without executing its compiler goal.
                plans.setupMojoExecution(session, project, execution);
                RequestedTests.configure(project, execution, selected);
                PluginParameterExpressionEvaluator evaluator = new PluginParameterExpressionEvaluator(session, execution);
                // A property alone need not appear in the effective POM's plugin XML.
                // Use the installed Mojo's binding, not a guessed property-name map:
                // old compiler versions do not bind every modern maven.compiler.* option.
                for (Xpp3Dom bound : execution.getConfiguration().getChildren()) {
                    if (selected.getChild(bound.getName()) != null || bound.getValue() == null
                            || !bound.getValue().startsWith("${maven.compiler.")) continue;
                    Object value = evaluator.evaluate(bound.getValue());
                    if (value instanceof String || value instanceof Number || value instanceof Boolean || value instanceof File) {
                        Xpp3Dom resolved = new Xpp3Dom(bound.getName());
                        resolved.setValue(value.toString());
                        selected.addChild(resolved);
                    }
                }
                String parameter = "compile".equals(goal) ? "generatedSourcesDirectory" : "generatedTestSourcesDirectory";
                Xpp3Dom node = execution.getConfiguration().getChild(parameter);
                File generated = null;
                if (node != null) {
                    Object value = MojoParameters.value(node, evaluator);
                    if (value != null) generated = evaluator.alignToBaseDirectory(
                        value instanceof File ? (File) value : new File(value.toString())).getCanonicalFile();
                }
                Scope scope = "compile".equals(goal) ? result.main : result.test;
                String expected = "compile".equals(goal) ? project.getBuild().getOutputDirectory() : project.getBuild().getTestOutputDirectory();
                String actual = setting(execution, evaluator, "outputDirectory", "");
                scope.standardOutputs &= !actual.isEmpty() && new File(expected).getCanonicalFile()
                        .equals(evaluator.alignToBaseDirectory(new File(actual)).getCanonicalFile());
                String target = setting(execution, evaluator, "target", "");
                if (scope == result.test) target = setting(execution, evaluator, "testTarget", target);
                target = setting(execution, evaluator, "release", target);
                if (scope == result.test) target = setting(execution, evaluator, "testRelease", target);
                try {
                    scope.highestTarget = Math.max(scope.highestTarget,
                        Integer.parseInt(target.startsWith("1.") ? target.substring(2) : target));
                } catch (NumberFormatException unknownPlatform) {
                    scope.standardOutputs = false; // Don't guess the runtime required by a merged output.
                }
                Set<String> selection = new HashSet<>();
                String[] filters = scope == result.main ? new String[]{"includes", "excludes"} : new String[]{"testIncludes", "testExcludes"};
                for (String filter : filters) {
                    Xpp3Dom patterns = selected.getChild(filter);
                    if (patterns != null) for (Xpp3Dom pattern : patterns.getChildren())
                        selection.add(filter + ":" + pattern.getValue());
                }
                scope.selections.add(selection);
                String explicit = setting(execution, evaluator, "executable", "").trim();
                String fork = setting(execution, evaluator, "fork", "false");
                String executable = explicit.isEmpty()
                        ? toolchainCompiler(session, toolchains, execution, evaluator, snapshot)
                        : Boolean.parseBoolean(fork) ? explicit : null;
                if (scope.ids.isEmpty()) {
                    scope.executable = executable;
                    scope.jdkSource = executable != null && explicit.isEmpty() ? "maven_toolchain"
                            : Boolean.parseBoolean(fork) ? "maven_fork" : "build_jdk";
                } else if (!Objects.equals(scope.executable, executable)) scope.ambiguous = true;
                // Option arity/validity below comes from the Maven JVM's javac.
                // A fork/toolchain can use a different JDK (even with compilerId=javac).
                scope.add(execution.getExecutionId(), selected, generated,
                        executable != null
                        || !"false".equalsIgnoreCase(fork)
                        || !"javac".equals(setting(execution, evaluator, "compilerId", "javac")));
                if (scope.execution == null) scope.execution = execution;
            }
            return result;
        } catch (Exception error) {
            throw new MojoExecutionException("Unable to resolve active Maven compiler executions", error);
        } finally {
            session.setCurrentProject(previous);
        }
    }

    // Same precedence as AbstractCompilerMojo: an explicit executable suppresses
    // toolchains, but is launched only in forked mode. A toolchain enables fork.
    private static String toolchainCompiler(MavenSession session, ToolchainManager manager,
            MojoExecution execution, PluginParameterExpressionEvaluator evaluator,
            ConfigurationSnapshot snapshot) throws Exception {
        Xpp3Dom config = execution.getConfiguration().getChild("jdkToolchain");
        Toolchain selected = config == null ? null : requestedJdk(session, manager, config, evaluator, snapshot);
        if (selected == null) selected = manager.getToolchainFromBuildContext("jdk", session);
        return selected == null ? null : selected.findTool("javac");
    }

    // Both plugins use Maven's requirements map. Unlike javac, a test execution
    // with an explicit, unmatched toolchain must not silently use another JVM.
    static Toolchain requestedJdk(MavenSession session, ToolchainManager manager, Xpp3Dom config,
            PluginParameterExpressionEvaluator evaluator, ConfigurationSnapshot snapshot) throws Exception {
        snapshot.observeToolchains(session);
        Map<String,String> requirements = new LinkedHashMap<>();
        for (Xpp3Dom child : config.getChildren())
            requirements.put(child.getName(), Objects.toString(MojoParameters.value(child, evaluator), ""));
        List<Toolchain> matches = manager.getToolchains(session, "jdk", requirements);
        return matches.isEmpty() ? null : matches.get(0);
    }

    private static void evaluate(Xpp3Dom configuration, PluginParameterExpressionEvaluator evaluator)
            throws org.codehaus.plexus.component.configurator.expression.ExpressionEvaluationException {
        if (configuration.getValue() != null) {
            Object value = evaluator.evaluate(configuration.getValue());
            if (value instanceof String || value instanceof Number || value instanceof Boolean || value instanceof File)
                configuration.setValue(value.toString());
        }
        for (Xpp3Dom child : configuration.getChildren()) evaluate(child, evaluator);
    }

    private static String setting(MojoExecution execution, PluginParameterExpressionEvaluator evaluator,
                                  String name, String fallback) throws Exception {
        Xpp3Dom node = execution.getConfiguration().getChild(name);
        if (node == null) return fallback;
        Object value = MojoParameters.value(node, evaluator);
        return value == null ? fallback : value.toString();
    }

    /** Compare only; keep the original effective configuration for compilation and later validation. */
    private static boolean equivalent(Xpp3Dom left, Xpp3Dom right, boolean strict, Set<String> policies) {
        if (canonical(left).toString().equals(canonical(right).toString())) return true;
        if (strict) return false;
        JavaCompiler javac = ToolProvider.getSystemJavaCompiler();
        if (javac == null) return false;
        String first = optionalWarningKey(left, javac, policies);
        return first != null && first.equals(optionalWarningKey(right, javac, policies));
    }

    private static String optionalWarningKey(Xpp3Dom source, JavaCompiler javac, Set<String> policies) {
        // Do not guess how a free-form string, old argument map or argfile was tokenized.
        for (String key : Arrays.asList("compilerArgument", "compilerArguments", "testCompilerArgument",
                                       "testCompilerArguments", "testCompilerArgs"))
            if (source.getChild(key) != null) return null;
        Xpp3Dom copy = new Xpp3Dom(source);
        for (int i = copy.getChildCount() - 1; i >= 0; i--) {
            Xpp3Dom field = copy.getChild(i);
            if ("compilerArgs".equals(field.getName())) {
                if (field.getAttributeNames().length != 0 || field.getValue() != null) return null;
                for (Xpp3Dom arg : field.getChildren())
                    if (arg.getValue() != null && arg.getValue().startsWith("@")) return null;
                for (int j = 0; j < field.getChildCount();) {
                    Xpp3Dom arg = field.getChild(j);
                    String v = arg.getValue();
                    if (v == null || arg.getChildCount() != 0 || arg.getAttributeNames().length != 0
                            || (!"arg".equals(arg.getName()) && !"compilerArg".equals(arg.getName()))
                            || v.startsWith("-Xplugin:")) return null;
                    int operands = javac.isSupportedOption(v);
                    if (operands < 0 || j + operands >= field.getChildCount()) return null;
                    if (operands == 0 && ("-nowarn".equals(v) || "-deprecation".equals(v)
                            || "-Xlint".equals(v) || v.startsWith("-Xlint:") || "-Werror".equals(v))) {
                        if ("-Werror".equals(v)) policies.add(v);
                        field.removeChild(j);
                    } else j += 1 + operands; // An operand that looks like a warning option is still an operand.
                }
                if (field.getChildCount() == 0 && field.getValue() == null) copy.removeChild(i);
            } else if (("showWarnings".equals(field.getName()) || "showDeprecation".equals(field.getName())
                    || "failOnWarning".equals(field.getName()))
                    && field.getAttributeNames().length == 0 && field.getChildCount() == 0 && ("true".equalsIgnoreCase(field.getValue())
                    || "false".equalsIgnoreCase(field.getValue()))) {
                if ("failOnWarning".equals(field.getName()) && Boolean.parseBoolean(field.getValue()))
                    policies.add(field.getName());
                copy.removeChild(i);
            }
        }
        return canonical(copy).toString();
    }

    private static Xpp3Dom canonical(Xpp3Dom source) {
        Xpp3Dom result = new Xpp3Dom(source.getName());
        result.setValue(source.getValue());
        String[] attributes = source.getAttributeNames();
        Arrays.sort(attributes);
        for (String attribute : attributes) result.setAttribute(attribute, source.getAttribute(attribute));
        Xpp3Dom[] children = source.getChildren();
        // Order among equal-name entries (compiler args, processor paths) is
        // meaningful; ordering distinct scalar field names is not.
        if (!"compilerArgs".equals(source.getName()))
            Arrays.sort(children, Comparator.comparing(Xpp3Dom::getName));
        for (Xpp3Dom child : children) result.addChild(canonical(child));
        return result;
    }
}
