package io.jolink.gradle;

import java.io.File;
import java.io.IOException;
import java.util.*;
import org.gradle.api.*;
import org.gradle.api.file.ConfigurableFileCollection;
import org.gradle.api.invocation.Gradle;
import org.gradle.api.tasks.SourceSet;
import org.gradle.api.tasks.SourceSetContainer;
import org.gradle.api.tasks.compile.JavaCompile;

/** Split a declared source producer at the JavaCompile tasks whose outputs it consumes. */
final class CompilationStages {
    private final Map<JavaCompile, Map<String, Object>> plans = new HashMap<>();
    final Map<JavaCompile, Set<Task>> early = new HashMap<>();
    final Map<JavaCompile, Set<Task>> compilerInputs = new HashMap<>();
    final Map<JavaCompile, DeclaredOutputs.Inputs> argumentInputs = new HashMap<>();
    final Set<String> producers = new HashSet<>();
    final Set<String> classDirectories = new HashSet<>();

    Map<String, Object> plan(JavaCompile task) { return plans.get(task); }

    void discover(JavaCompile consumer, SourceSet source, java.util.function.Consumer<JavaCompile> upstream) throws Exception {
        DeclaredOutputs.Inputs arguments = ArgumentProviderInputs.collect(
                consumer, consumer.getOptions().getCompilerArgumentProviders());
        argumentInputs.put(consumer, arguments);
        Set<Task> inputs = compilerInputProducers(consumer, arguments);
        compilerInputs.put(consumer, inputs);
        for (Task task : inputs) producers.add(task.getPath());
        Set<Task> tasks = JavaCompileActions.sourceProducers(consumer);
        early.put(consumer, tasks);
        for (Task task : tasks) producers.add(task.getPath());
        if (defer(consumer, source, consumer.getProject().getTasks().getByName(source.getProcessResourcesTaskName()),
                tasks, upstream)) early.remove(consumer);
    }

    // Compiler paths are read while exporting the model, even for a source set
    // whose Java generator runs later. Follow declared outputs, not task names.
    private Set<Task> compilerInputProducers(JavaCompile compiler, DeclaredOutputs.Inputs arguments) throws IOException {
        DeclaredOutputs.Inputs paths = new DeclaredOutputs.Inputs();
        paths.read(compiler.getClasspath());
        // A sibling language compiler can read Java sources too. Its classes
        // are owned by the SourceSet, not a separate pre-compile generator.
        paths.files.removeAll(classDirectories);
        paths.trees.removeIf(tree -> classDirectories.contains(tree.get("directory")));
        paths.add(arguments);
        if (compiler.getOptions().getAnnotationProcessorPath() != null)
            paths.read(compiler.getOptions().getAnnotationProcessorPath());
        if (compiler.getOptions().getSourcepath() != null)
            paths.read(compiler.getOptions().getSourcepath());
        Set<Task> inputs = new LinkedHashSet<>();
        for (Task producer : paths.producers(compiler, task -> task instanceof JavaCompile)) {
            // Normal project outputs and post-compile generators belong to the
            // compilation graph; never pull JavaCompile into Probe preparation.
            Set<Task> steps = new LinkedHashSet<>();
            Set<JavaCompile> compilers = new LinkedHashSet<>();
            dependencies(producer, steps, compilers);
            if (compilers.isEmpty()) inputs.addAll(steps);
        }
        return inputs;
    }

    private boolean defer(JavaCompile consumer, SourceSet source, Task resources, Set<Task> producers,
            java.util.function.Consumer<JavaCompile> upstream) throws IOException {
        if (producers.isEmpty() || !JavaTaskCompatibility.since("6.1")) return false;
        // A task generating sources for a different Java compilation may itself
        // need compiled code. Stop at that boundary, not at its transitive inputs.
        Set<File> javaRoots = source.getJava().getSrcDirs();
        Set<Task> direct = new LinkedHashSet<>();
        for (Task task : producers) {
            if (task == consumer) continue;
            for (File output : CompositeProjects.taskOutputs(task))
                if (javaRoots.stream().anyMatch(root -> root.toPath().startsWith(output.toPath())))
                    direct.add(task);
        }
        if (direct.isEmpty() || direct.stream().anyMatch(t -> t instanceof JavaCompile)) return false;
        Set<Task> steps = new LinkedHashSet<>();
        Map<String, String> compilers = new TreeMap<>();
        Set<JavaCompile> inputsFrom = new LinkedHashSet<>();
        for (Task task : direct) dependencies(task, steps, inputsFrom);
        for (JavaCompile compiler : inputsFrom) {
            if (!compiler.getProject().getRootDir().equals(consumer.getProject().getRootDir())) return false;
            compilers.put(compiler.getPath(), JavaTaskCompatibility.destination(compiler).getCanonicalPath());
        }
        if (compilers.isEmpty() || compilers.containsKey(consumer.getPath())) return false;
        if (steps.stream().anyMatch(t -> !t.getProject().getRootDir().equals(consumer.getProject().getRootDir())))
            return false;

        Map<String, Object> plan = new LinkedHashMap<>();
        Set<String> tasks = new TreeSet<>(), outputs = new TreeSet<>(), roots = new TreeSet<>();
        for (Task task : direct) {
            tasks.add(task.getPath());
            for (File file : CompositeProjects.taskOutputs(task)) {
                outputs.add(file.getCanonicalPath());
                for (File root : javaRoots) if (root.toPath().startsWith(file.toPath())) roots.add(root.getCanonicalPath());
            }
        }
        // Preserve Gradle's resource filtering and renaming after generation.
        tasks.add(resources.getPath());
        for (File file : CompositeProjects.taskOutputs(resources)) outputs.add(file.getCanonicalPath());
        DeclaredOutputs.Inputs inputs = new DeclaredOutputs.Inputs();
        for (Task task : steps) inputs.add(CompositeProjects.taskInputs(task));
        inputs.add(CompositeProjects.taskInputs(resources));
        inputs.exportTo(plan);
        plan.put("tasks", tasks);
        plan.put("compilers", compilers);
        plan.put("outputs", outputs);
        plan.put("sources", roots);
        plans.put(consumer, plan);
        inputsFrom.forEach(upstream);
        return true;
    }

    private static void dependencies(Task task, Set<Task> steps, Set<JavaCompile> compilers) {
        if (task instanceof JavaCompile) {
            compilers.add((JavaCompile)task);
            return;
        }
        if (steps.add(task))
            for (Task dependency : CompositeProjects.taskDependencies(task))
                dependencies(dependency, steps, compilers);
    }

    // Gradle runs the original generator and its prerequisites, but the
    // selected compilers have already run in the private JDT workspace.
    static void bind(Gradle gradle, Map<String, String> arguments) {
        if (!arguments.containsKey("jolink.gradle.stage.0")) return;
        for (int i = 0; ; i++) {
            String mapping = arguments.get("jolink.gradle.stage." + i);
            if (mapping == null) return;
            String[] parts = mapping.split("=", 2);
            JavaCompile task = (JavaCompile) gradle.getRootProject().getTasks().getByPath(parts[0]);
            File bin = new File(parts[1]);
            task.setEnabled(false);
            task.getDestinationDirectory().set(bin);
            SourceSetContainer sets = task.getProject().getExtensions().getByType(SourceSetContainer.class);
            for (SourceSet set : sets) {
                if (task.getName().equals(set.getCompileJavaTaskName()))
                    ((ConfigurableFileCollection) set.getOutput().getClassesDirs()).setFrom(bin);
            }
        }
    }
}
