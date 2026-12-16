package io.jolink.gradle;

import java.io.IOException;
import java.io.InputStream;
import java.util.ArrayList;
import java.util.List;
import org.gradle.api.Project;

/** Read straight-line compilerArgs.add("literal") actions without invoking user code. */
final class LiteralCompilerArguments {
    private static final String COMPILE = "org/gradle/api/tasks/compile/JavaCompile";
    private static final String OPTIONS = "org/gradle/api/tasks/compile/CompileOptions";
    private static final String TASK = "org/gradle/api/Task";
    private static final String EXECUTE = "(L" + TASK + ";)V";

    static List<String> read(Class<?> type) {
        if (type.isSynthetic()) return null;
        String name = type.getName().replace('.', '/');
        try (InputStream stream = type.getResourceAsStream("/" + name + ".class")) {
            if (stream == null) return null;
            // Gradle's own ASM is not exported to the init-script plugin loader.
            ClassLoader loader = Project.class.getClassLoader();
            Class<?> reader = loader.loadClass("org.objectweb.asm.ClassReader");
            Object node = loader.loadClass("org.objectweb.asm.tree.ClassNode").getConstructor().newInstance();
            reader.getMethod("accept", loader.loadClass("org.objectweb.asm.ClassVisitor"), int.class)
                    .invoke(reader.getConstructor(InputStream.class).newInstance(stream), node, 6); // skip debug and frames
            if (!name.equals(field(node, "name"))) return null;
            // Action.execute(Object) must actually dispatch to this typed
            // implementation; a raw action can also have an unrelated overload.
            boolean bridge = false;
            Object[] body = null;
            for (Object method : (List<?>) field(node, "methods")) {
                if (!"execute".equals(field(method, "name"))) continue;
                if (!((List<?>) field(method, "tryCatchBlocks")).isEmpty()) return null;
                Object list = field(method, "instructions");
                Object[] code = (Object[]) list.getClass().getMethod("toArray").invoke(list);
                if (EXECUTE.equals(field(method, "desc"))) body = code;
                if ("(Ljava/lang/Object;)V".equals(field(method, "desc")))
                    bridge = code.length == 5 && load(code[0], 0) && load(code[1], 1)
                            && opcode(code[2]) == 192 && TASK.equals(field(code[2], "desc"))
                            && call(code[3], name, "execute", EXECUTE) && opcode(code[4]) == 177;
            }
            return bridge && body != null ? literals(body) : null;
        } catch (IOException | ReflectiveOperationException unavailable) {
            return null;
        }
    }

    private static Object field(Object node, String name) throws ReflectiveOperationException {
        return node.getClass().getField(name).get(node);
    }

    private static int opcode(Object node) throws ReflectiveOperationException {
        return (Integer) node.getClass().getMethod("getOpcode").invoke(node);
    }

    private static boolean call(Object op, String owner, String name, String descriptor)
            throws ReflectiveOperationException {
        return owner.equals(field(op, "owner")) && name.equals(field(op, "name")) && descriptor.equals(field(op, "desc"));
    }

    private static boolean load(Object op, int slot) throws ReflectiveOperationException {
        return opcode(op) == 25 && field(op, "var").equals(slot); // ALOAD
    }

    private static boolean cast(Object op) throws ReflectiveOperationException {
        return opcode(op) == 192 && COMPILE.equals(field(op, "desc")); // CHECKCAST
    }

    private static List<String> literals(Object[] code) throws ReflectiveOperationException {
        List<String> result = new ArrayList<>();
        int i = 0, slot = 1;
        // The cast can be inline or assigned to a single local variable.
        if (code.length >= 3 && load(code[0], 1) && cast(code[1]) && opcode(code[2]) == 58) {
            slot = (Integer) field(code[2], "var");
            i = 3;
        }
        while (code.length - i >= 7 && load(code[i], slot)) {
            i++;
            if (cast(code[i])) i++;
            if (!call(code[i++], COMPILE, "getOptions", "()L" + OPTIONS + ";")
                    || !call(code[i++], OPTIONS, "getCompilerArgs", "()Ljava/util/List;")
                    || opcode(code[i]) != 18) return null; // LDC
            Object constant = field(code[i++], "cst");
            if (!(constant instanceof String)
                    || !call(code[i++], "java/util/List", "add", "(Ljava/lang/Object;)Z")
                    || opcode(code[i++]) != 87) return null; // POP
            result.add((String) constant);
        }
        return i == code.length - 1 && opcode(code[i]) == 177 ? result : null; // RETURN
    }
}
