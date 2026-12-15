package io.jolink.maven;

import java.io.File;
import java.io.DataInputStream;
import java.io.EOFException;
import java.io.InputStream;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.nio.file.attribute.FileTime;
import java.security.MessageDigest;
import java.util.*;
import java.util.stream.Collectors;
import java.util.stream.Stream;
import org.apache.maven.execution.MavenSession;
import org.apache.maven.plugin.BuildPluginManager;
import org.apache.maven.plugin.MojoExecution;
import org.apache.maven.plugin.PluginParameterExpressionEvaluator;
import org.apache.maven.model.Resource;
import org.apache.maven.project.MavenProject;
import org.codehaus.plexus.util.xml.Xpp3Dom;

/** Let Maven filter/copy resources; keep their outputs separate from old javac classes. */
final class ResourcePreparation implements AutoCloseable {
    static final String MAIN = "jolink.resources.main";
    static final String TEST = "jolink.resources.test";
    static final String INPUTS = "jolink.resources.inputs";
    private final Map<Path, Output> outputs = new LinkedHashMap<>();
    private final Map<Path, Map<Path, FileTime>> observed = new LinkedHashMap<>();
    private final List<Resource> resourceSets = new ArrayList<>();
    private String consumer = "";
    void addSelection(Resource selection) { resourceSets.add(selection); }
    void separateConsumerOutputs() {
        consumer = "\n" + System.getProperty("jolink.probe.scope", "test");
    }

    static boolean handles(MojoExecution execution) {
        return "org.apache.maven.plugins".equals(execution.getGroupId())
            && "maven-resources-plugin".equals(execution.getArtifactId())
            && Arrays.asList("resources", "testResources", "copy-resources").contains(execution.getGoal());
    }

    void execute(MavenSession session, MavenProject project, MojoExecution execution,
            BuildPluginManager plugins) throws Exception {
        execute(session, project, execution, plugins, true);
    }

    void execute(MavenSession session, MavenProject project, MojoExecution execution,
            BuildPluginManager plugins, boolean observeInputs) throws Exception {
        Xpp3Dom original = execution.getConfiguration();
        Xpp3Dom configured = new Xpp3Dom(original);
        Xpp3Dom output = configured.getChild("outputDirectory");
        PluginParameterExpressionEvaluator evaluator = new PluginParameterExpressionEvaluator(session, execution);
        Object resolved = MojoParameters.value(output, evaluator);
        Path destination = evaluator.alignToBaseDirectory(resolved instanceof File ? (File) resolved
            : new File(String.valueOf(resolved))).getCanonicalFile().toPath();
        Path owner = destination;
        for (String outputRoot : Arrays.asList(project.getBuild().getOutputDirectory(), project.getBuild().getTestOutputDirectory())) {
            Path path = new File(outputRoot).getCanonicalFile().toPath();
            if (destination.startsWith(path)) { owner=path; break; }
        }
        Output prepared = output(owner, project);
        output.setValue(prepared.staging.resolve(owner.relativize(destination)).toString());
        try {
            execution.setConfiguration(configured);
            plugins.executeMojo(session, execution);
            if (observeInputs) collectInputs(original, evaluator, execution);
            // A later preparation goal may read the normal Maven output path.
            prepared.publish(false);
        } finally {
            execution.setConfiguration(original);
        }
    }

    private Output output(Path owner, MavenProject project) throws Exception {
        Output prepared = outputs.get(owner);
        if (prepared == null) {
            byte[] hash = MessageDigest.getInstance("SHA-256").digest(
                (project.getBasedir().getCanonicalPath() + "\n" + owner + consumer).getBytes(StandardCharsets.UTF_8));
            StringBuilder key = new StringBuilder();
            for (byte b : hash) key.append(String.format("%02x", b & 255));
            Path root = Paths.get(System.getProperty("jolink.probe.resourceCache",
                System.getProperty("user.home") + "/.cache/jolink-runtime/maven-resources"));
            prepared = new Output(owner, root.resolve(key.toString()));
            outputs.put(owner, prepared);
        }
        return prepared;
    }

