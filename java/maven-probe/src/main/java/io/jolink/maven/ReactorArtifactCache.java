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

/** One immutable main JAR per producer input revision, shared by test and launch. */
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
            if ((!includeTest && "test".equals(dep.getScope())) || dep.getFile() == null) continue;
            File file = dep.getFile().getCanonicalFile();
            add(dep.getId());
            add(file.getPath());
            add(file.length() + ":" + file.lastModified());
            dependencies.add(file.getPath());
        }
        baseKey = hex(digest.digest());
        for (String name : state.stringPropertyNames())
            if (name.startsWith("input.")) inputs.add(state.getProperty(name));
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

    private void bind(Path jar) {
        project.setContextValue(SHARED, true);
        project.setContextValue(ReactorArtifacts.KEY, jar.toFile());
        inputs.addAll(dependencies);
        project.setContextValue(ReactorArtifacts.INPUTS, new ArrayList<>(inputs));
    }
}
