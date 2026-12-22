package net.jolink.runtime.test;

import java.io.BufferedReader;
import java.io.BufferedWriter;
import java.io.File;
import java.io.IOException;
import java.io.InputStreamReader;
import java.io.OutputStreamWriter;
import java.io.PrintWriter;
import java.io.StringWriter;
import java.io.StringReader;
import java.lang.reflect.Array;
import java.lang.reflect.Constructor;
import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Method;
import java.net.InetAddress;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.nio.charset.Charset;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.util.ArrayList;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.LinkedHashSet;
import java.util.Properties;

/** Isolated Java 8 runner for explicit JUnit and TestNG class and method selectors. */
public final class TestRunner {
    private static final int MAX_FAILURES = 8;
    private static final int MAX_TEXT = 8 * 1024;
    private static final Properties TEST_OPTIONS = new Properties();

    private static String[] optionValues(String name) {
        String value = TEST_OPTIONS.getProperty(name, "").trim();
        return value.isEmpty() ? new String[0] : value.split("\\s*,\\s*");
    }

    // One JVM per execution. Keep class declarations, not live listener instances.
    private static final List<Class<?>> JUNIT4_LISTENERS = new ArrayList<>();
    private static final List<Class<?>> TESTNG_LISTENERS = new ArrayList<>();

    private static Class<?> listenerType(String framework, String provider, String type,
                                         ClassLoader loader) throws ClassNotFoundException {
        if (provider.equals(framework)) return Class.forName(type, false, loader);
        if ("auto".equals(framework)) {
            try {
                return Class.forName(type, false, loader);
            } catch (ClassNotFoundException absent) {
                // Mixed classpaths need not contain every provider.
            }
        }
        return null;
    }

    private static void resolveListeners(String framework, ClassLoader loader) throws ClassNotFoundException {
        String[] names = optionValues("listeners");
        if (names.length == 0) return;
        Class<?> junit = listenerType(framework, "junit4", "org.junit.runner.notification.RunListener", loader);
        Class<?> testng = listenerType(framework, "testng", "org.testng.ITestNGListener", loader);
        Set<String> seen = new LinkedHashSet<>();
        for (String name : names) {
            if (!seen.add(name)) continue;
            Class<?> type = Class.forName(name, false, loader);
            boolean forJUnit = junit != null && junit.isAssignableFrom(type);
            boolean forTestNG = testng != null && testng.isAssignableFrom(type);
            if (!forJUnit && !forTestNG)
                throw new IllegalArgumentException("Invalid listener for " + framework + ": " + name);
            if (forJUnit) JUNIT4_LISTENERS.add(type);
            if (forTestNG) TESTNG_LISTENERS.add(type);
        }
    }

    private TestRunner() {
    }

    public static void main(String[] args) {
        Map<String, String> options = parse(args);
        String host = options.get("host");
        String portText = options.get("port");
        String token = options.get("token");
        String runId = options.get("run-id");
        String framework = options.get("framework");
        String selectorsFile = options.get("selectors-file");
        String classpathFile = options.get("classpath-file");
        if (host == null || portText == null || token == null
                || runId == null || framework == null
                || selectorsFile == null || classpathFile == null) {
            System.exit(2);
            return;
        }
        try (Socket socket = new Socket(
                InetAddress.getByName(host), Integer.parseInt(portText));
             BufferedWriter protocol = new BufferedWriter(
                     new OutputStreamWriter(
                             socket.getOutputStream(), StandardCharsets.UTF_8))) {
            emit(protocol, hello(token, runId));
            List<String> selectors = readSelectors(Paths.get(selectorsFile));
            if (options.containsKey("options-file")) {
                try (BufferedReader reader = Files.newBufferedReader(Paths.get(options.get("options-file")), StandardCharsets.UTF_8)) {
                    TEST_OPTIONS.load(reader);
                }
            }
            configureProjectClasspath(Paths.get(classpathFile));
            TEST_OPTIONS.setProperty("report_directory", Paths.get(classpathFile).toAbsolutePath()
                    .resolveSibling("test-output").toString());
            ClassLoader loader = ClassLoader.getSystemClassLoader();
            Thread.currentThread().setContextClassLoader(loader);
            resolveListeners(framework, loader);
            String order = options.get("run-order");
            Result result = runSelected(selectors, loader, framework, order);
            emit(protocol, resultJson(
                    token,
                    runId,
                    result.framework == null ? framework : result.framework,
                    result));
        } catch (Throwable error) {
            try {
                sendInfrastructureFailure(
                        host,
                        portText,
                        token,
                        runId,
                        error
                );
            } catch (Throwable ignored) {
                // Python also treats a missing terminal frame as infrastructure failure.
            }
            System.exit(2);
            return;
        }
        // User tests may leave non-daemon pools, schedulers, or SDK threads.
        // The Test Runner is disposable and must terminate after its protocol
        // terminal frame has been flushed and the socket has been closed.
        System.exit(0);
    }

