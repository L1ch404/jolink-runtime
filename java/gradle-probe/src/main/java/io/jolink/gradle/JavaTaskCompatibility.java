package io.jolink.gradle;

import java.io.File;
import java.util.Map;
import org.gradle.api.tasks.compile.JavaCompile;
import org.gradle.api.tasks.bundling.Jar;
import org.gradle.api.tasks.testing.Test;
import org.gradle.api.tasks.JavaExec;
import org.gradle.util.GradleVersion;

/** Read the same Java model through the APIs provided by each Gradle version. */
final class JavaTaskCompatibility {
    static boolean since(String version) {
        return GradleVersion.current().getBaseVersion().compareTo(GradleVersion.version(version)) >= 0;
    }

    static String declaredMain(JavaExec task) {
        if (since("6.4")) return MainClass.fixed(task);
        // Gradle 4/5 use a String getter, removed from modern JavaExec.
        try { return (String) JavaExec.class.getMethod("getMain").invoke(task); }
        catch (ReflectiveOperationException ignored) { return null; }
    }

    private static final class MainClass {
        static String fixed(JavaExec task) {
            // Property.getOrNull() would run arbitrary providers. Follow only
            // property-to-property conventions (application -> run) and constants.
            Object value = task.getMainClass();
            while (value instanceof org.gradle.api.internal.provider.DefaultProperty)
                value = ((org.gradle.api.internal.provider.DefaultProperty<?>) value).getProvider();
            return value instanceof org.gradle.api.internal.provider.Providers.FixedValueProvider
                    ? (String) ((org.gradle.api.provider.Provider<?>) value).getOrNull() : null;
        }
    }

    @SuppressWarnings("deprecation")
    static File archive(Jar jar) {
        return since("5.1") ? jar.getArchiveFile().get().getAsFile() : jar.getArchivePath();
    }

    static File destination(JavaCompile task) {
        if (since("6.1")) return task.getDestinationDirectory().get().getAsFile();
        try { return (File) JavaCompile.class.getMethod("getDestinationDir").invoke(task); }
        catch (ReflectiveOperationException e) { throw new org.gradle.api.GradleException("Unable to read compiler output", e); }
    }

    static File generated(JavaCompile task) throws Exception {
        if (since("6.3")) {
            org.gradle.api.file.Directory d = task.getOptions().getGeneratedSourceOutputDirectory().getOrNull();
            return d == null ? null : d.getAsFile();
        }
        return (File) task.getOptions().getClass().getMethod("getAnnotationProcessorGeneratedSourcesDirectory").invoke(task.getOptions());
    }

    static void compiler(JavaCompile task, File fallback, Map<String,Object> result) throws Exception {
        result.put("release", since("6.6") ? task.getOptions().getRelease().getOrNull() : null);
        result.put("compilerJavaHome", fallback.getCanonicalPath());
        result.put("compilerJavaVersion", Integer.parseInt(org.gradle.api.JavaVersion.current().getMajorVersion()));
        if (since("6.7")) Modern.compiler(task, result);
    }

    static void launcher(Test task, File fallback, File executable, Map<String,Object> result) throws Exception {
        result.put("javaHome", fallback.getCanonicalPath());
        result.put("javaExecutable", executable.getCanonicalPath());
        result.put("javaVersion", Integer.parseInt(org.gradle.api.JavaVersion.current().getMajorVersion()));
        result.put("javaSelectionSource", "gradle_default_executable");
        if (since("6.7")) Modern.launcher(task, result);
    }

    // Toolchain classes did not exist before 6.7; load them only on those versions.
    private static final class Modern {
        static void compiler(JavaCompile task, Map<String,Object> result) throws Exception {
            org.gradle.jvm.toolchain.JavaCompiler c = task.getJavaCompiler().getOrNull();
            if (c == null) return;
            result.put("compilerJdkSource", "gradle_java_compiler");
            result.put("compilerJavaHome", c.getMetadata().getInstallationPath().getAsFile().getCanonicalPath());
            result.put("compilerJavaVersion", c.getMetadata().getLanguageVersion().asInt());
        }
        static void launcher(Test task, Map<String,Object> result) throws Exception {
            org.gradle.jvm.toolchain.JavaLauncher l = task.getJavaLauncher().getOrNull();
            if (l == null) return;
            result.put("javaHome", l.getMetadata().getInstallationPath().getAsFile().getCanonicalPath());
            result.put("javaExecutable", l.getExecutablePath().getAsFile().getCanonicalPath());
            result.put("javaVersion", l.getMetadata().getLanguageVersion().asInt());
            result.put("javaSelectionSource", "resolved_java_launcher");
        }
    }
}
