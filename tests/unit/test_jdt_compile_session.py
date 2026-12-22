from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import shutil
import subprocess
import threading
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from jolink_runtime.launch import jdt_compile_session as session_module
from jolink_runtime.launch.jdt_compile_session import (
    JdtCandidate,
    JdtCompileError,
    PersistentJdtCompileSession,
    WorkerJavaRuntime,
    lombok_worker_jvm_arguments,
    select_target_system_home,
)
from jolink_runtime.launch.jdt_workspace_store import JdtWorkspaceStore


class _FakeWorker:
    def __init__(self, session: PersistentJdtCompileSession) -> None:
        self.session = session
        self.process = SimpleNamespace(poll=lambda: None)
        self.closed = False
        self.fail_compile = False
        self.omit_compilation = False
        self.compiled_units_override = None
        self.on_build = None
        self.command_error: JdtCompileError | None = None
        self.command_count = 0
        self.commands = []
        self.save_ok = True
        self.on_gc = None
        self.resource_value: bytes | None = None
        self.delete_resource = False
        self.diagnostics = []
        self.processor_reads = {}
        self.diagnostics_truncated = False

    def command(self, command: str, **_kwargs):
        self.command_count += 1
        self.commands.append(command)
        if self.command_error is not None:
            raise self.command_error
        if command.startswith("APT_SOURCE_PATH\t"):
            return {"ok": True}
        if command == "APT_SOURCE_INPUTS":
            return {"ok": True, "projects": self.processor_reads}
        if command == "SAVE":
            return {
                "ok": self.save_ok,
                "status": "saved" if self.save_ok else "failed",
            }
        if command == "GC":
            if self.on_gc is not None:
                self.on_gc()
            return {"ok": True, "status": "gc_requested", "metrics": {
                "heap_used_bytes": 1024, "heap_committed_bytes": 4096,
            }}
        assert command.split("\t")[1] in {"FULL", "INCREMENTAL"}
        if self.on_build is not None:
            self.on_build()
        source = self.session.private_source / "example/App.java"
        output = self.session.output_directory / "example/App.class"
        output.parent.mkdir(parents=True, exist_ok=True)
        before = output.read_bytes() if output.exists() else None
        if not self.fail_compile and not self.omit_compilation:
            output.write_bytes(hashlib.sha256(source.read_bytes()).digest())
        resource = self.session.output_directory / "META-INF/generated.json"
        old_resource = resource.read_bytes() if resource.is_file() else None
        if self.delete_resource:
            for existing in self.session.output_directory.rglob("*"):
                if existing.is_file() and existing.suffix != ".class":
                    existing.unlink()
        elif self.resource_value is not None:
            resource.parent.mkdir(parents=True, exist_ok=True)
            resource.write_bytes(self.resource_value)
        after = output.read_bytes() if output.exists() else None
        return {
            "operation_ok": True,
            "compile_ok": not self.fail_compile,
            "actual_build_kind": (
                "FULL" if command.endswith("FULL") else "INCREMENTAL"
            ),
            "compiled_source_units": (
                list(self.compiled_units_override)
                if self.compiled_units_override is not None
                else ([] if self.omit_compilation else ["src/example/App.java"])
            ),
            "changed_classes": (
                ["example/App.class"] if before != after else []
            ),
            "deleted_classes": [],
            "changed_resources": (
                ["META-INF/generated.json"]
                if self.resource_value is not None and self.resource_value != old_resource
                else []
            ),
            "deleted_resources": [],
            "error_count": 1 if self.fail_compile else 0,
            "warning_count": 0,
            "diagnostic_details": list(self.diagnostics),
            "diagnostics_truncated": self.diagnostics_truncated,
        }

    def close(self) -> bool:
        self.closed = True
        return True

    def force_close(self) -> bool:
        return self.close()


def _candidate(tmp_path: Path) -> JdtCandidate:
    return JdtCandidate(
        candidate_id="test",
        root=tmp_path / "candidate",
        launcher=tmp_path / "candidate/launcher.jar",
        worker_java_sha256="unused",
        lock={},
    )


def test_unbuilt_test_dependency_is_kept_for_workspace_resolution(tmp_path):
    output = tmp_path / "upstream/build/classes/java/main"
    session = PersistentJdtCompileSession(
        root=tmp_path / "session", candidate=_candidate(tmp_path),
        worker_java_home=tmp_path / "jdk", source_roots=(),
        classpath_entries=(), test_classpath_entries=(output,),
        source_encoding="UTF-8",
    )
    assert session.test_classpath_entries == (output.resolve(),)
    assert not output.exists()


def test_portable_product_candidate_accepts_verified_minimum_worker_jdk(
    tmp_path: Path,
    monkeypatch,
) -> None:
    java_home = tmp_path / "jdk"
    java = java_home / "bin" / ("java.exe" if os.name == "nt" else "java")
    java.parent.mkdir(parents=True)
    java.write_bytes(b"portable-java")
    candidate = JdtCandidate(
        candidate_id="product",
        root=tmp_path / "candidate",
        launcher=tmp_path / "launcher.jar",
        worker_java_sha256=None,
        lock={},
        worker_java_minimum=17,
    )
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(
            stderr=(
                'openjdk version "17.0.16" 2025-07-15\n'
                "    sun.arch.data.model = 64\n"
            ),
            stdout="",
        ),
    )

    runtime = candidate.verify_worker_java(java_home)
    assert runtime.executable == java
    assert runtime.major == 17
    assert runtime.data_model == 64


def test_invalid_worker_override_uses_locked_minimum_without_a_second_probe(tmp_path, monkeypatch):
    home = tmp_path / "worker"
    monkeypatch.setenv("JOLINK_WORKER_JAVA_HOME", str(home))
    candidate = JdtCandidate(candidate_id="test", root=tmp_path, launcher=tmp_path / "launcher",
                             worker_java_sha256=None, lock={"worker_runtime": "temurin-21"}, worker_java_minimum=21)
    with pytest.raises(JdtCompileError) as missing:
        candidate.select_worker_java()
    assert missing.value.context["worker_java"]["major"] is None
    java = home / "bin" / ("java.exe" if os.name == "nt" else "java")
    java.parent.mkdir(parents=True)
    java.touch()
    calls = []
    def probe(*args, **kwargs):
        calls.append(args)
        return SimpleNamespace(stderr='openjdk version "17.0.1"', stdout="")
    monkeypatch.setattr(subprocess, "run", probe)
    with pytest.raises(JdtCompileError) as old:
        candidate.select_worker_java()
    assert len(calls) == 1
    assert old.value.context["worker_java"] == {
        "source": "JOLINK_WORKER_JAVA_HOME", "major": 17, "required_minimum": 21}