    private static Result runSelected(List<String> selectors, ClassLoader loader,
            String framework, String order) throws Exception {
        if ("alphabetical".equals(order) || "reversealphabetical".equals(order)) {
            Map<String, List<String>> classes = new java.util.TreeMap<String, List<String>>(
                    "reversealphabetical".equals(order)
                        ? Collections.reverseOrder() : java.util.Comparator.naturalOrder());
            for (String selector : selectors) {
                classes.computeIfAbsent(Selector.parse(selector).className,
                        key -> new ArrayList<String>()).add(selector);
            }
            boolean allTestNG = "testng".equals(framework);
            if ("auto".equals(framework)) {
                allTestNG = true;
                for (String selector : selectors) {
                    allTestNG &= "testng".equals(selectorFramework(selector, loader));
                }
            }
            if (allTestNG) {
                List<String> ordered = new ArrayList<String>();
                for (List<String> group : classes.values()) ordered.addAll(group);
                return runTestNG(ordered, loader);
            }
            // Discovery selector order is not an execution-order guarantee in
            // JUnit Platform. Execute each class group, retaining method selectors.
            Result total = new Result();
            total.framework = framework;
            for (List<String> group : classes.values()) {
                total.merge(runSelected(group, loader, framework, ""));
            }
            return total;
        }
        if ("junit3".equals(framework)) return runJUnit3(selectors, loader);
        if ("junit4".equals(framework)) return runJUnit4(selectors, loader);
        if ("junit5".equals(framework)) return runJUnit5(selectors, loader);
        if ("testng".equals(framework)) return runTestNG(selectors, loader);
        if ("auto".equals(framework)) return runAuto(selectors, loader);
        throw new IllegalArgumentException("Unsupported test framework.");
    }

    private static Result runJUnit3(List<String> selectors, ClassLoader loader) throws Exception {
        if (optionValues("groups").length != 0 || optionValues("excluded_groups").length != 0)
            throw new IllegalArgumentException("JUnit 3 does not support JUnit category filters.");
        Class<?> test = Class.forName("junit.framework.Test", true, loader);
        Class<?> suite = Class.forName("junit.framework.TestSuite", true, loader);
        Class<?> results = Class.forName("junit.framework.TestResult", true, loader);
        Class<?> problems = Class.forName("junit.framework.TestFailure", true, loader);
        Object out = results.getConstructor().newInstance();
        long start = System.nanoTime();
        for (String selector : selectors) {
            Selector parsed = Selector.parse(selector);
            Class<?> cls = Class.forName(parsed.className, false, loader);
            Object instance;
            if (parsed.methodName != null) {
                Method method = cls.getMethod(parsed.methodName);
                if (!Class.forName("junit.framework.TestCase", false, loader).isAssignableFrom(cls)
                        || !parsed.methodName.startsWith("test") || method.getReturnType() != Void.TYPE)
                    throw new IllegalArgumentException("Not a selectable JUnit 3 test method: " + selector);
                instance = suite.getMethod("createTest", Class.class, String.class).invoke(null, cls, parsed.methodName);
            } else {
                Method factory = legacySuite(cls);
                if (factory != null && !java.lang.reflect.Modifier.isStatic(factory.getModifiers()))
                    throw new IllegalArgumentException("JUnit 3 suite() must be static: " + selector);
                instance = factory == null ? suite.getConstructor(Class.class).newInstance(cls) : factory.invoke(null);
            }
            test.getMethod("run", results).invoke(test.cast(instance), out);
        }
        Result total = new Result();
        total.framework = "junit3";
        total.tests = number(out, "runCount");
        total.failed = total.failedTests = number(out, "failureCount") + number(out, "errorCount");
        total.passed = Math.max(0, total.tests - total.failed);
        total.durationMs = (System.nanoTime() - start) / 1_000_000;
        for (String group : new String[]{"failures", "errors"}) {
            java.util.Enumeration<?> entries = (java.util.Enumeration<?>) results.getMethod(group).invoke(out);
            while (entries.hasMoreElements() && total.failures.size() < MAX_FAILURES) {
                Object item = entries.nextElement();
                total.addFailure(failure(String.valueOf(problems.getMethod("failedTest").invoke(item)),
                        (Throwable) problems.getMethod("thrownException").invoke(item)));
            }
        }
        return total;
    }

    private static Method legacySuite(Class<?> cls) {
        try {
            return cls.getMethod("suite");
        } catch (NoSuchMethodException absent) {
            return null;
        }
    }

