import json
from pathlib import Path
from types import SimpleNamespace
import pytest

from jolink_runtime.launch.gradle_native_session import GradleNativeSession
from jolink_runtime.launch.jdt_compile_session import JdtCompileError


def compiler(tmp_path, *, named=False, **inputs):
    source = tmp_path / 'src'
    generated = tmp_path / 'generated'
    source.mkdir()
    (source / 'App.java').write_text('class App {}')
    grammar = tmp_path / 'schema.input'
    grammar.write_text('A')
    out = tmp_path / 'classes'
    out.mkdir()
    module = dict(module_root=str(tmp_path), source_roots=[str(source), str(generated)], test_source_roots=[],
                  output_directory=str(out), test_output_directory=str(tmp_path/'test'),
                  preparation_named_outputs=[str(grammar)] if named else [],
                  native_compile=dict(build_root=str(tmp_path), tasks=['classes'], outputs=[str(out)],
                                      resource_inputs=[], extraInputFiles=[str(grammar)], extraGeneratedPaths=[str(generated)],
                                      **inputs))
    return GradleNativeSession(tmp_path/'private', (module,), tmp_path, tmp_path/'jdk'), source, generated, grammar


def test_native_compiler_uses_same_comparison_for_named_preparation_outputs(tmp_path):
    import os
    c, _, _, artifact = compiler(tmp_path, named=True)
    try:
        c.start(run_operation=lambda _: SimpleNamespace(succeeded=True))
        st = artifact.stat()
        os.utime(artifact, ns=(st.st_atime_ns,st.st_mtime_ns+10_000_000_000))
        assert c.workspace_source_changes() == ()
        artifact.write_text('B')
        assert c.workspace_source_changes() == (artifact,)
        artifact.unlink()
        assert c.workspace_source_changes() == (artifact,)
    finally:
        c.close()


def test_native_consumer_reuses_rewritten_generated_java(tmp_path):
    import os
    from jolink_runtime.launch.maven_native_session import MavenNativeSession

    root = tmp_path / "generated"
    root.mkdir()
    file = root / "Value.java"
    file.write_text("class Value {}")
    out = tmp_path / "classes"
    module = dict(module_root=str(tmp_path), build_directory=str(tmp_path),
                  source_roots=[str(root)], test_source_roots=[],
                  output_directory=str(out), test_output_directory=str(tmp_path / "test"),
                  native_compile=dict(build_root=str(tmp_path), outputs=[str(out)],
                                      resource_inputs=[], maven={}))
    compiler = MavenNativeSession(tmp_path / "private", (module,), tmp_path, tmp_path / "jdk")
    try:
        compiler.stamps = compiler._inputs()
        stat = file.stat()
        os.utime(file, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))
        assert compiler.workspace_source_changes() == ()
        file.write_text("class Other {}")
        assert compiler.workspace_source_changes() == (file,)
        file.unlink()
        assert compiler.workspace_source_changes() == (file,)
    finally:
        compiler.close()


def test_maven_commits_generated_sources_and_named_products_together(tmp_path, monkeypatch):
    from jolink_runtime.launch.maven_native_session import MavenNativeSession

    target = tmp_path / "target"
    generated = target / "generated-sources"
    java = generated / "Generated.java"
    product = target / "suite.zip"
    archive = target / "upstream.jar"
    module = dict(module_root=str(tmp_path), build_directory=str(target),
                  source_roots=[str(generated)], test_source_roots=[],
                  output_directory=str(target / "classes"), test_output_directory=str(target / "test-classes"),
                  post_test_products=[str(product)], artifact_products=[str(archive)],
                  native_compile=dict(build_root=str(tmp_path), outputs=[str(target / "classes")],
                                      resource_inputs=[], maven={}))
    c = MavenNativeSession(tmp_path / "private", (module,), tmp_path, tmp_path / "jdk")
    monkeypatch.setattr(c, "_command", lambda _: ("mvn", "test-compile"))

    def build(spec):
        generated.mkdir(parents=True)
        java.write_text("class Generated {}")
        product.write_bytes(b"test")
        archive.write_bytes(b"main")
        return SimpleNamespace(succeeded=True)

    try:
        c.start(run_operation=build)
        assert c.workspace_source_changes() == ()
        java.write_text("class Changed {}")
        product.unlink()
        archive.write_bytes(b"new main")
        assert set(c.workspace_source_changes()) == {java, product, archive}
    finally:
        c.close()


def test_generated_sources_do_not_make_warm_compilation_dirty(tmp_path):
    c, _, generated, grammar = compiler(tmp_path)
    def build(spec):
        generated.mkdir()
        (generated / 'Generated.java').write_text('class Generated {}')
        return SimpleNamespace(succeeded=True)
    try:
        c.start(run_operation=build)
        assert c.workspace_source_changes() == ()
        added = generated / 'HandWritten.java'
        added.write_text('class HandWritten {}')
        assert c.workspace_source_changes() == (added,)
        added.unlink()
        grammar.write_text('changed grammar')
        assert c.workspace_source_changes() == (grammar,)
    finally:
        c.close()


