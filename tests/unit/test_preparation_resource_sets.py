"""Maven resource selection must not turn ordinary edits into Probe invalidations."""

import json
import os
from dataclasses import replace
from pathlib import Path

import pytest
from test_build_configuration import model

from jolink_runtime.launch.configuration_inputs import (
    _named_output_digest,
    module_preparation_fields,
    plan_preparation_stamps,
    preparation_stamps,
)


@pytest.mark.parametrize("kind", ["test", "launch"])
def test_named_output_uses_content_without_hashing_unchanged_files(model, kind, monkeypatch):
    named = model.root / "target" / "generated.txt"
    named.parent.mkdir(exist_ok=True)
    plain = named.with_name("ordinary-input.txt")
    named.write_bytes(b"one")
    plain.write_bytes(b"input")
    inputs = (plain, named)
    model.plan = replace(model.plan, preparation_inputs=inputs, preparation_named_outputs=(named,))
    model.world = replace(model.world, modules=({
        "module_root": str(model.root), "preparation_inputs": list(map(str, inputs)),
        "preparation_named_outputs": [str(named)],
    },))
    opened = []
    original = Path.open
    def count(path, *args, **kwargs):
        if path in inputs and args and args[0] == "rb":
            opened.append(path)
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, "open", count)
    model.save(kind)
    assert opened == [named]
    _named_output_digest.cache_clear()  # simulate an MCP reopen
    assert model.load(kind) is not None and opened == [named]
    stamp = named.stat()
    os.utime(named, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 10_000_000_000))
    assert model.load(kind) is not None and opened == [named, named]
    assert model.load(kind) is not None and opened == [named, named]
    if os.name == "nt":  # Windows st_ctime is creation time; replace to change file identity.
        replacement = named.with_suffix(".new")
        replacement.write_bytes(b"two")
        replacement.replace(named)
    else:
        named.write_bytes(b"two")
    # Match the saved mtime and size, but with new ctime or file identity.
    os.utime(named, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert model.load(kind) is None and opened == [named, named, named]
    named.unlink()
    assert model.load(kind) is None
    named.write_bytes(b"one")
    assert model.load(kind) is not None
    stat = plain.stat()
    os.utime(plain, ns=(stat.st_atime_ns, stat.st_mtime_ns + 10_000_000_000))
    assert model.load(kind) is None and plain not in opened


@pytest.mark.parametrize("kind", ["test", "launch"])
def test_generated_java_is_content_sensitive_only_in_tracked_build_roots(model, kind, monkeypatch):
    build = model.root / "out space"
    main, test = build / "from-model", build / "test-code"
    ordinary = model.root / "src/main/java"
    tracked = (main, test, ordinary, build / "unused")
    files = [root / "example/Value.java" for root in tracked]
    for path in files:
        path.parent.mkdir(parents=True)
        path.write_bytes(b"one")
    extra = main / "settings.xml"
    extra.write_bytes(b"input")
    modules = (dict(module_root=str(model.root), build_directory=str(build), source_roots=[str(main), str(ordinary)],
                    test_source_roots=[str(test)], preparation_inputs=list(map(str, tracked))),)
    model.plan = replace(model.plan, **module_preparation_fields(modules))
    model.world = replace(model.world, modules=modules)
    reads = []
    original = Path.open
    def record(path, *args, **kwargs):
        if path in [*files, extra] and args and args[0] == "rb":
            reads.append(path)
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, "open", record)
    model.save(kind)
    assert reads == files[:2]
    _named_output_digest.cache_clear()
    restored = model.load(kind)
    assert restored is not None
    if kind == "test":
        model.fast.model_snapshot(restored[0])
    assert reads == files[:2]
    for path in files[:2]:
        stamp = path.stat()
        os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 5_000_000_000))
        assert model.load(kind) is not None
    assert reads == files[:2] * 2
    if kind == "launch":
        plan = model.load(kind).jdt_plan
        assert plan_preparation_stamps(plan) == plan.preparation_baseline
    for path in [extra, *files[2:]]:
        stat = path.stat()
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))
        assert model.load(kind) is None and path not in reads
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    generated = files[1]
    generated.write_bytes(b"two")
    assert model.load(kind) is None
    generated.unlink()
    assert model.load(kind) is None
    generated.write_bytes(b"one")
    assert model.load(kind) is not None
    generated.with_name("Extra.java").write_text("added")
    assert model.load(kind) is None


