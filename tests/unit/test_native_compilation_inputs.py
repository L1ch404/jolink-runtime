from pathlib import Path
from types import SimpleNamespace
import pytest

from jolink_runtime.launch.gradle_native_session import GradleNativeSession
from jolink_runtime.launch.jdt_compile_session import JdtCompileError


def compiler(tmp_path, *, named=False):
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
                                      resource_inputs=[], extraInputFiles=[str(grammar)], extraGeneratedPaths=[str(generated)]))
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
