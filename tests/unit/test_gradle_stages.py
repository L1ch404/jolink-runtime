"""Stage boundaries come from data dependencies, not plugin or task names."""
from jolink_runtime.launch.gradle_stages import GradleStages, compilation_batches


def project(name, *, inputs=(), consumes=()):
    value = dict(name=name, output_directory=name, classpath=list(inputs))
    if consumes:
        value["generation_stage"] = dict(compilers={":" + p: p for p in consumes})
    return value


def test_only_compiled_producers_split_a_workspace():
    # Unordered diamond: normal Java edges need no extra Gradle invocation.
    graph = [
        project("app", inputs=["index", "other"]),
        project("api", inputs=["base"]),
        project("base"),
        project("reader", consumes=["app", "base"]),
        project("other", consumes=["base"]),
        project("index", consumes=["api"]),
    ]
    assert [{p["name"] for p in batch} for batch in compilation_batches(graph)] == [
        {"api", "base"}, {"other", "index", "app"}, {"reader"}]


def test_stages_stop_on_errors_and_keep_earlier_compile_evidence(tmp_path):
    main = project("lib")
    target = project("resources", consumes=["lib"])
    target["generation_stage"].update(outputs=[], extraInputFiles=[], extraInputTrees=[])
    stages = GradleStages(tmp_path, [main, target], tmp_path, False)
    stages.previous["resources"] = {}
    frames = []

    def build(client, kind, paths, batch):
        frames.append((paths, batch))
        before = batch == "\t@lib"
        return dict(operation_ok=True, compile_ok=before, actual_build_kind="INCREMENTAL" if before else None,
                    diagnostics=[] if before else ["error"], changed_classes=[], deleted_classes=[],
                    changed_resources=[], deleted_resources=[], elapsed_ms=2, diagnostics_ms=1,
                    compiled_source_units=["lib/src/X.java"] if before else [], deleted_source_units=[],
                    build_diagnostics={"decisions": []})

    result = stages.build(None, "INCREMENTAL", ("lib/src/X.java", "resources/src/Y.java"), build)
    assert frames == [(["lib/src/X.java"], "\t@lib"), (["resources/src/Y.java"], "\t@+resources")]
    assert not result["compile_ok"] and result["diagnostics"] == ["error"]
    assert result["actual_build_kind"] == "INCREMENTAL"
    assert result["compiled_source_units"] == ["lib/src/X.java"]
    assert result["elapsed_ms"] == 4
    assert stages.pending()
    frames.clear()
    main["name"] = "bad"
    stages.build(None, "INCREMENTAL", (), build)
    assert frames == [([], "\t@bad")]
