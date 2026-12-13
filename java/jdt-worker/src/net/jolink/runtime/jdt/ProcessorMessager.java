package net.jolink.runtime.jdt;

import java.lang.reflect.Field;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

import javax.lang.model.element.AnnotationMirror;
import javax.lang.model.element.AnnotationValue;
import javax.lang.model.element.Element;
import javax.tools.Diagnostic.Kind;

import org.eclipse.core.resources.IProject;
import org.eclipse.jdt.internal.apt.pluggable.core.dispatch.IdeAnnotationProcessorManager;
import org.eclipse.jdt.internal.apt.pluggable.core.dispatch.IdeMessagerImpl;
import org.eclipse.jdt.internal.apt.pluggable.core.dispatch.IdeProcessingEnvImpl;
import org.eclipse.jdt.internal.compiler.apt.dispatch.BaseMessagerImpl;
import org.eclipse.jdt.internal.compiler.apt.dispatch.BaseProcessingEnvImpl;

import net.jolink.runtime.jdt.WorkerApplication.ProblemDiagnostic;

/** Eclipse logs diagnostics without a source context at INFO, even for ERROR. */
final class ProcessorMessager extends IdeMessagerImpl {
    private static final Map<IProject, List<ProblemDiagnostic>> unlocated = new HashMap<>();
    private final IdeProcessingEnvImpl environment;
    private final IProject project;
    private final boolean test;

    private ProcessorMessager(IdeAnnotationProcessorManager manager, IdeProcessingEnvImpl environment,
            IProject project, boolean test) {
        super(manager, environment);
        this.environment = environment;
        this.project = project;
        this.test = test;
    }

    static void install(IdeAnnotationProcessorManager manager, BaseProcessingEnvImpl environment,
            IProject project, boolean test) {
        try {
            Field field = BaseProcessingEnvImpl.class.getDeclaredField("_messager");
            field.setAccessible(true);
            field.set(environment, new ProcessorMessager(manager, (IdeProcessingEnvImpl) environment, project, test));
        } catch (ReflectiveOperationException error) {
            throw new IllegalStateException("Cannot configure APT diagnostics.", error);
        }
    }

    static synchronized void beginBuild() {
        unlocated.clear();
    }

    static synchronized List<ProblemDiagnostic> errors(IProject project) {
        return unlocated.getOrDefault(project, List.of());
    }

    // The other printMessage overloads delegate here, including the two-argument form.
    @Override
    public void printMessage(Kind kind, CharSequence message, Element element,
            AnnotationMirror annotation, AnnotationValue value) {
        if (kind == Kind.ERROR) {
            environment.setErrorRaised(true);
            // An element from a binary dependency may also have no source location.
            if (element == null || BaseMessagerImpl.createProblem(kind, message, element, annotation, value)
                    ._referenceContext == null) {
                synchronized (ProcessorMessager.class) {
                    unlocated.computeIfAbsent(project, key -> new ArrayList<>())
                            .add(new ProblemDiagnostic(test, message.toString()));
                }
                return;
            }
        }
        super.printMessage(kind, message, element, annotation, value);
    }
}
