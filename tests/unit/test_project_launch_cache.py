from __future__ import annotations

from pathlib import Path
import pytest

from jolink_runtime.launch.contracts import JvmLaunchPlan, LaunchIntent
from jolink_runtime.launch.build_world_identity import build_world_fingerprint
from jolink_runtime.launch.jdt_compile_session import (
    JdtBuildWorldPlan,
    resource_tree_fingerprint,
)
from jolink_runtime.launch.project_launch_cache import ProjectLaunchCache, stabilize_jdt_plan
from jolink_runtime.launch.toolchain import JavaToolchainCandidate


@pytest.mark.parametrize("processor_roots", [(), (Path("resources.jar"), Path("not-created.zip"), Path("sources"))])
@pytest.mark.parametrize("module_launch", [None, False, True])
def test_cache_reuses_outputs_but_invalidates_changed_pom(
    tmp_path: Path, monkeypatch, processor_roots, module_launch,
) -> None:
    project = tmp_path / "project"
    source = project / "src/main/java/example/App.java"
    resource = project / "src/main/resources/application.yml"
    pom = project / "pom.xml"
    dependency = project / "deps/library.jar"
    java = tmp_path / "jdk/bin/java"
    javac = tmp_path / "jdk/bin/javac"
    for path, content in (
        (source, "class App {}\n"),
        (resource, "name: one\n"),
        (pom, "<project/>\n"),
    ):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    dependency.parent.mkdir(parents=True)
    dependency.write_bytes(b"jar")
    java.parent.mkdir(parents=True)
    java.write_bytes(b"java")
    javac.write_bytes(b"javac")
    platform = tmp_path / "jdk/lib/rt.jar"
    platform.parent.mkdir()
    platform.write_bytes(b"target platform")
    fingerprint = build_world_fingerprint(
        configuration_inputs=(pom,),
        configuration_environment_names=(),
        javac_executable=javac,
        compile_classpath=(dependency,),
    )
    plan = JdtBuildWorldPlan(
        project_root=project,
        module_root=project,
        source_roots=(source.parent.parent,),
        dependency_entries=(dependency,),
        processor_entries=(),
        lombok_entries=(),
        target_java_home=tmp_path / "jdk",
        source_encoding="UTF-8",
        source_level=8,
        generated_source_directory=project / "generated/main",
        processor_source_roots=processor_roots,
        target_level=8,
        fingerprint=fingerprint,
        configuration_inputs=(pom,),
        configuration_environment_names=(),
        javac_executable=javac,
        freshness_entries=(dependency,),
        resource_roots=(resource.parent,),
        resource_fingerprint=resource_tree_fingerprint((resource.parent,)),
    )
    plan = stabilize_jdt_plan(plan, attempt_directory=tmp_path / "attempt")
    toolchain = JavaToolchainCandidate(
        home=tmp_path / "jdk",
        java_executable=java,
        javac_executable=javac,
        source="test",
        detected_major_version=8,
        detected_compiler_major_version=8,
    )
    intent = LaunchIntent(
        source="idea",
        launch_name="App",
        launch_type="java_application",
        main_class="example.App",
        working_directory=project,
    )
    jvm_plan = JvmLaunchPlan(
        java_executable=java,
        classpath=(project / "target/classes", dependency),
        main_class="example.App",
        working_directory=project,
        module_launch=module_launch,
    )
    cache = ProjectLaunchCache(tmp_path / "cache")
    cache.save(
        project_root=project,
        intent=intent,
        build_system="maven",
        build_offline=False,
        build_jdk=toolchain,
        runtime_jdk=toolchain,
        module_output=project / "target/classes",
        generation_input_roots=(project / "target/classes",),
        resource_source_roots=(resource.parent,),
        jvm_plan=jvm_plan,
        jdt_plan=plan,
    )

    source.write_text("class App { int value; }\n", encoding="utf-8")
    resource.write_text("name: two\n", encoding="utf-8")
    original_read = Path.read_bytes

    def read_configuration_only(path):
        assert path.suffix not in {".java", ".class", ".jar"}, path
        return original_read(path)

    def no_recalculation(*args, **kwargs):
        raise AssertionError("a cached launch must not recalculate compiler identity")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_bytes", read_configuration_only)
        patch.setattr("jolink_runtime.launch.jdt_compilation.capture_compilation_configuration", no_recalculation)
        reused = cache.load(
            project_root=project,
            intent=intent,
            build_system="maven",
            ready_port=8080,
            startup_wait_timeout_seconds=12,
        )

    assert reused is not None
    assert reused.jvm_plan.ready_port == 8080
    assert reused.jvm_plan.module_launch is module_launch
    assert reused.jdt_plan.resource_fingerprint == plan.resource_fingerprint
    assert reused.jdt_plan.compilation_configuration == plan.compilation_configuration
    assert reused.jdt_plan.generated_source_directory == plan.generated_source_directory
    assert reused.jdt_plan.processor_source_roots == processor_roots

    # Old cache entries may contain an unresolved alias even after callers
    # start supplying the canonical project path.
    import json
    alias = tmp_path / "alias"
    try:
        alias.symlink_to(project, target_is_directory=True)
    except OSError:
        alias = None
    if alias is not None:
        stored = cache._file(project, intent.launch_name)
        raw = json.loads(stored.read_text())
        raw["jdt_plan"]["project_root"] = str(alias)
        raw["jdt_plan"]["module_root"] = str(alias)
        stored.write_text(json.dumps(raw))
        restored = cache.load(project_root=project, intent=intent, build_system="maven",
                              ready_port=8080, startup_wait_timeout_seconds=12)
        assert restored.jdt_plan.project_root == project.resolve()
        assert restored.jdt_plan.module_root == project.resolve()

    pom.write_text("<project><changed/></project>\n", encoding="utf-8")
    assert cache.load(
        project_root=project,
        intent=intent,
        build_system="maven",
        ready_port=8080,
        startup_wait_timeout_seconds=12,
    ) is None
