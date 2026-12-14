from pathlib import Path
from types import SimpleNamespace

from jolink_runtime.launch.jpms_runtime import MergedTestModule, module_runtime, module_vm_arguments


def fixture(tmp_path):
    main, tests, lib = (tmp_path / name for name in ("main", "test", "lib"))
    outputs = {name: path / "bin" for name, path in (("main", main), ("test", tests), ("lib", lib))}
    resources = {name: tmp_path / (name + "-resources") for name in outputs}
    junit = tmp_path / "junit.jar"
    scopes = {name: {"output": output, "module_path": (outputs["lib"],),
                     "resources": (resources[name],), "scope": "test" if name == "test" else "main"}
              for name, output in outputs.items()}
    compiler = SimpleNamespace(output_directory=outputs["main"], test_output_directory=outputs["test"],
        module_metadata={"main": {"module_name": "demo.app"}, "lib": {"module_name": "demo.lib"},
                         "test": {"module_name": None, "patched_module_name": "demo.app"}},
        module_runtime_scopes=lambda: scopes,
        _source_map={tmp_path / "SomeTest.java": tests / "src/example/tests/SomeTest.java"},
        _outputs={str(tmp_path / "target/classes"): outputs["main"],
                  str(tmp_path / "target/test-classes"): outputs["test"]})
    entries = (outputs["test"], outputs["main"], outputs["lib"], *resources.values(), junit)
    return compiler, entries, outputs, resources, junit


def test_named_tests_share_module_paths_and_patch_resources(tmp_path):
    compiler, entries, output, resources, junit = fixture(tmp_path)
    plan = module_runtime(compiler, entries, tests=True)
    assert plan.name == "demo.app"
    assert plan.module_path == (output["main"], output["lib"])
    assert plan.classpath == (junit,)
    assert "demo.app=ALL-UNNAMED" in plan.arguments
    assert "demo.app/example.tests=ALL-UNNAMED" in plan.arguments
    patch = next(arg for arg in plan.arguments if arg.startswith("demo.app=") and str(output["test"]) in arg)
    assert str(resources["main"]) in patch and str(resources["test"]) in patch


def test_native_classpath_test_policy_is_not_forced_to_named(tmp_path):
    compiler, entries, *_ = fixture(tmp_path)
    plan = module_runtime(compiler, entries, tests=True, enabled=False)
    assert plan.name is None and plan.classpath == entries
    assert not plan.module_path and not plan.arguments


def test_named_test_roots_do_not_change_application_or_explicit_classpath(tmp_path):
    compiler, entries, outputs, resources, junit = fixture(tmp_path)
    compiler.module_metadata["test"] = {"module_name": "demo.tests"}
    separate = module_runtime(compiler, entries, tests=True)
    assert separate.module_path == (outputs["test"], outputs["main"], outputs["lib"], junit)
    assert "ALL-MODULE-PATH" in separate.arguments
    assert not separate.merge_test_output
    compiler.module_metadata["test"] = {"module_name": "demo.app"}
    same = module_runtime(compiler, entries, tests=True)
    assert same.merge_test_output
    patch = next(arg for arg in same.arguments if arg.startswith("demo.app="))
    assert patch.index(str(resources["test"])) < patch.index(str(resources["main"]))
    plain = module_runtime(compiler, entries, tests=True, enabled=False)
    assert plain.classpath == entries and not plain.merge_test_output
    app = module_runtime(compiler, (outputs["main"], resources["main"], junit))
    assert app.module_path == (outputs["main"],) and app.classpath == (junit,)
    assert not app.merge_test_output and "ALL-MODULE-PATH" not in app.arguments
    assert str(resources["test"]) not in " ".join(app.arguments)


