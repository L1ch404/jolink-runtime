package io.jolink.maven;

import java.io.File;
import java.io.IOException;
import java.util.*;
import org.apache.maven.plugin.MojoExecutionException;
import org.apache.maven.project.MavenProject;
import org.codehaus.plexus.util.xml.Xpp3Dom;
import org.eclipse.aether.RepositorySystem;
import org.eclipse.aether.RepositorySystemSession;

/** Processor paths are build dependencies even when absent from Maven's project graph. */
final class ReactorProcessorDependencies {
    static Set<MavenProject> collect(MavenProject project, CompilerExecutions executions,
            boolean tests, Collection<MavenProject> projects, Set<String> testsRequired,
            RepositorySystem resolver, RepositorySystemSession session)
            throws MojoExecutionException, IOException {
        Map<String, MavenProject> outputs = new HashMap<>();
        Set<String> testOutputs = new HashSet<>();
        for (MavenProject local : projects) {
            outputs.put(new File(local.getBuild().getOutputDirectory()).getCanonicalPath(), local);
            String test = new File(local.getBuild().getTestOutputDirectory()).getCanonicalPath();
            outputs.put(test, local);
            testOutputs.add(test);
        }
        Set<MavenProject> result = new LinkedHashSet<>();
        for (CompilerExecutions.Scope scope : tests
                ? Arrays.asList(executions.main, executions.test) : Collections.singletonList(executions.main)) {
            for (Xpp3Dom configuration : scope.configurations) {
                Xpp3Dom proc = configuration.getChild("proc");
                if (proc != null && "none".equalsIgnoreCase(proc.getValue())) continue;
                Xpp3Dom args = configuration.getChild("compilerArgs");
                if (args != null && Arrays.stream(args.getChildren()).anyMatch(a -> "-proc:none".equals(a.getValue()))) continue;
                Xpp3Dom paths = configuration.getChild("annotationProcessorPaths");
                if (paths == null || paths.getChildCount() == 0) continue;
                Xpp3Dom management = configuration.getChild("annotationProcessorPathsUseDepMgmt");
                for (String path : RuntimePathResolver.processors(project, resolver, session, paths,
                        management != null && Boolean.parseBoolean(management.getValue()))) {
                    MavenProject local = outputs.get(path);
                    if (local == null) continue;
                    if (testOutputs.contains(path)) testsRequired.add(local.getId());
                    if (local != project) result.add(local);
                }
            }
        }
        return result;
    }

    static List<MavenProject> order(List<MavenProject> reactor, Map<MavenProject, Set<MavenProject>> dependencies)
            throws MojoExecutionException {
        List<MavenProject> ordered = new ArrayList<>();
        Set<MavenProject> active = new LinkedHashSet<>();
        for (MavenProject project : reactor) if (dependencies.containsKey(project))
            visit(project, dependencies, ordered, active);
        return ordered;
    }

    private static void visit(MavenProject project, Map<MavenProject, Set<MavenProject>> dependencies,
            List<MavenProject> ordered, Set<MavenProject> active) throws MojoExecutionException {
        if (ordered.contains(project)) return;
        if (!active.add(project)) throw new MojoExecutionException("Cyclic reactor processor dependency: " + project.getId());
        for (MavenProject dependency : dependencies.getOrDefault(project, Collections.emptySet()))
            visit(dependency, dependencies, ordered, active);
        active.remove(project);
        ordered.add(project);
    }
}