    private static Result runJUnit4(
            List<String> selectors, ClassLoader loader) throws Exception {
        Class<?> requestType = Class.forName(
                "org.junit.runner.Request", true, loader);
        Class<?> coreType = Class.forName(
                "org.junit.runner.JUnitCore", true, loader);
        Object core = coreType.getConstructor().newInstance();
        for (Class<?> registered : JUNIT4_LISTENERS) {
            Class<?> type = Class.forName("org.junit.runner.notification.RunListener", true, loader);
            Object listener = registered.getConstructor().newInstance();
            coreType.getMethod("addListener", type).invoke(core, listener);
        }
        Method run = coreType.getMethod("run", requestType);
        Method classRequest = requestType.getMethod("aClass", Class.class);
        Method methodRequest = requestType.getMethod(
                "method", Class.class, String.class);
        Result total = new Result();
        total.framework = "junit4";
        for (String selector : selectors) {
            Selector parsed = Selector.parse(selector);
            Class<?> testClass = Class.forName(parsed.className, false, loader);
            Object request = parsed.methodName == null
                    ? classRequest.invoke(null, testClass)
                    : methodRequest.invoke(null, testClass, parsed.methodName);
            for (String option : new String[] {"groups", "excluded_groups"}) {
                String[] names = optionValues(option);
                if (names.length == 0) continue;
                Class<?>[] categories = new Class<?>[names.length];
                for (int i = 0; i < names.length; i++) categories[i] = Class.forName(names[i], true, loader);
                Class<?> categoryFilter = Class.forName("org.junit.experimental.categories.Categories$CategoryFilter", true, loader);
                Object filter = categoryFilter.getMethod("groups".equals(option) ? "include" : "exclude", Class[].class)
                    .invoke(null, (Object) categories);
                request = requestType.getMethod("filterWith", Class.forName("org.junit.runner.manipulation.Filter", true, loader))
                    .invoke(request, filter);
            }
            Object result = run.invoke(core, request);
            long runCount = number(result, "getRunCount");
            long failureCount = number(result, "getFailureCount");
            long ignoreCount = number(result, "getIgnoreCount");
            long assumptionCount = optionalNumber(
                    result, "getAssumptionFailureCount");
            total.tests += runCount + ignoreCount;
            total.failed += failureCount;
            total.failedTests += failureCount;
            total.skipped += ignoreCount + assumptionCount;
            total.passed += Math.max(
                    0, runCount - failureCount - assumptionCount);
            total.durationMs += number(result, "getRunTime");
            @SuppressWarnings("unchecked")
            List<Object> failures = (List<Object>) result.getClass()
                    .getMethod("getFailures").invoke(result);
            for (Object failure : failures) {
                total.addFailure(failure(
                        String.valueOf(failure.getClass()
                                .getMethod("getTestHeader").invoke(failure)),
                        (Throwable) failure.getClass()
                                .getMethod("getException").invoke(failure)));
            }
        }
        return total;
    }

