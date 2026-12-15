package io.jolink.compiler;

import java.io.*;
import java.nio.charset.Charset;
import java.nio.file.*;
import java.util.*;
import java.util.function.Supplier;
import java.util.regex.*;
import java.util.stream.Stream;

/** Cold selection, before a JDT source index exists. One instance per Probe request. */
public final class JavaSourceLookup {
    private final Set<String> paths = new LinkedHashSet<>();
    private final Set<String> filenames = new HashSet<>();
    private final boolean mixed;
    private final Map<Path, String> declarations = new HashMap<>();

    public JavaSourceLookup(String selectors, boolean mixed) {
        this.mixed = mixed;
        for (String selector : selectors.split(",")) {
            String path = selector.split("#", 2)[0].split("\\$", 2)[0].replace('.', '/');
            if (!path.isEmpty()) {
                paths.add(path);
                filenames.add(path.substring(path.lastIndexOf('/') + 1) + ".java");
            }
        }
    }

    public boolean matches(Collection<File> roots, boolean search, Supplier<String> encoding) throws IOException {
        Set<String> missing = new HashSet<>(paths);
        for (String path : paths) {
            for (File root : roots) {
                Path java = root.toPath().resolve(path + ".java");
                if ((Files.isRegularFile(java) && path.equals(declaration(java, encoding)))
                        || (mixed && otherLanguage(root, path))) {
                    missing.remove(path);
                    break;
                }
            }
        }
        if (!search || missing.isEmpty()) return missing.isEmpty();

        // Only on a conventional-layout miss. Walk once for the whole selection,
        // reading just the files whose names can own one of the requested types.
        for (File root : roots) {
            if (!root.isDirectory()) continue;
            try (Stream<Path> files = Files.walk(root.toPath())) {
                Iterator<Path> candidates = files.filter(p -> filenames.contains(p.getFileName().toString()))
                        .filter(Files::isRegularFile).iterator();
                while (candidates.hasNext()) {
                    missing.remove(declaration(candidates.next(), encoding));
                    if (missing.isEmpty()) return true;
                }
            }
        }
        return false;
    }

    private static boolean otherLanguage(File root, String path) {
        return new File(root, path + ".groovy").isFile() || new File(root, path + ".scala").isFile()
                || new File(root, path + ".kt").isFile()
                || (path.endsWith("Kt") && new File(root, path.substring(0, path.length() - 2) + ".kt").isFile());
    }

    private String declaration(Path file, Supplier<String> encoding) throws IOException {
        String known = declarations.get(file);
        if (known != null) return known;
        String name = encoding.get();
        Charset charset = name == null || name.isEmpty() ? Charset.defaultCharset() : Charset.forName(name);
        String source = new String(Files.readAllBytes(file), charset);
        String filename = file.getFileName().toString();
        String path = packagePrefix(source) + filename.substring(0, filename.length() - 5);
        declarations.put(file, path);
        return path;
    }

    private static final Pattern ESCAPE = Pattern.compile("\\\\u+([a-fA-F0-9]{4})");

    private static String packagePrefix(String source) throws IOException {
        // Unicode escapes are translated before comments. Stop at the first
        // import/type: a package-looking comment or string is not a declaration.
        if (source.contains("\\u")) {
            Matcher matcher = ESCAPE.matcher(source);
            StringBuffer translated = new StringBuffer();
            while (matcher.find()) matcher.appendReplacement(translated,
                    Matcher.quoteReplacement(String.valueOf((char) Integer.parseInt(matcher.group(1), 16))));
            source = matcher.appendTail(translated).toString();
        }
        StreamTokenizer tokens = new StreamTokenizer(new StringReader(
                source.startsWith("\uFEFF") ? source.substring(1) : source));
        tokens.ordinaryChar('/');
        tokens.slashSlashComments(true);
        tokens.slashStarComments(true);
        tokens.ordinaryChar('.');
        tokens.wordChars('_', '_');
        tokens.wordChars('$', '$');
        if (tokens.nextToken() != StreamTokenizer.TT_WORD || !"package".equals(tokens.sval)) return "";
        StringBuilder prefix = new StringBuilder();
        while (tokens.nextToken() == StreamTokenizer.TT_WORD) {
            prefix.append(tokens.sval).append('/');
            int next = tokens.nextToken();
            if (next == ';') break;
            if (next != '.') return "";
        }
        return prefix.toString();
    }
}
