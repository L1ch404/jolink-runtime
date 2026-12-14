package io.jolink.maven;

import java.io.File;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.security.MessageDigest;
import java.util.*;
import java.util.stream.Stream;
import org.apache.maven.plugin.MojoExecution;
import org.apache.maven.plugin.logging.Log;
import org.apache.maven.project.MavenProject;

/** Shared main JARs and optional, separately versioned reactor test outputs. */
final class ReactorArtifactCache {
    static final String SHARED = "jolink.reactor.artifact.shared";
    private final MavenProject project;
    private final Path root, index;
    private final Properties state = new Properties();
    private final MessageDigest digest = MessageDigest.getInstance("SHA-256");
    private final String baseKey;
    private final Set<String> dependencies = new LinkedHashSet<>();
    private final Set<String> inputs = new LinkedHashSet<>();

    ReactorArtifactCache(MavenProject project, ConfigurationSnapshot configuration, Path root,
                         CompilerExecutions.Scope compiler, List<MojoExecution> stages,
                         Set<MavenProject> processors)
            throws Exception {
        this.project = project;
        this.root = root;
        add(project.getBasedir().getCanonicalPath());
        index = root.resolve(hex(digest.digest()) + ".properties");
        if (Files.isRegularFile(index)) try (java.io.InputStream in = Files.newInputStream(index)) {
            state.load(in);
        }
        add(project.getBasedir().getCanonicalPath());
        add(System.getProperty("java.home"));
        add(System.getProperty("java.version"));
        // The full effective model also contains unrelated test-only overrides.
        add(project.getId());
        add(compiler.configurations.toString());
        add(String.valueOf(compiler.executable));
        for (MojoExecution stage : stages) {
            add(stage.getGroupId() + ":" + stage.getArtifactId() + ":" + stage.getVersion() + ":" + stage.getGoal());
            add(String.valueOf(stage.getConfiguration()));
        }
        for (MavenProject p = project; p != null; p = p.getParent()) {
            File pom = ConfigurationSnapshot.sourcePom(p);
            if (pom != null) add(configuration.stamps.get(pom.getCanonicalPath()));
            p.getActiveProfiles().forEach(profile -> add(profile.getId()));
        }
        for (String source : project.getCompileSourceRoots()) tree(Paths.get(source), true);
        for (String resources : paths(ResourcePreparation.MAIN)) tree(Paths.get(resources), false);
        // A producer may itself use a processor absent from its ordinary classpath.
        // The prepared JAR path includes that processor's entire input revision.
        for (MavenProject processor : processors) add(ReactorArtifacts.file(processor).getCanonicalPath());
        boolean includeTest = ReactorArtifacts.needsTestDependencies(stages);
        for (org.apache.maven.artifact.Artifact dep : project.getArtifacts()) {
            if (includeTest || !"test".equals(dep.getScope())) dependency(dep);
        }
        baseKey = hex(digest.digest());
        for (String name : state.stringPropertyNames())
            if (name.startsWith("input.")) inputs.add(state.getProperty(name));
    }

    private void dependency(org.apache.maven.artifact.Artifact dep) throws IOException {
        if (dep.getFile() == null) return;
        File file = dep.getFile().getCanonicalFile();
        add(dep.getId());
        add(file.getPath());
        add(file.length() + ":" + file.lastModified());
        dependencies.add(file.getPath());
    }

    private void add(String value) {
        digest.update(String.valueOf(value).getBytes(StandardCharsets.UTF_8));
        digest.update((byte) 0);
    }

    private void tree(Path root, boolean javaOnly) throws IOException {
        add(root.toString());
        if (!Files.exists(root)) { add("missing"); return; }
        byte[] buffer = new byte[32768];
        try (Stream<Path> files = Files.walk(root)) {
            for (Path p : (Iterable<Path>) files.filter(Files::isRegularFile)
                    .filter(p -> !javaOnly || p.toString().endsWith(".java")).sorted()::iterator) {
                add(root.relativize(p).toString());
                add(Long.toString(Files.size(p)));
                try (java.io.InputStream in = Files.newInputStream(p)) {
                    for (int n; (n = in.read(buffer)) != -1;) digest.update(buffer, 0, n);
                }
            }
        }
    }