    private static Result runJUnit5(
            List<String> selectors, ClassLoader loader) throws Exception {
        Class<?> builderType = Class.forName(
                "org.junit.platform.launcher.core.LauncherDiscoveryRequestBuilder",
                true, loader);
        Class<?> selectorsType = Class.forName(
                "org.junit.platform.engine.discovery.DiscoverySelectors",
                true, loader);
        Class<?> selectorType = Class.forName(
                "org.junit.platform.engine.DiscoverySelector", true, loader);
        Object builder = builderType.getMethod("request").invoke(null);
        Object selectorArray = Array.newInstance(selectorType, selectors.size());
        for (int index = 0; index < selectors.size(); index++) {
            Selector parsed = Selector.parse(selectors.get(index));
            Object selector = parsed.methodName == null
                    ? selectorsType.getMethod("selectClass", String.class)
                            .invoke(null, parsed.className)
                    : selectorsType.getMethod("selectMethod", String.class)
                            .invoke(null, junit5MethodSelector(parsed, loader));
            Array.set(selectorArray, index, selector);
        }
        builderType.getMethod("selectors", selectorArray.getClass())
                .invoke(builder, selectorArray);
        Properties configuration = new Properties();
        configuration.load(new StringReader(TEST_OPTIONS.getProperty("configuration_parameters", "")));
        if (!configuration.isEmpty()) {
            Map<String, String> parameters = new LinkedHashMap<>();
            for (String key : configuration.stringPropertyNames()) parameters.put(key, configuration.getProperty(key));
            builderType.getMethod("configurationParameters", Map.class).invoke(builder, parameters);
        }
        List<Object> filters = new ArrayList<>();
        for (String[] option : new String[][] {
                {"groups", "TagFilter", "includeTags"}, {"excluded_groups", "TagFilter", "excludeTags"},
                {"include_engines", "EngineFilter", "includeEngines"}, {"exclude_engines", "EngineFilter", "excludeEngines"}}) {
            String[] values = optionValues(option[0]);
            if (values.length > 0) filters.add(Class.forName("org.junit.platform.launcher." + option[1], true, loader)
                .getMethod(option[2], String[].class).invoke(null, (Object) values));
        }
        if (!filters.isEmpty()) {
            Object array = Array.newInstance(Class.forName("org.junit.platform.engine.Filter", true, loader), filters.size());
            for (int i = 0; i < filters.size(); i++) Array.set(array, i, filters.get(i));
            builderType.getMethod("filters", array.getClass()).invoke(builder, array);
        }
        Object request = builderType.getMethod("build").invoke(builder);

        Class<?> listenerType = Class.forName(
                "org.junit.platform.launcher.listeners.SummaryGeneratingListener",
                true, loader);
        Object listener = listenerType.getConstructor().newInstance();
        Class<?> listenerInterface = Class.forName(
                "org.junit.platform.launcher.TestExecutionListener", true, loader);
        Object listenerArray = Array.newInstance(listenerInterface, 1);
        Array.set(listenerArray, 0, listener);
        Class<?> launcherType = Class.forName(
                "org.junit.platform.launcher.Launcher", true, loader);
        Object launcher = Class.forName(
                "org.junit.platform.launcher.core.LauncherFactory", true, loader)
                .getMethod("create").invoke(null);
        launcherType.getMethod(
                "registerTestExecutionListeners", listenerArray.getClass())
                .invoke(launcher, listenerArray);
        Method execute = findExecute(launcherType, request.getClass());
        if (execute.getParameterTypes().length == 1) {
            execute.invoke(launcher, request);
        } else {
            execute.invoke(
                    launcher,
                    request,
                    Array.newInstance(listenerInterface, 0));
        }

        Object summary = listenerType.getMethod("getSummary").invoke(listener);
        Class<?> summaryType = Class.forName(
                "org.junit.platform.launcher.listeners.TestExecutionSummary",
                true, loader);
        Result result = new Result();
        result.framework = "junit5";
        result.tests = number(summaryType, summary, "getTestsFoundCount");
        result.passed = number(summaryType, summary, "getTestsSucceededCount");
        result.failedTests = number(
                summaryType, summary, "getTestsFailedCount");
        result.failedContainers = number(
                summaryType, summary, "getContainersFailedCount");
        result.failed = number(summaryType, summary, "getTotalFailureCount");
        result.skipped = number(summaryType, summary, "getTestsSkippedCount")
                + number(summaryType, summary, "getTestsAbortedCount");
        long started = number(summaryType, summary, "getTimeStarted");
        long finished = number(summaryType, summary, "getTimeFinished");
        result.durationMs = Math.max(0, finished - started);
        @SuppressWarnings("unchecked")
        List<Object> failures = (List<Object>) summaryType
                .getMethod("getFailures").invoke(summary);
        Class<?> failureType = Class.forName(
                "org.junit.platform.launcher.listeners.TestExecutionSummary$Failure",
                true, loader);
        Class<?> identifierType = Class.forName(
                "org.junit.platform.launcher.TestIdentifier", true, loader);
        for (Object item : failures) {
            Object identifier = failureType
                    .getMethod("getTestIdentifier").invoke(item);
            String name = String.valueOf(identifierType
                    .getMethod("getDisplayName").invoke(identifier));
            Throwable error = (Throwable) failureType
                    .getMethod("getException").invoke(item);
            result.addFailure(failure(name, error));
        }
        return result;
    }

    private static String junit5MethodSelector(
            Selector selector, ClassLoader loader) throws Exception {
        Class<?> type = Class.forName(selector.className, false, loader);
        List<Method> matches = new ArrayList<Method>();
        for (Method method : type.getDeclaredMethods()) {
            if (selector.methodName.equals(method.getName())) {
                matches.add(method);
            }
        }
        if (matches.size() > 1) {
            throw new IllegalArgumentException(
                    "An overloaded JUnit 5 method requires a signature selector.");
        }
        if (matches.size() != 1
                || matches.get(0).getParameterTypes().length == 0) {
            return selector.className + "#" + selector.methodName;
        }
        StringBuilder value = new StringBuilder(selector.className)
                .append('#').append(selector.methodName).append('(');
        Class<?>[] parameters = matches.get(0).getParameterTypes();
        for (int index = 0; index < parameters.length; index++) {
            if (index > 0) {
                value.append(',');
            }
            value.append(parameters[index].getTypeName());
        }
        return value.append(')').toString();
    }

    private static Result runAuto(
            List<String> selectors, ClassLoader loader) throws Exception {
        List<String> junit3 = new ArrayList<String>();
        List<String> junit4 = new ArrayList<String>();
        List<String> junit5 = new ArrayList<String>();
        List<String> testng = new ArrayList<String>();
        for (String selector : selectors) {
            String framework = selectorFramework(selector, loader);
            if ("junit3".equals(framework)) {
                junit3.add(selector);
            } else if ("junit4".equals(framework)) {
                junit4.add(selector);
            } else if ("junit5".equals(framework)) {
                junit5.add(selector);
            } else if ("testng".equals(framework)) {
                testng.add(selector);
            } else {
                throw new IllegalArgumentException(
                        "The selected test framework is ambiguous or unsupported.");
            }
        }
        Result total = new Result();
        if (!junit3.isEmpty()) total.merge(runJUnit3(junit3, loader));
        if (!junit4.isEmpty()) {
            total.merge(runJUnit4(junit4, loader));
        }
        if (!junit5.isEmpty()) {
            total.merge(runJUnit5(junit5, loader));
        }
        if (!testng.isEmpty()) {
            total.merge(runTestNG(testng, loader));
        }
        int frameworkCount = (!junit3.isEmpty() ? 1 : 0) + (!junit4.isEmpty() ? 1 : 0)
                + (!junit5.isEmpty() ? 1 : 0)
                + (!testng.isEmpty() ? 1 : 0);
        total.framework = frameworkCount > 1
                ? "mixed"
                : !junit5.isEmpty() ? "junit5"
                : !testng.isEmpty() ? "testng" : !junit3.isEmpty() ? "junit3" : "junit4";
        return total;
    }

