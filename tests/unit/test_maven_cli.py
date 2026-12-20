"""All Maven executions must use one base without leaking operation-specific flags."""

import pytest

from jolink_runtime.launch.maven_cli import maven_command, maven_offline
from jolink_runtime.launch.maven_probe import PreparedMavenProbe


@pytest.mark.parametrize("value, expected", [
    ("-o -Pdev", True), ("--offline", True), ('-Dnote="not --offline here"', False),
    ("-Dflag=-o", False), ("--offline-extra", False), ("-Dname=中文", False),
])
def test_maven_offline_is_an_option_not_a_substring(monkeypatch, value, expected):
    monkeypatch.setenv("MAVEN_ARGS", value)
    assert maven_offline() is expected


@pytest.mark.parametrize("scope", ["runtime", "test"])
@pytest.mark.parametrize("mode", [None, "true", "post", "upstream"])
def test_maven_base_and_scope_survive_replay(tmp_path, scope, mode):
    root = tmp_path / "项目 build"
    prefix = ("/bin/sh", str(root / "mvnw"))
    repo = root / "local repo"
    probe = PreparedMavenProbe("demo:plugin:1:export-build-world", root / "private settings.xml",
                               root / "output", "impl", "1", "local", root / "real settings.xml")
    options = dict(repository=repo, offline=True, profiles=("dev", "second"))
    base = maven_command(prefix, root / "pom.xml", settings=probe.settings_file, **options)
    command = probe.reactor_command(prefix, root / "pom.xml", target=root / "app", scope=scope,
                                    main_class="demo.App", tests=("demo.ATest", "demo.BTest#selected"),
                                    source_files=("src/My Test.java",), test_plugins=(), native=mode, **options)
    assert command[:len(base)] == tuple(base)
    assert command[:2] == prefix
    for opt, arg in (("-f", root / "pom.xml"), ("-s", probe.settings_file), ("-P", "dev,second")):
        assert command.count(opt) == 1 and command[command.index(opt) + 1] == str(arg)
    assert command.count("--offline") == 1 and command.count(f"-Dmaven.repo.local={repo}") == 1
    assert f"-Djolink.probe.userSettings={probe.user_settings}" in command
    assert f"-Djolink.probe.scope={scope}" in command
    assert command[-1] == "demo:plugin:1:export-reactor-world"
    assert (probe.artifact_cache_argument in command) == (mode is None)
    assert (f"-Djolink.probe.nativeCompile={mode}" in command) == (mode is not None)
    for flag in ("-Dmaven.test.skip=false", "-DskipTests=false", "-Djolink.probe.testPlugins=",
                 "-Djolink.probe.testClasses=demo.ATest,demo.BTest#selected",
                 "-Djolink.probe.sourceFiles=src/My Test.java"):
        assert (flag in command) == (scope == "test")
    assert ("-Djolink.probe.mainClass=demo.App" in command) == (scope == "runtime")


@pytest.mark.parametrize("legacy", [True, False])
def test_private_plugin_repository_never_replaces_the_fallback(tmp_path, legacy):
    repo = tmp_path / "read only"
    private = tmp_path / "plugins"
    cmd = maven_command(("mvn",), tmp_path / "pom.xml", repository=repo,
                        plugin_repository={"plugins": private, "legacy": legacy})
    assert [x for x in cmd if x.startswith("-Dmaven.repo.local=")] == [f"-Dmaven.repo.local={private}"]
    assert ("-Daether.offline.protocols=file" in cmd) == legacy
    assert (f"-Dmaven.repo.local.tail={repo}" in cmd) != legacy
    assert "-P" not in cmd and "--offline" not in cmd and "-s" not in cmd