def test_worker_selection_prefers_build_jdk_and_skips_32_bit(
    tmp_path: Path,
    monkeypatch,
) -> None:
    build = tmp_path / "build-jdk"
    target = tmp_path / "target-jdk"
    fallback = tmp_path / "fallback-jdk"
    for home in (build, target, fallback):
        java = home / "bin/java"
        java.parent.mkdir(parents=True)
        java.write_bytes(b"java")
    candidate = JdtCandidate(
        candidate_id="product",
        root=tmp_path / "candidate",
        launcher=tmp_path / "launcher.jar",
        worker_java_sha256=None,
        lock={},
        worker_java_minimum=8,
        worker_class_major=52,
    )
    observed = {
        build: WorkerJavaRuntime(build, build / "bin/java", 17, 64),
        target: WorkerJavaRuntime(target, target / "bin/java", 8, 64),
        fallback: WorkerJavaRuntime(fallback, fallback / "bin/java", 8, 64),
    }
    monkeypatch.setattr(
        JdtCandidate,
        "verify_worker_java",
        lambda self, home: observed[home],
    )
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    monkeypatch.setenv("JAVA_HOME", str(fallback))

    selected = candidate.select_worker_java((build, target))

    assert selected.home == build
    assert selected.major == 17


def test_lombok_add_opens_depends_on_worker_java_major() -> None:
    assert lombok_worker_jvm_arguments(8, lombok_enabled=True) == ()
    assert lombok_worker_jvm_arguments(11, lombok_enabled=True) == (
        "--add-opens=java.base/java.lang=ALL-UNNAMED",
    )
    assert lombok_worker_jvm_arguments(17, lombok_enabled=False) == ()


def test_target_java8_platform_is_selected_separately_from_runtime_jdk(
    tmp_path: Path,
    monkeypatch,
) -> None:
    runtime = tmp_path / "runtime-11"
    runtime.joinpath("lib").mkdir(parents=True)
    runtime.joinpath("lib/jrt-fs.jar").write_bytes(b"jrt")
    runtime.joinpath("release").write_text('JAVA_VERSION="11"\n')
    target = tmp_path / ".jdks/target-8"
    target.joinpath("jre/lib").mkdir(parents=True)
    target.joinpath("jre/lib/rt.jar").write_bytes(b"rt")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.delenv("JAVA_HOME", raising=False)

    assert select_target_system_home((runtime,), 8) == target


def _session(tmp_path: Path, monkeypatch) -> tuple[
    PersistentJdtCompileSession, Path, _FakeWorker
]:
    source_root = tmp_path / "project/src/main/java"
    source = source_root / "example/App.java"
    source.parent.mkdir(parents=True)
    source.write_text(
        "package example; class App { int value() { return 1; } }",
        encoding="utf-8",
    )
    session = PersistentJdtCompileSession(
        root=tmp_path / "session",
        candidate=_candidate(tmp_path),
        worker_java_home=tmp_path / "jdk",
        source_roots=(source_root,),
        classpath_entries=(tmp_path / "dependency.jar",),
        source_encoding="UTF-8",
    )
    worker = _FakeWorker(session)
    monkeypatch.setattr(
        session,
        "_start_worker",
        lambda **_kwargs: worker,
    )
    return session, source, worker


def test_snippet_request_preserves_java_text_and_does_not_build(tmp_path, monkeypatch):
    session, _, worker = _session(tmp_path, monkeypatch)
    session.start()
    session.accept_baseline()
    observed = []
    expected = {"ok": False, "diagnostics": ["Unknown method"], "classes": []}

    def command(value):
        observed.append(value)
        return expected

    monkeypatch.setattr(worker, "command", command)
    expression = '"中文\\n" + names.get(0)\n// tail = value'
    result = session.compile_snippet(
        expression, "example.Outer$Inner", ("I", "Ljava/util/List<Ljava/lang/String;>;"),
        ("count", "names"), is_static=True, imports=("java.util.*",),
    )
    assert result is expected
    assert session.ready
    assert len(observed) == 1
    kind, payload = observed[0].split("\t")
    assert kind == "COMPILE_SNIPPET"
    properties = dict(line.split("=", 1) for line in base64.b64decode(payload).decode().splitlines())
    decode = lambda key: base64.b64decode(properties[key]).decode()
    assert decode("expression") == expression
    assert decode("declaring_type") == "example.Outer$Inner"
    assert decode("local_type.1") == "Ljava/util/List<Ljava/lang/String;>;"
    assert decode("local_name.1") == "names"
    assert decode("import.0") == "java.util.*"
    assert properties["is_static"] == "true"
    assert properties["local_count"] == "2"


def test_snippet_requires_an_active_session_and_paired_local_types(tmp_path, monkeypatch):
    session, _, worker = _session(tmp_path, monkeypatch)
    with pytest.raises(JdtCompileError, match="not active"):
        session.compile_snippet("1", "example.App")
    with pytest.raises(ValueError, match="equal lengths"):
        session.compile_snippet("1", "example.App", local_names=("x",))
    assert worker.command_count == 0


def test_persistent_jdt_session_full_then_incremental(
    tmp_path: Path,
    monkeypatch,
) -> None:
    dependency = tmp_path / "dependency.jar"
    dependency.write_bytes(b"dependency")
    session, source, worker = _session(tmp_path, monkeypatch)
    assert session.min_heap_mb == 64
    assert session.max_heap_mb == 2048

    full = session.start()
    session.accept_baseline()
    source.write_text(
        "package example; class App { int value() { return 2; } }",
        encoding="utf-8",
    )
    incremental = session.compile((source,))

    assert full.compile_ok is True
    assert full.actual_build_kind == "FULL"
    assert incremental.compile_ok is True
    assert incremental.actual_build_kind == "INCREMENTAL"
    assert incremental.compiled_source_count == 1
    assert incremental.changed_classes == ("example/App.class",)
    assert incremental.source_changes_pending is False
    assert session.close() is True
    assert worker.closed is True


def test_local_workspace_reopens_then_compiles_detected_source_changes(
    tmp_path: Path,
    monkeypatch,
) -> None:
    project = tmp_path / "project"
    source_root = project / "src/main/java"
    source = source_root / "example/App.java"
    source.parent.mkdir(parents=True)
    source.write_text(
        "package example; class App { int value() { return 1; } }",
        encoding="utf-8",
    )
    dependency = tmp_path / "dependency.jar"
    dependency.write_bytes(b"dependency")
    store = JdtWorkspaceStore(tmp_path / "cache")
    identity = {"build_world_fingerprint": "world", "candidate": "test"}

    first_lease = store.claim(
        project_root=project,
        module_root=project,
        identity=identity,
    )
    assert first_lease.reusable is False
    first = PersistentJdtCompileSession(
        root=first_lease.root,
        candidate=_candidate(tmp_path),
        worker_java_home=tmp_path / "jdk",
        source_roots=(source_root,),
        classpath_entries=(dependency,),
        source_encoding="UTF-8",
        preserve_root_on_close=True,
    )
    first_worker = _FakeWorker(first)
    monkeypatch.setattr(first, "_start_worker", lambda **_kwargs: first_worker)
    assert first.start().actual_build_kind == "FULL"
    first.accept_baseline()
    first_lease.mark_initialized()
    first_lease.checkpoint()
    assert json.loads(
        first_lease.state_file.read_text(encoding="utf-8")
    )["clean_shutdown"] is True
    first_lease.mark_dirty()
    assert json.loads(
        first_lease.state_file.read_text(encoding="utf-8")
    )["clean_shutdown"] is False
    first_lease.checkpoint()
    assert first.close() is True
    first_lease.release(clean=first.last_close_clean)

    source.write_text(
        "package example; class App { int value() { return 2; } }",
        encoding="utf-8",
    )
    second_lease = store.claim(
        project_root=project,
        module_root=project,
        identity=identity,
    )
    assert second_lease.reusable is True
    second = PersistentJdtCompileSession(
        root=second_lease.root,
        candidate=_candidate(tmp_path),
        worker_java_home=tmp_path / "jdk",
        source_roots=(source_root,),
        classpath_entries=(dependency,),
        source_encoding="UTF-8",
        preserve_root_on_close=True,
    )
    second_worker = _FakeWorker(second)

    def reopen(**_kwargs):
        second._worker_ready_frame = {
            "workspace_project_state": "reopened"
        }
        return second_worker

    monkeypatch.setattr(second, "_start_worker", reopen)
    restored = second.start(
        reuse_workspace=True,
        build_on_reuse=False,
    )
    assert restored.actual_build_kind is None
    second.accept_baseline()
    assert second.workspace_source_changes() == (source.resolve(),)
    incremental = second.compile(second.workspace_source_changes())
    assert incremental.actual_build_kind == "INCREMENTAL"
    assert incremental.compiled_source_units == ("src/example/App.java",)
    second_lease.mark_initialized()
    assert second.close() is True
    second_lease.release(clean=second.last_close_clean)

    state = json.loads(
        second_lease.state_file.read_text(encoding="utf-8")
    )
    assert state["clean_shutdown"] is True