def test_indirect_outputs_refresh_only_watched_files_and_persist(tmp_path):
    stage = tmp_path / "staging"
    metadata = stage / "metadata"
    metadata.mkdir(parents=True)
    old = metadata / "old.xml"
    old.write_text("obsolete")
    new = metadata / "new.xml"
    c, _, _, archive = compiler(tmp_path, named=True, extraInputTrees=[
        {"directory": str(stage), "includes": ["**/*.xml"]}])
    report = c.root / "gradle-init/native-outputs.jsonl"

    def build(spec):
        assert "-Djolink.gradle.recordOutputs=true" in spec.argv
        old.unlink()
        new.write_text("generated")
        (metadata / "ignored.txt").write_text("excluded")
        archive.write_text("repackaged")
        report.write_text(json.dumps([str(metadata)]) + "\n" + json.dumps([str(archive)]) + "\n")
        return SimpleNamespace(succeeded=True)

    try:
        c.start(run_operation=build)
        assert c.workspace_source_changes() == ()
        assert str(old) not in c.stamps and str(new) in c.stamps
        reopened = GradleNativeSession(c.root, c.modules, tmp_path, c.home)
        try:
            result = reopened.start(reuse_workspace=True, run_operation=lambda _: pytest.fail("unexpected rebuild"))
            assert result.compiled_source_count == 0
            new.unlink()
            archive.write_text("external change")
            assert set(reopened.workspace_source_changes()) == {new, archive}
        finally:
            reopened.close()
    finally:
        c.close()


def test_resources_sharing_a_declared_generated_source_tree_keep_their_stamps(tmp_path):
    c, _, generated, _ = compiler(tmp_path)
    c.resources = (generated,)
    resource = generated / "payload.bin"

    def build(spec):
        generated.mkdir()
        resource.write_bytes(b"generated")
        (generated / "Data.java").write_text("class Data {}")
        report = c.root / "gradle-init/native-outputs.jsonl"
        report.write_text(json.dumps([str(generated)]))
        return SimpleNamespace(succeeded=True)

    try:
        c.start(run_operation=build)
        assert c.workspace_source_changes() == ()
        resource.write_bytes(b"external")
        assert c.workspace_source_changes() == (resource,)
    finally:
        c.close()


def test_build_does_not_acknowledge_unowned_edits_or_previous_reports(tmp_path):
    c, source, _, grammar = compiler(tmp_path, extraInputTrees=[{"directory": str(tmp_path / "src")}])
    report = c.root / "gradle-init/native-outputs.jsonl"
    java = source / "App.java"

    def build(spec):
        assert not report.exists()
        report.write_text(json.dumps([str(grammar)]))
        return SimpleNamespace(succeeded=True)

    def next_build(spec):
        assert not report.exists()
        grammar.write_text("external edit during build")
        java.write_text("class App { int change; }")
        report.write_text(json.dumps([str(source)]))
        return SimpleNamespace(succeeded=True)

    try:
        c.start(run_operation=build)
        c._build(next_build)
        assert set(c.workspace_source_changes()) == {grammar, java}
    finally:
        c.close()


def test_failed_build_does_not_commit_intermediate_outputs(tmp_path):
    c, _, _, grammar = compiler(tmp_path)
    success = lambda _: SimpleNamespace(succeeded=True)
    try:
        c.start(run_operation=success)
        saved = c.index.read_bytes()

        def failure(spec):
            # A successful producer may have reported before a downstream
            # compiler failed. Never publish that partial build as current.
            grammar.write_text("partially generated")
            (c.root / "gradle-init/native-outputs.jsonl").write_text(json.dumps([str(grammar)]))
            spec.output_capture.write_text('compile error')
            return SimpleNamespace(succeeded=False, return_code=1)
        with pytest.raises(JdtCompileError):
            c._build(failure)
        assert c.index.read_bytes() == saved
        assert grammar in c.workspace_source_changes()
    finally:
        c.close()


def test_reverting_a_failed_added_source_requests_recovery(tmp_path):
    c, source, _, _ = compiler(tmp_path)
    success = lambda _: SimpleNamespace(succeeded=True)
    try:
        c.start(run_operation=success)
        bad = source/'Bad.java'
        bad.write_text('broken')
        def failure(spec):
            spec.output_capture.write_text('compile error')
            return SimpleNamespace(succeeded=False, return_code=1)
        with pytest.raises(JdtCompileError):
            c._build(failure)
        bad.unlink()
        assert c.workspace_source_changes() == (bad,)
        c._build(success)
        assert c.working_compile_state == 'valid'
        assert c.last_compile_error_count == 0 and not c.last_compile_diagnostics
        assert c.workspace_source_changes() == ()
    finally:
        c.close()
