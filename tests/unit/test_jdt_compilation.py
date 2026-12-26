"""Launch and tests must derive identity from the same actual constructor inputs."""

from dataclasses import replace
import json
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from jolink_runtime.launch import jdt_compilation as shared
from jolink_runtime.launch.jdt_modules import module_name
from jolink_runtime.launch.jdt_workspace_store import JdtWorkspaceStore
from jolink_runtime.launch.main_outputs import matches_main
from test_launch_workspace_identity import plan, modules_plan
from test_build_configuration import model


def test_worker_uses_one_agent_for_mixed_modules_without_changing_factory_paths(plan, tmp_path):
    from jolink_runtime.launch.lombok_agent import agent_path
    jars = [tmp_path / "renamed.jar", tmp_path / "version-two.jar"]
    for path, version in zip(jars, ("1.18.12", "1.18.30")):
        with ZipFile(path, "w") as archive:
            archive.writestr("META-INF/MANIFEST.MF", f"Lombok-Version: {version}\n")
    library, app = modules_plan(plan).modules
    library.update(lombok_entries=[str(jars[0])], processor_entries=[str(jars[0])])
    app["test_compiler"] = {"lombok_entries": [str(jars[1])], "processor_entries": [str(jars[1])]}
    world = world_for(replace(plan, modules=(library, app)),
                      java_agents=("/other.jar=trace",))
    cfg = shared.test_compilation_configuration(world)
    assert cfg["lombok"]["project_versions"] == ["1.18.12", "1.18.30"]
    assert cfg["options"]["java_agents"] == ["/other.jar=trace", f"{agent_path()}=ECJ"]
    lib, target = cfg["options"]["modules"].values()
    assert lib["lombok_entries"] == lib["processor_entries"] == [str(jars[0])]
    assert target["test_compiler"] == app["test_compiler"]
    assert "lombok" not in shared.launch_compilation_configuration(plan)
    library["lombok_entries"] = []
    assert shared.test_compilation_configuration(world)["lombok"]["project_versions"] == ["1.18.30"]


def world_for(plan, **overrides):
    return SimpleNamespace(
        **{
            "module_root": plan.module_root, "target_java_home": plan.target_java_home,
            "main_source_roots": plan.source_roots, "main_dependencies": plan.dependency_entries,
            "test_source_roots": (), "test_dependencies": (),
            "source_level": plan.source_level, "target_level": plan.target_level,
            "release_level": plan.release_level, "source_encoding": plan.source_encoding,
            "method_parameters": plan.method_parameters,
            "processor_entries": plan.processor_entries, "processor_names": plan.processor_names,
            "processor_options": plan.processor_options,
            "generated_source_directory": plan.generated_source_directory,
            "processor_source_roots": plan.processor_source_roots,
            "java_agents": (), "lombok_entries": plan.lombok_entries,
            "extra_worker_jvm_arguments": (), "worker_min_heap_mb": plan.worker_min_heap_mb,
            "worker_max_heap_mb": plan.worker_max_heap_mb, "modules": plan.modules,
            **overrides,
        }
    )


@pytest.mark.parametrize("field,value", [
    ("source_roots", (Path("new-sources"),)), ("dependency_entries", (Path("new.jar"),)),
    ("source_encoding", "GBK"), ("source_level", 17), ("target_level", 11), ("release_level", 8),
    ("target_java_home", Path("different-platform")), ("method_parameters", True),
    ("processor_entries", (Path("processor.jar"),)), ("processor_names", ("example.Processor",)),
    ("processor_options", {"flag": None}), ("lombok_entries", (Path("lombok.jar"),)),
    ("worker_max_heap_mb", 1024),
    ("generated_source_directory", Path("generated-sources")),
    ("processor_source_roots", (Path("explicit-source-path"),)),
])
def test_both_consumers_use_the_same_compiler_identity_rules(plan, field, value):
    old_launch = shared.launch_compilation_configuration(plan)
    old_test = shared.test_compilation_configuration(world_for(plan))
    assert old_launch == old_test
    changed = replace(plan, **{field: value})
    new_launch = shared.launch_compilation_configuration(changed)
    new_test = shared.test_compilation_configuration(world_for(changed))
    assert new_launch == new_test
    assert new_launch != old_launch


