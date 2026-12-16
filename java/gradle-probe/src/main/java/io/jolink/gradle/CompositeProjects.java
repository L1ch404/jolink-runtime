package io.jolink.gradle;

import org.gradle.api.Project;
import org.gradle.api.Task;
import org.gradle.api.GradleException;
import org.gradle.api.internal.project.ProjectInternal;
import org.gradle.api.internal.project.ProjectStateRegistry;
import org.gradle.api.initialization.IncludedBuild;
import org.gradle.api.invocation.Gradle;
import java.util.concurrent.Callable;
import org.gradle.api.artifacts.component.ProjectComponentIdentifier;
import org.gradle.api.internal.GradleInternal;
import org.gradle.internal.build.BuildState;
import org.gradle.internal.build.IncludedBuildState;
import org.gradle.internal.build.BuildStateRegistry;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.LinkedHashSet;
import java.io.File;

/** Resolve project identity through Gradle's build tree, never project path alone. */
final class CompositeProjects {
    private static final boolean MODERN_STATE = java.util.Arrays.stream(org.gradle.api.internal.project.ProjectState.class.getMethods())
            .anyMatch(m -> m.getName().equals("fromMutableState"));
    private static final boolean WITH_STATE = java.util.Arrays.stream(IncludedBuildState.class.getMethods())
            .anyMatch(m -> m.getName().equals("withState"));
    static Project configuredProject(org.gradle.api.internal.project.ProjectState state) {
        if (MODERN_STATE) return state.getMutableModel();
        try {
            org.gradle.api.internal.SettingsInternal settings = (org.gradle.api.internal.SettingsInternal)
                    BuildState.class.getMethod("getLoadedSettings").invoke(state.getOwner());
            return settings.getGradle().getRootProject().project(state.getComponentIdentifier().getProjectPath());
        } catch (ReflectiveOperationException e) { throw new GradleException("Unable to read configured nested project", e); }
    }
    static <T> T read(Project project, Callable<T> query) {
        if (!MODERN_STATE) {
            org.gradle.api.internal.project.ProjectState state = ((ProjectInternal) project).getServices().get(ProjectStateRegistry.class).stateFor(project);
            try {
                org.gradle.internal.Factory<T> factory = () -> {
                    try { return query.call(); }
                    catch (Exception e) { throw new GradleException("Unable to read " + project, e); }
                };
                @SuppressWarnings("unchecked") T value = (T) org.gradle.api.internal.project.ProjectState.class
                        .getMethod("withMutableState", org.gradle.internal.Factory.class).invoke(state, factory);
                return value;
            } catch (ReflectiveOperationException e) { throw new GradleException("Unable to lock " + project, e); }
        }
        return ((ProjectInternal) project).getServices().get(ProjectStateRegistry.class).stateFor(project).fromMutableState(ignored -> {
            try { return query.call(); }
            catch (RuntimeException error) { throw error; }
            catch (Exception error) { throw new GradleException("Unable to read " + project, error); }
        });
    }

    static Project producer(Project consumer, ProjectComponentIdentifier id) {
        // Resolution has configured the producer. Query Gradle by its complete
        // component identity, including the owning build.
        return configuredProject(((ProjectInternal) consumer).getServices().get(ProjectStateRegistry.class).stateFor(id));
    }

    static Set<Task> taskDependencies(Task task) {
        return read(task.getProject(), () -> new LinkedHashSet<>(task.getTaskDependencies().getDependencies(task)));
    }

    static Set<File> taskOutputs(Task task) {
        return read(task.getProject(), () -> new LinkedHashSet<>(task.getOutputs().getFiles().getFiles()));
    }

    static DeclaredOutputs.Inputs taskInputs(Task task) {
        return taskFiles(task, false);
    }

    static DeclaredOutputs.Inputs taskFiles(Task task, boolean outputs) {
        return read(task.getProject(), () -> {
            DeclaredOutputs.Inputs inputs = new DeclaredOutputs.Inputs();
            inputs.read(outputs ? task.getOutputs().getFiles() : task.getInputs().getFiles());
            return inputs;
        });
    }

    static List<Project> includedProjects(Project root) {
        List<Project> result = new ArrayList<>();
        BuildStateRegistry builds = ((GradleInternal) root.getGradle()).getServices().get(BuildStateRegistry.class);
        // Configuration of one participant can discover another nested build.
        java.util.Set<BuildState> visited = new java.util.HashSet<>();
        while (true) {
            List<IncludedBuildState> pending = new ArrayList<>(builds.getIncludedBuilds());
            pending.removeAll(visited);
            if (pending.isEmpty()) return result;
            for (IncludedBuildState build : pending) {
                visited.add(build);
                if (build.isImplicitBuild()) continue;
                if (WITH_STATE) {
                    build.withState(model -> { result.addAll(model.getRootProject().getAllprojects()); return null; });
                } else {
                    try {
                        GradleInternal model = (GradleInternal) IncludedBuildState.class.getMethod("getConfiguredBuild").invoke(build);
                        result.addAll(model.getRootProject().getAllprojects());
                    } catch (ReflectiveOperationException e) {
                        throw new GradleException("Unable to read included Gradle build", e);
                    }
                }
            }
        }
    }

    static String buildPath(Project project) {
        String path = ((GradleInternal) project.getGradle()).getIdentityPath().getPath();
        return ":".equals(path) ? "" : path;
    }

    // Before 6.8 the CLI interprets :build:task as a subproject path. Use
    // included-build task references without replacing the local task requests.
    static void routeIncludedTasks(Gradle gradle, String bridgeName) {
        Map<String, IncludedBuild> builds = new HashMap<>();
        for (IncludedBuild build : gradle.getIncludedBuilds()) builds.put(build.getName(), build);
        if (builds.isEmpty()) return;
        List<String> local = new ArrayList<>();
        List<Object> included = new ArrayList<>();
        for (String path : gradle.getStartParameter().getTaskNames()) {
            int end = path.indexOf(':', 1);
            IncludedBuild owner = end < 0 ? null : builds.get(path.substring(1, end));
            if (owner == null) local.add(path);
            else included.add(owner.task(path.substring(end)));
        }
        if (included.isEmpty()) return;
        Task bridge = gradle.getRootProject().getTasks().create(bridgeName).dependsOn(included);
        local.add(bridge.getPath());
        gradle.getStartParameter().setTaskNames(local);
    }

    static Object taskReference(Project target, Task task) {
        Project owner = task.getProject();
        if (target.getRootDir().equals(owner.getRootDir())) return task;
        BuildState state = ((GradleInternal) owner.getGradle()).getOwner();
        try {
            // getModel moved to a parent interface and changed its covariant
            // return type between Gradle 6 and 8. The public IncludedBuild
            // task reference retains the build identity in either version.
            return ((IncludedBuild) IncludedBuildState.class.getMethod("getModel").invoke(state)).task(task.getPath());
        } catch (ReflectiveOperationException error) {
            throw new GradleException("Unable to reference included-build task " + task, error);
        }
    }
}
