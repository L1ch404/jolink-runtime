"""Build selection participates in cache identity; runtime-only choices do not."""

import copy
import os
import shutil
from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_build_configuration import model as shared_model
from test_fast_test_model_identity import active_project
from test_project_launch_jdk import Context
from test_project_launch_jdk import cached_launch as shared_cached_launch

from jolink_runtime.launch.contracts import JvmLaunchPlan
from jolink_runtime.launch.fast_test_manager import FastTestManager
from jolink_runtime.launch.idea_environment import (
    IdeaBuildPreferences,
    IdeaEnvironmentImporter,
    build_preferences_key,
)
from jolink_runtime.launch.jdt_launch_service import JdtLaunchService
from jolink_runtime.launch.build_environment import apply_build_preferences
from jolink_runtime.launch.compile_observation import observe
from jolink_runtime.launch.configuration_inputs import build_configuration_stamps, environment_input_stamps

model = shared_model
cached_launch = shared_cached_launch


def baseline():
    return {
        "custom_maven_home": "maven-A", "user_settings_file": "settings-A.xml",
        "local_repository": "repository-A", "active_profiles": ["A"],
        "maven_runner_jdk_name": "build", "project_jdk_name": "runtime",
        "jdk_homes_by_name": {"build": ["jdk-build-A"], "runtime": ["jdk-runtime-A"]},
    }


def save(model, kind, preferences, system="maven"):
    if kind == "test":
        model.fast.save(replace(model.world, build_system=system, build_preferences=preferences), model.toolchain)
    else:
        model.launch.save(
            project_root=model.root, intent=model.intent, build_system=system, build_offline=True,
            build_jdk=model.toolchain, runtime_jdk=model.toolchain, module_output=model.world.main_output,
            generation_input_roots=(), resource_source_roots=(), jdt_plan=model.plan,
            jvm_plan=JvmLaunchPlan(java_executable=model.toolchain.java_executable,
                                  classpath=(), main_class="App", working_directory=model.root),
            build_preferences=preferences,
        )


def load(model, kind, preferences, system="maven"):
    if kind == "test":
        return model.fast.load(model.root, system, build_preferences=preferences)
    return model.launch.load(project_root=model.root, intent=model.intent, build_system=system,
                             ready_port=0, startup_wait_timeout_seconds=1, build_preferences=preferences)


@pytest.mark.parametrize("kind", ["launch", "test"])
@pytest.mark.parametrize("change", ["custom_maven_home", "user_settings_file", "local_repository",
                                     "active_profiles", "maven_runner_jdk_name", "jdk_mapping", "removed"])
def test_build_choice_change_invalidates_and_new_choice_is_persisted(model, kind, change):
    before = baseline()
    save(model, kind, before)
    assert load(model, kind, before) is not None
    after = copy.deepcopy(before)
    if change == "jdk_mapping":
        after["jdk_homes_by_name"]["build"] = ["jdk-build-B"]
    elif change == "removed":
        after = {}
    else:
        after[change] = ["B"] if change == "active_profiles" else "B"
    assert load(model, kind, after) is None
    save(model, kind, after)
    restored = load(model, kind, after)
    assert restored is not None
    if kind == "test":
        assert restored[0].build_preferences == after


@pytest.mark.parametrize("kind", ["launch", "test"])
@pytest.mark.parametrize("system", ["maven", "gradle"])
def test_runtime_and_unrelated_sdk_edits_keep_build_cache(model, kind, system):
    before = baseline()
    save(model, kind, before, system)
    after = copy.deepcopy(before)
    after.update(project_jdk_name="new-runtime", warnings=["different warning"], known_jdk_names=["new"])
    after["jdk_homes_by_name"]["runtime"] = ["other-runtime-home"]
    after["jdk_homes_by_name"]["unrelated"] = ["another-installed-sdk"]
    if system == "gradle":
        after.update(custom_maven_home="B", user_settings_file="B", local_repository="B", active_profiles=["B"])
    assert load(model, kind, after, system) is not None


@pytest.mark.parametrize("runner", [None, "#USE_PROJECT_JDK", "Project JDK"])
@pytest.mark.parametrize("system", ["maven", "gradle"])
def test_project_sdk_changes_matter_when_it_is_also_the_build_jdk(runner, system):
    before = baseline()
    before["maven_runner_jdk_name"] = runner
    after = copy.deepcopy(before)
    after["project_jdk_name"] = "other-project-sdk"
    assert build_preferences_key(before, system) != build_preferences_key(after, system)
    after = copy.deepcopy(before)
    after["jdk_homes_by_name"]["runtime"] = ["changed-sdk-home"]
    assert build_preferences_key(before, system) != build_preferences_key(after, system)


