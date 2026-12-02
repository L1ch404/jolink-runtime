package io.jolink.gradle;

import org.gradle.api.Project;
import org.gradle.api.Task;
import org.gradle.api.GradleException;
import org.gradle.api.internal.project.ProjectInternal;
import org.gradle.api.internal.project.ProjectStateRegistry;
import org.gradle.api.initialization.IncludedBuild;
import java.util.concurrent.Callable;
import org.gradle.api.artifacts.component.ProjectComponentIdentifier;
import org.gradle.api.internal.GradleInternal;
import org.gradle.internal.build.BuildState;
import org.gradle.internal.build.IncludedBuildState;
import org.gradle.internal.build.BuildStateRegistry;
import java.util.ArrayList;
import java.util.List;

/** Resolve project identity through Gradle's build tree, never project path alone. */
final class CompositeProjects {
    static <T> T read(Project project, Callable<T> query) {
        return ((ProjectInternal) project).getServices().get(ProjectStateRegistry.class).stateFor(project).fromMutableState(ignored -> {
            try { return query.call(); }
            catch (RuntimeException error) { throw error; }
            catch (Exception error) { throw new GradleException("Unable to read " + project, error); }
        });
    }

    static Project producer(Project consumer, ProjectComponentIdentifier id) {
        // Resolution has configured the producer. Query Gradle by its complete
        // component identity, including the owning build.
        return ((ProjectInternal) consumer).getServices().get(ProjectStateRegistry.class)
                .stateFor(id).getMutableModel();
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
                if (!build.isImplicitBuild())
                    build.withState(model -> { result.addAll(model.getRootProject().getAllprojects()); return null; });
            }
        }
    }

    static String buildPath(Project project) {
        String path = ((GradleInternal) project.getGradle()).getIdentityPath().getPath();
        return ":".equals(path) ? "" : path;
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
