package io.jolink.gradle;

import java.io.File;
import java.util.*;
import org.gradle.api.Project;
import org.gradle.api.Task;
import org.gradle.api.tasks.SourceSet;
import org.gradle.api.tasks.SourceSetContainer;
import org.gradle.api.tasks.testing.Test;

/** Select the actual Test task and its source set, without resolving every matrix JVM. */
final class TestSelection {
    final Test task;
    final SourceSet sources;

    private TestSelection(Test task, SourceSet sources) {
        this.task = task;
        this.sources = sources;
    }

    static final class Failure extends RuntimeException {
        final String code;
        final List<String> candidates;
        Failure(String code, String message, List<String> candidates) {
            super(message);
            this.code = code;
            this.candidates = candidates;
        }
    }

    static TestSelection select(Project project, String requested, String tests) {
        SourceSetContainer sets = project.getExtensions().getByType(SourceSetContainer.class);
        // Ordinary projects should not realize unrelated integration/matrix tasks.
        Task preferred = project.getTasks().findByName(requested.isEmpty() ? "test" : requested.substring(requested.lastIndexOf(':') + 1));
        if (preferred instanceof Test && preferred.getEnabled()
                && (requested.isEmpty() || requested.equals(preferred.getName()) || requested.equals(preferred.getPath()))) {
            for (SourceSet source : sets)
                if (!source.getName().equals("main") && contains(source, tests)
                        && !Collections.disjoint(((Test) preferred).getTestClassesDirs().getFiles(), source.getOutput().getClassesDirs().getFiles()))
                    return new TestSelection((Test) preferred, source);
        }
        List<TestSelection> matches = new ArrayList<>();
        for (Test task : project.getTasks().withType(Test.class)) {
            if (!requested.isEmpty() && !requested.equals(task.getName()) && !requested.equals(task.getPath())) continue;
            if (!task.getEnabled()) continue;
            for (SourceSet source : sets) {
                if (source.getName().equals("main") || !contains(source, tests)) continue;
                if (!Collections.disjoint(task.getTestClassesDirs().getFiles(), source.getOutput().getClassesDirs().getFiles()))
                    matches.add(new TestSelection(task, source));
            }
        }
        if (matches.size() == 1) return matches.get(0);
        List<String> candidates = new ArrayList<>();
        for (TestSelection match : matches) if (!candidates.contains(match.task.getPath())) candidates.add(match.task.getPath());
        Collections.sort(candidates);
        throw new Failure(matches.isEmpty() ? "GRADLE_TEST_TASK_NOT_FOUND" : "GRADLE_TEST_TASK_AMBIGUOUS",
                matches.isEmpty() ? "No enabled Test task owns the selected tests. Check test_task and the test selectors."
                        : "Multiple Test tasks own the selected tests. Specify test_task: " + candidates, candidates);
    }

    static boolean contains(SourceSet sources, String tests) {
        Set<File> roots = new LinkedHashSet<>(sources.getAllSource().getSrcDirs());
        roots.removeAll(sources.getResources().getSrcDirs());
        roots.addAll(sources.getJava().getSrcDirs());
        if (tests.isEmpty()) return true;
        for (String name : tests.split(",")) {
            String path = name.split("#", 2)[0].split("\\$", 2)[0].replace('.', '/');
            boolean found = false;
            for (File root : roots) {
                for (String ext : Arrays.asList(".java", ".groovy", ".kt", ".scala")) found |= new File(root, path + ext).isFile();
                if (path.endsWith("Kt")) found |= new File(root, path.substring(0, path.length() - 2) + ".kt").isFile();
            }
            if (!found) return false;
        }
        return true;
    }
}
