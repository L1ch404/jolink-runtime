package io.jolink.gradle;

import java.lang.reflect.Method;
import java.lang.reflect.Proxy;
import java.util.List;
import org.gradle.api.Task;
import org.gradle.api.file.FileCollection;
import org.gradle.api.internal.TaskInputsInternal;
import org.gradle.api.internal.project.ProjectInternal;
import org.gradle.process.CommandLineArgumentProvider;

/** Use Gradle's annotations/PropertyWalker for both compiler and test JVM providers. */
final class ArgumentProviderInputs {
    static Object visitor(Task task, Class<?> visitor, DeclaredOutputs.Inputs inputs) {
        return Proxy.newProxyInstance(visitor.getClassLoader(), new Class<?>[]{visitor}, (proxy, method, args) -> {
            if (method.getName().equals("visitInputFileProperty")) {
                if (args.length == 1) // Gradle 5 supplies the resolved property spec.
                    inputs.read((FileCollection) method.getParameterTypes()[0].getMethod("getPropertyFiles").invoke(args[0]));
                else inputs.read(task.getProject().files(args[args.length - 2]));
            }
            return method.getReturnType() == boolean.class ? false : null;
        });
    }

    static DeclaredOutputs.Inputs collect(Task task, List<CommandLineArgumentProvider> providers) throws Exception {
        DeclaredOutputs.Inputs inputs = new DeclaredOutputs.Inputs();
        if (providers.isEmpty()) return inputs;
        Method visit = java.util.Arrays.stream(TaskInputsInternal.class.getMethods())
                .filter(m -> m.getName().equals("visitRegisteredProperties")).findFirst().get();
        Class<?> visitor = visit.getParameterTypes()[0];
        Object collector = visitor(task, visitor, inputs);
        String pkg = visitor.getPackage().getName();
        Class<?> type = Class.forName(pkg + (pkg.equals("org.gradle.internal.properties")
                ? ".bean.PropertyWalker" : ".PropertyWalker"), false, visitor.getClassLoader());
        Object walker = ((ProjectInternal) task.getProject()).getServices().get(type);
        Method walk = java.util.Arrays.stream(type.getMethods())
                .filter(m -> m.getName().equals("visitProperties") && m.getParameterCount() == 3).findFirst().get();
        if (walk.getParameterTypes()[1] == visitor) {
            java.lang.reflect.Constructor<?> factory = Class.forName("org.gradle.api.internal.tasks.DefaultPropertySpecFactory").getConstructors()[0];
            Object specs = factory.newInstance(task, ((ProjectInternal) task.getProject()).getServices().get(factory.getParameterTypes()[1]));
            for (CommandLineArgumentProvider provider : providers) walk.invoke(walker, specs, collector, provider);
        } else {
            Object validation = walk.getParameterTypes()[1].getField("NOOP").get(null);
            for (CommandLineArgumentProvider provider : providers) walk.invoke(walker, provider, validation, collector);
        }
        return inputs;
    }
}
