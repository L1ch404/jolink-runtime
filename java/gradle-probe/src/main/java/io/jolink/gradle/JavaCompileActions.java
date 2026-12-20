package io.jolink.gradle;

import io.jolink.compiler.ErrorPronePatching;
import java.io.File;
import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.LinkedHashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import org.gradle.api.Action;
import org.gradle.api.internal.GeneratedSubclasses;
import org.gradle.api.internal.TaskInputsInternal;
import org.gradle.api.internal.project.ProjectInternal;
import org.gradle.api.internal.project.taskfactory.TaskActionFactory;
import org.gradle.api.internal.project.taskfactory.TaskClassInfo;
import org.gradle.api.internal.project.taskfactory.TaskClassInfoStore;
import org.gradle.api.tasks.compile.JavaCompile;
import org.gradle.api.Task;
import org.gradle.internal.reflect.Instantiator;
import org.gradle.internal.service.ServiceRegistry;
import org.gradle.process.CommandLineArgumentProvider;

/** Compare the configured task to the stock compiler of this Gradle distribution. */
final class JavaCompileActions {
    static final class CheckPatching implements Action<Task> {
        private final java.nio.file.Path output;
        CheckPatching(java.nio.file.Path output) { this.output = output; }

        @Override public void execute(Task task) {
            if (ErrorPronePatching.inPlace(((JavaCompile) task).getOptions().getAllCompilerArgs())) {
                ErrorPronePatching.report(output);
                throw new org.gradle.api.GradleException(ErrorPronePatching.MESSAGE);
            }
        }
    }

    private List<Class<?>> stock;

    static Set<Task> sourceProducers(JavaCompile task) throws Exception {
        DeclaredOutputs.Inputs inputs = new DeclaredOutputs.Inputs();
        inputs.read(task.getSource());
        Set<Task> producers = new LinkedHashSet<>();
        inputs.followProducers(task, producers, new LinkedHashSet<>());
        return producers;
    }

    static boolean dependsOn(Task task, Task dependency, Set<Task> seen) {
        if (task == dependency) return true;
        if (!seen.add(task)) return false;
        for (Task parent : CompositeProjects.taskDependencies(task))
            if (dependsOn(parent, dependency, seen)) return true;
        return false;
    }

