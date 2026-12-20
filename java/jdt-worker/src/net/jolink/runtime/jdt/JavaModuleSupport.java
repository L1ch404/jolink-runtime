package net.jolink.runtime.jdt;

import java.lang.module.ModuleDescriptor;
import java.lang.module.ModuleFinder;
import java.nio.charset.Charset;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

import org.eclipse.core.resources.IProject;
import org.eclipse.jdt.core.IClasspathAttribute;
import org.eclipse.jdt.internal.core.builder.ClasspathLocation;
import org.eclipse.jdt.core.JavaCore;
import org.eclipse.jdt.core.dom.AST;
import org.eclipse.jdt.core.dom.ASTParser;
import org.eclipse.jdt.core.dom.CompilationUnit;
import org.eclipse.jdt.core.dom.ModuleDeclaration;
import org.eclipse.jdt.core.dom.RequiresDirective;

/** Translate resolved module inputs into the Java Builder's native attributes. */
final class JavaModuleSupport {
    private List<String> modulePath = List.of();
    private Set<String> modularEntries = Set.of();
    private String patchModule;
    private List<String> reads = List.of();
    private List<String> exports = List.of();
    private List<String> additionalRoots = List.of();
    private boolean moduleMode;
    private String releaseVersion;

    void setRelease(String release) {
        releaseVersion = release == null || release.isEmpty() ? null : release;
    }

    void configure(String modulePathFile, String patchModule, String readsFile, String exportsFile,
                   String rootsFile) throws Exception {
        modulePath = lines(modulePathFile);
        modularEntries = new LinkedHashSet<>();
        for (String entry : modulePath) modularEntries.add(key(entry));
        this.patchModule = patchModule == null || patchModule.isEmpty() ? null : patchModule;
        reads = lines(readsFile);
        exports = lines(exportsFile);
        additionalRoots = lines(rootsFile);
    }

    void prepare(IProject project) throws Exception {
        moduleMode = !modulePath.isEmpty() || patchModule != null || !reads.isEmpty() || !exports.isEmpty() || !additionalRoots.isEmpty()
                || Files.isRegularFile(project.getLocation().toFile().toPath().resolve("src/module-info.java"));
        if (patchModule != null || modulePath.stream().noneMatch(e -> e.startsWith("project:"))) return;
        ModuleDeclaration descriptor = sourceModule(project);
        if (descriptor == null) return;
        String name = descriptor.getName().getFullyQualifiedName();
        // JDT's incremental NameEnvironment registers the prerequisite first.
        // When a test descriptor has the same name, keep its own requires edges
        // on this project's classpath without changing the main project.
        for (String entry : modulePath) {
            if (!entry.startsWith("project:") || !name.equals(moduleName(entry, project))) continue;
            Set<String> edges = new LinkedHashSet<>(reads);
            for (Object directive : descriptor.moduleStatements()) {
                if (directive instanceof RequiresDirective requires)
                    edges.add(name + "=" + requires.getName().getFullyQualifiedName());
            }
            reads = List.copyOf(edges);
            break;
        }
    }

    IClasspathAttribute[] attributes(String entry, IProject project, IClasspathAttribute... existing) throws Exception {
        List<IClasspathAttribute> result = new ArrayList<>(List.of(existing));
        boolean platform = !entry.startsWith("project:") && Paths.get(entry).getFileName().toString().equals("jrt-fs.jar");
        if ((platform && moduleMode) || modularEntries.contains(key(entry))) {
            result.add(JavaCore.newClasspathAttribute(IClasspathAttribute.MODULE, "true"));
            if (patchModule != null && !platform && patchModule.equals(moduleName(entry, project))) {
                result.add(JavaCore.newClasspathAttribute(IClasspathAttribute.PATCH_MODULE,
                        patchModule + "=" + project.getFullPath().append("src").toPortableString()));
            }
        }
        // JDT's ModuleUpdater collects these globally from classpath attributes.
        // Put them on the one system entry, avoiding duplicate update edges.
        if (platform) {
            if (!additionalRoots.isEmpty()) {
                // LIMIT_MODULES replaces the default roots; javac --add-modules extends them.
                // Ask the project's target JRT (or its ct.sym release), not the Worker JVM, for the defaults.
                Set<String> selected = new LinkedHashSet<>(
                        ClasspathLocation.forJrtSystem(entry, null, null, releaseVersion).getModuleNames(null));
                selected.addAll(additionalRoots);
                result.add(JavaCore.newClasspathAttribute(IClasspathAttribute.LIMIT_MODULES, String.join(",", selected)));
            }
            if (!reads.isEmpty()) result.add(JavaCore.newClasspathAttribute(IClasspathAttribute.ADD_READS, String.join(":", reads)));
            if (!exports.isEmpty()) result.add(JavaCore.newClasspathAttribute(IClasspathAttribute.ADD_EXPORTS, String.join(":", exports)));
        }
        return result.toArray(new IClasspathAttribute[0]);
    }

    String metadata(IProject project) throws Exception {
        return "{\"module_name\":" + WorkerApplication.jsonNullable(sourceModuleName(project))
                + ",\"patched_module_name\":" + WorkerApplication.jsonNullable(patchModule)
                + ",\"module_path\":" + WorkerApplication.jsonArray(modulePath) + "}";
    }

    /** Capture only when a new application JVM is about to define its modules. */
    static String runtimePackages(IProject project) {
        Path output = project.getLocation().toFile().toPath().resolve("bin");
        if (!Files.isRegularFile(output.resolve("module-info.class"))) return "null";
        ModuleDescriptor descriptor = ModuleFinder.of(output).findAll().iterator().next().descriptor();
        return "{\"module_name\":" + WorkerApplication.json(descriptor.name())
                + ",\"packages\":" + WorkerApplication.jsonArray(descriptor.packages().stream().sorted().toList()) + "}";
    }

    private static String moduleName(String entry, IProject project) throws Exception {
        if (entry.startsWith("project:")) {
            return sourceModuleName(project.getWorkspace().getRoot().getProject(entry.substring(8)));
        }
        return ModuleFinder.of(Paths.get(entry)).findAll().stream()
                .map(reference -> reference.descriptor().name()).findFirst().orElse(null);
    }

    static String sourceModuleName(IProject project) throws Exception {
        ModuleDeclaration module = sourceModule(project);
        return module == null ? null : module.getName().getFullyQualifiedName();
    }

    private static ModuleDeclaration sourceModule(IProject project) throws Exception {
        Path descriptor = project.getLocation().toFile().toPath().resolve("src/module-info.java");
        if (!Files.isRegularFile(descriptor)) return null;
        Charset encoding = Charset.forName(project.getFolder("src").getDefaultCharset(true));
        ASTParser parser = ASTParser.newParser(AST.getJLSLatest());
        parser.setKind(ASTParser.K_COMPILATION_UNIT);
        parser.setUnitName("module-info.java");
        Map<String, String> options = new LinkedHashMap<>();
        JavaCore.setComplianceOptions(JavaCore.VERSION_9, options);
        parser.setCompilerOptions(options);
        parser.setSource(Files.readString(descriptor, encoding).toCharArray());
        return ((CompilationUnit) parser.createAST(null)).getModule();
    }

    private static List<String> lines(String file) throws Exception {
        if (file == null || file.isEmpty()) return List.of();
        return Files.readAllLines(Paths.get(file), StandardCharsets.UTF_8).stream()
                .map(String::trim).filter(value -> !value.isEmpty()).toList();
    }

    private static String key(String entry) {
        return entry.startsWith("project:") ? entry : Paths.get(entry).toAbsolutePath().normalize().toString();
    }
}