    // A Mojo can write directly into the normal output tree. Take one
    // metadata baseline per scope, not one scan per execution or source edit.
    void observeOutputs(MavenProject project, boolean tests) throws Exception {
        if (!observed.isEmpty()) return;
        Path build = new File(project.getBuild().getDirectory()).getCanonicalFile().toPath();
        for (String directory : Arrays.asList(project.getBuild().getOutputDirectory(),
                tests ? project.getBuild().getTestOutputDirectory() : null)) {
            if (directory == null) continue;
            Path root = new File(directory).getCanonicalFile().toPath();
            if (!root.equals(build) && root.startsWith(build)) observed.put(root, resourceTimes(root));
        }
    }

    private static Map<Path, FileTime> resourceTimes(Path root) throws IOException {
        Map<Path, FileTime> times = new HashMap<>();
        if (Files.isDirectory(root)) {
            Files.walkFileTree(root, new SimpleFileVisitor<Path>() {
                public FileVisitResult visitFile(Path file, java.nio.file.attribute.BasicFileAttributes attrs) {
                    if (attrs.isRegularFile() && !file.toString().endsWith(".class"))
                        times.put(file, attrs.lastModifiedTime());
                    return FileVisitResult.CONTINUE;
                }
            });
        }
        return times;
    }

    void finish(MavenProject project, Set<String> inputs, Set<String> namedOutputs) throws Exception {
        for (Path root : observed.keySet()) {
            Map<Path, FileTime> before = observed.get(root);
            for (Map.Entry<Path, FileTime> entry : resourceTimes(root).entrySet()) {
                Path file = entry.getKey();
                Path relative = root.relativize(file);
                // Incremental Mojos can leave an explicitly named output or
                // an already prepared copy inside their declared tree untouched.
                if (entry.getValue().equals(before.get(file)) && !inputs.contains(file.toString())) {
                    Output prior = outputs.get(root);
                    if (prior == null || !prior.previous.contains(relative)
                            || !insideDeclaredTree(file, root, inputs)) continue;
                }
                Output.copyChanged(file, output(root, project).staging.resolve(relative));
                namedOutputs.add(file.toString());
            }
            // A Mojo's outputDirectory parameter is not a request to monitor
            // every compiled class. Track the published resources below.
            inputs.remove(root.toString());
        }
        for (Output output : outputs.values()) {
            output.publish(true);
            inputs.add(output.directory.toString());
            for (Path file : files(output.directory)) inputs.add(output.nativeDirectory.resolve(file).toString());
        }
        project.setContextValue(MAIN, directories(project.getBuild().getOutputDirectory()));
        project.setContextValue(TEST, directories(project.getBuild().getTestOutputDirectory()));
        project.setContextValue(INPUTS, resourceSets);
    }

    private static boolean insideDeclaredTree(Path file, Path root, Set<String> inputs) {
        for (Path dir = file.getParent(); !dir.equals(root); dir = dir.getParent())
            if (inputs.contains(dir.toString())) return true;
        return false;
    }

    private void collectInputs(Xpp3Dom configuration, PluginParameterExpressionEvaluator evaluator,
            MojoExecution execution) throws Exception {
        if (Boolean.parseBoolean(String.valueOf(value(configuration.getChild("skip"), evaluator)))) return;
        Xpp3Dom configured = configuration.getChild("resources");
        if (configured == null) return;
        List<Resource> resources = new ArrayList<>();
        if (configured.getChildCount() == 0) {
            Object resolved = value(configured, evaluator);
            if (resolved instanceof Collection<?>)
                for (Object item : (Collection<?>) resolved) resources.add((Resource) item);
        } else {
            for (Xpp3Dom child : configured.getChildren()) {
                Resource resource = new Resource();
                resource.setDirectory(String.valueOf(value(child.getChild("directory"), evaluator)));
                resource.setIncludes(patterns(child.getChild("includes"), evaluator));
                resource.setExcludes(patterns(child.getChild("excludes"), evaluator));
                resources.add(resource);
            }
        }
        boolean defaults = !"false".equalsIgnoreCase(String.valueOf(value(configuration.getChild("addDefaultExcludes"), evaluator)));
        // Read the resource plugin's scanner defaults, not a different Plexus
        // version from the Probe's compile-time dependencies/Maven API realm.
        String[] defaultExcludes = defaults ? (String[]) execution.getMojoDescriptor().getPluginDescriptor()
            .getClassRealm().loadClass("org.codehaus.plexus.util.DirectoryScanner")
            .getField("DEFAULTEXCLUDES").get(null) : new String[0];
        for (Resource resource : resources) {
            Resource input = new Resource();
            input.setDirectory(evaluator.alignToBaseDirectory(new File(resource.getDirectory())).getCanonicalPath());
            input.setIncludes(new ArrayList<>(resource.getIncludes()));
            input.setExcludes(new ArrayList<>(resource.getExcludes()));
            for (String pattern : defaultExcludes) input.addExclude(pattern);
            resourceSets.add(input);
        }
    }