def test_defaults_and_noisy_summary_fields_do_not_force_launch_cache_migration(model):
    current = IdeaBuildPreferences().cache_values()
    save(model, "launch", {**current, "warnings": ["old warning"]})
    assert load(model, "launch", current) is not None


@pytest.mark.parametrize("kind", ["test", "launch"])
@pytest.mark.parametrize("system", ["maven", "gradle"])
def test_cache_follows_effective_build_java_not_environment_strings(model, monkeypatch, kind, system):
    first = model.toolchain.home
    second = first.with_name("another-jdk")
    shutil.copytree(first, second)
    for jdk in (first, second):
        for binary in (jdk / "bin").iterdir():
            binary.chmod(0o755)
    prefs = IdeaBuildPreferences()
    def hit():
        return load(model, kind, prefs.cache_values(), system) is not None

    monkeypatch.delenv("JAVA_HOME", raising=False)
    monkeypatch.setenv("PATH", str(first / "bin"))
    before = prefs.cache_values()
    assert before["build_jdk"]["source"] == "PATH"
    save(model, kind, before, system)
    assert hit()
    monkeypatch.setenv("PATH", os.pathsep.join([str(first / "unrelated"), str(first / "bin")]))
    assert hit()
    monkeypatch.setenv("JAVA_HOME", str(first))
    monkeypatch.setenv("PATH", str(second / "bin"))
    assert hit()
    monkeypatch.setenv("JAVA_HOME", str(second))
    details = {}
    with observe(details):
        assert not hit()
    assert details["cache_reason"] == "build_jdk_changed"
    assert details["previous_build_java_home"] == os.path.normcase(str(first))
    monkeypatch.delenv("JAVA_HOME")
    assert not hit()
    monkeypatch.setenv("JAVA_HOME", str(first / "missing"))
    assert not hit()
    monkeypatch.setenv("PATH", str(first / "bin"))
    assert hit()
    release = first / "release"
    os.utime(release, ns=(1, release.stat().st_mtime_ns + 2_000_000_000))
    assert not hit()
    save(model, kind, prefs.cache_values(), system)
    model.toolchain.javac_executable.unlink()
    assert not hit()


def test_build_jdk_sources_preserve_precedence_and_share_a_physical_jdk(model, monkeypatch):
    home = model.toolchain.home
    monkeypatch.setenv("JAVA_HOME", str(home))
    sdk = IdeaBuildPreferences(project_jdk_name="sdk", jdk_homes_by_name={"sdk": (home,)})
    runner = replace(sdk, maven_runner_jdk_name="sdk")
    sources = [
        (IdeaBuildPreferences(), "JAVA_HOME"),
        (sdk, "idea_project_jdk"),
        (runner, "idea_maven_runner"),
        (replace(runner, maven_runner_jdk_name="#USE_PROJECT_JDK"), "idea_project_jdk"),
        (replace(runner, maven_runner_jdk_name="#JAVA_HOME"), "JAVA_HOME"),
        (apply_build_preferences(runner, build_java_home=home), "build_java_home"),
        (apply_build_preferences(runner, fallback_java_home=home), "java_home"),
    ]
    for preference, source in sources:
        values = preference.cache_values()
        assert values["build_jdk"]["source"] == source
        assert build_preferences_key(values, "maven") == build_preferences_key(sdk.cache_values(), "maven")
    assert replace(runner, maven_runner_jdk_name="missing").cache_values()["build_jdk"] is None


def test_live_test_model_cannot_borrow_new_disk_preferences(model, monkeypatch):
    manager = FastTestManager()
    manager._cache = model.fast
    old = IdeaBuildPreferences(active_profiles=("A",)).cache_values()
    new = IdeaBuildPreferences(active_profiles=("B",)).cache_values()
    world = replace(model.world, build_preferences=old)
    live, attempt, closed = active_project(model, manager, monkeypatch, world)
    monkeypatch.setattr(manager._idea, "import_preferences", lambda root: IdeaBuildPreferences(active_profiles=("A",)))
    assert manager._ensure_project(attempt) is live
    model.fast.save(replace(world, build_preferences=new), model.toolchain)
    monkeypatch.setattr(manager._idea, "import_preferences", lambda root: IdeaBuildPreferences(active_profiles=("B",)))
    seen = []
    replacement = SimpleNamespace()
    monkeypatch.setattr(manager, "_start_build_world", lambda **kw: seen.append(kw["world"].build_preferences) or replacement)
    assert manager._ensure_project(attempt) is replacement
    assert closed == [] and seen == [new]  # The refreshed compiler model decides reuse.
    assert live.configuration_snapshot["build_preferences"] == old