    private static Result runTestNG(
            List<String> selectors, ClassLoader loader) throws Exception {
        Class<?> testngType = Class.forName("org.testng.TestNG", true, loader);
        Class<?> suiteType = Class.forName(
                "org.testng.xml.XmlSuite", true, loader);
        Class<?> testType = Class.forName(
                "org.testng.xml.XmlTest", true, loader);
        Class<?> classType = Class.forName(
                "org.testng.xml.XmlClass", true, loader);
        Class<?> includeType = Class.forName(
                "org.testng.xml.XmlInclude", true, loader);
        Object suite = suiteType.getConstructor().newInstance();
        suiteType.getMethod("setName", String.class)
                .invoke(suite, "joLink Fast Test");
        Object test = testType.getConstructor(suiteType).newInstance(suite);
        testType.getMethod("setName", String.class)
                .invoke(test, "explicit selectors");
        // TestNG's XML API used a String before changing to Boolean. Preserve
        // the requested class order through the API the project actually ships.
        try {
            testType.getMethod("setPreserveOrder", Boolean.class).invoke(test, Boolean.TRUE);
        } catch (NoSuchMethodException legacy) {
            testType.getMethod("setPreserveOrder", String.class).invoke(test, "true");
        }

        Map<String, Set<String>> selected =
                new LinkedHashMap<String, Set<String>>();
        Set<String> wholeClasses = new LinkedHashSet<String>();
        for (String raw : selectors) {
            Selector selector = Selector.parse(raw);
            selected.computeIfAbsent(selector.className, key -> new LinkedHashSet<String>());
            if (selector.methodName == null) {
                wholeClasses.add(selector.className);
            } else {
                Set<String> methods = selected.get(selector.className);
                if (methods == null) {
                    methods = new LinkedHashSet<String>();
                    selected.put(selector.className, methods);
                }
                methods.add(selector.methodName);
            }
        }
        for (String className : wholeClasses) {
            selected.put(className, Collections.<String>emptySet());
        }
        List<Object> classes = new ArrayList<Object>();
        for (Map.Entry<String, Set<String>> item : selected.entrySet()) {
            Class<?> selectedClass = Class.forName(
                    item.getKey(), false, loader);
            Object xmlClass = classType.getConstructor(Class.class)
                    .newInstance(selectedClass);
            if (!item.getValue().isEmpty()) {
                List<Object> includes = new ArrayList<Object>();
                for (String method : item.getValue()) {
                    includes.add(includeType.getConstructor(String.class)
                            .newInstance(method));
                }
                classType.getMethod("setIncludedMethods", List.class)
                        .invoke(xmlClass, includes);
            }
            classes.add(xmlClass);
        }
        testType.getMethod("setXmlClasses", List.class).invoke(test, classes);

        Object listener = Class.forName(
                "org.testng.TestListenerAdapter", true, loader)
                .getConstructor().newInstance();
        Object testng = testngType.getConstructor().newInstance();
        if (TEST_OPTIONS.containsKey("groups")) testngType.getMethod("setGroups", String.class)
            .invoke(testng, TEST_OPTIONS.getProperty("groups"));
        if (TEST_OPTIONS.containsKey("excluded_groups")) testngType.getMethod("setExcludedGroups", String.class)
            .invoke(testng, TEST_OPTIONS.getProperty("excluded_groups"));
        // Keep reports in the attempt, not in the user's working directory.
        testngType.getMethod("setOutputDirectory", String.class).invoke(testng, TEST_OPTIONS.getProperty("report_directory"));
        testngType.getMethod("setUseDefaultListeners", boolean.class)
                .invoke(testng, Boolean.parseBoolean(TEST_OPTIONS.getProperty("use_default_listeners")));
        // TestNG dispatches every listener interface itself, including early
        // annotation transformers. Keep joLink's result collector independent.
        if (!TESTNG_LISTENERS.isEmpty())
            testngType.getMethod("setListenerClasses", List.class).invoke(testng, TESTNG_LISTENERS);
        testngType.getMethod("addListener", Object.class)
                .invoke(testng, listener);
        testngType.getMethod("setXmlSuites", List.class)
                .invoke(testng, Collections.singletonList(suite));
        long started = System.currentTimeMillis();
        testngType.getMethod("run").invoke(testng);

        Class<?> listenerType = listener.getClass();
        @SuppressWarnings("unchecked")
        List<Object> passed = (List<Object>) listenerType
                .getMethod("getPassedTests").invoke(listener);
        @SuppressWarnings("unchecked")
        List<Object> failed = (List<Object>) listenerType
                .getMethod("getFailedTests").invoke(listener);
        @SuppressWarnings("unchecked")
        List<Object> skipped = (List<Object>) listenerType
                .getMethod("getSkippedTests").invoke(listener);
        @SuppressWarnings("unchecked")
        List<Object> partial = (List<Object>) listenerType
                .getMethod("getFailedButWithinSuccessPercentageTests")
                .invoke(listener);
        @SuppressWarnings("unchecked")
        List<Object> configurationFailures = (List<Object>) listenerType
                .getMethod("getConfigurationFailures").invoke(listener);
        Result result = new Result();
        result.framework = "testng";
        result.tests = passed.size() + failed.size() + skipped.size()
                + partial.size();
        result.passed = passed.size();
        result.failedTests = failed.size() + partial.size();
        result.failedContainers = configurationFailures.size();
        result.failed = result.failedTests + result.failedContainers;
        result.skipped = skipped.size();
        result.durationMs = Math.max(
                0, System.currentTimeMillis() - started);
        Class<?> testResultType = Class.forName(
                "org.testng.ITestResult", true, loader);
        for (Object item : failed) {
            result.addFailure(testNgFailure(item, testResultType));
        }
        for (Object item : partial) {
            result.addFailure(testNgFailure(item, testResultType));
        }
        for (Object item : configurationFailures) {
            result.addFailure(testNgFailure(item, testResultType));
        }
        return result;
    }

