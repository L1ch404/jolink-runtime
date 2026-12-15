"""Fast Test must use only the selected test project's declaration-based index."""

import json
from dataclasses import replace
from pathlib import Path

import pytest
from test_build_configuration import model as project_model

from jolink_runtime.launch.fast_test_manager import FastTestManager
from jolink_runtime.launch.jdt_modules import module_name

model = project_model


@pytest.fixture(params=["plain", "split"])
def indexed(model, request):
    manager = FastTestManager()
    manager._cache = model.fast
    root = model.world.test_source_roots[0]
    source = root / "deep/physical/Example.java"
    source.parent.mkdir(parents=True)
    source.write_text("package p; public class Example {}", encoding="utf-8")
    modules = ()
    prefix = "test-src/"
    if request.param == "split":
        modules = (dict(module_root=str(model.root), test_compiler={"source_encoding": "utf-8"}),)
        prefix = module_name(model.root) + "_test/src/"
    world = replace(model.world, modules=modules, source_encoding="ascii" if modules else "utf-8")
    directory = model.fast.workspace_store(model.root, "maven").workspace_root(model.root, model.root)
    directory.mkdir(parents=True)
    index = directory / "source-index.json"

    def save(name="p/Example.java", original=source, folder=prefix):
        stamp = original.stat()
        index.write_text(json.dumps({
            "source_layout": "package-v1",
            "sources": {str(original): [folder + name, [stamp.st_mtime_ns, stamp.st_size]]},
        }))

    save()
    return lambda *tests: manager._test_selection_in_module(world, tests), source, index, save


def test_reopen_uses_saved_paths_without_parsing_or_scanning(indexed, monkeypatch):
    match, source, index, _ = indexed
    regular = source.parents[2] / "normal/Other.java"
    regular.parent.mkdir()
    regular.touch()
    read = Path.read_bytes

    def only_index(path):
        assert path == index
        return read(path)

    monkeypatch.setattr(Path, "read_bytes", only_index)
    monkeypatch.setattr(Path, "rglob", lambda *args: pytest.fail("unexpected workspace scan"))
    assert match("p.Example$Nested#run", "normal.Other", "p.Example#other")
    assert not match("p.Example", "different.Example")
    assert not match("different.Example")


def test_reopen_does_not_trust_deleted_or_repackaged_test(indexed):
    match, source, _, _ = indexed
    source.write_text("package 新包; class Example {}", encoding="utf-8")
    assert not match("p.Example")
    assert match("新包.Example")
    source.unlink()
    assert not match("p.Example")


def test_reopen_does_not_mix_scopes_or_modules(indexed, tmp_path):
    match, _, _, save = indexed
    for prefix in ("src/", "module_other_test/src/", "module_other/src/"):
        save(folder=prefix)
        assert not match("p.Example")
    outside = tmp_path / "Example.java"
    outside.touch()
    save(original=outside)
    assert not match("p.Example")


def test_unknown_layout_or_missing_index_is_a_cache_miss(indexed):
    match, _, index, _ = indexed
    index.write_text(index.read_text().replace("package-v1", "legacy"))
    assert not match("p.Example")
    index.unlink()
    assert not match("p.Example")


def test_standard_and_native_selectors_do_not_need_an_index(model, monkeypatch):
    manager = FastTestManager()
    manager._cache = model.fast
    monkeypatch.setattr(model.fast, "workspace_store", lambda *args: pytest.fail("index not needed"))
    root = model.world.test_source_roots[0]
    for suffix, selector, config in (
        ("java", "p.Example#method", {}),
        ("kt", "p.ExampleKt", {"gradle_native": True}),
        ("groovy", "p.Example$Nested", {"gradle_native": True}),
        ("scala", "p.Example", {"gradle_native": True}),
    ):
        path = root / ("p/Example." + suffix)
        path.parent.mkdir(exist_ok=True)
        path.touch()
        world = replace(model.world, compilation_configuration=config)
        assert manager._test_selection_in_module(world, [selector])
        path.unlink()
    for kind in ("maven_native", "gradle_native"):
        world = replace(model.world, compilation_configuration={kind: True})
        assert not manager._test_selection_in_module(world, ["p.Example"])
