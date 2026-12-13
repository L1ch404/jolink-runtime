"""A post step is independent of javac, but cannot override a real native requirement."""

import pytest

from jolink_runtime.launch.maven_native_session import attach_maven_native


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
