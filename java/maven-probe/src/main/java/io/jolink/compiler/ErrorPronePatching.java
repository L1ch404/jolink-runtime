package io.jolink.compiler;

import java.io.IOException;
import java.io.UncheckedIOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.regex.Pattern;

/** Shared by both build probes. In-place fixes are edits, not compiler checks. */
public final class ErrorPronePatching {
    private ErrorPronePatching() {}

    public static final String MESSAGE =
            "Error Prone -XepPatchLocation:IN_PLACE would edit source files. "
            + "Disable in-place patching for this build and retry.";

    // javac accepts one -Xplugin argument containing a whitespace-separated option list.
    private static final Pattern IN_PLACE = Pattern.compile(
            "(?:^|\\s)-XepPatchLocation:IN_PLACE(?:\\s|$)");

    public static void report(Path directory) {
        try {
            Files.write(directory.resolve("source-rewrite.txt"), MESSAGE.getBytes(StandardCharsets.UTF_8));
        } catch (IOException e) {
            throw new UncheckedIOException(MESSAGE, e);
        }
    }

    public static boolean inPlace(Iterable<String> arguments) {
        for (String argument : arguments) {
            if (argument != null && IN_PLACE.matcher(argument).find()) return true;
        }
        return false;
    }
}