def test_restamped_generated_tree_only_reads_changed_files_once(tmp_path):
    generated = tmp_path / "gen"
    generated.mkdir()
    files = [generated / f"Value{i}.java" for i in range(310)]
    for path in files:
        path.write_bytes(b"one")

    def stamp(baseline=None):
        return preparation_stamps([generated], generated_roots=[generated], baseline=baseline)

    old = stamp()
    for path in files:
        stat = path.stat()
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))
    assert stamp(old) == old
    _named_output_digest.cache_clear()
    assert stamp(old) == old
    assert _named_output_digest.cache_info().misses == 0
    changed = files[-1]
    replacement = tmp_path / "next"
    replacement.write_bytes(b"two")
    stat = changed.stat()
    os.utime(replacement, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    replacement.replace(changed)
    assert stamp(old) != old
    assert _named_output_digest.cache_info().misses == 1


def test_untouched_source_roots_do_not_expand_the_preparation_scan(tmp_path):
    root = tmp_path / "build" / "only-registered"
    root.mkdir(parents=True)
    (root / "Value.java").touch()
    fields = module_preparation_fields([{
        "build_directory": str(tmp_path / "build"), "source_roots": [str(root)],
        "preparation_roots": [str(root)],
    }])
    assert plan_preparation_stamps(type("Plan", (), fields)) == {"root:" + str(root): True}


def test_literal_preparation_selection_does_not_walk_compiler_outputs(tmp_path, monkeypatch):
    import os
    def unexpected(*args):
        pytest.fail("a literal input must not enumerate target/classes")
    monkeypatch.setattr(os, "walk", unexpected)
    resources = [{"directory": str(tmp_path), "includes": ["dependency-reduced-pom.xml"]}]
    assert preparation_stamps([], resource_sets=resources) == {}
    selected = tmp_path/"dependency-reduced-pom.xml"
    selected.touch()
    assert set(preparation_stamps([], resource_sets=resources)) == {str(selected)}
    selected.unlink()
    assert preparation_stamps([], resource_sets=resources) == {}


@pytest.mark.parametrize("kind", ["test", "launch"])
def test_generated_resource_keeps_its_named_output_comparison(model, kind):
    output = model.root / "target/prepared/value.txt"
    output.parent.mkdir(parents=True)
    output.write_text("A")
    resources = ({"directory": str(output.parent), "includes": ["**/*"]},)
    model.plan = replace(model.plan, preparation_inputs=(output,), preparation_named_outputs=(output,),
                         preparation_resource_sets=resources)
    model.world = replace(model.world, modules=({"module_root":str(model.root),
        "preparation_inputs":[str(output)], "preparation_named_outputs":[str(output)],
        "preparation_resource_sets":resources},))
    model.save(kind)
    st = output.stat()
    os.utime(output, ns=(st.st_atime_ns, st.st_mtime_ns+10_000_000_000))
    assert model.load(kind) is not None
    output.write_text("B")
    assert model.load(kind) is None
    output.unlink()
    assert model.load(kind) is None
from jolink_runtime.launch.jdt_modules import compilation_modules


@pytest.mark.parametrize("kind", ["test", "launch"])
def test_both_caches_follow_resource_patterns_and_preserve_them_on_disk(model, kind):
    root = model.root / "src/main/java"
    selected = root / "mapper.xml"
    selected.write_text("<mapper/>", encoding="utf-8")
    resources = ({"directory": str(root), "includes": ["**/*.xml"],
                  "excludes": ["ignored/**", "**/.git/**"]},)
    model.plan = replace(model.plan, preparation_resource_sets=resources)
    model.world = replace(model.world, modules=({
        "module_root": str(model.root), "preparation_resource_sets": resources,
    },))
    model.save(kind)
    for name in ("App.java", "debug.py", "results.json", "ignored/new.xml", ".git/config.xml"):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        for content in ("new", "edited temporary content"):
            path.write_text(content, encoding="utf-8")
            assert model.load(kind) is not None, name
        path.unlink()
        assert model.load(kind) is not None, name

    restored = model.load(kind)
    if kind == "launch":
        assert restored.jdt_plan.preparation_resource_sets == resources
    else:
        world, _ = restored
        assert world.modules[0]["preparation_resource_sets"] == list(resources)

    selected.write_text("<mapper>changed</mapper>", encoding="utf-8")
    assert model.load(kind) is None
    model.save(kind)
    added = root / "nested/new.xml"
    added.parent.mkdir()
    added.write_text("<new/>", encoding="utf-8")
    assert model.load(kind) is None
    model.save(kind)
    added.unlink()
    assert model.load(kind) is None


def test_resource_selection_is_not_an_extension_denylist(tmp_path):
    root = tmp_path / "resources"
    resources = ({"directory": str(root), "includes": ["**/*"], "excludes": []},)
    empty = preparation_stamps((), resource_sets=resources)
    root.mkdir()
    assert preparation_stamps((), resource_sets=resources) == empty
    for name in ("sample.java", "probe.py", "fixture.json"):
        before = preparation_stamps((), resource_sets=resources)
        path = root / name
        path.write_text("resource content", encoding="utf-8")
        assert preparation_stamps((), resource_sets=resources) != before


def test_resource_patterns_do_not_override_generator_inputs(tmp_path):
    path = tmp_path / "GeneratorInput.java"
    path.write_text("old", encoding="utf-8")
    resources = ({"directory": str(tmp_path), "includes": ["*.xml"]},)
    before = preparation_stamps((path,), resource_sets=resources)
    path.write_text("new generator input", encoding="utf-8")
    assert preparation_stamps((path,), resource_sets=resources) != before


def test_resource_bookkeeping_is_not_a_compiler_configuration_change():
    original = ({"module_root": "app", "source_roots": ["src"]},)
    changed = ({**original[0], "preparation_resource_sets": [{
        "directory": "src", "includes": ["*.xml"], "excludes": [],
    }]},)
    assert compilation_modules(original) == compilation_modules(changed)


@pytest.mark.parametrize("kind,old_schema", [
    ("test", "jolink.fast-test-world.v37"),
    ("test", "jolink.fast-test-world.v36"), ("launch", "jolink.project-launch-cache.v31"),
    ("test", "jolink.fast-test-world.v35"), ("launch", "jolink.project-launch-cache.v30"),
    ("test", "jolink.fast-test-world.v29"), ("launch", "jolink.project-launch-cache.v23"),
    ("test", "jolink.fast-test-world.v11"), ("launch", "jolink.project-launch-cache.v7"),
    ("test", "jolink.fast-test-world.v20"), ("launch", "jolink.project-launch-cache.v17"),
])
def test_old_unfiltered_model_is_refreshed_without_deleting_compiled_outputs(model, kind, old_schema):
    model.save(kind)
    file = (model.fast._directory(model.root, "maven") / "build-world.json"
            if kind == "test" else model.launch._file(model.root, model.intent.launch_name))
    data = json.loads(file.read_text(encoding="utf-8"))
    data["schema"] = old_schema
    file.write_text(json.dumps(data), encoding="utf-8")
    compiled = model.root / "target/classes/Keep.class"
    compiled.write_bytes(b"existing bytecode")
    assert model.load(kind) is None
    assert compiled.read_bytes() == b"existing bytecode"
