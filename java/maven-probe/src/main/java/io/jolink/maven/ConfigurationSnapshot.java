package io.jolink.maven;

import java.io.ByteArrayInputStream;
import java.io.File;
import java.io.IOException;
import java.io.StringWriter;
import java.nio.file.Files;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.ArrayList;
import java.util.Collections;
import java.util.IdentityHashMap;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.Map;
import java.util.Set;
import org.apache.maven.model.Model;
import org.apache.maven.model.building.FileModelSource;
import org.apache.maven.model.building.ModelProcessor;
import org.apache.maven.model.io.ModelParseException;
import org.apache.maven.model.io.ModelReader;
import org.apache.maven.model.io.xpp3.MavenXpp3Writer;
import org.apache.maven.project.MavenProject;

/** Bind Maven's retained raw models to bytes before any preparation goals run. */
final class ConfigurationSnapshot {
    final Map<String, String> stamps = new LinkedHashMap<>();
    final Set<String> changes = new LinkedHashSet<>();
    final Set<String> modelMismatches = new LinkedHashSet<>();

    // Lifecycle extensions can replace the active POM with an interpolated
    // file that is removed at session end. Track the source of the raw model.
    static File sourcePom(MavenProject project) {
        Model original = project.getOriginalModel();
        File source = original == null ? null : original.getPomFile();
        return source == null ? project.getFile() : source;
    }

    static ConfigurationSnapshot capture(Iterable<MavenProject> projects, ModelProcessor reader) throws IOException {
        ConfigurationSnapshot result = new ConfigurationSnapshot();
        Map<String, String> currentModels = new LinkedHashMap<>();
        Set<MavenProject> seen = Collections.newSetFromMap(new IdentityHashMap<MavenProject, Boolean>());
        for (MavenProject project : projects) {
            for (MavenProject item = project; item != null && seen.add(item); item = item.getParent()) {
                File file = sourcePom(item);
                if (file == null) continue; // Maven's synthetic super model has no local POM.
                String path = file.getCanonicalPath();
                if (!result.stamps.containsKey(path)) {
                    if (!file.isFile()) {
                        result.stamps.put(path, "missing");
                        result.changes.add(path);
                    } else {
                        // Parse and hash the same bytes. A later filesystem read
                        // must not relabel an older parsed model with newer content.
                        byte[] bytes = Files.readAllBytes(file.toPath());
                        result.stamps.put(path, sha256(bytes));
                        try {
                            Map<String, Object> options = new LinkedHashMap<>();
                            options.put(ModelReader.IS_STRICT, Boolean.FALSE);
                            options.put(ModelProcessor.SOURCE, new FileModelSource(file));
                            currentModels.put(path, canonical(reader.read(new ByteArrayInputStream(bytes), options)));
                        } catch (ModelParseException malformed) {
                            result.changes.add(path);
                        }
                    }
                }
                // Compare every retained model even if several projects share
                // this POM path; parent instances need not be the same object.
                Model original = item.getOriginalModel();
                if (original == null) {
                    result.changes.add(path);
                } else if (currentModels.containsKey(path) && !canonical(original).equals(currentModels.get(path))) {
                    // Maven may merge plugin management or interpolate a profile
                    // into this retained model without changing the file.
                    result.modelMismatches.add(path);
                }
            }
        }
        // If any retained instance for this path had a hard error, it must not
        // be downgraded to a model-only mismatch by another parent instance.
        result.modelMismatches.removeAll(result.changes);
        result.changes.addAll(result.modelMismatches);
        return result;
    }

    void observeToolchains(org.apache.maven.execution.MavenSession session) throws IOException {
        for (File file : new File[]{session.getRequest().getUserToolchainsFile(),
                                    session.getRequest().getGlobalToolchainsFile()}) {
            if (file == null) continue;
            String path = file.getCanonicalPath();
            if (!stamps.containsKey(path))
                stamps.put(path, file.isFile() ? sha256(Files.readAllBytes(file.toPath())) : "missing");
        }
    }

    void appendTo(StringBuilder json) {
        json.append(",\"configurationStamps\":{");
        boolean comma = false;
        for (Map.Entry<String, String> entry : stamps.entrySet()) {
            ExportBuildWorldMojo.field(json, entry.getKey(), entry.getValue(), comma);
            comma = true;
        }
        json.append('}');
        ExportBuildWorldMojo.stringList(json, "configurationChanges", new ArrayList<>(changes), true);
        ExportBuildWorldMojo.stringList(json, "configurationModelMismatches", new ArrayList<>(modelMismatches), true);
    }

    private static String canonical(Model model) throws IOException {
        StringWriter writer = new StringWriter();
        new MavenXpp3Writer().write(writer, model);
        return writer.toString();
    }

    private static String sha256(byte[] bytes) {
        try {
            StringBuilder result = new StringBuilder(64);
            for (byte value : MessageDigest.getInstance("SHA-256").digest(bytes))
                result.append(String.format("%02x", value & 0xff));
            return result.toString();
        } catch (NoSuchAlgorithmException impossible) {
            throw new IllegalStateException(impossible);
        }
    }
}
