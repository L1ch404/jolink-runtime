package io.jolink.gradle;

import java.io.File;
import java.lang.reflect.Method;
import java.net.URLClassLoader;
import java.nio.charset.Charset;
import java.util.*;
import org.gradle.api.Project;
import org.gradle.api.file.FileCollection;
import org.gradle.api.tasks.compile.JavaCompile;
import org.gradle.api.tasks.bundling.Jar;
import org.gradle.api.tasks.JavaExec;

/** Read the evaluated Gradle modularity policy, without running compilation. */
final class ModuleConfiguration {
    static Map<String, Object> compile(JavaCompile task, Collection<Project> projects) throws Exception {
        Map<String, Object> result = new LinkedHashMap<>();
        File source = descriptor(task);
        boolean module = JavaTaskCompatibility.since("6.4") && task.getModularity().getInferModulePath().get() && source != null;
        // inferModulePath controls dependency placement, not whether javac
        // compiles an explicitly supplied module-info.java as a named module.
        result.put("moduleDescriptor", source == null ? null : source.getCanonicalPath());
        result.put("moduleName", source == null ? null : name(task.getProject(), source, task.getOptions().getEncoding()));
        result.put("modulePath", paths(task, module, task.getClasspath(), projects));
        return result;
    }

    static JavaExec launchTask(Project project, GradleModuleGraph graph, String mainClass) {
        if (mainClass.isEmpty()) return null;
        Set<String> names = new LinkedHashSet<>(project.getTasks().withType(JavaExec.class).getNames());
        if (project.getPluginManager().hasPlugin("application") && names.remove("run")) {
            JavaExec run = matchingTask(project, graph, "run", mainClass);
            if (run != null && graph.containsMainOutput(project, run.getClasspath())) return run;
        }
        JavaExec match = null;
        for (String name : names) {
            JavaExec task = matchingTask(project, graph, name, mainClass);
            if (task == null) continue;
            if (match != null) return null;
            match = task;
        }
        // Resolving a classpath can itself fetch dependencies or fail offline.
        // Only inspect it once a single task has claimed this entry point.
        return match != null && graph.containsMainOutput(project, match.getClasspath()) ? match : null;
    }

    private static JavaExec matchingTask(Project project, GradleModuleGraph graph, String name, String mainClass) {
        JavaExec task = (JavaExec) project.getTasks().getByName(name);
        if (!task.getEnabled() || graph.stages.producers.contains(task.getPath())
                || !mainClass.equals(JavaTaskCompatibility.declaredMain(task))) return null;
        return task;
    }

    static Map<String, Object> runtime(JavaCompile compiler, GradleModuleGraph graph) throws Exception {
        JavaExec selected = graph.launch;
        // A JavaExec producing sources isn't the application's runtime classpath.
        if (selected == null || graph.stages.producers.contains(selected.getPath())) return null;
        boolean module = JavaTaskCompatibility.since("6.4") && selected.getModularity().getInferModulePath().get()
                && selected.getMainModule().isPresent();
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("taskPath", selected.getPath());
        result.put("moduleName", module ? selected.getMainModule().get() : null);
        result.put("modulePath", paths(compiler, module, selected.getClasspath(), graph.projects.values()));
        List<String> classpath = new ArrayList<>();
        for (File file : selected.getClasspath()) classpath.add(file.getCanonicalPath());
        result.put("classpath", classpath);
        return result;
    }

    private static List<String> paths(JavaCompile task, boolean module, FileCollection classpath, Collection<Project> projects) throws Exception {
        if (!module) return Collections.emptyList();
        Method access = JavaCompile.class.getDeclaredMethod("getJavaModuleDetector");
        access.setAccessible(true);
        Object detector = access.invoke(task);
        Object path = detector.getClass().getMethod("inferModulePath", boolean.class, FileCollection.class)
                .invoke(detector, module, classpath);
        Set<File> selected = new LinkedHashSet<>(((FileCollection) path).getFiles());
        if (module) for (Project producer : projects) {
            CompositeProjects.read(producer, () -> {
                Object compile = producer.getTasks().findByName("compileJava");
                boolean named = compile instanceof JavaCompile && descriptor((JavaCompile) compile) != null;
                if (named) {
                    File output = JavaTaskCompatibility.destination((JavaCompile) compile);
                    if (classpath.getFiles().contains(output)) selected.add(output);
                }
                Object jar = producer.getTasks().findByName("jar");
                if (jar instanceof Jar && (named || ((Jar) jar).getManifest().getAttributes().containsKey("Automatic-Module-Name"))) {
                    File archive = JavaTaskCompatibility.archive((Jar) jar);
                    if (classpath.getFiles().contains(archive)) selected.add(archive);
                }
                return null;
            });
        }
        List<String> modules = new ArrayList<>();
        for (File file : classpath) if (selected.contains(file)) modules.add(file.getCanonicalPath());
        return modules;
    }

    private static File descriptor(JavaCompile task) {
        for (File source : task.getSource()) if (source.getName().equals("module-info.java")) return source;
        return null;
    }

    @SuppressWarnings({"unchecked", "rawtypes"})
    private static String name(Project project, File source, String encoding) throws Exception {
        File[] jars = new File(project.getGradle().getGradleHomeDir(), "lib").listFiles(
                file -> file.getName().startsWith("javaparser-core-") && file.getName().endsWith(".jar"));
        if (jars == null || jars.length == 0) throw new IllegalStateException("Gradle's Java source parser is unavailable");
        try (URLClassLoader loader = new URLClassLoader(new java.net.URL[]{jars[0].toURI().toURL()}, ModuleConfiguration.class.getClassLoader())) {
            Class<?> configuration = loader.loadClass("com.github.javaparser.ParserConfiguration");
            Class<?> level = loader.loadClass("com.github.javaparser.ParserConfiguration$LanguageLevel");
            Object config = configuration.getConstructor().newInstance();
            configuration.getMethod("setLanguageLevel", level).invoke(config, Enum.valueOf((Class)level, "JAVA_9"));
            configuration.getMethod("setCharacterEncoding", Charset.class).invoke(config,
                    encoding == null ? Charset.defaultCharset() : Charset.forName(encoding));
            Class<?> parserType = loader.loadClass("com.github.javaparser.JavaParser");
            Object parser = parserType.getConstructor(configuration).newInstance(config);
            Object parsed = parserType.getMethod("parse", File.class).invoke(parser, source);
            Object unit = ((Optional<?>) parsed.getClass().getMethod("getResult").invoke(parsed)).get();
            Object module = ((Optional<?>) unit.getClass().getMethod("getModule").invoke(unit)).get();
            return (String) module.getClass().getMethod("getNameAsString").invoke(module);
        }
    }
}
