"""Backend selection and persisted Maven test post-processing state."""

import hashlib
import json
from types import SimpleNamespace

import pytest

from jolink_runtime.launch.maven_native_session import attach_maven_native
from jolink_runtime.launch.maven_test_post import MavenTestPost


@pytest.mark.parametrize("kind", ["types", "descriptors", "archive"])
def test_comment_only_cache_is_expired_only_for_plexus(tmp_path, kind):
    # Reopening an unchanged workspace produces no source delta to repair a
    # stale descriptor. Recreate the pre-fix cache key, not a random bad key.
    _, target = modules(tmp_path, kind)
    target.update(post_test_inputs=[], post_test_outputs=[], test_resource_roots=[])
    world = SimpleNamespace(modules=(target,))
    compiler = SimpleNamespace(root=tmp_path, projects=[])
    snapshot = dict(inputs={}, environment_inputs={}, preparation_stamps={})
    plan = {"scope": "test"}
    legacy = [plan, {}, {}, {}, [(["goal"], [])]]
    key = hashlib.sha256(json.dumps(legacy, sort_keys=True).encode()).hexdigest()
    path = tmp_path / "post-test/state.json"
    path.parent.mkdir()
    path.write_text(json.dumps(dict(config=key, shapes={})))

    post = MavenTestPost(plan, world, compiler, snapshot)
    assert (post.state is None) == (kind == "descriptors")
    assert path.exists() == (kind != "descriptors")


@pytest.mark.parametrize("kind", ["types", "descriptors", "archive"])
def test_post_only_does_not_change_application_or_require_javac(tmp_path, kind):
    upstream, target = modules(tmp_path, kind)
    attach(tmp_path, [upstream, target], tests=False)
    assert not any("native_compile" in m or "maven_post" in m for m in [upstream, target])
    attach(tmp_path, [upstream, target], tests=True)
    assert "native_compile" not in upstream and "native_compile" not in target
    assert target["maven_post"]["profiles"] == ["dev"]
    assert target["maven_post"]["offline"]
    assert target["skipped_compiler_checks"] == ["check"]


@pytest.mark.parametrize("tests", [True, False])
def test_main_descriptor_uses_post_processing_for_launch_and_test(tmp_path, tests):
    upstream, target = modules(tmp_path, "plugin-descriptor")
    attach(tmp_path, [upstream, target], tests=tests)
    assert target["maven_post"]["scope"] == ("test" if tests else "runtime")
    assert not any("native_compile" in item for item in (upstream, target))


@pytest.mark.parametrize(("kinds", "detached"), [
    (["intermediate", "intermediate", "test-tree"], True),
    (["test-compiler", "descriptors"], True),
    (["test-tree", "intermediate"], False),
    (["intermediate"], False),
    (["test-tree", "native"], False),
])
def test_detach_only_chains_with_a_runner_visible_result(tmp_path, kinds, detached):
    upstream, target = modules(tmp_path, "test-tree")
    target.update(post_test_kinds=kinds, post_test_executions=[str(i) for i in range(len(kinds))])
    attach(tmp_path, [upstream, target], tests=True)
    assert ("maven_post" in target) == detached
    assert ("native_compile" in target) != detached


@pytest.mark.parametrize("reason", ["native_main_compile", "native_test_compile", "unknown", "missing"])
def test_post_goal_does_not_override_native_constraints(tmp_path, reason):
    upstream, target = modules(tmp_path, "types")
    if reason == "unknown":
        target.update(post_test_kinds=["types", "native"], post_test_executions=["index", "transform"])
    elif reason == "missing":
        target.pop("post_test_kinds")
    else:
        upstream[reason] = True
    attach(tmp_path, [upstream, target], tests=True)
    assert "maven_post" not in target
    assert target["native_compile"]["maven"]["scope"] == "test"
    assert upstream["native_compile"]["outputs"]


def modules(root, kind):
    def module(name):
        return dict(module_root=str(root / name), output_directory=str(root / name / "classes"),
                    test_output_directory=str(root / name / "tests"), skipped_compiler_checks=["check"])
    return module("lib"), dict(module("app"), post_test_kinds=[kind], post_test_executions=["goal"])


def attach(root, items, tests):
    attach_maven_native(items, target=root / "app", build_root=root, maven_argv=("mvn",),
                        settings=None, local_repository=root / "repository", offline=True,
                        profiles=["dev"], tests=tests)