def test_saved_workspace_is_reused_without_unclean_shutdown_audit(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    store = JdtWorkspaceStore(tmp_path / "cache")
    identity = {"build_world_fingerprint": "world"}
    first = store.claim(
        project_root=project,
        module_root=project,
        identity=identity,
    )
    first.root.joinpath("workspace/plain-fixture").mkdir(parents=True)
    first.mark_initialized()
    first.release(clean=False)

    second = store.claim(
        project_root=project,
        module_root=project,
        identity=identity,
    )

    assert second.reusable is True
    assert second.root.exists() is True


def test_persistent_jdt_session_supports_test_only_source_roots(
    tmp_path: Path,
    monkeypatch,
) -> None:
    test_root = tmp_path / "project/test"
    source = test_root / "example/AppTest.java"
    source.parent.mkdir(parents=True)
    source.write_text(
        "package example; class AppTest { int value() { return 1; } }",
        encoding="utf-8",
    )
    dependency = tmp_path / "dependency.jar"
    dependency.write_bytes(b"dependency")
    session = PersistentJdtCompileSession(
        root=tmp_path / "session",
        candidate=_candidate(tmp_path),
        worker_java_home=tmp_path / "jdk",
        source_roots=(),
        classpath_entries=(dependency,),
        source_encoding="UTF-8",
        test_source_roots=(test_root,),
    )

    class TestOnlyWorker(_FakeWorker):
        def command(self, command: str, **kwargs):
            if command == "SAVE":
                return super().command(command, **kwargs)
            self.command_count += 1
            private = self.session.private_test_source / "example/AppTest.java"
            output = self.session.test_output_directory / "example/AppTest.class"
            output.parent.mkdir(parents=True, exist_ok=True)
            before = output.read_bytes() if output.exists() else None
            output.write_bytes(hashlib.sha256(private.read_bytes()).digest())
            after = output.read_bytes()
            return {
                "operation_ok": True,
                "compile_ok": True,
                "actual_build_kind": (
                    "FULL" if command.endswith("FULL") else "INCREMENTAL"
                ),
                "compiled_source_units": ["test-src/example/AppTest.java"],
                "changed_classes": (
                    ["example/AppTest.class"] if before != after else []
                ),
                "deleted_source_units": [],
                "deleted_classes": [],
                "error_count": 0,
                "warning_count": 0,
                "diagnostic_details": [],
                "diagnostics_truncated": False,
                "main_compile_ok": True,
                "test_compile_ok": True,
            }

    worker = TestOnlyWorker(session)
    monkeypatch.setattr(session, "_start_worker", lambda **_kwargs: worker)

    full = session.start()
    session.accept_baseline()
    source.write_text(
        "package example; class AppTest { int value() { return 2; } }",
        encoding="utf-8",
    )
    incremental = session.compile((source,))

    assert full.compile_ok is True
    assert full.compiled_source_units == ("test-src/example/AppTest.java",)
    assert incremental.compile_ok is True
    assert incremental.compiled_source_units == (
        "test-src/example/AppTest.java",
    )
    assert session.close() is True


def test_compile_ready_is_false_until_initial_full_build_completes(
    tmp_path: Path,
    monkeypatch,
) -> None:
    dependency = tmp_path / "dependency.jar"
    dependency.write_bytes(b"dependency")
    session, _source, worker = _session(tmp_path, monkeypatch)
    entered = threading.Event()
    release = threading.Event()

    def block_full() -> None:
        entered.set()
        assert release.wait(5)

    worker.on_build = block_full
    result: list[object] = []
    thread = threading.Thread(target=lambda: result.append(session.start()))
    thread.start()
    assert entered.wait(5)

    assert session.ready is False

    release.set()
    thread.join(5)
    assert not thread.is_alive()
    assert result
    assert session.ready is False
    session.accept_baseline()
    assert session.ready is True


def test_package_mapping_persistence_and_changed_files_only(tmp_path, monkeypatch):
    session, _app, worker = _session(tmp_path, monkeypatch)
    root = session.source_roots[0]
    foo = root / "fixtures/deep/Foo.java"
    foo.parent.mkdir(parents=True)
    foo.write_text("class Foo {}")
    assert session.start().compile_ok
    session.accept_baseline()
    private = session.private_source / "Foo.java"
    assert session._source_map[foo] == private
    assert not (session.private_source / "fixtures/deep/Foo.java").exists()
    assert json.loads((session.root / "source-index.json").read_text())["sources"][str(foo)][0] == "src/Foo.java"

    def no_parse(*args):
        raise AssertionError("unchanged source was parsed")

    with monkeypatch.context() as patch:
        patch.setattr(session_module, "source_relative_path", no_parse)
        session._restore_persisted_source_map()
        assert session.workspace_source_changes() == ()
        assert session.compile(()).compiled_source_count == 0
        assert session.compile((foo,)).compiled_source_count == 0

    parsed = []
    original_parser = session_module.source_relative_path
    def parse(content, name, encoding):
        parsed.append(name)
        return original_parser(content, name, encoding)
    monkeypatch.setattr(session_module, "source_relative_path", parse)
    foo.write_text("package moved; class Foo {}")
    session.compile(session.workspace_source_changes())
    assert parsed == ["Foo.java"]
    assert not private.exists()
    assert session._source_map[foo] == session.private_source / "moved/Foo.java"
    assert session.workspace_source_changes() == ()
    assert worker.commands.count("BUILD\tFULL") == 1
    foo.unlink()
    session.compile(session.workspace_source_changes())
    assert foo not in session._source_map
    assert not (session.private_source / "moved/Foo.java").exists()
    assert parsed == ["Foo.java"]  # deletion uses saved path, no content read
    session._restore_persisted_source_map()
    assert session.workspace_source_changes() == ()


def test_old_source_index_remaps_once_without_forcing_full(tmp_path, monkeypatch):
    session, _app, worker = _session(tmp_path, monkeypatch)
    session.start()
    session.accept_baseline()
    foo = session.source_roots[0] / "deep/Foo.java"
    foo.parent.mkdir(parents=True)
    foo.write_text("class Foo {}")
    old = session.private_source / "deep/Foo.java"
    old.parent.mkdir(parents=True)
    old.write_bytes(foo.read_bytes())
    session._remember_source(foo, old)
    session.save_source_index()
    index = session.root / "source-index.json"
    value = json.loads(index.read_text())
    value.pop("source_layout")
    index.write_text(json.dumps(value))
    session._restore_persisted_source_map()
    session.compile(session.workspace_source_changes())
    assert not old.exists()
    assert session._source_map[foo] == session.private_source / "Foo.java"
    assert worker.commands.count("BUILD\tFULL") == 1
    session._restore_persisted_source_map()
    assert session.workspace_source_changes() == ()


def test_package_mapping_collision_and_batch_swap(tmp_path, monkeypatch):
    session, _app, _worker = _session(tmp_path, monkeypatch)
    root = session.source_roots[0]
    one, two = root / "one/Foo.java", root / "two/Foo.java"
    for path, package in ((one, "a"), (two, "b")):
        path.parent.mkdir(parents=True)
        path.write_text(f"package {package}; class Foo {{}}")
    session.start()
    session.accept_baseline()
    one.write_text("package b; class Foo { int x; }")
    with pytest.raises(JdtCompileError, match="compilation path"):
        session.compile((one,))
    assert (session.private_source / "a/Foo.java").exists()
    assert (session.private_source / "b/Foo.java").read_text() == "package b; class Foo {}"
    two.write_text("package a; class Foo { int y; }")
    session.compile((one, two))
    assert session._source_map[one] == session.private_source / "b/Foo.java"
    assert session._source_map[two] == session.private_source / "a/Foo.java"


def test_module_layout_uses_each_scope_encoding(tmp_path):
    from jolink_runtime.launch.jdt_modules import ModuleCompileSession

    module = tmp_path / "project"
    main, test = module / "main", module / "tests"
    main.mkdir(parents=True)
    test.mkdir()
    one, two = main / "One.java", test / "Two.java"
    one.write_bytes("package 中文; class One {}".encode("gbk"))
    two.write_bytes("package 中文; class Two {}".encode("utf-8"))
    session = ModuleCompileSession(
        root=tmp_path / "session", candidate=_candidate(tmp_path),
        worker_java_home=tmp_path / "jdk", source_roots=(main,),
        classpath_entries=(), source_encoding="UTF-8", target_module=module,
        split_tests=True,
        modules=({
            "module_root": str(module), "source_roots": [str(main)],
            "test_source_roots": [str(test)], "source_encoding": "GBK",
            "output_directory": str(module / "target/classes"),
            "test_output_directory": str(module / "target/test-classes"),
            "classpath": [], "test_compiler": {"source_encoding": "UTF-8"},
        },),
    )
    session._materialize_sources()
    for source in (one, two):
        mirrored = session._source_map[source]
        assert mirrored.parts[-2:] == ("中文", source.name)
        assert mirrored.read_bytes() == source.read_bytes()
    session.save_source_index()
    session._restore_persisted_source_map()
    assert session.workspace_source_changes() == ()


def test_initial_full_uses_frozen_launch_sources_then_incremental_reads_live_edit(
    tmp_path: Path,
    monkeypatch,
) -> None:
    source_root = tmp_path / "project/src/main/java"
    source = source_root / "example/App.java"
    source.parent.mkdir(parents=True)
    baseline_text = "package example; class App { int value() { return 1; } }"
    edited_text = "package example; class App { int value() { return 2; } }"
    source.write_text(baseline_text, encoding="utf-8")
    snapshot_root = tmp_path / "launch-snapshot"
    snapshot = snapshot_root / "example/App.java"
    snapshot.parent.mkdir(parents=True)
    snapshot.write_text(baseline_text, encoding="utf-8")
    source.write_text(edited_text, encoding="utf-8")
    dependency = tmp_path / "dependency.jar"
    dependency.write_bytes(b"dependency")
    session = PersistentJdtCompileSession(
        root=tmp_path / "session",
        candidate=_candidate(tmp_path),
        worker_java_home=tmp_path / "jdk",
        source_roots=(source_root,),
        baseline_source_roots=(snapshot_root,),
        classpath_entries=(dependency,),
        source_encoding="UTF-8",
    )
    worker = _FakeWorker(session)
    monkeypatch.setattr(session, "_start_worker", lambda **_kwargs: worker)

    full = session.start()
    session.accept_baseline()
    full_bytes = (session.output_directory / "example/App.class").read_bytes()
    incremental = session.compile((source,))
    incremental_bytes = (
        session.output_directory / "example/App.class"
    ).read_bytes()

    assert full.compile_ok is True
    assert full_bytes == hashlib.sha256(baseline_text.encode()).digest()
    assert incremental.compile_ok is True
    assert incremental.changed_classes == ("example/App.class",)
    assert incremental_bytes == hashlib.sha256(edited_text.encode()).digest()


def test_publication_delta_accumulates_until_runtime_apply_is_confirmed(
    tmp_path: Path,
    monkeypatch,
) -> None:
    dependency = tmp_path / "dependency.jar"
    dependency.write_bytes(b"dependency")
    session, source, _worker = _session(tmp_path, monkeypatch)
    session.start()
    session.accept_baseline()

    source.write_text(
        "package example; class App { int value() { return 2; } }",
        encoding="utf-8",
    )
    first = session.compile((source,))
    source.write_text(
        "package example; class App { int value() { return 3; } }",
        encoding="utf-8",
    )
    second = session.compile((source,))

    assert first.runtime_changed_classes == ("example/App.class",)
    assert second.runtime_changed_classes == ("example/App.class",)

    session.mark_published()
    third = session.compile((source,))
    assert third.changed_classes == ()
    assert third.runtime_changed_classes == ()


def test_accept_and_apply_baselines_do_not_hash_output_files(tmp_path, monkeypatch):
    (tmp_path / "dependency.jar").write_bytes(b"dependency")
    session, _source, _worker = _session(tmp_path, monkeypatch)
    session.start()
    monkeypatch.setattr(
        "jolink_runtime.launch.jdt_compile_session._sha256_file",
        lambda _path: (_ for _ in ()).throw(AssertionError("unexpected file hash")),
    )
    session.accept_baseline()
    session.mark_published()
    session.reset_publication_baseline(tmp_path / "unused-output")


def test_unchanged_source_does_not_call_worker_build(tmp_path, monkeypatch):
    (tmp_path / "dependency.jar").write_bytes(b"dependency")
    session, source, worker = _session(tmp_path, monkeypatch)
    session.start()
    session.accept_baseline()
    worker.command = lambda _command: (_ for _ in ()).throw(
        AssertionError("unexpected BUILD for unchanged source")
    )
    result = session.compile((source,))
    assert result.compile_ok
    assert result.compiled_source_count == 0
    assert result.runtime_changed_classes == ()


def test_config_refresh_uses_worker_lock_and_forces_unchanged_source(tmp_path, monkeypatch):
    session, source, worker = _session(tmp_path, monkeypatch)
    session.start()
    session.accept_baseline()

    def refresh(_client, _sources, **_options):
        assert session._operation_lock.locked()
        return {source}

    monkeypatch.setattr(session._lombok, "refresh", refresh)
    assert session.workspace_source_changes() == (source,)
    result = session.compile(())
    assert result.actual_build_kind == "INCREMENTAL"
    assert result.compiled_source_count == 1
    assert worker.commands[-2].startswith("BUILD\tINCREMENTAL\t")


def test_processor_input_only_change_compiles_and_saves_prebuild_snapshot(tmp_path, monkeypatch):
    session, source, worker = _session(tmp_path, monkeypatch)
    auxiliary = tmp_path / "template.txt"
    auxiliary.write_text("alpha")
    session.processor_entries = (tmp_path / "processor.jar",)
    session.processor_options = {"anyName": str(auxiliary)}
    session.start()
    session.accept_baseline()
    assert not session.workspace_source_changes()
    auxiliary.write_text("bravo")
    assert session.workspace_source_changes() == (source,)
    # Another change while APT runs must not be stamped as already compiled.
    worker.on_build = lambda: auxiliary.write_text("changed-during-build")
    result = session.compile(())
    assert result.actual_build_kind == "INCREMENTAL"
    assert result.compiled_source_count == 1
    assert session.workspace_source_changes() == (source,)
    worker.on_build = None
    worker.fail_compile = True
    assert not session.compile(()).compile_ok
    saved = json.loads((session.root / "source-index.json").read_text())
    assert saved["processor_file_inputs"] == session._processor_inputs.snapshot()
    auxiliary.write_text("recover")
    worker.fail_compile = False
    assert session.compile(()).compile_ok
    assert not session.workspace_source_changes()


def test_discovered_source_path_resource_uses_shared_persisted_invalidation(tmp_path, monkeypatch):
    session, source, worker = _session(tmp_path, monkeypatch)
    resource = tmp_path / "template.txt"
    resource.write_text("alpha")
    session.processor_entries = (tmp_path / "processor.jar",)
    # No -A path is provided; only the Worker's actual read discovers this input.
    worker.processor_reads = {session.private_project.name: {
        str(resource): [resource.stat().st_mtime_ns, resource.stat().st_size]}}
    session.start()
    session.accept_baseline()
    saved = json.loads((session.root / "source-index.json").read_text())
    assert str(resource) in saved["processor_file_inputs"][str(session.private_project)]
    assert not session.workspace_source_changes()
    resource.write_text("bravo")
    assert session.workspace_source_changes() == (source,)
    assert session.compile(()).actual_build_kind == "INCREMENTAL"
    # A later incremental compilation need not visit/read every old dependency.
    worker.processor_reads = {}
    session._restore_persisted_source_map()
    resource.unlink()
    assert session.workspace_source_changes() == (source,)


def test_explicit_empty_processor_sourcepath_does_not_fall_back_to_sources(tmp_path, monkeypatch):
    session, source, worker = _session(tmp_path, monkeypatch)
    session.processor_entries = (tmp_path / "processor.jar",)
    session.processor_source_roots = ()
    session.start()
    mapping = (session.root / "apt-source-paths.txt").read_text().splitlines()
    assert mapping == [base64.b64encode(session.private_project.name.encode()).decode()]


@pytest.mark.parametrize("restore", ["_restore_persisted_source_map", "_synchronize_persisted_sources"])
def test_legacy_source_index_initializes_processor_inputs_once(tmp_path, monkeypatch, restore):
    session, source, worker = _session(tmp_path, monkeypatch)
    auxiliary = tmp_path / "input.txt"
    auxiliary.write_text("stable")
    session.processor_entries = (tmp_path / "processor.jar",)
    session.processor_options = {"custom": str(auxiliary)}
    session.start()
    session.accept_baseline()
    index = session.root / "source-index.json"
    legacy = json.loads(index.read_text())
    legacy.pop("processor_file_inputs")
    index.write_text(json.dumps(legacy))
    getattr(session, restore)()
    assert session.workspace_source_changes() == (source,)
    result = session.compile(())
    assert result.actual_build_kind == "INCREMENTAL"
    assert not session.workspace_source_changes()
    assert json.loads(index.read_text())["processor_file_inputs"]


def test_build_saves_jdt_state_and_source_index_before_return(tmp_path, monkeypatch):
    session, source, worker = _session(tmp_path, monkeypatch)
    session.start()
    session.accept_baseline()
    assert worker.commands == ["BUILD\tFULL", "SAVE"]
    index = session.root / "source-index.json"
    full = json.loads(index.read_text(encoding="utf-8"))
    assert full["compile_state"] == "valid"
    assert full["sources"][str(source)][1] == list(session._source_stamp(source))

    source.write_text(
        "package example; class App { int value() { return 2; } }",
        encoding="utf-8",
    )
    result = session.compile((source,))
    assert result.compile_ok
    assert worker.commands[-2].startswith("BUILD\tINCREMENTAL\t")
    assert worker.commands[-1] == "SAVE"
    updated = json.loads(index.read_text(encoding="utf-8"))
    assert updated["sources"][str(source)][1] == list(session._source_stamp(source))
    calls = worker.command_count
    session.compile((source,))
    assert worker.command_count == calls


@pytest.mark.parametrize("setting", [None, "0", "1"])
def test_optional_gc_follows_saved_full_incremental_and_error(
    tmp_path, monkeypatch, caplog, setting
):
    if setting is None:
        monkeypatch.delenv("JOLINK_JDT_GC_AFTER_BUILD", raising=False)
    else:
        monkeypatch.setenv("JOLINK_JDT_GC_AFTER_BUILD", setting)
    caplog.set_level(logging.INFO)
    session, source, worker = _session(tmp_path, monkeypatch)
    saved_states = []

    def observe_gc():
        assert worker.commands[-2:] == ["SAVE", "GC"]
        saved = json.loads((session.root / "source-index.json").read_text())
        assert saved["sources"][str(source)][1] == list(session._source_stamp(source))
        saved_states.append(saved["compile_state"])

    worker.on_gc = observe_gc
    try:
        assert session.start().compile_ok
        session.accept_baseline()
        for fail in (False, True):
            source.write_text(f"package example; class App {{ int value = {int(fail) + 2}; }}")
            worker.fail_compile = fail
            worker.diagnostics = [{"message": "compile error"}] if fail else []
            result = session.compile((source,))
            assert result.compile_ok is not fail
            assert result.error_count == int(fail)
            assert result.diagnostics == tuple(worker.diagnostics)
            before = list(worker.commands)
            # Cached success and cached failure both skip BUILD/SAVE/GC.
            assert session.compile((source,)).compile_ok is not fail
            assert worker.commands == before
        if setting == "1":
            assert saved_states == ["valid", "valid", "failed"]
            assert worker.commands.count("GC") == 3
            assert caplog.text.count("jdt.gc.requested") == 3
            assert "status=gc_requested" in caplog.text
            assert "heap_used_bytes=1024 heap_committed_bytes=4096" in caplog.text
        else:
            assert "GC" not in worker.commands
            assert "jdt.gc.requested" not in caplog.text
    finally:
        session.close()


def test_worker_noop_build_does_not_request_gc(tmp_path, monkeypatch):
    monkeypatch.setenv("JOLINK_JDT_GC_AFTER_BUILD", "1")
    session, source, worker = _session(tmp_path, monkeypatch)
    session.start()
    session.accept_baseline()
    original_command = worker.command

    def command(value, **kwargs):
        result = original_command(value, **kwargs)
        if value.startswith("BUILD"):
            result["actual_build_kind"] = None
            result["compiled_source_units"] = []
        return result

    worker.command = command
    before = worker.commands.count("GC")
    try:
        result = session._build("INCREMENTAL", source_changes_pending=False)
        assert result.actual_build_kind is None
        assert worker.commands.count("GC") == before
    finally:
        session.close()


def test_gc_duration_is_included_in_compilation_duration(tmp_path, monkeypatch):
    from jolink_runtime.launch import jdt_compile_session as module

    monkeypatch.setenv("JOLINK_JDT_GC_AFTER_BUILD", "1")
    clock = [10.0]
    monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    session, _, worker = _session(tmp_path, monkeypatch)
    worker.on_gc = lambda: clock.__setitem__(0, clock[0] + 0.125)
    try:
        result = session.start()
        assert result.elapsed_ms == 125.0
        assert result.jdt_build_ms == 0.0
    finally:
        session.close()


def test_gc_does_not_depend_on_info_logging(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("JOLINK_JDT_GC_AFTER_BUILD", "1")
    caplog.set_level(logging.ERROR)
    session, _, worker = _session(tmp_path, monkeypatch)
    try:
        assert session.start().compile_ok
        assert worker.commands == ["BUILD\tFULL", "SAVE", "GC"]
        assert "jdt.gc.requested" not in caplog.text
    finally:
        session.close()


def test_gc_transport_failure_uses_existing_worker_error_path(tmp_path, monkeypatch):
    monkeypatch.setenv("JOLINK_JDT_GC_AFTER_BUILD", "1")
    session, source, worker = _session(tmp_path, monkeypatch)
    session.start()
    session.accept_baseline()
    source.write_text("package example; class App { int value = 2; }")

    def fail_gc():
        raise JdtCompileError("JDT_WORKER_TIMEOUT", "GC reply did not arrive")

    worker.on_gc = fail_gc
    with pytest.raises(JdtCompileError, match="GC reply did not arrive"):
        session.compile((source,))
    assert worker.closed
    assert worker.commands[-2:] == ["SAVE", "GC"]
    assert json.loads((session.root / "source-index.json").read_text())["compile_state"] == "valid"


def test_build_log_distinguishes_incremental_request_from_full_fallback(tmp_path, monkeypatch, caplog):
    session, source, worker = _session(tmp_path, monkeypatch)
    session.start()
    session.accept_baseline()
    source.write_text("package example; class App { int value() { return 2; } }", encoding="utf-8")
    original = worker.command

    def command(value, **kwargs):
        frame = original(value, **kwargs)
        if value.startswith("BUILD"):
            frame["actual_build_kind"] = "FULL"
            frame["build_diagnostics"] = {
                "source": "jdt_builder_trace",
                "decisions": [{"project": "plain-fixture", "reason": "INCREMENTAL_LOOP_LIMIT_EXCEEDED"}],
                "incremental_loop_limit": 10,
                "truncated": False,
            }
        return frame

    worker.command = command
    with caplog.at_level(logging.INFO):
        changes = session.workspace_source_changes()
        result = session.compile(changes)
    assert result.actual_build_kind == "FULL"
    assert "changed_sources=1" in caplog.text
    assert "requested=INCREMENTAL actual=FULL full_fallback=True" in caplog.text
    assert "INCREMENTAL_LOOP_LIMIT_EXCEEDED" in caplog.text
    assert "jdt.workspace.saved" in caplog.text


def test_save_rejection_does_not_report_compile_success_or_retry_full(
    tmp_path, monkeypatch
):
    session, source, worker = _session(tmp_path, monkeypatch)
    session.start()
    session.accept_baseline()
    before = (session.root / "source-index.json").read_bytes()
    source.write_text(
        "package example; class App { int value() { return 2; } }",
        encoding="utf-8",
    )
    worker.save_ok = False
    with pytest.raises(JdtCompileError) as error:
        session.compile((source,))
    assert error.value.error_code == "JDT_WORKSPACE_SAVE_FAILED"
    assert worker.closed
    assert worker.commands[-2].startswith("BUILD\tINCREMENTAL\t")
    assert worker.commands[-1] == "SAVE"
    assert (session.root / "source-index.json").read_bytes() == before


def test_saved_source_index_remembers_actual_compile_failure(tmp_path, monkeypatch):
    session, source, worker = _session(tmp_path, monkeypatch)
    session.start()
    session.accept_baseline()
    source.write_text("package example; this does not compile", encoding="utf-8")
    worker.fail_compile = True
    worker.diagnostics = [{"message": "Syntax error", "severity_name": "error"}]
    assert session.compile((source,)).compile_ok is False
    assert worker.commands[-1] == "SAVE"

    # Simulate loading the persisted facts in a new compiler instance.
    session._working_compile_state = "unknown"
    session._last_compile_error_count = 0
    session._last_compile_diagnostics = ()
    session._restore_persisted_source_map()
    assert session.working_compile_state == "failed"
    assert session.last_compile_error_count == 1
    assert session.last_compile_diagnostics[0]["message"] == "Syntax error"
    before = worker.command_count
    assert session.compile((source,)).compile_ok is False
    assert worker.command_count == before


def test_compile_failure_keeps_mutable_output_non_publishable(
    tmp_path: Path,
    monkeypatch,
) -> None:
    (tmp_path / "dependency.jar").write_bytes(b"dependency")
    session, source, worker = _session(tmp_path, monkeypatch)
    session.start()
    session.accept_baseline()
    baseline = (
        session.output_directory / "example/App.class"
    ).read_bytes()
    source.write_text("broken source", encoding="utf-8")
    worker.fail_compile = True
    worker.diagnostics = [
        {
            "resource": "src/example/App.java",
            "line": 1,
            "severity_name": "ERROR",
            "message": "syntax error",
        }
    ]

    failed = session.compile((source,))

    assert failed.compile_ok is False
    assert failed.error_count == 1
    assert session.working_compile_state == "failed"
    assert session.last_compile_error_count == 1
    assert session.last_compile_diagnostics[0]["message"] == "syntax error"
    assert failed.output_directory.joinpath(
        "example/App.class"
    ).read_bytes() == baseline
    worker.fail_compile = False
    worker.diagnostics = []
    source.write_text(
        "package example; class App { int value() { return 2; } }",
        encoding="utf-8",
    )
    recovered = session.compile((source,))
    assert recovered.compile_ok is True
    assert session.working_compile_state == "valid"
    assert session.last_compile_error_count == 0
    assert recovered.runtime_changed_classes == ("example/App.class",)


def test_source_edit_during_compile_is_detected_on_next_source_scan(
    tmp_path: Path,
    monkeypatch,
) -> None:
    (tmp_path / "dependency.jar").write_bytes(b"dependency")
    session, source, worker = _session(tmp_path, monkeypatch)
    session.start()
    session.accept_baseline()
    source.write_text(
        "package example; class App { int value() { return 2; } }",
        encoding="utf-8",
    )
    def edit_during_build():
        before = source.stat()
        source.write_text(
            "package example; class App { int value() { return 3; } }",
            encoding="utf-8",
        )
        # Two same-size writes can share a filesystem timestamp on Windows.
        os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000_000))

    worker.on_build = edit_during_build

    result = session.compile((source,))

    assert result.compile_ok is True
    assert result.source_changes_pending is False
    assert session.workspace_source_changes() == (source.resolve(),)






