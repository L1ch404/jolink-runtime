package io.jolink.gradle;

import java.io.File;
import java.io.IOException;
import java.nio.file.Path;
import java.util.*;
import org.gradle.api.file.FileCollection;
import org.gradle.api.InvalidUserCodeException;
import org.gradle.api.Project;
import org.gradle.api.Task;
import org.gradle.api.tasks.SourceSet;
import org.gradle.api.tasks.bundling.Jar;
import org.gradle.api.tasks.util.PatternSet;

/** Facts for directories registered via SourceSet.output.dir, not arbitrary task actions. */
final class DeclaredOutputs {
    static void describeArchive(Jar jar, Map<String, Object> model) throws IOException {
        if (jar == null) return;
        model.put("archive", JavaTaskCompatibility.archive(jar).getCanonicalPath());
        model.put("archiveTask", jar.getPath());
        Inputs inputs = new Inputs();
        inputs.read(jar.getInputs().getFiles());
        // A standard SourceSet JAR can use the same exploded classes/resources
        // mapping as a normal project dependency. Keep custom packaging native.
        if (plainArchive(jar, model, inputs)) {
            model.put("plainArchive", true);
            if (jar.getManifest().getAttributes().containsKey("Automatic-Module-Name"))
                model.put("automaticModule", true);
        }
        Map<String, Object> facts = new LinkedHashMap<>();
        inputs.exportTo(facts);
        facts.put("extraGeneratedPaths", Collections.singletonList(jar.getTemporaryDir().getCanonicalPath()));
        model.put("archiveInputs", facts);
    }

    private static boolean plainArchive(Jar jar, Map<String, Object> model, Inputs inputs) throws IOException {
        if (jar.getActions().size() != 1 || jar.getRootSpec().hasCustomActions()
                || !jar.getManifest().getSections().isEmpty()
                || !Arrays.asList("Manifest-Version", "Automatic-Module-Name", "Implementation-Title",
                        "Implementation-Version").containsAll(jar.getManifest().getAttributes().keySet())
                || !jar.getIncludes().isEmpty() || !jar.getExcludes().isEmpty()) return false;
        Set<Object> expected = new HashSet<>((Collection<?>) model.get("classesDirectories"));
        if (model.get("resourcesDirectory") != null) expected.add(model.get("resourcesDirectory"));
        Set<Object> roots = new HashSet<>(inputs.files);
        for (Map<String, Object> tree : inputs.trees) {
            if (!((Collection<?>)tree.get("includes")).isEmpty() || !((Collection<?>)tree.get("excludes")).isEmpty())
                return false;
            roots.add(tree.get("directory"));
        }
        roots.remove(new File(jar.getTemporaryDir(), "MANIFEST.MF").getCanonicalPath());
        return expected.equals(roots);
    }

    static void describe(Project project, SourceSet source, Map<String, Object> model) throws IOException {
        Set<File> dirs = source.getOutput().getDirs().getFiles();
        if (dirs.isEmpty()) return;
        Set<String> extra = paths(dirs);
        Task classes = project.getTasks().getByName(source.getClassesTaskName());
        Set<? extends Task> builtBy = source.getOutput().getDirs().getBuildDependencies().getDependencies(null);
        Set<Task> standard = new HashSet<>();
        Set<String> classDirs = paths(source.getOutput().getClassesDirs().getFiles());
        // Older Gradle also includes unrelated lifecycle dependencies here.
        // Only cut off producers which really own a standard classes output.
        for (Task task : source.getOutput().getClassesDirs().getBuildDependencies().getDependencies(null)) {
            if (!Collections.disjoint(paths(CompositeProjects.taskOutputs(task)), classDirs))
                standard.add(task);
        }
        standard.add(project.getTasks().getByName(source.getCompileJavaTaskName()));
        standard.add(project.getTasks().getByName(source.getProcessResourcesTaskName()));
        standard.remove(classes);
        standard.removeAll(builtBy);

        // A project can wire its producer into classes.dependsOn rather than
        // output.dir(builtBy: ...). Its destination can be below the registered root.
        Set<Task> related = new LinkedHashSet<>();
        collect(classes, standard, related);
        for (Task task : builtBy) collect(task, standard, related);
        Set<Task> producers = new LinkedHashSet<>();
        Set<String> unowned = new LinkedHashSet<>(extra);
        for (Task task : related) {
            if (task == classes) continue;
            Set<String> destinations = paths(CompositeProjects.taskOutputs(task));
            boolean matches = false;
            for (String dir : extra) {
                Path root = new File(dir).toPath();
                for (String destination : destinations) {
                    Path out = new File(destination).toPath();
                    if (root.startsWith(out)) unowned.remove(dir);
                    // A nested destination only owns its own subtree.
                    if (root.startsWith(out) || out.startsWith(root)) matches = true;
                }
            }
            if (matches || builtBy.contains(task)) collect(task, standard, producers);
        }
        Set<String> tasks = new LinkedHashSet<>();
        for (Task task : builtBy) tasks.add(task.getPath());
        Inputs inputs = new Inputs();
        Set<String> generated = new LinkedHashSet<>();
        Set<String> deferred = new LinkedHashSet<>();
        for (Task task : producers) {
            generated.addAll(paths(CompositeProjects.taskOutputs(task)));
            try {
                inputs.add(CompositeProjects.taskInputs(task));
            } catch (InvalidUserCodeException e) {
                // e.g. Copy.from(compileJava.destinationDirectory.map(...)).
                // Revisit the entire input collection, including sibling files.
                if (CompositeProjects.taskDependencies(task).stream()
                        .allMatch(parent -> parent.getState().getExecuted())) throw e;
                deferred.add(CompositeProjects.buildPath(task.getProject()) + task.getPath());
            }
        }
        if (!deferred.isEmpty()) model.put("deferredInputTasks", deferred);
        model.put("extraOutputDirs", extra);
        model.put("extraOutputTasks", tasks);
        inputs.exportTo(model);
        model.put("extraGeneratedPaths", generated);
        model.put("extraUnownedDirs", unowned);
    }