    private static Failure testNgFailure(Object item, Class<?> resultType)
            throws Exception {
        String name = String.valueOf(
                resultType.getMethod("getName").invoke(item));
        Throwable error = (Throwable) resultType
                .getMethod("getThrowable").invoke(item);
        if (error == null) {
            error = new AssertionError("TestNG reported a failure without a cause.");
        }
        return failure(name, error);
    }

    private static String selectorFramework(
            String raw, ClassLoader loader) throws Exception {
        Selector selector = Selector.parse(raw);
        Class<?> type = Class.forName(selector.className, false, loader);
        Set<String> frameworks = new LinkedHashSet<String>();
        for (java.lang.annotation.Annotation annotation : type.getAnnotations()) {
            recordFramework(
                    annotation.annotationType(),
                    frameworks,
                    new LinkedHashSet<Class<?>>(),
                    0);
        }
        recordMethodFrameworks(
                type, selector.methodName, frameworks,
                new LinkedHashSet<Class<?>>());
        if (selector.methodName == null) {
            // A Jupiter container may have only @Nested children, no test methods.
            for (Class<?> nested : type.getDeclaredClasses()) {
                for (java.lang.annotation.Annotation annotation : nested.getAnnotations()) {
                    if ("org.junit.jupiter.api.Nested".equals(annotation.annotationType().getName())) {
                        frameworks.add("junit5");
                    }
                }
            }
        }
        if (frameworks.isEmpty()) {
            try {
                Class<?> legacy = Class.forName("junit.framework.Test", false, loader);
                Method factory = legacySuite(type);
                if (legacy.isAssignableFrom(type) || (factory != null && java.lang.reflect.Modifier.isStatic(factory.getModifiers())
                        && legacy.isAssignableFrom(factory.getReturnType()))) {
                    try { Class.forName("org.junit.runner.JUnitCore", false, loader); return "junit4"; }
                    catch (ClassNotFoundException absent) { return "junit3"; }
                }
            } catch (ClassNotFoundException absent) { /* Not a JUnit 3/4 classpath. */ }
        }
        if (frameworks.size() != 1) {
            return "unknown";
        }
        return frameworks.iterator().next();
    }

    private static boolean recordMethodFrameworks(
            Class<?> type,
            String methodName,
            Set<String> frameworks,
            Set<Class<?>> visitedTypes) {
        if (type == null || type == Object.class || !visitedTypes.add(type)) {
            return false;
        }
        boolean namedDeclarationFound = false;
        for (Method method : type.getDeclaredMethods()) {
            if (methodName != null && !methodName.equals(method.getName())) {
                continue;
            }
            namedDeclarationFound = true;
            for (java.lang.annotation.Annotation annotation
                    : method.getAnnotations()) {
                recordFramework(
                        annotation.annotationType(),
                        frameworks,
                        new LinkedHashSet<Class<?>>(),
                        0);
            }
        }
        // A declaration on the most-derived class shadows inherited methods
        // with the same public selector name, even when it is not a test.
        if (methodName != null && namedDeclarationFound) {
            return true;
        }
        for (Class<?> contract : type.getInterfaces()) {
            if (recordMethodFrameworks(
                    contract, methodName, frameworks, visitedTypes)
                    && methodName != null) {
                return true;
            }
        }
        boolean inherited = recordMethodFrameworks(
                type.getSuperclass(), methodName, frameworks, visitedTypes);
        return namedDeclarationFound || inherited;
    }

