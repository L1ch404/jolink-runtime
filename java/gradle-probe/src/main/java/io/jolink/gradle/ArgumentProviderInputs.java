package io.jolink.gradle;

import java.lang.reflect.Method;
import java.lang.reflect.Proxy;
import java.util.List;
import org.gradle.api.Task;
import org.gradle.api.internal.TaskInputsInternal;
import org.gradle.api.internal.file.FileCollectionInternal;
import org.gradle.api.internal.project.ProjectInternal;
import org.gradle.process.CommandLineArgumentProvider;

/** Use Gradle's annotations/PropertyWalker for both compiler and test JVM providers. */
final class ArgumentProviderInputs {
    static DeclaredOutputs.Inputs collect(Task task, List<CommandLineArgumentProvider> providers) throws Exception {
        DeclaredOutputs.Inputs inputs = new DeclaredOutputs.Inputs();
        if (providers.isEmpty()) return inputs;
        Method visit = java.util.Arrays.stream(TaskInputsInternal.class.getMethods())
                .filter(m -> m.getName().equals("visitRegisteredProperties")).findFirst().get();
        Class<?> visitor = visit.getParameterTypes()[0];
        Object collector = Proxy.newProxyInstance(visitor.getClassLoader(), new Class<?>[]{visitor}, (proxy, method, args) -> {
            if (method.getName().equals("visitInputFileProperty"))
                ((FileCollectionInternal) task.getProject().files(args[args.length - 2])).visitStructure(inputs);
            return null;
        });
        String pkg = visitor.getPackage().getName();
        Class<?> type = Class.forName(pkg + (pkg.equals("org.gradle.internal.properties")
                ? ".bean.PropertyWalker" : ".PropertyWalker"), false, visitor.getClassLoader());
        Object walker = ((ProjectInternal) task.getProject()).getServices().get(type);
        Method walk = java.util.Arrays.stream(type.getMethods())
                .filter(m -> m.getName().equals("visitProperties") && m.getParameterCount() == 3).findFirst().get();
        Object validation = walk.getParameterTypes()[1].getField("NOOP").get(null);
        for (CommandLineArgumentProvider provider : providers) walk.invoke(walker, provider, validation, collector);
        return inputs;
    }
}
