package io.jolink.gradle;

import java.io.File;
import java.lang.reflect.Proxy;
import java.util.Arrays;
import org.gradle.api.GradleException;
import org.gradle.api.file.FileCollection;
import org.gradle.api.internal.file.FileCollectionInternal;
import org.gradle.api.internal.file.FileCollectionStructureVisitor;
import org.gradle.api.internal.file.FileTreeInternal;
import org.gradle.api.internal.file.collections.FileSystemMirroringFileTree;
import org.gradle.api.tasks.util.PatternSet;

/** Preserve roots and patterns through the file collection API of the running Gradle. */
final class FileCollectionInputs {
    private static final boolean STRUCTURE = Arrays.stream(FileCollectionInternal.class.getMethods())
            .anyMatch(m -> m.getName().equals("visitStructure"));

    static void read(FileCollection collection, DeclaredOutputs.Inputs inputs) {
        if (STRUCTURE) {
            Modern.read((FileCollectionInternal) collection, inputs);
            return;
        }
        try {
            Class<?> visitor = Class.forName("org.gradle.api.internal.file.FileCollectionLeafVisitor");
            Object collector = Proxy.newProxyInstance(visitor.getClassLoader(), new Class<?>[]{visitor}, (proxy, method, args) -> {
                switch (method.getName()) {
                    case "visitCollection": case "visitGenericFileTree":
                        inputs.collection((FileCollection) args[0]); break;
                    case "visitFileTree": inputs.tree((File) args[0], (PatternSet) args[1]); break;
                }
                return null;
            });
            FileCollectionInternal.class.getMethod("visitLeafCollections", visitor).invoke(collection, collector);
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
        public void visitFileTreeBackedByFile(File file, FileTreeInternal tree, FileSystemMirroringFileTree mirror) { inputs.backingFile(file); }
        public void visitGenericFileTree(FileTreeInternal tree, FileSystemMirroringFileTree mirror) { inputs.collection(tree); }
    }
}