    private static void recordFramework(
            Class<?> annotationType,
            Set<String> frameworks,
            Set<Class<?>> visited,
            int depth) {
        if (!visited.add(annotationType) || depth > 8) {
            return;
        }
        String annotation = annotationType.getName();
        if ("org.junit.Test".equals(annotation)
                || "org.junit.runner.RunWith".equals(annotation)) {
            frameworks.add("junit4");
        }
        // Use Platform's test marker, including composed tests/templates/factories.
        // Extensions and lifecycle annotations do not choose a test framework.
        if ("org.junit.platform.commons.annotation.Testable".equals(annotation)
                || "org.junit.jupiter.api.Nested".equals(annotation)) {
            frameworks.add("junit5");
        }
        if (annotation.startsWith("org.testng.annotations.")) {
            frameworks.add("testng");
        }
        if (annotation.startsWith("java.lang.annotation.")) {
            return;
        }
        for (java.lang.annotation.Annotation meta
                : annotationType.getAnnotations()) {
            recordFramework(
                    meta.annotationType(), frameworks, visited, depth + 1);
        }
    }

    private static Method findExecute(Class<?> launcherType, Class<?> requestType)
            throws NoSuchMethodException {
        for (Method method : launcherType.getMethods()) {
            if ("execute".equals(method.getName())
                    && method.getParameterTypes().length >= 1
                    && method.getParameterTypes()[0].isAssignableFrom(requestType)) {
                return method;
            }
        }
        throw new NoSuchMethodException("JUnit Platform Launcher.execute");
    }

    private static long number(Object target, String method) throws Exception {
        return ((Number) target.getClass().getMethod(method).invoke(target))
                .longValue();
    }

    private static long optionalNumber(Object target, String method)
            throws Exception {
        try {
            return number(target, method);
        } catch (NoSuchMethodException ignored) {
            return 0;
        }
    }

    private static long number(
            Class<?> api, Object target, String method) throws Exception {
        return ((Number) api.getMethod(method).invoke(target)).longValue();
    }

    private static Failure failure(String test, Throwable error) {
        StringWriter trace = new StringWriter();
        error.printStackTrace(new PrintWriter(trace));
        return new Failure(
                test,
                error.getClass().getName(),
                bounded(error.getMessage()),
                bounded(trace.toString())
        );
    }

    private static List<String> readSelectors(Path path) throws IOException {
        List<String> selectors = new ArrayList<String>();
        try (BufferedReader reader = Files.newBufferedReader(
                path, StandardCharsets.UTF_8)) {
            for (String line; (line = reader.readLine()) != null;) {
                String value = line.trim();
                if (!value.isEmpty()) {
                    Selector.parse(value);
                    selectors.add(value);
                }
            }
        }
        if (selectors.isEmpty() || selectors.size() > 64) {
            throw new IllegalArgumentException("Invalid test selector count.");
        }
        return selectors;
    }

    private static void configureProjectClasspath(Path path)
            throws IOException {
        List<String> entries = new ArrayList<String>();
        try (BufferedReader reader = Files.newBufferedReader(
                path, StandardCharsets.UTF_8)) {
            for (String line; (line = reader.readLine()) != null;) {
                if (line.isEmpty()) {
                    continue;
                }
                Path entry = Paths.get(line).toAbsolutePath().normalize();
                // Match the Java launcher's classpath semantics: absent optional
                // outputs are harmless until an actual class is required.
                entries.add(entry.toString());
                if (entries.size() > 4096) {
                    throw new IOException("Test classpath has too many entries.");
                }
            }
        }
        if (entries.isEmpty()) {
            throw new IOException("Test classpath is empty.");
        }
        System.setProperty("java.class.path", String.join(
                File.pathSeparator, entries));
    }

    private static Map<String, String> parse(String[] args) {
        Map<String, String> values = new LinkedHashMap<String, String>();
        for (int index = 0; index + 1 < args.length; index += 2) {
            if (!args[index].startsWith("--")) {
                return new LinkedHashMap<String, String>();
            }
            values.put(args[index].substring(2), args[index + 1]);
        }
        return values;
    }

    private static void sendInfrastructureFailure(
            String host,
            String portText,
            String token,
            String runId,
            Throwable error) throws IOException {
        if (host == null || portText == null || token == null || runId == null) {
            return;
        }
        error = rootCause(error);
        try (Socket socket = new Socket(
                InetAddress.getByName(host), Integer.parseInt(portText));
             BufferedWriter protocol = new BufferedWriter(
                     new OutputStreamWriter(
                             socket.getOutputStream(), StandardCharsets.UTF_8))) {
            emit(protocol, "{\"event\":\"infrastructure_failed\","
                    + "\"token\":" + json(token) + ","
                    + "\"test_run_id\":" + json(runId) + ","
                    + "\"error_type\":" + json(error.getClass().getName()) + ","
                    + "\"message\":" + json(bounded(error.getMessage())) + "}");
        }
    }