@pytest.mark.parametrize("scope", ["main", "test"])
def test_split_project_settings_reach_identity_and_constructor(plan, tmp_path, scope):
    plan = modules_plan(plan)
    target = {**plan.modules[-1], "test_source_roots": [str(tmp_path / "test")],
              "test_compiler": {"source_level": 17, "source_encoding": "GBK",
                                "processor_names": ["example.TestProcessor"],
                                "processor_options": {"test": "yes"}, "classpath": []}}
    world = world_for(replace(plan, modules=(*plan.modules[:-1], target)))
    before = shared.test_compilation_configuration(world)
    assert before["options"]["modules"][module_name(target["module_root"])]["test_compiler"]["source_level"] == 17
    changed = dict(target)
    if scope == "main":
        changed["processor_options"] = {"main": "changed"}
    else:
        changed["test_compiler"] = {**target["test_compiler"], "processor_options": {"test": "changed"}}
    world.modules = (*world.modules[:-1], changed)
    after = shared.test_compilation_configuration(world)
    assert after != before
    _, compiler = shared.open_compile_session(
        after, store=JdtWorkspaceStore(tmp_path / "cache"), project_root=plan.project_root,
        module_root=Path(target["module_root"]), candidate=SimpleNamespace(root=tmp_path / "candidate"),
        worker_java=SimpleNamespace(home=tmp_path / "worker-jdk", major=21), resource_modules=world.modules,
    )
    main, test = compiler.projects[-2:]
    assert main["source_level"] == 8 and test["source_level"] == 17
    assert main["source_encoding"] == "UTF-8" and test["source_encoding"] == "GBK"
    assert test["processor_names"] == ["example.TestProcessor"]
    assert main["processor_options"] == ({"main": "changed"} if scope == "main" else {})
    assert test["processor_options"] == {"test": "changed" if scope == "test" else "yes"}


@pytest.mark.parametrize("test_roots", [[], ["test-resources"], None])
def test_processor_output_views_survive_cache_without_scope_leaks(plan, tmp_path, test_roots):
    lib, app = modules_plan(plan).modules
    processor = [str(tmp_path / "processor.jar")]
    lib.update(processor_entries=processor, processor_output_roots=["lib-resources"])
    app.update(processor_entries=processor, processor_output_roots=["main-resources"],
               test_source_roots=["test-sources"], test_compiler={"processor_entries": processor})
    if test_roots is not None:
        app["test_compiler"]["processor_output_roots"] = test_roots
    world = world_for(replace(plan, modules=(lib, app)))
    saved = json.loads(json.dumps(shared.test_compilation_configuration(world)))
    _, compiler = shared.open_compile_session(
        saved, store=JdtWorkspaceStore(tmp_path / "cache"), project_root=plan.project_root,
        module_root=Path(app["module_root"]), resource_modules=world.modules,
        candidate=SimpleNamespace(root=tmp_path / "candidate"),
        worker_java=SimpleNamespace(home=tmp_path / "worker-jdk", major=21),
    )
    views = {project.name: list(outputs) for project, (_, outputs) in compiler._processor_resource_scopes().items()}
    assert views == {module_name(lib["module_root"]): ["lib-resources"],
                     module_name(app["module_root"]): ["main-resources"],
                     module_name(app["module_root"]) + "_test": test_roots or []}


def test_runtime_metadata_never_enters_either_compilation_configuration(plan):
    plan = modules_plan(plan)
    changed = tuple({**m, "resource_roots": ["new-resources"], "test_resource_roots": ["test-resources"],
                     "runtime_classpath": ["runtime-only.jar"], "preparation_inputs": ["changed-input"],
                     "skipped_build_steps": ["formatter"], "skipped_compiler_checks": ["lint"]} for m in plan.modules)
    assert shared.launch_compilation_configuration(plan) == shared.launch_compilation_configuration(replace(plan, modules=changed))
    assert shared.test_compilation_configuration(world_for(plan)) == shared.test_compilation_configuration(
        world_for(replace(plan, modules=changed), test_jvm_arguments=("-Dlabel=new",),
                   test_run_order="alphabetical", tests=("OtherTest",)))