def test_workspace_identity_follows_resolved_configuration_not_build_choice(cached_launch):
    f = cached_launch
    prepared = f.pipeline.prepare(Context(), f.request, attempt_directory=f.attempt)
    preferences = baseline()
    prepared = replace(prepared, build_preferences_identity=preferences)
    first = f.pipeline._stabilize(prepared).jdt_build_world_plan.fingerprint
    assert f.pipeline._stabilize(prepared).jdt_build_world_plan.fingerprint == first
    changed = {**preferences, "active_profiles": ["B"]}
    second = f.pipeline._stabilize(replace(prepared, build_preferences_identity=changed))
    # A profile selection requires re-Probe, but identical exported compiler
    # settings must not discard the incremental workspace.
    assert second.jdt_build_world_plan.fingerprint == first
    changed_plan = replace(prepared.jdt_build_world_plan, source_level=17, target_level=17)
    changed_compiler = f.pipeline._stabilize(replace(prepared, jdt_build_world_plan=changed_plan))
    assert changed_compiler.jdt_build_world_plan.fingerprint != first
    runtime_only = {**preferences, "project_jdk_name": "different-runtime"}
    same = f.pipeline._stabilize(replace(prepared, build_preferences_identity=runtime_only))
    assert same.jdt_build_world_plan.fingerprint == first


@pytest.mark.parametrize("system", ["maven", "gradle"])
def test_stabilizing_a_model_keeps_its_captured_configuration_baseline(cached_launch, system):
    f = cached_launch
    prepared = f.pipeline.prepare(Context(), f.request, attempt_directory=f.attempt)
    prepared = replace(prepared, build_system=system)
    captured = dict(prepared.jdt_build_world_plan.configuration_stamps)
    config = prepared.jdt_build_world_plan.project_root / "pom.xml"
    config.write_text(config.read_text() + "\n<!-- edited after Probe -->")
    stabilized = f.pipeline._stabilize(prepared)
    assert stabilized.jdt_build_world_plan.configuration_stamps == captured
    assert JdtLaunchService.configuration_rejection(stabilized).data["error_code"] == "BUILD_CONFIGURATION_CHANGED"


def test_running_model_uses_its_own_build_preferences_snapshot(model, monkeypatch):
    old = IdeaBuildPreferences(active_profiles=("A",))
    new = IdeaBuildPreferences(active_profiles=("B",))
    plan = replace(model.plan, configuration_stamps=model.fast.input_snapshot(model.world))
    prepared = SimpleNamespace(jdt_build_world_plan=plan, build_system="maven",
                               build_preferences_identity=old.cache_values())
    monkeypatch.setattr(IdeaEnvironmentImporter, "import_preferences", lambda self, root: old)
    assert JdtLaunchService.configuration_rejection(prepared) is None
    # A new disk model cannot make the original running model current.
    save(model, "launch", new.cache_values())
    monkeypatch.setattr(IdeaEnvironmentImporter, "import_preferences", lambda self, root: new)
    assert JdtLaunchService.configuration_rejection(prepared).data["error_code"] == "BUILD_CONFIGURATION_CHANGED"


@pytest.mark.parametrize("system", ["maven", "gradle"])
def test_live_launch_uses_effective_build_java_and_preserves_config_references(model, monkeypatch, system):
    prefs = IdeaBuildPreferences()
    monkeypatch.setattr(IdeaEnvironmentImporter, "import_preferences", lambda self, root: prefs)
    home = model.toolchain.home
    other = home.with_name("other")
    shutil.copytree(home, other)
    monkeypatch.setenv("JAVA_HOME", str(home))
    plan = replace(model.plan, configuration_stamps=build_configuration_stamps(
        model.root, system, model.plan.configuration_inputs))
    active = SimpleNamespace(jdt_build_world_plan=plan, build_system=system,
                             build_preferences_identity=prefs.cache_values())
    assert JdtLaunchService.configuration_rejection(active) is None
    monkeypatch.setenv("JAVA_HOME", str(other))
    assert JdtLaunchService.configuration_rejection(active)
    fixed = apply_build_preferences(prefs, build_java_home=home)
    active.request = SimpleNamespace(build_java_home=home)
    active.build_preferences_identity = fixed.cache_values()
    assert JdtLaunchService.configuration_rejection(active) is None
    # The model still depends on explicitly referenced environment inputs.
    active.jdt_build_world_plan = replace(plan, environment_stamps=environment_input_stamps(["JAVA_HOME"]))
    monkeypatch.setenv("JAVA_HOME", str(home))
    assert JdtLaunchService.configuration_rejection(active)