    private static Throwable rootCause(Throwable error) {
        Throwable current = error;
        Set<Throwable> seen = new LinkedHashSet<Throwable>();
        while (current != null && seen.add(current)) {
            Throwable next = current instanceof InvocationTargetException
                    ? ((InvocationTargetException) current).getTargetException()
                    : current.getCause();
            if (next == null || next == current) {
                return current;
            }
            current = next;
        }
        return current == null ? error : current;
    }

    private static String hello(String token, String runId) {
        return "{\"event\":\"runner_ready\",\"token\":" + json(token)
                + ",\"test_run_id\":" + json(runId)
                + ",\"java_home\":" + json(System.getProperty("java.home"))
                + ",\"java_version\":" + json(System.getProperty("java.version"))
                + ",\"output_encoding\":" + json(outputEncoding()) + "}";
    }

    private static String outputEncoding() {
        try {
            // Newer JDKs expose the actual PrintStream encoding; keep Java 8 bytecode.
            return ((Charset) java.io.PrintStream.class.getMethod("charset").invoke(System.out)).name();
        } catch (ReflectiveOperationException unavailableOnOlderJdk) {
            return System.getProperty("sun.stdout.encoding", Charset.defaultCharset().name());
        }
    }

    private static String resultJson(
            String token,
            String runId,
            String framework,
            Result result) {
        StringBuilder out = new StringBuilder(2048);
        out.append("{\"event\":\"run_finished\",\"token\":")
                .append(json(token))
                .append(",\"test_run_id\":").append(json(runId))
                .append(",\"framework\":").append(json(framework))
                .append(",\"tests\":").append(result.tests)
                .append(",\"passed_count\":").append(result.passed)
                .append(",\"failed_count\":").append(result.failed)
                .append(",\"failed_test_count\":").append(result.failedTests)
                .append(",\"failed_container_count\":")
                .append(result.failedContainers)
                .append(",\"skipped_count\":").append(result.skipped)
                .append(",\"duration_ms\":").append(result.durationMs)
                .append(",\"passed\":").append(result.failed == 0)
                .append(",\"failures\":[");
        for (int index = 0; index < result.failures.size(); index++) {
            if (index > 0) {
                out.append(',');
            }
            Failure failure = result.failures.get(index);
            out.append("{\"test\":").append(json(failure.test))
                    .append(",\"exception\":").append(json(failure.exception))
                    .append(",\"message\":").append(json(failure.message))
                    .append(",\"trace\":").append(json(failure.trace))
                    .append('}');
        }
        return out.append("]}").toString();
    }

    private static void emit(BufferedWriter protocol, String frame)
            throws IOException {
        protocol.write(frame);
        protocol.newLine();
        protocol.flush();
    }

    private static String bounded(String value) {
        if (value == null) {
            return "";
        }
        return value.length() <= MAX_TEXT
                ? value : value.substring(0, MAX_TEXT);
    }

    private static String json(String value) {
        StringBuilder result = new StringBuilder("\"");
        for (int index = 0; index < value.length(); index++) {
            char character = value.charAt(index);
            switch (character) {
                case '\\': result.append("\\\\"); break;
                case '"': result.append("\\\""); break;
                case '\n': result.append("\\n"); break;
                case '\r': result.append("\\r"); break;
                case '\t': result.append("\\t"); break;
                default:
                    if (character < 0x20) {
                        result.append(String.format("\\u%04x", (int) character));
                    } else {
                        result.append(character);
                    }
            }
        }
        return result.append('"').toString();
    }

    private static final class Selector {
        final String className;
        final String methodName;

        Selector(String className, String methodName) {
            this.className = className;
            this.methodName = methodName;
        }

        static Selector parse(String raw) {
            int marker = raw.indexOf('#');
            String className = marker < 0 ? raw : raw.substring(0, marker);
            String methodName = marker < 0 ? null : raw.substring(marker + 1);
            if (!className.matches("[A-Za-z_$][A-Za-z0-9_$.]*")
                    || (methodName != null
                    && !methodName.matches("[A-Za-z_$][A-Za-z0-9_$]*"))) {
                throw new IllegalArgumentException("Invalid test selector.");
            }
            return new Selector(className, methodName);
        }
    }

    private static final class Result {
        String framework;
        long tests;
        long passed;
        long failed;
        long failedTests;
        long failedContainers;
        long skipped;
        long durationMs;
        final List<Failure> failures = new ArrayList<Failure>();

        void addFailure(Failure failure) {
            if (failures.size() < MAX_FAILURES) {
                failures.add(failure);
            }
        }

        void merge(Result other) {
            tests += other.tests;
            passed += other.passed;
            failed += other.failed;
            failedTests += other.failedTests;
            failedContainers += other.failedContainers;
            skipped += other.skipped;
            durationMs += other.durationMs;
            for (Failure failure : other.failures) {
                addFailure(failure);
            }
        }
    }

    private static final class Failure {
        final String test;
        final String exception;
        final String message;
        final String trace;

        Failure(String test, String exception, String message, String trace) {
            this.test = test;
            this.exception = exception;
            this.message = message;
            this.trace = trace;
        }
    }
}