@pytest.mark.parametrize("tests", [False, True])
def test_created_compiler_uses_exactly_the_identity_options_without_rescanning(plan, tmp_path, monkeypatch, tests):
    config = (shared.test_compilation_configuration(world_for(plan)) if tests
              else shared.launch_compilation_configuration(plan))
    # Any option passed to the constructor is automatically part of identity.
    config["options"]["timeout"] = 42.0
    saved = json.loads(json.dumps(config))
    seen = []
    monkeypatch.setattr(shared, "PersistentJdtCompileSession", lambda **kw: seen.append(kw) or object())
    def unexpected(*args, **kwargs):
        raise AssertionError("restoring saved compiler configuration must not re-scan libraries")
    monkeypatch.setattr(shared, "discover_target_system_entries", unexpected)
    monkeypatch.setattr(shared, "build_world_fingerprint", unexpected)
    store = JdtWorkspaceStore(tmp_path / "cache")
    args = dict(store=store, project_root=plan.project_root, module_root=plan.module_root,
                candidate=SimpleNamespace(root=tmp_path / "candidate"),
                worker_java=SimpleNamespace(home=tmp_path / "worker-jdk", major=21))
    lease, _ = shared.open_compile_session(saved, **args)
    (lease.root / "workspace").mkdir(parents=True)
    lease.mark_initialized()
    again, _ = shared.open_compile_session(saved, **args)
    assert again.reusable
    for actual in seen:
        options = {k: v for k, v in actual.items() if k not in {"root", "candidate", "worker_java_home", "preserve_root_on_close"}}
        assert json.loads(json.dumps(options, default=str)) == lease.identity["options"]
    assert config == saved  # No mutation of the cached dictionary.


def test_fast_test_cache_restores_compiler_options_without_recalculating(model, monkeypatch):
    configuration = shared.test_compilation_configuration(model.world)
    world = replace(model.world, compilation_configuration=configuration)
    model.fast.save(world, model.toolchain)
    def unexpected(*args, **kwargs):
        raise AssertionError("reading a cached model must not rediscover compilation inputs")
    monkeypatch.setattr(shared, "capture_compilation_configuration", unexpected)
    monkeypatch.setattr(shared, "discover_target_system_entries", unexpected)
    monkeypatch.setattr(shared, "build_world_fingerprint", unexpected)
    original_read = Path.read_bytes
    def small_configuration_only(path):
        assert path.suffix not in {".java", ".class", ".jar"}, path
        return original_read(path)
    monkeypatch.setattr(Path, "read_bytes", small_configuration_only)
    restored, _ = model.fast.load(world.project_root, world.build_system)
    assert restored.compilation_configuration == configuration


def test_shared_acceptance_saves_the_source_index_before_workspace_identity():
    events = []
    compiler = SimpleNamespace(accept_baseline=lambda: events.append("baseline"),
                               save_source_index=lambda: events.append("source-index"))
    workspace = SimpleNamespace(mark_initialized=lambda: events.append("identity"))
    shared.accept_compile_session(compiler, workspace)
    assert events == ["baseline", "source-index", "identity"]


