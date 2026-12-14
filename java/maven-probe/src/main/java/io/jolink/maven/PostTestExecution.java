package io.jolink.maven;

import java.io.File;
import java.nio.file.Path;
import java.util.*;
import org.apache.maven.plugin.MojoExecution;
import org.apache.maven.plugin.PluginParameterExpressionEvaluator;
import org.apache.maven.project.MavenProject;
import org.codehaus.plexus.util.xml.Xpp3Dom;

/** Classify by what a goal reads, not merely the phase to which it is bound. */
final class PostTestExecution {
    // Maven interpolates POM paths (including nested Ant attributes) before
    // the Mojo runs. Redirect those too, not just the MavenProject defaults.
    static void redirect(Xpp3Dom config, String original, String staged) {
        if (config == null) return;
        if (config.getValue() != null) config.setValue(redirect(config.getValue(), original, staged));
        for (String key : config.getAttributeNames())
            config.setAttribute(key, redirect(config.getAttribute(key), original, staged));
        for (Xpp3Dom child : config.getChildren()) redirect(child, original, staged);
    }

    private static String redirect(String value, String original, String staged) {
        String path = value.replace(File.separatorChar, '/');
        String prefix = original.replace(File.separatorChar, '/');
        return path.equals(prefix) || path.startsWith(prefix + "/") ? staged + path.substring(prefix.length()) : value;
    }

    static String kind(MojoExecution execution, PluginParameterExpressionEvaluator evaluator,
            MavenProject project, Set<String> outputs) throws Exception {
        String goal = execution.getGroupId() + ":" + execution.getArtifactId() + ":" + execution.getGoal();
        Xpp3Dom config = execution.getConfiguration();
        Path build = new File(project.getBuild().getDirectory()).getCanonicalFile().toPath();
        Path tests = new File(project.getBuild().getTestOutputDirectory()).getCanonicalFile().toPath();
        if (!tests.startsWith(build) || tests.equals(build)) return "native";
        Path main = new File(project.getBuild().getOutputDirectory()).getCanonicalFile().toPath();
        boolean isolated = main.startsWith(build) && !main.startsWith(tests) && !tests.startsWith(main);
        // Additional language compilers can run after javac in test-compile.
        // Only stage those that explicitly consume test sources and write to
        // this project's test output, not arbitrary plugin working directories.
        Xpp3Dom testOutput = config.getChild("testOutputDirectory");
        if (isolated && "test-compile".equals(execution.getLifecyclePhase()) && testOutput != null
                && execution.getMojoDescriptor().getParameterMap().containsKey("testSources")
                && tests.toString().equals(String.valueOf(MojoParameters.value(testOutput, evaluator))))
            return "test-compiler";
        // Ordered bytecode pipelines often copy from test-classes to a private
        // intermediate directory, transform it, then copy back. Only detach
        // such a chain if its final output is the test tree we can publish.
        Xpp3Dom outputDirectory = config.getChild("outputDirectory");
        if (isolated && outputDirectory != null) {
            Object value = MojoParameters.value(outputDirectory, evaluator);
            if (inBuild(value, build)) {
                Path dir = new File(value.toString()).getCanonicalFile().toPath();
                if ("org.apache.maven.plugins:maven-resources-plugin:copy-resources".equals(goal)) {
                    if (dir.startsWith(tests)) return "test-tree";
                    if (!dir.equals(build)) return "intermediate";
                }
                if (config.getChild("injar") != null && config.getChild("outjar") != null
                        && inDirectory(config.getChild("injar"), evaluator, dir)
                        && inDirectory(config.getChild("outjar"), evaluator, dir))
                    return dir.startsWith(tests) ? "test-tree" : "intermediate";
            }
        }
        if ("org.eclipse.sisu:sisu-maven-plugin:test-index".equals(goal)) {
            outputs.add(tests.resolve("META-INF/sisu/javax.inject.Named").toString());
            return "types";
        }
        if ("org.codehaus.plexus:plexus-component-metadata:generate-test-metadata".equals(goal)) {
            for (String name : Arrays.asList("testGeneratedMetadata", "testIntermediaryMetadata")) {
                Xpp3Dom node = config.getChild(name);
                Path root = "testGeneratedMetadata".equals(name) ? tests : build;
                if (node == null || !output(MojoParameters.value(node, evaluator), evaluator, root, outputs)) return "native";
            }
            return "descriptors";
        }
        if ("org.apache.maven.plugins:maven-antrun-plugin:run".equals(goal)) {
            Xpp3Dom target = config.getChild("target");
            if (target == null || target.getAttribute("if") != null || target.getAttribute("unless") != null)
                return "native";
            boolean archive = false;
            Set<Path> copied = new HashSet<>();
            for (Xpp3Dom task : target.getChildren()) {
                String name = task.getName();
                if (Arrays.asList("zip", "war", "jar").contains(name)) {
                    String file = task.getAttribute("destfile");
                    if (file == null || task.getAttribute("basedir") != null || task.getChildCount() == 0
                            || !output(evaluator.evaluate(file), evaluator, build, outputs)) return "native";
                    archive = true;
                } else if (Arrays.asList("copy", "mkdir", "delete").contains(name)) {
                    String destination = task.getAttribute("copy".equals(name) ? "todir"
                            : "mkdir".equals(name) ? "dir" : "file");
                    if (destination == null || ("copy".equals(name) && task.getAttribute("file") != null)) return "native";
                    Object path = evaluator.evaluate(destination);
                    if (!inBuild(path, build)) return "native";
                    if ("copy".equals(name)) copied.add(new File(path.toString()).getCanonicalFile().toPath());
                } else return "native";
                // Only package files from the selected test output or external
                // resources. Unknown build-directory inputs still need Maven.
                for (Xpp3Dom files : task.getChildren()) {
                    if (!"fileset".equals(files.getName()) || files.getAttribute("dir") == null) return "native";
                    Object dir = evaluator.evaluate(files.getAttribute("dir"));
                    if (inBuild(dir, build)) {
                        Path input = new File(dir.toString()).getCanonicalFile().toPath();
                        if (!input.startsWith(tests) && copied.stream().noneMatch(input::startsWith)) return "native";
                    }
                }
            }
            if (archive) return "archive";
        }
        return "native";
    }

    private static boolean inDirectory(Xpp3Dom parameter, PluginParameterExpressionEvaluator evaluator, Path dir)
            throws Exception {
        Object path = MojoParameters.value(parameter, evaluator);
        return path != null && dir.resolve(path.toString()).normalize().startsWith(dir);
    }

    private static boolean inBuild(Object value, Path build) throws Exception {
        return value != null && new File(value.toString()).isAbsolute()
                && new File(value.toString()).getCanonicalFile().toPath().startsWith(build);
    }

    private static boolean output(Object value, PluginParameterExpressionEvaluator evaluator,
            Path build, Set<String> outputs) throws Exception {
        if (value == null || !new File(value.toString()).isAbsolute()) return false;
        Path path = evaluator.alignToBaseDirectory(new File(value.toString())).getCanonicalFile().toPath();
        if (!path.startsWith(build) || path.equals(build)) return false;
        outputs.add(path.toString());
        return true;
    }
}
