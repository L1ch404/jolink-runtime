"""Policy for explicit Fast Test selections, shared by Surefire and Failsafe.

The lists classify *behavior*, not Maven versions. Missing a newly published option
is a descriptor-audit failure, not a reason to inspect plugin JARs on warm runs.
"""

# The caller selects tests. Discovery settings route them to the correct environment.
SELECTION = {
    "includes", "excludes", "includesFile", "excludesFile", "test", "it.test",
    "skip", "skipExec", "skipTests", "skipITs", "failIfNoTests",
    "failIfNoSpecifiedTests", "failIfNoSpecifiedTestsDeprecated",
}

RUNTIME = {
    "workingDirectory", "jvm", "jdkToolchain", "enableAssertions", "environmentVariables",
    "excludedEnvironmentVariables", "argLine", "systemProperties", "systemPropertyVariables",
    "systemPropertiesFile", "additionalClasspathElements", "groups", "excludedGroups",
    "includeJUnit5Engines", "excludeJUnit5Engines", "properties", "useModulePath",
    "useManifestOnlyJar", "useSystemClassLoader", "childDelegation",
}

# Accept these only with evidence from Maven, never by just dropping the XML.
RESOLVED = {
    "classpathDependencyExcludes": "excludedTestClasspath",
    "classpathDependencyScopeExclude": "excludedTestClasspath",
    "additionalClasspathDependencies": "additionalTestClasspath",
    "promoteUserPropertiesToSystemProperties": "userPropertiesPrivate",
}

# Fast Test uses one disposable process per execution group. Report deviations
# from native scheduling; the caller never requests fork debugging via this API.
DEVELOPMENT = {
    "parallel", "threadCount", "threadCountClasses", "threadCountMethods",
    "threadCountSuites", "perCoreThreadCount", "useUnlimitedThreads", "parallelOptimized",
    "forkCount", "forkMode", "reuseForks", "rerunFailingTestsCount", "skipAfterFailureCount",
    "testFailureIgnore", "parallelTestsTimeoutInSeconds", "parallelTestsTimeoutForcedInSeconds",
    "forkedProcessTimeoutInSeconds", "forkedProcessExitTimeoutInSeconds", "runOrder",
    "runOrderRandomSeed", "shutdown", "enableProcessChecker", "failOnFlakeCount",
    "runLastFailed", "runOrderStatisticsFileChecksum", "debugForkedProcess",
    "forkNode", "forkedProcessTimeoutExtensionContext",
}

REPORTING = {
    "summaryFile", "disableXmlReport", "printSummary", "redirectTestOutputToFile",
    "reportFormat", "reportsDirectory", "trimStackTrace", "useFile", "reportNameSuffix",
    "encoding", "consoleOutputReporter", "statelessTestsetReporter", "statelessTestsetInfoReporter",
    "enableOutErrElements", "enablePropertiesElement", "reportTestTimestamp",
    "stackTraceFilterPrefixes", "stackTraceMaxFrames", "tempDir",
}

# Discovery via the project's real classpath, not Maven artifact name heuristics.
PROVIDER_HINTS = {"junitArtifactName", "testNGArtifactName", "junitPlatformArtifactName"}

# These require a different source/output layout, a suite, or a provider lifecycle.
# Keep them visible to the audit, but don't claim the standalone Runner implements them.
NATIVE_ONLY = {
    "suiteXmlFiles", "objectFactory", "dependenciesToScan", "remoteRepositories",
    "classesDirectory", "testClassesDirectory", "testSourceDirectory", "basedir",
}

DIRECT = SELECTION | RUNTIME | DEVELOPMENT | REPORTING | PROVIDER_HINTS
