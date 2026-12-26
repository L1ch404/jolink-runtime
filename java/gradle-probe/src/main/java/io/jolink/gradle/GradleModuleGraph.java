package io.jolink.gradle;

import java.io.File;
import java.io.IOException;
import java.util.*;
import org.gradle.api.Project;
import org.gradle.api.Task;
import org.gradle.api.GradleException;
import org.gradle.api.artifacts.Configuration;
import org.gradle.api.artifacts.component.ProjectComponentIdentifier;
import org.gradle.api.artifacts.result.ResolvedArtifactResult;
import org.gradle.api.file.FileCollection;
import org.gradle.api.tasks.JavaExec;
import org.gradle.api.tasks.SourceSet;
import org.gradle.api.tasks.SourceSetContainer;
import org.gradle.api.tasks.bundling.Jar;
import org.gradle.api.tasks.compile.JavaCompile;

/** Follow Gradle's resolved project artifacts; never run their producing tasks. */
final class GradleModuleGraph {
    final Map<String, Project> projects = new LinkedHashMap<>();
    final Map<String, Map<String, String>> artifacts = new LinkedHashMap<>();
    final Map<Project, Set<SourceSet>> scopes = new LinkedHashMap<>();
    final SourceSet entry;
    JavaExec launch;
    final CompilationStages stages = new CompilationStages();
    final Map<SourceSet, Jar> selectedJars = new LinkedHashMap<>();
    final Set<String> includedRoots = new LinkedHashSet<>();

    GradleModuleGraph(Project target, SourceSet entry, TestSelection tests, String mainClass) throws IOException {
        this.entry = entry;
        List<Map.Entry<Project, SourceSet>> pending = new ArrayList<>();
        if (!CompositeProjects.buildPath(target).isEmpty()) includedRoots.add(target.getRootDir().getCanonicalPath());
        select(target, entry, pending);
        if (tests != null) select(target, tests.sources, pending);
        for (int i = 0; i < pending.size(); i++) {
            Project project = pending.get(i).getKey();
            SourceSet source = pending.get(i).getValue();
            CompositeProjects.read(project, () -> {
                for (String name : Arrays.asList(source.getCompileClasspathConfigurationName(),
                        source.getRuntimeClasspathConfigurationName(), source.getAnnotationProcessorConfigurationName())) {
                    Configuration configuration = project.getConfigurations().getByName(name);
                    ProjectComponentIdentifier buildOwner = (ProjectComponentIdentifier) configuration.getIncoming()
                            .getResolutionResult().getRoot().getId();
                    for (ResolvedArtifactResult artifact : configuration.getIncoming().getArtifacts().getArtifacts()) {
                        if (!(artifact.getId().getComponentIdentifier() instanceof ProjectComponentIdentifier)) continue;
                        ProjectComponentIdentifier id = (ProjectComponentIdentifier) artifact.getId().getComponentIdentifier();
                        // Compare identities from the same resolution graph. Unlike
                        // isCurrentBuild() (removed in Gradle 9), this also preserves
                        // the distinction between same-path projects in included builds.
                        Project producer = id.getBuild().equals(buildOwner.getBuild())
                                ? project.getRootProject().project(id.getProjectPath()) : CompositeProjects.producer(project, id);
                        if (!producer.getRootDir().equals(target.getRootDir()))
                            includedRoots.add(producer.getRootDir().getCanonicalPath());
                        SourceSetContainer sets = producer.getExtensions().getByType(SourceSetContainer.class);
                        String path = artifact.getFile().getCanonicalPath();
                        if (artifacts.containsKey(path)) continue;
                        SourceSet main = sets.getByName("main");
                        SourceSet owner = main;
                        String kind = outputKind(producer, owner, artifact.getFile());
                        if (kind == null) for (SourceSet candidate : sets) {
                            if (candidate == main) continue;
                            kind = outputKind(producer, candidate, artifact.getFile());
                            if (kind != null) { owner = candidate; break; }
                        }
                        if (kind == null) throw new GradleException("GRADLE_PROJECT_ARTIFACT_UNSUPPORTED: " + artifact.getId().getDisplayName());
                        remember(producer, owner, artifact.getFile(), kind);
                        select(producer, owner, pending);
                    }
                }
                Task compiler = project.getTasks().getByName(source.getCompileJavaTaskName());
                if (compiler instanceof JavaCompile) {
                    selectSourceOutputs(((JavaCompile) compiler).getClasspath(), compiler, pending);
                    FileCollection processors = ((JavaCompile) compiler).getOptions().getAnnotationProcessorPath();
                    if (processors != null) selectSourceOutputs(processors, compiler, pending, true);
                    stages.discover((JavaCompile) compiler, source, task -> {
                        Project owner = task.getProject();
                        CompositeProjects.read(owner, () -> {
                            for (SourceSet set : owner.getExtensions().getByType(SourceSetContainer.class))
                                if (set.getCompileJavaTaskName().equals(task.getName())) select(owner, set, pending);
                            return null;
                        });
                    });
                }
                // The test task owns the runtime path. main.runtimeClasspath
                // may contain additional application-only generated variants.
                if (tests == null)
                    selectSourceOutputs(source.getRuntimeClasspath(), compiler, pending);
                if (tests != null && tests.task != null && source == tests.sources)
                    selectSourceOutputs(tests.task.getClasspath(), tests.task, pending);
                if (tests == null && source == entry) {
                    // Discover source producers first; an unrelated JavaExec
                    // must not pull its configurations into this graph.
                    launch = ModuleConfiguration.launchTask(project, this, mainClass);
                    if (launch != null) selectSourceOutputs(launch.getClasspath(), launch, pending);
                }
                return null;
            });
        }
    }

