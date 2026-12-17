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

    static JavaExec launchTask(Project project, GradleModuleGraph graph) {
        JavaExec selected = null;
        // The application's run task remains the launch authority when the
        // caller overrides its main class (as IDE launch configurations do).
        Object run = project.getTasks().findByName("run");
        if (run instanceof JavaExec) selected = (JavaExec) run;
        if (selected == null) {
            // Discover names without realizing every task or reading mainClass:
            // that Provider may depend on a compiler/generated file. The caller
            // already supplies the entry point. Multiple tasks do not establish
            // an unambiguous runtime authority for a direct-main launch.
            Set<String> names = project.getTasks().withType(JavaExec.class).getNames();
            if (names.size() == 1)
                selected = (JavaExec) project.getTasks().getByName(names.iterator().next());
        }
        if (selected == null || (selected == run && graph.entry.getName().equals("main"))) return selected;
        // A maintenance task or a run task for a different source set is not this launch.
        return graph.containsMainOutput(project, selected.getClasspath()) ? selected : null;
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