@pytest.mark.parametrize("changed", ["none", "source_level", "processor_options", "binary", "worker", "not_ready"])
@pytest.mark.parametrize("tests", [False, True])
def test_live_reuse_compares_the_same_identity_as_disk_without_scanning(plan, tmp_path, monkeypatch, changed, tests):
    config = shared.test_compilation_configuration(world_for(plan)) if tests else shared.launch_compilation_configuration(plan)
    candidate = SimpleNamespace(root=tmp_path/"candidate")
    worker = SimpleNamespace(home=tmp_path/"java", major=21)
    identity = shared.compile_session_identity(config,candidate=candidate,worker_java=worker)
    lease = SimpleNamespace(identity=identity, root=tmp_path/"workspace")
    compiler = SimpleNamespace(ready=changed!="not_ready")
    fresh = json.loads(json.dumps(config))
    if changed == "source_level": fresh["options"]["source_level"] = 17
    if changed == "processor_options": fresh["options"]["processor_options"] = {"new":"value"}
    if changed == "binary": fresh["binary_inputs"] = "new dependency content"
    if changed == "worker": worker = SimpleNamespace(home=tmp_path/"other-java", major=21)
    def unexpected(*args, **kwargs):
        pytest.fail("comparing already captured compiler models must not scan or reopen a workspace")
    monkeypatch.setattr(shared, "build_world_fingerprint", unexpected)
    monkeypatch.setattr(shared, "discover_target_system_entries", unexpected)
    assert shared.reuse_compile_session(lease,compiler,fresh,candidate=candidate,worker_java=worker) is (changed=="none")
    assert lease.identity == identity


@pytest.mark.parametrize("reuse,changed,ok", [(False, False, True), (False, False, False),
                                             (True, False, True), (True, False, False),
                                             (True, True, True), (True, True, False)])
def test_shared_initialization_uses_one_build_and_preserves_errors(reuse, changed, ok):
    events = []
    opened = SimpleNamespace(compile_ok=ok, actual_build_kind=None if reuse else "FULL")
    increment = SimpleNamespace(compile_ok=ok, actual_build_kind="INCREMENTAL")
    compiler = SimpleNamespace(
        start=lambda **kw: events.append(("start", kw)) or opened,
        workspace_source_changes=lambda: events.append("scan") or ((Path("A.java"),) if changed else ()),
        compile=lambda paths: events.append(("compile", paths)) or increment,
    )
    result = shared.initialize_compile_session(compiler, reuse_workspace=reuse)
    assert result is (increment if reuse and changed else opened)
    assert result.compile_ok is ok
    assert events == [("start", {"reuse_workspace": True, "build_on_reuse": False} if reuse else {})] + (
        ["scan"] + ([("compile", (Path("A.java"),))] if changed else []) if reuse else [])


def test_shared_initialization_forwards_source_mirror_reuse():
    events = []
    opened = SimpleNamespace(compile_ok=True, actual_build_kind="FULL")
    compiler = SimpleNamespace(start=lambda **kw: events.append(("start", kw)) or opened)
    result = shared.initialize_compile_session(compiler, reuse_workspace=False, reuse_source_mirror=True)
    assert result is opened
    assert events == [("start", {"reuse_source_mirror": True})]


def test_sync_source_mirror_reuses_unchanged_and_handles_add_edit_delete_move(tmp_path):
    from jolink_runtime.launch.jdt_compile_session import JdtCompileError, PersistentJdtCompileSession

    src = tmp_path / "src"
    keep = src / "pkg/Keep.java"
    edit = src / "pkg/Edit.java"
    remove = src / "pkg/Remove.java"
    move = src / "pkg/Move.java"
    for path, content in (
        (keep, "package pkg; public class Keep { int v = 1; }"),
        (edit, "package pkg; public class Edit { int v = 1; }"),
        (remove, "package pkg; public class Remove {}"),
        (move, "package pkg; public class Move {}"),
    ):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    ws_root = tmp_path / "ws"
    candidate = SimpleNamespace(root=tmp_path / "candidate")
    session = PersistentJdtCompileSession(
        root=ws_root, candidate=candidate, worker_java_home=tmp_path / "jdk",
        source_roots=(src,), classpath_entries=(), source_encoding="UTF-8", source_level=8,
    )
    ws_root.mkdir(parents=True)
    session._materialize_sources()
    session.save_source_index()

    keep_mirror = session.private_source / "pkg/Keep.java"
    keep_stat_before = keep_mirror.stat()

    # Edit one, delete one, change package of one, add a new one; leave Keep untouched.
    edit.write_text("package pkg; public class Edit { int v = 222; }", encoding="utf-8")
    remove.unlink()
    move.write_text("package moved; public class Move { int m = 9; }", encoding="utf-8")
    added = src / "pkg/Added.java"
    added.write_text("package pkg; public class Added {}", encoding="utf-8")

    session2 = PersistentJdtCompileSession(
        root=ws_root, candidate=candidate, worker_java_home=tmp_path / "jdk",
        source_roots=(src,), classpath_entries=(), source_encoding="UTF-8", source_level=8,
    )
    session2._sync_source_mirror_from_index()

    assert keep_mirror.stat().st_ino == keep_stat_before.st_ino
    assert keep_mirror.stat().st_mtime_ns == keep_stat_before.st_mtime_ns
    assert "222" in (session2.private_source / "pkg/Edit.java").read_text(encoding="utf-8")
    assert not (session2.private_source / "pkg/Remove.java").exists()
    assert not (session2.private_source / "pkg/Move.java").exists()
    assert (session2.private_source / "moved/Move.java").is_file()
    assert (session2.private_source / "pkg/Added.java").is_file()

    # Symlinked .java must still be rejected cleanly.
    link = src / "pkg/Link.java"
    link.symlink_to(keep)
    with pytest.raises(JdtCompileError) as exc:
        session2._sync_source_mirror_from_index()
    assert exc.value.error_code == "SOURCE_LINK_UNSUPPORTED"