def test_workspace_source_changes_tracks_unpublished_edits(
    tmp_path: Path,
    monkeypatch,
) -> None:
    (tmp_path / "dependency.jar").write_bytes(b"dependency")
    session, source, _worker = _session(tmp_path, monkeypatch)
    session.start()
    session.accept_baseline()
    assert session.workspace_source_changes() == ()

    source.write_text(
        "package example; class App { int value() { return 2; } }",
        encoding="utf-8",
    )
    assert session.workspace_source_changes() == (source.resolve(),)

    session.compile((source,))
    assert session.workspace_source_changes() == ()


def test_source_addition_and_deletion_update_private_mirror_and_outputs(
    tmp_path: Path,
    monkeypatch,
) -> None:
    (tmp_path / "dependency.jar").write_bytes(b"dependency")
    session, source, worker = _session(tmp_path, monkeypatch)
    session.start()
    session.accept_baseline()
    added = source.with_name("Added.java")
    added.write_text(
        "package example; class Added { int value() { return 7; } }",
        encoding="utf-8",
    )
    original_command = worker.command

    def lifecycle_command(command: str, **kwargs):
        if command == "SAVE":
            return original_command(command, **kwargs)
        if command.endswith("FULL"):
            return original_command(command)
        private = session.private_source / "example/Added.java"
        output = session.output_directory / "example/Added.class"
        if private.is_file():
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(hashlib.sha256(private.read_bytes()).digest())
            return {
                "operation_ok": True,
                "compile_ok": True,
                "actual_build_kind": "INCREMENTAL",
                "compiled_source_units": ["src/example/Added.java"],
                "changed_classes": ["example/Added.class"],
                "deleted_classes": [],
                "error_count": 0,
                "warning_count": 0,
                "diagnostic_details": [],
                "diagnostics_truncated": False,
            }
        output.unlink(missing_ok=True)
        return {
            "operation_ok": True,
            "compile_ok": True,
            "actual_build_kind": "INCREMENTAL",
            "compiled_source_units": [],
            "deleted_source_units": ["src/example/Added.java"],
            "changed_classes": [],
            "deleted_classes": ["example/Added.class"],
            "error_count": 0,
            "warning_count": 0,
            "diagnostic_details": [],
            "diagnostics_truncated": False,
        }

    worker.command = lifecycle_command

    added_result = session.compile((added,))
    assert added_result.changed_classes == ("example/Added.class",)
    assert session.workspace_source_changes() == ()

    added.unlink()
    deleted_result = session.compile((added,))
    assert deleted_result.deleted_classes == ("example/Added.class",)
    assert deleted_result.deleted_source_units == (
        "src/example/Added.java",
    )
    assert session.workspace_source_changes() == ()




