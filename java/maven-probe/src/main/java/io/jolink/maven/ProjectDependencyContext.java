package io.jolink.maven;

import java.util.HashMap;
import java.util.Map;
import java.util.Set;
import org.apache.maven.artifact.Artifact;
import org.apache.maven.artifact.factory.ArtifactFactory;
import org.apache.maven.project.MavenProject;

/** Populate Maven's dependency views once from the already-resolved reactor graph. */
final class ProjectDependencyContext {
    static void populate(MavenProject project, Set<Artifact> resolved, ArtifactFactory factory) throws Exception {
        // Use Maven's factory for direct declarations (scope/type/classifier,
        // optional and version ranges), not the transitive set or an empty fallback.
        project.setDependencyArtifacts(project.createArtifacts(factory, null, null));
        project.setResolvedArtifacts(resolved);
        project.setArtifacts(resolved);
        Map<String, Artifact> byId = new HashMap<>();
        for (Artifact artifact : resolved) byId.put(artifact.getDependencyConflictId(), artifact);
        for (Artifact direct : project.getDependencyArtifacts()) {
            Artifact artifact = byId.get(direct.getDependencyConflictId());
            if (artifact != null) {
                direct.setFile(artifact.getFile());
                direct.setDependencyTrail(artifact.getDependencyTrail());
                direct.setResolvedVersion(artifact.getVersion());
                direct.setResolved(artifact.getFile() != null);
            }
        }
    }
}