    // Gradle exposes doFirst, the compiler and doLast as one ordered list.
    // Only a prefix of understood configuration actions is representable.
    // Never replay arbitrary build scripts or drop post-compile transformations.
    private List<String> configuredArguments(JavaCompile task, Map<String, Object> model)
            throws ReflectiveOperationException {
        if (GeneratedSubclasses.unpack(task.getClass()) != JavaCompile.class) return null;
        if (stock == null) {
            ServiceRegistry services = ((ProjectInternal) task.getProject()).getServices();
            Instantiator instances = services.get(Instantiator.class);
            TaskClassInfo info = services.get(TaskClassInfoStore.class).getTaskClassInfo(JavaCompile.class);
            // gradleApi() relocates this method's Guava ImmutableList return
            // type; the actual Gradle distribution does not. Use the common List.
            List<?> factories = (List<?>) TaskClassInfo.class.getMethod("getTaskActionFactories").invoke(info);
            stock = new ArrayList<>();
            for (Object f : factories) {
                // Gradle 4.x factories already hold their Instantiator.
                Object action = f instanceof org.gradle.internal.Factory<?>
                        ? ((org.gradle.internal.Factory<?>) f).create() : ((TaskActionFactory) f).create(instances);
                stock.add(action.getClass());
            }
        }
        List<Action<? super Task>> actions = task.getActions();
        int prefix = actions.size() - stock.size();
        if (prefix < 0) return null;
        for (int i = 0; i < stock.size(); i++)
            if (actions.get(prefix + i).getClass() != stock.get(i)) return null;

        List<Action<? super Task>> configure = new ArrayList<>();
        for (int i = 0; i < prefix; i++) {
            Action<? super Task> action = actions.get(i);
            Class<?> type = implementation(action);
            if (type == null) return null;
            if (type == CheckPatching.class) continue;
            model.put("compilerSetupActions", true);
            switch (type.getName()) {
                case "org.springframework.boot.gradle.plugin.JavaPluginAction$AdditionalMetadataLocationsConfigurer":
                case "org.springframework.boot.gradle.plugin.JavaPluginAction$ConfigurationProcessorCompilerArgsConfigurer":
                    // Let the installed plugin determine processor presence,
                    // source-set locations and argument syntax for its version.
                    configure.add(action);
                    break;
                case "net.ltgt.gradle.errorprone.ErrorPronePlugin$ConfigureForkingTaskAction":
                    // Only selects the javac process. Keep the plugin's actual
                    // ArgumentProviders for the shared compiler policy below.
                    break;
                default:
                    // Never invoke an unknown action just to discover its effects.
                    List<String> additions = LiteralCompilerArguments.read(type);
                    if (additions == null) return null;
                    configure.add(ignored -> task.getOptions().getCompilerArgs().addAll(additions));
            }
        }
        List<String> original = task.getOptions().getCompilerArgs();
        if (configure.isEmpty()) return task.getOptions().getAllCompilerArgs();
        task.getOptions().setCompilerArgs(new ArrayList<>(original));
        try {
            for (Action<? super Task> action : configure) action.execute(task);
            // Let Gradle append providers while they can still see the
            // configured prefix, exactly once and in the original order.
            return task.getOptions().getAllCompilerArgs();
        } finally {
            task.getOptions().setCompilerArgs(original);
        }
    }

    private static Class<?> implementation(Action<?> action) {
        Class<?> type = action.getClass();
        if (!type.getName().equals("org.gradle.api.internal.AbstractTask$TaskActionWrapper"))
            return type;
        try {
            Field delegate = type.getDeclaredField("action");
            delegate.setAccessible(true);
            return delegate.get(action).getClass();
        } catch (ReflectiveOperationException | RuntimeException unavailable) {
            return null; // unknown Gradle wrapper: let the original task run
        }
    }