    private static Object value(Xpp3Dom node, PluginParameterExpressionEvaluator evaluator) throws Exception {
        return MojoParameters.value(node, evaluator);
    }

    private static List<String> patterns(Xpp3Dom node, PluginParameterExpressionEvaluator evaluator) throws Exception {
        List<String> result = new ArrayList<>();
        if (node != null) for (Xpp3Dom child : node.getChildren()) result.add(String.valueOf(value(child, evaluator)));
        return result;
    }

    private List<String> directories(String nativePath) throws Exception {
        Output output = outputs.get(new File(nativePath).getCanonicalFile().toPath());
        return output == null ? Collections.emptyList() : Collections.singletonList(output.directory.toString());
    }

    private static Set<Path> files(Path root) throws Exception {
        if (!Files.isDirectory(root)) return Collections.emptySet();
        try (Stream<Path> paths = Files.walk(root)) {
            return paths.filter(Files::isRegularFile).map(root::relativize).collect(Collectors.toCollection(LinkedHashSet::new));
        }
    }

    @Override
    public void close() throws Exception {
        for (Output output : outputs.values()) {
            try (Stream<Path> paths = Files.walk(output.staging)) {
                for (Path path : paths.sorted(Comparator.reverseOrder()).collect(Collectors.toList())) Files.delete(path);
            }
        }
    }

    private static final class Output {
        final Path nativeDirectory, directory, ownership, staging;
        final Set<Path> previous;
        Output(Path destination, Path directory) throws Exception {
            this.nativeDirectory = destination;
            this.directory = directory;
            ownership = directory.resolveSibling(directory.getFileName() + ".files");
            previous = new LinkedHashSet<>();
            if (Files.isRegularFile(ownership))
                for (String name : Files.readAllLines(ownership, StandardCharsets.UTF_8)) previous.add(Paths.get(name));
            Files.createDirectories(directory);
            // Give Maven a fresh output set without deleting resources already
            // used by another cached launch/Test model.
            staging = Files.createTempDirectory(directory.getParent(), "resources-");
        }
        void publish(boolean removeObsolete) throws Exception {
            Set<Path> current = files(staging);
            for (Path relative : current) {
                copyChanged(staging.resolve(relative), directory.resolve(relative));
                copyChanged(staging.resolve(relative), nativeDirectory.resolve(relative));
            }
            if (removeObsolete) {
                for (Path relative : files(directory)) if (!current.contains(relative)) Files.delete(directory.resolve(relative));
                for (Path relative : previous) if (!current.contains(relative)) Files.deleteIfExists(nativeDirectory.resolve(relative));
                Files.write(ownership, current.stream().map(Path::toString).collect(Collectors.toList()), StandardCharsets.UTF_8);
            }
        }
        private static void copyChanged(Path source, Path destination) throws Exception {
            if (sameContent(source, destination)) return;
            Files.createDirectories(destination.getParent());
            Files.copy(source, destination, StandardCopyOption.REPLACE_EXISTING);
        }
        private static boolean sameContent(Path source, Path destination) throws Exception {
            if (!Files.isRegularFile(destination) || Files.size(source) != Files.size(destination)) return false;
            try (InputStream left = Files.newInputStream(source);
                    DataInputStream right = new DataInputStream(Files.newInputStream(destination))) {
                byte[] a = new byte[8192], b = new byte[8192];
                for (int count; (count = left.read(a)) != -1;) {
                    right.readFully(b, 0, count);
                    for (int i = 0; i < count; i++) if (a[i] != b[i]) return false;
                }
                return right.read() == -1;
            } catch (EOFException shortened) {
                return false;
            }
        }
    }
}