    private static Set<String> paths(Collection<File> files) throws IOException {
        Set<String> result = new LinkedHashSet<>();
        for (File f : files) result.add(f.getCanonicalPath());
        return result;
    }

    private static void collect(Task task, Set<Task> standard, Set<Task> seen) {
        if (standard.contains(task) || !seen.add(task)) return;
        for (Task dep : CompositeProjects.taskDependencies(task)) collect(dep, standard, seen);
    }

    /** Keep file-tree roots and patterns even if no file currently matches. */
    static final class Inputs {
        final Set<String> files = new LinkedHashSet<>();
        final Set<Map<String, Object>> trees = new LinkedHashSet<>();
        void add(Inputs other) { files.addAll(other.files); trees.addAll(other.trees); }
        void read(FileCollection collection) {
            FileCollectionInputs.read(collection, this);
        }
        void exportTo(Map<String, Object> model) {
            model.put("extraInputFiles", files);
            model.put("extraInputTrees", trees);
        }
        /** Track original inputs when a registered input is itself another task's output. */
        void followProducers(Task consumer, Set<Task> seen, Set<String> generated) throws IOException {
            for (Task task : producers(consumer, seen::contains)) {
                if (!seen.add(task)) continue;
                generated.addAll(paths(CompositeProjects.taskOutputs(task)));
                Inputs upstream = CompositeProjects.taskInputs(task);
                upstream.followProducers(task, seen, generated);
                add(upstream);
            }
        }

        Set<Task> producers(Task consumer, java.util.function.Predicate<Task> stop) throws IOException {
            Set<Task> result = new LinkedHashSet<>();
            if (files.isEmpty() && trees.isEmpty()) return result;
            Set<Path> roots = new LinkedHashSet<>();
            for (String file : files) roots.add(new File(file).toPath());
            for (Map<String, Object> tree : trees) roots.add(new File((String) tree.get("directory")).toPath());
            Deque<Task> pending = new ArrayDeque<>(CompositeProjects.taskDependencies(consumer));
            Set<Task> searched = new HashSet<>();
            while (!pending.isEmpty()) {
                Task task = pending.removeFirst();
                if (!searched.add(task) || stop.test(task)) continue;
                Set<String> outputs = paths(CompositeProjects.taskOutputs(task));
                boolean feedsInput = outputs.stream().map(p -> new File(p).toPath())
                        .anyMatch(out -> roots.stream().anyMatch(in -> in.startsWith(out) || out.startsWith(in)));
                if (!feedsInput) {
                    // Lifecycle/aggregate tasks may sit between the compiler and
                    // the producer. They need not declare their own file outputs.
                    pending.addAll(CompositeProjects.taskDependencies(task));
                    continue;
                }
                result.add(task);
            }
            return result;
        }
        private String canonical(File f) {
            try { return f.getCanonicalPath(); }
            catch (IOException e) { throw new org.gradle.api.GradleException("Cannot resolve producer input " + f, e); }
        }
        void collection(Iterable<File> entries) {
            for (File f : entries) files.add(canonical(f));
        }
        void tree(File dir, PatternSet patterns) {
            Map<String, Object> input = new LinkedHashMap<>();
            input.put("directory", canonical(dir));
            input.put("includes", new LinkedHashSet<>(patterns.getIncludes()));
            input.put("excludes", new LinkedHashSet<>(patterns.getExcludes()));
            if (!patterns.isCaseSensitive()) input.put("caseSensitive", false);
            trees.add(input);
        }
        void backingFile(File f) {
            files.add(canonical(f));
        }
    }
}