    // File collections (including compileClasspath += other.output) have no
    // ProjectComponentIdentifier. Follow their declared producers, matching
    // actual selected paths so an unrelated task does not pull in a SourceSet.
    private void selectSourceOutputs(FileCollection files, Task consumer,
                                    List<Map.Entry<Project, SourceSet>> pending) {
        selectSourceOutputs(files, consumer, pending, false);
    }

    private void selectSourceOutputs(FileCollection files, Task consumer,
                                    List<Map.Entry<Project, SourceSet>> pending, boolean processorPath) {
        Set<File> selected = files.getFiles();
        for (Task task : files.getBuildDependencies().getDependencies(consumer)) {
            Project owner = task.getProject();
            CompositeProjects.read(owner, () -> {
                SourceSetContainer sets = owner.getExtensions().findByType(SourceSetContainer.class);
                if (sets == null) return null;
                for (SourceSet set : sets) {
                    // Gradle 6 exposes only the lifecycle task for SourceSet.output.
                    if (set.getClassesTaskName().equals(task.getName())
                            || set.getCompileJavaTaskName().equals(task.getName())) {
                        if (!Collections.disjoint(selected, set.getOutput().getClassesDirs().getFiles()))
                            select(owner, set, pending);
                    } else if (task instanceof Jar && set.getJarTaskName().equals(task.getName())) {
                        File file = JavaTaskCompatibility.archive((Jar) task);
                        if (selected.contains(file)) {
                            // Processor discovery reads the actual service descriptor in the JAR.
                            if (processorPath) selectedJars.put(set, (Jar) task);
                            remember(owner, set, file, outputKind(owner, set, file));
                            select(owner, set, pending);
                        }
                    }
                }
                return null;
            });
        }
    }

    private void remember(Project producer, SourceSet source, File file, String kind) throws IOException {
        Map<String, String> facts = new LinkedHashMap<>();
        facts.put("projectDirectory", producer.getProjectDir().getCanonicalPath());
        facts.put("kind", kind);
        facts.put("sourceSet", source.getName());
        artifacts.put(file.getCanonicalPath(), facts);
    }

    private void select(Project p, SourceSet s, List<Map.Entry<Project, SourceSet>> pending) {
        projects.putIfAbsent(p.getRootDir().getAbsolutePath() + "\0" + p.getPath(), p);
        if (scopes.computeIfAbsent(p, ignored -> new LinkedHashSet<>()).add(s)) {
            CompositeProjects.read(p, () -> {
                for (File dir : s.getOutput().getClassesDirs())
                    stages.classDirectories.add(dir.getCanonicalPath());
                return null;
            });
            pending.add(new AbstractMap.SimpleImmutableEntry<>(p, s));
        }
    }

    void runtimeArtifacts(Collection<String> paths) throws IOException {
        // A modular application run task places its own Jar on the runtime
        // path; it is not a dependency artifact of its own configuration.
        for (String path : paths) {
            if (artifacts.containsKey(path)) continue;
            File file = new File(path);
            for (Map.Entry<Project, Set<SourceSet>> entry : scopes.entrySet()) {
                for (SourceSet source : entry.getValue()) {
                    String kind = outputKind(entry.getKey(), source, file);
                    if (kind == null) continue;
                    remember(entry.getKey(), source, file, kind);
                }
            }
        }
    }

    boolean containsMainOutput(Project project, FileCollection classpath) {
        for (File file : classpath) {
            String kind = outputKind(project, entry, file);
            if ("classes".equals(kind) || "jar".equals(kind)) return true;
        }
        return false;
    }

    private String outputKind(Project p, SourceSet s, File file) {
        if (s.getOutput().getClassesDirs().getFiles().contains(file)) return "classes";
        if (s.getOutput().getDirs().getFiles().contains(file)) return "extra";
        if (file.equals(s.getOutput().getResourcesDir())) return "resources";
        Task jar = p.getTasks().findByName(s.getJarTaskName());
        if (jar instanceof Jar && file.equals(JavaTaskCompatibility.archive((Jar) jar))) {
            // If javac writes a versioned descriptor, the ordinary classes
            // root cannot substitute for the resolved multi-release JAR.
            Task compiler = p.getTasks().getByName(s.getCompileJavaTaskName());
            if (!s.getName().equals("main") || ((Jar) jar).getManifest().getAttributes().containsKey("Automatic-Module-Name") || (compiler instanceof JavaCompile &&
                    !s.getOutput().getClassesDirs().contains(JavaTaskCompatibility.destination((JavaCompile)compiler))))
                selectedJars.put(s, (Jar) jar);
            return "jar";
        }
        return null;
    }
}