    private static String hex(byte[] hash) {
        StringBuilder result = new StringBuilder();
        for (byte b : hash) result.append(String.format("%02x", b & 255));
        return result.toString();
    }

    @SuppressWarnings("unchecked")
    private List<String> paths(String key) {
        List<String> paths = (List<String>) project.getContextValue(key);
        return paths == null ? Collections.emptyList() : paths;
    }

    private String key() throws IOException {
        add(baseKey);
        for (String path : new TreeSet<>(inputs)) tree(Paths.get(path), false);
        return hex(digest.digest());
    }

    boolean reuse(Log log) throws Exception {
        if (!key().equals(state.getProperty("inputs"))) return false;
        Path jar = root.resolve(state.getProperty("jar"));
        if (!Files.isRegularFile(jar)) return false;
        bind(jar);
        log.info("joLink reused reactor artifact: " + project.getId());
        return true;
    }

    void save(Log log) throws Exception {
        File produced = ReactorArtifacts.file(project);
        Path output = new File(project.getBuild().getOutputDirectory()).getCanonicalFile().toPath();
        inputs.clear();
        inputs.addAll(paths(ReactorArtifacts.INPUTS));
        inputs.removeAll(paths(ReactorArtifacts.PRODUCTS));
        inputs.removeIf(path -> Paths.get(path).startsWith(output) || path.equals(produced.getPath()));
        String inputKey = key();
        Path jar = root.resolve(inputKey).resolve(produced.getName());
        Files.createDirectories(jar.getParent());
        if (!Files.isRegularFile(jar)) {
            Path temp = Files.createTempFile(jar.getParent(), "package-", ".tmp");
            try {
                Files.copy(produced.toPath(), temp, StandardCopyOption.REPLACE_EXISTING);
                Files.move(temp, jar, StandardCopyOption.ATOMIC_MOVE);
            } finally { Files.deleteIfExists(temp); }
        }
        state.clear();
        state.setProperty("inputs", inputKey);
        state.setProperty("jar", root.relativize(jar).toString());
        int i = 0;
        for (String path : inputs) state.setProperty("input." + i++, path);
        Path temp = Files.createTempFile(root, "index-", ".tmp");
        try {
            try (java.io.OutputStream out = Files.newOutputStream(temp)) { state.store(out, null); }
            Files.move(temp, index, StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING);
        } finally { Files.deleteIfExists(temp); }
        bind(jar);
        log.info("joLink cached reactor artifact: " + project.getId());
    }

    @FunctionalInterface
    interface CompileTests { void run() throws Exception; }

    // The reactor uses the test output before package, not the filtered
    // test-jar attachment. Give it a revision independent of the main JAR.
    void prepareTests(CompilerExecutions.Scope compiler, Log log, MojoExecution attachment, CompileTests compile) throws Exception {
        Path jar = ReactorArtifacts.file(project).toPath();
        add(jar.toString());
        if (attachment != null) add(attachment.getConfiguration().toString());
        add(compiler.configurations.toString());
        add(String.valueOf(compiler.executable));
        for (String source : project.getTestCompileSourceRoots()) tree(Paths.get(source), true);
        for (String resources : paths(ResourcePreparation.TEST)) tree(Paths.get(resources), false);
        for (String input : paths(SourcePreparation.POST_INPUTS)) tree(Paths.get(input), false);
        for (org.apache.maven.artifact.Artifact dep : project.getArtifacts())
            if ("test".equals(dep.getScope())) dependency(dep);
        Path revision = root.resolve("test-" + hex(digest.digest()));
        Path tests = revision.resolve("test-classes");
        Path module = revision.resolve("module");
        String archive = attachment == null ? null : ((File) project.getContextValue(ReactorArtifacts.TEST_JAR_SOURCE)).getName();
        boolean named = ModuleConfiguration.descriptor(project.getCompileSourceRoots()) != null;
        if (!Files.isDirectory(tests) || (named && !Files.isDirectory(module))
                || (archive != null && (!Files.isRegularFile(revision.resolve(archive))
                        || named && !Files.isDirectory(revision.resolve("jar-module"))))) {
            log.info("joLink preparing reactor test output: " + project.getId());
            Path temp = Files.createTempDirectory(root, "test-build-");
            try {
                Path staged = temp.resolve("product");
                compileTests(temp, staged, jar, named, archive, compile);
                Files.createDirectories(revision);
                try (DirectoryStream<Path> parts = Files.newDirectoryStream(staged)) {
                    for (Path part : parts) {
                        Path dest = revision.resolve(part.getFileName());
                        if (!Files.exists(dest)) Files.move(part, dest, StandardCopyOption.ATOMIC_MOVE);
                    }
                }
            } finally {
                try (Stream<Path> paths = Files.walk(temp)) {
                    for (Path p : (Iterable<Path>) paths.sorted(Comparator.reverseOrder())::iterator)
                        Files.delete(p);
                }
            }
        } else log.info("joLink reused reactor test output: " + project.getId());
        project.setContextValue(ReactorArtifacts.TESTS, tests.toFile());
        if (named) project.setContextValue(ReactorArtifacts.PATCH, module.toFile());
        if (archive != null) project.setContextValue(ReactorArtifacts.TEST_JAR, revision.resolve(archive).toFile());
        inputs.addAll(dependencies);
        inputs.addAll(paths(SourcePreparation.POST_INPUTS));
        project.setContextValue(ReactorArtifacts.INPUTS, new ArrayList<>(inputs));
    }