def test_interrupt_poison_closes_worker_without_waiting_for_operation_lock(
    tmp_path: Path,
    monkeypatch,
) -> None:
    (tmp_path / "dependency.jar").write_bytes(b"dependency")
    session, _source, worker = _session(tmp_path, monkeypatch)
    session.start()
    session.accept_baseline()

    session.interrupt("TEST_CANCELLED")

    assert session.ready is False
    assert worker.closed is True


def test_source_outside_frozen_build_world_is_rejected(
    tmp_path: Path,
    monkeypatch,
) -> None:
    (tmp_path / "dependency.jar").write_bytes(b"dependency")
    session, source, _worker = _session(tmp_path, monkeypatch)
    session.start()
    session.accept_baseline()
    private = session.private_source / "example/App.java"
    private_before = private.read_bytes()
    source.write_text(
        "package example; class App { int value() { return 2; } }",
        encoding="utf-8",
    )
    outside = tmp_path / "Outside.java"
    outside.write_text("class Outside {}", encoding="utf-8")

    with pytest.raises(JdtCompileError) as captured:
        session.compile((source, outside))
    assert captured.value.error_code == "SOURCE_OUTSIDE_BUILD_WORLD"
    assert private.read_bytes() == private_before


def test_timeout_poisons_session_and_rejects_later_build(
    tmp_path: Path,
    monkeypatch,
) -> None:
    (tmp_path / "dependency.jar").write_bytes(b"dependency")
    session, source, worker = _session(tmp_path, monkeypatch)
    session.start()
    session.accept_baseline()
    worker.command_error = JdtCompileError(
        "JDT_WORKER_TIMEOUT", "late result"
    )
    source.write_text("package example; class App { int value() { return 2; } }")

    with pytest.raises(JdtCompileError) as timed_out:
        session.compile((source,))
    assert timed_out.value.error_code == "JDT_WORKER_TIMEOUT"
    calls_after_timeout = worker.command_count

    worker.command_error = None
    with pytest.raises(JdtCompileError) as poisoned:
        session.compile((source,))
    assert poisoned.value.error_code == "JDT_SESSION_POISONED"
    assert worker.command_count == calls_after_timeout
    assert worker.closed is True
    assert session.ready is False


