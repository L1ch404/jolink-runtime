package io.jolink.gradle;

import java.io.File;
import java.lang.reflect.Method;
import java.lang.reflect.Proxy;
import java.util.Arrays;
import org.gradle.api.GradleException;
import org.gradle.api.file.DirectoryTree;
import org.gradle.api.file.EmptyFileVisitor;
import org.gradle.api.file.FileCollection;
import org.gradle.api.file.FileVisitDetails;
import org.gradle.api.file.FileVisitor;
import org.gradle.api.internal.file.FileCollectionInternal;
import org.gradle.api.internal.file.FileCollectionStructureVisitor;
import org.gradle.api.internal.file.FileTreeInternal;
import org.gradle.api.internal.file.collections.FileSystemMirroringFileTree;
import org.gradle.api.tasks.util.PatternSet;

/** Preserve roots and patterns through the file collection API of the running Gradle. */
final class FileCollectionInputs {
    private static final Method VISIT = Arrays.stream(FileCollectionInternal.class.getMethods())
            .filter(m -> m.getName().equals("visitStructure") || m.getName().equals("visitLeafCollections")
                    || m.getName().equals("visitRootElements"))
            .findFirst().get();

    static void read(FileCollection collection, DeclaredOutputs.Inputs inputs) {
        if (VISIT.getName().equals("visitStructure")) {
            Modern.read((FileCollectionInternal) collection, inputs);
            return;
        }
        try {
            Class<?> visitor = VISIT.getParameterTypes()[0];
            Object collector = Proxy.newProxyInstance(visitor.getClassLoader(), new Class<?>[]{visitor}, (proxy, method, args) -> {
                switch (method.getName()) {
                    case "visitCollection":
                        inputs.collection((FileCollection) args[0]); break;
                    case "visitGenericFileTree": case "visitTree":
                        // Gradle 4/5: a zipTree's extracted files still contain
                        // the previous build's bytes when the archive changes.
                        FileTreeInternal.class.getMethod("visitTreeOrBackingFile", FileVisitor.class)
                                .invoke(args[0], new EmptyFileVisitor() {
                                    @Override public void visitFile(FileVisitDetails file) {
                                        inputs.backingFile(file.getFile());
                                    }
                                });
                        break;
                    case "visitDirectoryTree":
                        DirectoryTree tree = (DirectoryTree) args[0];
                        inputs.tree(tree.getDir(), tree.getPatterns()); break;
                    case "visitFileTree": inputs.tree((File) args[0], (PatternSet) args[1]); break;
                }
                return null;
            });
            VISIT.invoke(collection, collector);
        } catch (ReflectiveOperationException e) { throw new GradleException("Unable to read Gradle file collection inputs", e); }
    }

    // Do not load the newer visitor interface on distributions which do not have it.
    private static final class Modern implements FileCollectionStructureVisitor {
        private final DeclaredOutputs.Inputs inputs;
        private Modern(DeclaredOutputs.Inputs inputs) { this.inputs = inputs; }
        static void read(FileCollectionInternal collection, DeclaredOutputs.Inputs inputs) {
            collection.visitStructure(new Modern(inputs));
        }
        public void visitCollection(FileCollectionInternal.Source source, Iterable<File> entries) { inputs.collection(entries); }
        public void visitFileTree(File root, PatternSet patterns, FileTreeInternal tree) { inputs.tree(root, patterns); }
        // Gradle 6.0 used these callbacks before the mirror parameter was added.
        public void visitFileTreeBackedByFile(File file, FileTreeInternal tree) { inputs.backingFile(file); }
        public void visitGenericFileTree(FileTreeInternal tree) { inputs.collection(tree); }
        public void visitFileTreeBackedByFile(File file, FileTreeInternal tree, FileSystemMirroringFileTree mirror) {
            visitFileTreeBackedByFile(file, tree);
        }
        public void visitGenericFileTree(FileTreeInternal tree, FileSystemMirroringFileTree mirror) {
            visitGenericFileTree(tree);
        }
    }
}