    private static void overlay(Path from, Path to) throws IOException {
        try (Stream<Path> paths = Files.walk(from)) {
            for (Path p : (Iterable<Path>) paths.filter(Files::isRegularFile)::iterator) {
                Path dest = to.resolve(from.relativize(p));
                Files.createDirectories(dest.getParent());
                Files.copy(p, dest, StandardCopyOption.REPLACE_EXISTING);
            }
        }
    }

    private static void extract(Path jar, Path main) throws IOException {
        Files.createDirectories(main);
        try (java.util.jar.JarFile zip = new java.util.jar.JarFile(jar.toFile())) {
            for (java.util.jar.JarEntry entry : Collections.list(zip.entries())) {
                if (entry.isDirectory()) continue;
                Path file = main.resolve(entry.getName()).normalize();
                if (!file.startsWith(main)) throw new IOException("Invalid reactor entry: " + entry.getName());
                Files.createDirectories(file.getParent());
                try (java.io.InputStream in = zip.getInputStream(entry)) { Files.copy(in, file, StandardCopyOption.REPLACE_EXISTING); }
            }
        }
    }

    private void compileTests(Path temp, Path staged, Path jar, boolean named, String archive, CompileTests compile) throws Exception {
        org.apache.maven.model.Build original = project.getBuild();
        Path build = temp.resolve("build");
        Path main = build.resolve("classes"), tests = build.resolve("test-classes");
        // The main cache can survive a clean of the producer's target/.
        extract(jar, main);
        Files.createDirectories(tests);
        for (String resources : paths(ResourcePreparation.TEST)) overlay(Paths.get(resources), tests);
        try {
            project.setBuild(original.clone());
            project.setContextValue("jolink.original.build", original.getDirectory());
            project.getBuild().setDirectory(build.toString());
            project.getBuild().setOutputDirectory(main.toString());
            project.getBuild().setTestOutputDirectory(tests.toString());
            compile.run();
        } finally {
            project.setBuild(original);
        }
        Files.createDirectories(staged);
        Files.move(tests, staged.resolve("test-classes"));
        if (archive != null) {
            Files.move(build.resolve(archive), staged.resolve(archive));
            if (named) {
                Path filtered = staged.resolve("jar-module");
                extract(jar, filtered);
                extract(staged.resolve(archive), filtered);
            }
        }
        if (named) {
            // JDT expects a single definition per named binary module. Only
            // the test compiler uses this view; the JVM patches the real JAR.
            overlay(staged.resolve("test-classes"), main);
            Files.move(main, staged.resolve("module"));
        }
    }

    private void bind(Path jar) {
        project.setContextValue(SHARED, true);
        project.setContextValue(ReactorArtifacts.KEY, jar.toFile());
        inputs.addAll(dependencies);
        project.setContextValue(ReactorArtifacts.INPUTS, new ArrayList<>(inputs));
    }
}
