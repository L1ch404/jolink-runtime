package io.jolink.maven;

import java.io.File;
import java.io.IOException;
import java.util.*;
import java.util.regex.Pattern;
import org.apache.maven.execution.MavenSession;
import org.apache.maven.project.MavenProject;
import org.codehaus.plexus.util.xml.Xpp3Dom;

/** A reactor patch may explicitly request the packaged, filtered tests JAR. */
final class ReactorTestPatches {
    static Set<File> requestedArchives(Map<MavenProject, CompilerExecutions> compilers) throws IOException {
        Set<File> files = new HashSet<>();
        for (Map.Entry<MavenProject, CompilerExecutions> item : compilers.entrySet()) {
            for (Xpp3Dom config : item.getValue().test.configurations) {
                boolean next = false;
                for (String arg : ExportBuildWorldMojo.compilerArguments(config)) {
                    if (next || arg.startsWith("--patch-module=")) {
                        String patch = next ? arg : arg.substring("--patch-module=".length());
                        for (String path : patch.substring(patch.indexOf('=') + 1).split(Pattern.quote(File.pathSeparator)))
                            if (path.endsWith(".jar")) files.add(resolve(item.getKey(), path));
                    }
                    next = "--patch-module".equals(arg);
                }
            }
        }
        return files;
    }

    private static File resolve(MavenProject owner, String path) throws IOException {
        File file = new File(path);
        return (file.isAbsolute() ? file : new File(owner.getBasedir(), path)).getCanonicalFile();
    }

    static void redirect(MavenSession session, MavenProject project, Xpp3Dom config) throws IOException {
        Xpp3Dom args = config.getChild("compilerArgs");
        if (args == null) return;
        Map<File,File> outputs = new HashMap<>();
        for (MavenProject producer : session.getProjects()) {
            if (producer.getContextValue(ReactorArtifacts.TESTS) == null) continue;
            outputs.put(new File(producer.getBuild().getTestOutputDirectory()).getCanonicalFile(), ReactorArtifacts.tests(producer));
            File jar = (File) producer.getContextValue(ReactorArtifacts.TEST_JAR);
            if (jar != null) outputs.put((File) producer.getContextValue(ReactorArtifacts.TEST_JAR_SOURCE), jar);
        }
        if (outputs.isEmpty()) return;
        boolean next = false;
        for (Xpp3Dom arg : args.getChildren()) {
            String value = arg.getValue();
            if (value == null) continue;
            if (next || value.startsWith("--patch-module=")) {
                int start = value.indexOf('=', next ? 0 : "--patch-module=".length()) + 1;
                String[] paths = value.substring(start).split(Pattern.quote(File.pathSeparator), -1);
                for (int i = 0; i < paths.length; i++) {
                    File file = outputs.get(resolve(project, paths[i]));
                    if (file != null) paths[i] = file.getPath();
                }
                arg.setValue(value.substring(0, start) + String.join(File.pathSeparator, paths));
            }
            next = "--patch-module".equals(value);
        }
    }
}