def test_start_aborted_closes_worker_and_removes_failed_root(
    tmp_path: Path,
    monkeypatch,
) -> None:
    (tmp_path / "dependency.jar").write_bytes(b"dependency")
    session, _source, worker = _session(tmp_path, monkeypatch)
    original = worker.command

    def aborted(command: str):
        frame = original(command)
        frame["operation_ok"] = False
        return frame

    worker.command = aborted

    with pytest.raises(JdtCompileError) as captured:
        session.start()
    assert captured.value.error_code == "JDT_BUILD_ABORTED"
    assert session.ready is False
    assert worker.closed is True
    assert not session.root.exists()


def test_compile_reports_resource_delta_and_bounded_diagnostics(
    tmp_path: Path,
    monkeypatch,
) -> None:
    (tmp_path / "dependency.jar").write_bytes(b"dependency")
    session, source, worker = _session(tmp_path, monkeypatch)
    worker.resource_value = b"one"
    session.start()
    session.accept_baseline()
    source.write_text(
        "package example; class App { int value() { return 2; } }",
        encoding="utf-8",
    )
    worker.resource_value = b"two"
    worker.diagnostics = [
        {
            "resource": "example/App.java",
            "line": 1,
            "severity_name": "WARNING",
            "message": "bounded warning",
            "private": "not returned",
        }
    ]
    worker.diagnostics_truncated = True

    result = session.compile((source,))

    assert result.changed_resources == ("META-INF/generated.json",)
    assert result.deleted_resources == ()
    assert result.diagnostics == (
        {
            "resource": "example/App.java",
            "line": 1,
            "severity_name": "WARNING",
            "message": "bounded warning",
        },
    )
    assert result.diagnostics_truncated is True