def test_merged_module_refreshes_only_dirty_paths_and_recovers_from_failure(tmp_path):
    compiler, _, outputs, _, junit = fixture(tmp_path)
    main, test = outputs["main"], outputs["test"]
    compiler.class_file = lambda key: (key[1], outputs[key[0]] / key[1])
    for root in (main, test):
        root.mkdir(parents=True)
        (root / "module-info.class").write_bytes(root.parent.name.encode())
        (root / "shared.txt").write_text(root.parent.name)
    (main / "A.class").write_bytes(b"v1")
    (test / "Removed.class").write_bytes(b"test")
    view = MergedTestModule(tmp_path, compiler)
    paths = (test, main, junit)
    merged = view.directory
    assert view.materialize(paths) == (merged, junit)
    assert (merged / "shared.txt").read_text() == "test"
    assert (merged / "module-info.class").read_bytes() == b"test"
    (main / "A.class").write_bytes(b"v2")
    (test / "shared.txt").unlink()
    (test / "Removed.class").unlink()
    view.materialize(paths)
    assert (merged / "A.class").read_bytes() == b"v1"  # no scan without a build
    result = SimpleNamespace(compile_ok=True, actual_build_kind="INCREMENTAL",
                             changed_classes=(("main", "A.class"), ("lib", "A.class")),
                             deleted_classes=(("test", "Removed.class"),),
                             changed_resources=(), deleted_resources=(("test", "shared.txt"),))
    view.observe(result)
    view.materialize(paths)
    assert (merged / "A.class").read_bytes() == b"v2"
    assert (merged / "shared.txt").read_text() == "main"
    assert not (merged / "Removed.class").exists()
    assert (main / "module-info.class").read_bytes() == b"main"
    result.compile_ok = False
    view.observe(result)
    (main / "A.class").unlink()
    view.materialize(paths)
    assert not (merged / "A.class").exists()


def test_explicit_test_module_arguments_do_not_gain_automatic_access(tmp_path):
    compiler, entries, *_ = fixture(tmp_path)
    plan = module_runtime(compiler, entries, tests=True, test_access=False)
    assert plan.name == "demo.app"
    assert "--patch-module" in plan.arguments
    assert "--add-reads" not in plan.arguments and "--add-opens" not in plan.arguments


def test_native_output_paths_are_remapped_and_patches_merged(tmp_path):
    compiler, entries, output, resources, _ = fixture(tmp_path)
    plan = module_runtime(compiler, entries, tests=True, test_access=False)
    native = ("-Dkeep=yes", "--module-path=target/classes", "--patch-module",
              "demo.app=target/test-classes", "--add-reads", "demo.app=ALL-UNNAMED")
    arguments, paths = module_vm_arguments(native, plan, compiler, directory=tmp_path)
    assert paths == (output["main"], output["lib"])
    assert arguments.count("--patch-module") == 2  # One patch per app/lib, not duplicate app patches.
    assert "-Dkeep=yes" in arguments
    patches = [arguments[i + 1] for i, arg in enumerate(arguments) if arg == "--patch-module"]
    app = next(value for value in patches if value.startswith("demo.app="))
    assert app.count(str(output["test"])) == 1
    assert str(resources["main"]) in app
    assert not any("target/test-classes" in arg for arg in arguments)


def test_nonmodule_compiler_needs_no_module_methods(tmp_path):
    entries = (tmp_path / "classes",)
    assert module_runtime(SimpleNamespace(), entries).classpath == entries


def test_test_product_replaces_native_and_compiler_paths_in_module_arguments(tmp_path):
    compiler, entries, output, _, _ = fixture(tmp_path)
    staged = tmp_path / "post-test/classes"
    plan = module_runtime(compiler, entries, tests=True)
    arguments, _ = module_vm_arguments(("--patch-module=demo.app=target/test-classes",), plan, compiler,
                                       directory=tmp_path, outputs={output["test"]: staged})
    patch = next(arg for arg in arguments if arg.startswith("demo.app=") and str(staged) in arg)
    assert str(output["test"]) not in patch and patch.count(str(staged)) == 1
    compiler.module_metadata["test"] = {"module_name": "demo.tests"}
    named = module_runtime(compiler, entries, tests=True)
    _, path = module_vm_arguments((), named, compiler, directory=tmp_path, outputs={output["test"]: staged})
    assert path[0] == staged and output["test"] not in path


def test_application_classpath_policy_is_independent_of_module_compilation(tmp_path):
    compiler, entries, *_ = fixture(tmp_path)
    plan = module_runtime(compiler, entries, enabled=False)
    assert plan.name is None
    assert plan.classpath == entries
    assert not plan.module_path and not plan.arguments


def test_runtime_authority_includes_runtime_only_modules_without_promoting_plain_jars(tmp_path):
    compiler, entries, outputs, _, plain = fixture(tmp_path)
    runtime_only = tmp_path / "runtime-only.jar"
    plan = module_runtime(compiler, (*entries, runtime_only), runtime_name="demo.app",
                          runtime_module_path=(outputs["main"], outputs["lib"], runtime_only))
    assert plan.module_path == (outputs["main"], outputs["lib"], runtime_only)
    assert plain in plan.classpath and plain not in plan.module_path
    assert runtime_only not in plan.classpath
