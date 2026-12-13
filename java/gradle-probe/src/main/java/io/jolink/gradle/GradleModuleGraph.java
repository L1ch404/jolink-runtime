package io.jolink.gradle;

import java.io.File;
import java.io.IOException;
import java.util.*;
import org.gradle.api.Project;
import org.gradle.api.Task;
import org.gradle.api.GradleException;
import org.gradle.api.artifacts.Configuration;
import org.gradle.api.artifacts.FileCollectionDependency;
import org.gradle.api.artifacts.component.ProjectComponentIdentifier;
import org.gradle.api.artifacts.result.ResolvedArtifactResult;
import org.gradle.api.file.FileCollection;
import org.gradle.api.tasks.SourceSet;
import org.gradle.api.tasks.SourceSetOutput;
import org.gradle.api.tasks.SourceSetContainer;
import org.gradle.api.tasks.bundling.Jar;
import org.gradle.api.tasks.compile.JavaCompile;

/** Follow Gradle's resolved project artifacts; never run their producing tasks. */
final class GradleModuleGraph {
    final Map<String, Project> projects = new LinkedHashMap<>();
    final Map<String, Map<String, String>> artifacts = new LinkedHashMap<>();
    final Map<Project, Set<SourceSet>> scopes = new LinkedHashMap<>();
    final Set<SourceSet> variants = new LinkedHashSet<>();
    final Map<SourceSet, Jar> selectedJars = new LinkedHashMap<>();
    final Set<String> includedRoots = new LinkedHashSet<>();

    GradleModuleGraph(Project target, SourceSet tests) throws IOException {
        List<Map.Entry<Project, SourceSet>> pending = new ArrayList<>();
        if (!CompositeProjects.buildPath(target).isEmpty()) includedRoots.add(target.getRootDir().getCanonicalPath());
        SourceSetContainer initial = target.getExtensions().getByType(SourceSetContainer.class);
        select(target, initial.getByName("main"), pending);
        if (tests != null) select(target, tests, pending);
        for (int i = 0; i < pending.size(); i++) {
            Project project = pending.get(i).getKey();
            SourceSet source = pending.get(i).getValue();
            CompositeProjects.read(project, () -> {
                for (String name : Arrays.asList(source.getCompileClasspathConfigurationName(),
                        source.getRuntimeClasspathConfigurationName(), source.getAnnotationProcessorConfigurationName())) {
                    Configuration configuration = project.getConfigurations().getByName(name);
                    selectSourceOutputs(configuration, target, tests, pending);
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
                        Map<String, String> facts = new LinkedHashMap<>();
                        facts.put("projectDirectory", producer.getProjectDir().getCanonicalPath());
                        facts.put("kind", kind);
                        facts.put("sourceSet", owner.getName());
                        artifacts.put(path, facts);
                        if (owner != main) variants.add(owner);
                        select(producer, owner, pending);
                    }
                }
                return null;
            });
        }
    }

    // A direct sourceSets.*.output dependency has no ProjectComponentIdentifier.
    // Use the declared producer; on a clean checkout its files need not exist.
    private void selectSourceOutputs(Configuration configuration, Project target, SourceSet tests,
                                     List<Map.Entry<Project, SourceSet>> pending) {
        for (FileCollectionDependency dependency : configuration.getAllDependencies().withType(FileCollectionDependency.class)) {
            FileCollection files = dependency.getFiles();
            if (!(files instanceof SourceSetOutput)) continue;
            for (Task producer : files.getBuildDependencies().getDependencies(null)) {
                if (!(producer instanceof JavaCompile)) continue;
                Project owner = producer.getProject();
                CompositeProjects.read(owner, () -> {
                    SourceSetContainer sets = owner.getExtensions().getByType(SourceSetContainer.class);
                    for (SourceSet set : sets) {
                        if (set.getOutput() != files) continue;
                        if (set.getName().equals("test") && tests != null && owner != target) {
                            select(owner, sets.getByName("main"), pending);
                        } else if (!set.getName().equals("main") && set != tests) {
                            variants.add(set);
                        }
                        select(owner, set, pending);
                    }
                    return null;
                });
            }
        }
    }

    private void select(Project p, SourceSet s, List<Map.Entry<Project, SourceSet>> pending) {
        projects.putIfAbsent(p.getRootDir().getAbsolutePath() + "\0" + p.getPath(), p);
        if (scopes.computeIfAbsent(p, ignored -> new LinkedHashSet<>()).add(s))
            pending.add(new AbstractMap.SimpleImmutableEntry<>(p, s));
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
                    Map<String, String> facts = new LinkedHashMap<>();
                    facts.put("projectDirectory", entry.getKey().getProjectDir().getCanonicalPath());
                    facts.put("kind", kind);
                    facts.put("sourceSet", source.getName());
                    artifacts.put(path, facts);
                }
            }
        }
    }

    boolean containsMainOutput(Project project, FileCollection classpath) {
        SourceSet main = project.getExtensions().getByType(SourceSetContainer.class).getByName("main");
        for (File file : classpath) {
            String kind = outputKind(project, main, file);
            if ("classes".equals(kind) || "jar".equals(kind)) return true;
        }
        return false;
    }

    private String outputKind(Project p, SourceSet s, File file) {
        if (s.getOutput().getClassesDirs().getFiles().contains(file)) return "classes";
        if (s.getOutput().getDirs().getFiles().contains(file)) return "extra";
        if (file.equals(s.getOutput().getResourcesDir())) return "resources";
        Task jar = p.getTasks().findByName(s.getJarTaskName());
        if (jar instanceof Jar && file.equals(((Jar) jar).getArchiveFile().get().getAsFile())) {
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