def test_full_captures_native_resources_before_formal_overlay(
    tmp_path: Path,
    monkeypatch,
) -> None:
    (tmp_path / "dependency.jar").write_bytes(b"dependency")
    session, _source, worker = _session(tmp_path, monkeypatch)
    formal = tmp_path / "formal-output/META-INF/generated.json"
    formal.parent.mkdir(parents=True)
    formal.write_bytes(b"formal")
    session.baseline_main_output = formal.parents[1]
    worker.resource_value = b"native"

    session.start()

    native_hash = hashlib.sha256(b"native").hexdigest()
    assert session.native_full_resource_manifest == {
        "main/META-INF/generated.json": native_hash
    }
    assert (
        session.output_directory / "META-INF/generated.json"
    ).read_bytes() == b"formal"


def test_incremental_restores_frozen_formal_resources_before_delta(
    tmp_path: Path,
    monkeypatch,
) -> None:
    (tmp_path / "dependency.jar").write_bytes(b"dependency")
    session, source, worker = _session(tmp_path, monkeypatch)
    formal = tmp_path / "formal-output/message.txt"
    formal.parent.mkdir(parents=True)
    formal.write_bytes(b"formal-resource")
    session.baseline_main_output = formal.parent
    session.start()
    session.accept_baseline()
    source.write_text(
        "package example; class App { int value() { return 2; } }",
        encoding="utf-8",
    )
    worker.delete_resource = True

    result = session.compile((source,))

    assert result.runtime_changed_resources == ()
    assert result.runtime_deleted_resources == ()
    assert (session.output_directory / "message.txt").read_bytes() == (
        b"formal-resource"
    )
    formal.unlink()
    session._restore_frozen_resources()
    assert not (session.output_directory / "message.txt").exists()