def test_mirror_cleanup_never_unlinks_external_symlink_target(tmp_path):
    from jolink_runtime.launch.jdt_compile_session import PersistentJdtCompileSession

    src = tmp_path / "src"
    keep = src / "pkg/Keep.java"
    keep.parent.mkdir(parents=True)
    keep.write_text("package pkg; public class Keep {}", encoding="utf-8")

    external = tmp_path / "external/Original.java"
    external.parent.mkdir(parents=True)
    external.write_text("package external; public class Original {}", encoding="utf-8")

    ws_root = tmp_path / "ws"
    candidate = SimpleNamespace(root=tmp_path / "candidate")
    session = PersistentJdtCompileSession(
        root=ws_root, candidate=candidate, worker_java_home=tmp_path / "jdk",
        source_roots=(src,), classpath_entries=(), source_encoding="UTF-8", source_level=8,
    )
    ws_root.mkdir(parents=True)
    session._materialize_sources()
    session.save_source_index()

    # Inject a stale symlink inside the private mirror pointing to an external file.
    stale_link = session.private_source / "pkg/StaleLink.java"
    stale_link.symlink_to(external)

    session2 = PersistentJdtCompileSession(
        root=ws_root, candidate=candidate, worker_java_home=tmp_path / "jdk",
        source_roots=(src,), classpath_entries=(), source_encoding="UTF-8", source_level=8,
    )
    session2._sync_source_mirror_from_index()

    assert not stale_link.exists() and not stale_link.is_symlink()
    assert external.is_file() and "Original" in external.read_text(encoding="utf-8")