    void describe(JavaCompile task, Map<String, Object> model, CompilationStages stages) throws Exception {
        List<String> arguments = configuredArguments(task, model);
        // A task-graph listener can publish an extra file on the runtime
        // classpath without adding a task action. Only the owning compile
        // task can produce it. A graph listener alone is not a reason to switch.
        java.nio.file.Path classes = JavaTaskCompatibility.destination(task).getCanonicalFile().toPath();
        boolean custom = arguments == null;
        for (File output : task.getOutputs().getFiles().getFiles()) {
            java.nio.file.Path path = output.getCanonicalFile().toPath();
            if (!path.equals(classes) && path.startsWith(classes)) custom = true;
        }
        if (custom) model.put("customCompileActions", true);
        List<CommandLineArgumentProvider> providers = task.getOptions().getCompilerArgumentProviders();
        if (arguments == null) arguments = task.getOptions().getAllCompilerArgs();
        model.put("compilerArgsPrivate", arguments);
        // A processor may keep its own state under the task's temporary
        // directory. Only redirect files Gradle actually declares as outputs.
        Map<String, String> temporary = new LinkedHashMap<>();
        for (String argument : arguments) {
            int equals = argument.indexOf('=');
            if (!argument.startsWith("-A") || equals < 3) continue;
            File path = new File(argument.substring(equals + 1));
            if (!path.isAbsolute()) continue;
            File directory = task.getTemporaryDir();
            if (!path.getPath().startsWith(directory.getPath() + File.separator)) continue;
            java.nio.file.Path root = directory.toPath();
            java.nio.file.Path file = path.toPath().normalize();
            if (file.startsWith(root) && !file.equals(root) && task.getOutputs().getFiles().contains(path))
                temporary.put(argument.substring(equals + 1), root.relativize(file).toString());
        }
        if (!temporary.isEmpty()) model.put("processorTemporaryOutputs", temporary);
        model.put("compilerArgumentProviderCount", providers.size());
        model.put("compilerArgumentProvidersUnmodeled", false);
        // Standard JavaCompile actions can still depend on source producers.
        // Keep their original inputs, including empty file trees, for warm builds.
        DeclaredOutputs.Inputs sources = new DeclaredOutputs.Inputs();
        sources.read(task.getSource());
        // followProducers adds grammar/template inputs to this collection.
        // Preserve only JavaCompile's original file selection for the mirror.
        List<Map<String, Object>> sourceTrees = new ArrayList<>(sources.trees);
        Set<String> generated = new LinkedHashSet<>();
        Set<Task> producers = new LinkedHashSet<>();
        if (stages.plan(task) != null) model.put("generationStage", stages.plan(task));
        else sources.followProducers(task, producers, generated);
        if (!generated.isEmpty()) {
            model.put("generatedSourceDependencies", true);
            model.put("taskSourceTrees", sourceTrees);
        }
        producers.addAll(stages.compilerInputs.get(task));
        if (!producers.isEmpty()) {
            // These tasks now run during preparation. Observe their own input
            // selections and outputs, not the consuming JavaCompile's sources.
            // A grammar edit or removed output must prepare resources again.
            DeclaredOutputs.Inputs preparation = new DeclaredOutputs.Inputs();
            for (Task producer : producers) {
                preparation.add(CompositeProjects.taskInputs(producer));
                preparation.add(CompositeProjects.taskFiles(producer, true));
            }
            Map<String,Object> facts = new LinkedHashMap<>();
            preparation.exportTo(facts);
            model.put("sourcePreparation", facts);
        }
        if (!custom && providers.isEmpty() && arguments.isEmpty() && generated.isEmpty()) return;
        // Only inputs registered by the build, not JavaCompile's annotated source
        // and classpath. Keep the file tree (including its filters) even when empty.
        DeclaredOutputs.Inputs inputs = new DeclaredOutputs.Inputs();
        if (!generated.isEmpty()) {
            inputs.files.addAll(sources.files);
            inputs.trees.addAll(sources.trees);
        }
        for (Method visit : TaskInputsInternal.class.getMethods()) {
            if (!visit.getName().equals("visitRegisteredProperties")) continue;
            // Gradle 7 and 8 moved the visitor interface and changed its method
            // signature. Both end the file-property callback with (value, fileType).
            Class<?> visitor = visit.getParameterTypes()[0];
            Object collector = ArgumentProviderInputs.visitor(task, visitor, inputs);
            Set<Task> followed = new HashSet<>();
            if (!providers.isEmpty()) {
                // Ask Gradle to visit just the providers' annotated properties (not
                // the whole compiler classpath). File/directory inputs can change
                // the emitted flags without any change to sources or build scripts.
                DeclaredOutputs.Inputs declared = stages.argumentInputs.get(task);
                if (!declared.files.isEmpty() || !declared.trees.isEmpty()) {
                    // Direct files/trees can invalidate the exported arguments.
                    // A derived input still needs its producer to run in Gradle.
                    declared.followProducers(task, followed, generated);
                    inputs.add(declared);
                    if (stages.compilerInputs.get(task).containsAll(followed)) {
                        Map<String, Object> facts = new LinkedHashMap<>();
                        declared.exportTo(facts);
                        model.put("compilerArgumentInputs", facts);
                    } else model.put("fileBackedCompilerArguments", true);
                }
            }
            visit.invoke(task.getInputs(), collector);
            inputs.followProducers(task, followed, generated);
            model.put("extraGeneratedPaths", generated);
            inputs.exportTo(model);
            return;
        }
        throw new IllegalStateException("Gradle cannot expose registered JavaCompile inputs: " + task.getPath());
    }
}