def test_close_force_cancels_inflight_compile(
    tmp_path: Path,
    monkeypatch,
) -> None:
    (tmp_path / "dependency.jar").write_bytes(b"dependency")
    session, source, worker = _session(tmp_path, monkeypatch)
    session.start()
    session.accept_baseline()
    entered = threading.Event()
    released = threading.Event()

    def blocked(_command: str):
        entered.set()
        released.wait(5)
        raise JdtCompileError("JDT_WORKER_EXITED", "closed")

    worker.command = blocked
    source.write_text("package example; class App { int value() { return 2; } }")
    worker.force_close = lambda: (released.set() or worker.close())
    errors: list[str] = []

    def compile_in_thread() -> None:
        try:
            session.compile((source,))
        except JdtCompileError as error:
            errors.append(error.error_code)

    thread = threading.Thread(target=compile_in_thread)
    thread.start()
    assert entered.wait(1)
    started = time.monotonic()
    assert session.close() is True
    thread.join(1)

    assert time.monotonic() - started < 1
    assert errors == ["JDT_WORKER_EXITED"]
    assert not thread.is_alive()


def test_candidate_lock_verifies_every_artifact(tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    root = cache / "candidates/test"
    plugins = root / "plugins"
    plugins.mkdir(parents=True)
    configuration = root / "configuration"
    configuration.mkdir()
    plugin = plugins / "worker.jar"
    launcher = plugins / "launcher.jar"
    with zipfile.ZipFile(plugin, "w") as archive:
        archive.writestr(
            "Worker.class",
            b"\xca\xfe\xba\xbe\x00\x00\x00=",
        )
    worker_bytes = plugin.read_bytes()
    launcher.write_bytes(b"launcher")
    config = configuration / "config.ini"
    config.write_bytes(b"config")
    lock = {
        "candidate_id": "test",
        "artifacts": [
            {
                "filename": "launcher.jar",
                "sha256": hashlib.sha256(b"launcher").hexdigest(),
            }
        ],
        "worker_artifact": {
            "filename": "worker.jar",
            "sha256": hashlib.sha256(worker_bytes).hexdigest(),
        },
        "worker_build": {
            "java_home_identity": {"java_binary_sha256": "java-sha"}
        },
        "equinox": {
            "launcher_filename": "launcher.jar",
            "configuration_sha256": hashlib.sha256(b"config").hexdigest(),
        },
    }
    lock_path = tmp_path / "lock.json"
    lock_path.write_text(json.dumps(lock), encoding="utf-8")

    candidate = JdtCandidate.load(lock_path, cache)
    assert candidate.candidate_id == "test"

    plugin.write_bytes(b"changed")
    with pytest.raises(JdtCompileError) as captured:
        JdtCandidate.load(lock_path, cache)
    assert captured.value.error_code == "JDT_CANDIDATE_INTEGRITY_MISMATCH"
    assert captured.value.context == {"artifact": "worker.jar"}


def test_product_candidate_installs_bundles_worker_and_config_atomically(
    tmp_path: Path,
    monkeypatch,
) -> None:
    module_root = Path(__file__).resolve().parents[2] / (
        "src/jolink_runtime/launch"
    )
    worker = base64.b64decode(
        "".join(
            module_root.joinpath(
                "jdt-product-worker.jar.b64"
            ).read_text(encoding="ascii").split()
        ),
        validate=True,
    )
    config = module_root.joinpath("jdt-product-config.ini").read_bytes()
    bundle = b"official-bundle"
    lock = {
        "schema_version": 1,
        "candidate_id": "product-test",
        "worker_java_minimum": 17,
        "worker_class_major": json.loads((module_root / "jdt-product-candidate.json").read_text())["worker_class_major"],
        "repository_url": "https://example.invalid/eclipse",
        "artifacts": [
            {
                "filename": "launcher.jar",
                "sha256": hashlib.sha256(bundle).hexdigest(),
            }
        ],
        "worker_artifact": {
            "filename": "net.jolink.runtime.jdt.worker_0.1.0.jar",
            "sha256": hashlib.sha256(worker).hexdigest(),
        },
        "equinox": {
            "launcher_filename": "launcher.jar",
            "configuration_sha256": hashlib.sha256(config).hexdigest(),
        },
    }
    downloads: list[str] = []

    def download(url: str, destination: Path, *, artifact: str, expected_sha256: str) -> str:
        assert expected_sha256 == hashlib.sha256(bundle).hexdigest()
        downloads.append(url)
        assert artifact == "launcher.jar"
        destination.write_bytes(bundle)
        return hashlib.sha256(bundle).hexdigest()

    monkeypatch.setattr(
        JdtCandidate,
        "_download_product_artifact",
        staticmethod(download),
    )
    original_read_bytes = Path.read_bytes

    def crlf_product_config(path: Path) -> bytes:
        value = original_read_bytes(path)
        if path == module_root / "jdt-product-config.ini":
            return value.replace(b"\n", b"\r\n")
        return value

    monkeypatch.setattr(Path, "read_bytes", crlf_product_config)
    product_root = tmp_path / "content-addressed/product-test/lock-sha"
    original_rename = Path.rename
    raced = False

    def publish_from_other_process(source: Path, target: Path) -> Path:
        nonlocal raced
        if target == product_root and not raced:
            raced = True
            shutil.copytree(source, target)
            raise FileExistsError("concurrent product candidate publication")
        return original_rename(source, target)

    monkeypatch.setattr(Path, "rename", publish_from_other_process)

    JdtCandidate._install_product_candidate(
        lock,
        product_root=product_root,
        legacy_roots=(),
    )
    candidate = JdtCandidate._load_root(lock, product_root)

    assert candidate.root == product_root
    assert raced is True
    assert downloads == [
        "https://example.invalid/eclipse/plugins/launcher.jar"
    ]
    assert product_root.joinpath(
        "plugins/net.jolink.runtime.jdt.worker_0.1.0.jar"
    ).read_bytes() == worker
    assert product_root.joinpath(
        "configuration/config.ini"
    ).read_bytes() == config
