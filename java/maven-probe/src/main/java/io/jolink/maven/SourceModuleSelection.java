package io.jolink.maven;

import io.jolink.compiler.JavaSourceLookup;
import java.io.File;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import org.apache.maven.plugin.MojoExecutionException;
import org.apache.maven.project.MavenProject;

/** Locate a main class or selected tests in Maven's effective roots before resolving dependencies. */
final class SourceModuleSelection {
    static MavenProject select(List<MavenProject> projects, MavenProject requested, File directory,
            String selectors, boolean tests, String sourceFiles, Path output) throws IOException, MojoExecutionException {
        if (requested != null && !"pom".equals(requested.getPackaging())) return requested;
        List<MavenProject> modules = new ArrayList<>();
        for (MavenProject project : projects)
            if (!"pom".equals(project.getPackaging())) modules.add(project);
        if (modules.size() == 1) return modules.get(0);

        JavaSourceLookup lookup = new JavaSourceLookup(selectors, false);
        List<MavenProject> matches = new ArrayList<>();
        for (boolean search : new boolean[]{false, true}) {
            for (MavenProject project : modules) {
                List<File> roots = new ArrayList<>();
                for (String root : tests ? project.getTestCompileSourceRoots() : project.getCompileSourceRoots()) {
                    File source = new File(root);
                    roots.add(source.isAbsolute() ? source : new File(project.getBasedir(), root));
                }
                if (lookup.matches(roots, search,
                        () -> project.getProperties().getProperty("project.build.sourceEncoding"))) matches.add(project);
            }
            if (!matches.isEmpty()) break;
        }
        if (matches.size() == 1) return matches.get(0);
        if (matches.isEmpty() && sourceFiles != null && !sourceFiles.isEmpty()) {
            for (MavenProject project : modules) {
                boolean all = true;
                for (String name : sourceFiles.split(",")) {
                    File file = new File(name);
                    if (!file.isAbsolute()) file = new File(directory, name);
                    all &= file.getCanonicalFile().toPath().startsWith(project.getBasedir().getCanonicalFile().toPath());
                }
                if (all) matches.add(project);
            }
            if (matches.size() == 1) return matches.get(0);
        }
        String code = tests ? "FAST_TEST_MODULE_AMBIGUOUS" : "AMBIGUOUS_BUILD_MODULE";
        StringBuilder error = new StringBuilder(code);
        for (MavenProject project : matches.isEmpty() ? modules : matches) {
            error.append('\n').append(project.getBasedir().getCanonicalPath());
        }
        Files.write(output.resolve("selection-error.txt"), error.toString().getBytes(StandardCharsets.UTF_8));
        throw new MojoExecutionException("Select one Maven module or specify its project_path.");
    }
}