def test_excluded_symlink_source_is_ignored_before_symlink_rejection(tmp_path):
    from jolink_runtime.launch.jdt_compile_session import JdtCompileError
    from jolink_runtime.launch.jdt_modules import ModuleCompileSession

    project = tmp_path / "project"
    src = project / "src"
    keep = src / "Keep.java"
    keep.parent.mkdir(parents=True)
    keep.write_text("public class Keep {}", encoding="utf-8")

    external = tmp_path / "outside/Ignored.java"
    external.parent.mkdir(parents=True)
    external.write_text("public class Ignored {}", encoding="utf-8")
    ignored = src / "legacy/Ignored.java"
    ignored.parent.mkdir(parents=True)
    ignored.symlink_to(external)

    module = {
        "module_root": str(project),
        "source_roots": [str(src)],
        "test_source_roots": [],
        "source_patterns": {"excludes": ["legacy/**"]},
        "output_directory": str(project / "target/classes"),
        "classpath": [],
        "source_encoding": "UTF-8",
        "source_level": 8,
        "target_java_home": str(tmp_path / "jdk"),
    }
    ws_root = tmp_path / "ws"
    candidate = SimpleNamespace(root=tmp_path / "candidate")
    session = ModuleCompileSession(
        modules=(module,), target_module=project,
        root=ws_root, candidate=candidate, worker_java_home=tmp_path / "jdk",
        source_roots=(src,), classpath_entries=(), source_encoding="UTF-8", source_level=8,
    )
    ws_root.mkdir(parents=True)
    session._materialize_sources()
    session.save_source_index()
    assert any(p.name == "Keep.java" for p in session._source_map)
    assert not any(p.name == "Ignored.java" for p in session._source_map)

    # Mirror sync must also ignore excluded symlinks.
    session2 = ModuleCompileSession(
        modules=(module,), target_module=project,
        root=ws_root, candidate=candidate, worker_java_home=tmp_path / "jdk",
        source_roots=(src,), classpath_entries=(), source_encoding="UTF-8", source_level=8,
    )
    session2._sync_source_mirror_from_index()
    assert not any(p.name == "Ignored.java" for p in session2._source_map)

    # An included symlink must still be rejected.
    included_link = src / "IncludedLink.java"
    included_link.symlink_to(external)
    with pytest.raises(JdtCompileError) as exc:
        session2._sync_source_mirror_from_index()
    assert exc.value.error_code == "SOURCE_LINK_UNSUPPORTED"


def test_sync_source_mirror_detects_same_mtime_and_size_content_edit_via_ctime(tmp_path):
    import os
    from jolink_runtime.launch.jdt_compile_session import PersistentJdtCompileSession

    src = tmp_path / "src"
    keep = src / "pkg/Keep.java"
    target = src / "pkg/Target.java"
    for path, content in (
        (keep, "package pkg; public class Keep { int v = 1; }"),
        (target, "package pkg; public class Target { int v = 3; }"),
    ):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    ws_root = tmp_path / "ws"
    candidate = SimpleNamespace(root=tmp_path / "candidate")
    session = PersistentJdtCompileSession(
        root=ws_root, candidate=candidate, worker_java_home=tmp_path / "jdk",
        source_roots=(src,), classpath_entries=(), source_encoding="UTF-8", source_level=8,
    )
    ws_root.mkdir(parents=True)
    session._materialize_sources()
    session.save_source_index()

    keep_mirror = session.private_source / "pkg/Keep.java"
    keep_stat = keep_mirror.stat()

    # Overwrite target with identical byte length and explicitly preserve original mtime_ns.
    orig_stat = target.stat()
    target.write_text("package pkg; public class Target { int v = 4; }", encoding="utf-8")
    os.utime(target, ns=(orig_stat.st_atime_ns, orig_stat.st_mtime_ns))
    assert target.stat().st_size == orig_stat.st_size
    assert target.stat().st_mtime_ns == orig_stat.st_mtime_ns

    session2 = PersistentJdtCompileSession(
        root=ws_root, candidate=candidate, worker_java_home=tmp_path / "jdk",
        source_roots=(src,), classpath_entries=(), source_encoding="UTF-8", source_level=8,
    )
    session2._sync_source_mirror_from_index()

    assert keep_mirror.stat().st_ino == keep_stat.st_ino
    assert keep_mirror.stat().st_mtime_ns == keep_stat.st_mtime_ns
    assert "v = 4" in (session2.private_source / "pkg/Target.java").read_text(encoding="utf-8")


def test_shared_main_preserves_the_dependency_boundary(plan, tmp_path):
    plan = modules_plan(plan)
    plan = replace(plan, module_root=Path(plan.modules[-1]["module_root"]))
    test_jar = tmp_path / "test.jar"
    test_jar.write_bytes(b"one")
    worker = dict(candidate=SimpleNamespace(root=tmp_path / "worker"),
                  worker_java=SimpleNamespace(home=tmp_path / "jre", major=21))
    def tests():
        world = world_for(plan, test_dependencies=(test_jar,))
        return shared.compile_session_identity(shared.test_compilation_configuration(world), **worker)

    launch = shared.compile_session_identity(shared.launch_compilation_configuration(plan), **worker)
    before = tests()
    test_jar.write_bytes(b"replacement")
    after = tests()
    assert before != after and matches_main(before, launch, plan) and matches_main(after, launch, plan)
    assert not matches_main(after, dict(launch, worker="different"), plan)
    assert not matches_main(after, launch, replace(plan, module_root=tmp_path / "other"))
    changed = replace(plan, modules=({**plan.modules[0], "method_parameters": True}, plan.modules[1]))
    assert not matches_main(after, shared.compile_session_identity(
        shared.launch_compilation_configuration(changed), **worker), plan)
    plan.dependency_entries[-1].write_bytes(b"main replacement")
    assert not matches_main(tests(), launch, plan)


def test_lookup_only_never_resets_an_incompatible_workspace(plan, tmp_path):
    store = JdtWorkspaceStore(tmp_path / "cache")
    args = dict(project_root=plan.project_root, module_root=plan.module_root)
    old = store.claim(**args, identity={"worker": "previous"})
    classes = old.root / "workspace"
    classes.mkdir(parents=True)
    original = classes / "Example.class"
    original.write_bytes(b"compiled")
    old.mark_initialized()
    assert store.claim(**args, identity={"worker": "next"}, existing_only=True) is None
    assert original.read_bytes() == b"compiled"
    assert store.claim(**args, identity=old.identity, existing_only=True).reusable


def test_launch_and_test_aliases_follow_their_own_runtime_models(plan, tmp_path, monkeypatch):
    from jolink_runtime.launch.main_outputs import MainOutputs

    lib, app = modules_plan(plan).modules
    launch_alias, test_alias, updated = (tmp_path / name for name in ("app.jar", "test.jar", "new.jar"))
    launch_resources, test_resources = tmp_path / "app-res", tmp_path / "test-res"
    launch_resources.mkdir()
    test_resources.mkdir()

    def model(alias, resources):
        modules = (dict(lib, artifact_aliases=[str(alias)], resource_roots=[str(resources)]), app)
        return replace(plan, module_root=Path(app["module_root"]), modules=modules)

    launch = model(launch_alias, launch_resources)
    tests = model(test_alias, test_resources)
    candidate = SimpleNamespace(root=tmp_path / "candidate")
    worker = SimpleNamespace(home=tmp_path / "worker", major=21)
    lease, compiler = shared.open_compile_session(
        shared.test_compilation_configuration(world_for(tests)),
        store=JdtWorkspaceStore(tmp_path / "cache"), project_root=plan.project_root,
        module_root=tests.module_root, candidate=candidate, worker_java=worker, resource_modules=tests.modules)
    published = tmp_path / "published"
    project = SimpleNamespace(compiler=compiler, workspace_lease=lease, published_main=SimpleNamespace(name=published))
    view = MainOutputs(SimpleNamespace(_project=project), project, launch)
    name = module_name(lib["module_root"])
    output = Path(lib["output_directory"])
    entries = [launch_alias, test_alias, output]
    assert view.runtime_classpath(entries) == (published / name, launch_resources, test_alias)
    expected = (launch_alias, compiler.private_project / name / "bin", test_resources)
    assert compiler.runtime_classpath(entries) == expected
    compiler._layout(compiler.modules)  # Rebuilding the layout must not erase aliases.
    assert compiler.runtime_classpath(entries) == expected
    monkeypatch.setattr(type(compiler), "ready", True)
    fresh = model(updated, launch_resources)
    fresh = replace(fresh, compilation_configuration=shared.launch_compilation_configuration(fresh))
    assert view.refresh_plan(fresh, candidate, worker, plan.target_java_home)
    assert view.runtime_classpath([launch_alias, updated]) == (launch_alias, published / name, launch_resources)
    compiler.refresh_runtime_inputs((lib, app))
    assert compiler.runtime_classpath([test_alias]) == (test_alias,)
    assert view.runtime_classpath([updated]) == (published / name, launch_resources)
