"""Use the compiler's module facts for application and test JVM paths."""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path


def compiler_vm_arguments(arguments, modules, *, tests=False, target=None):
    """Carry preview bytecode and extra JDK roots into the consuming JVM."""
    scopes = list(modules)
    if tests:
        scopes.extend(m["test_compiler"] for m in modules if m.get("test_compiler"))
    result = list(arguments)
    if "--enable-preview" not in result and any(s.get("enable_preview") for s in scopes):
        result.append("--enable-preview")
    # Preview bytecode can come from any dependency. Extra resolution roots
    # belong to the selected module, not to its upstream compilers' module paths.
    if target is not None:
        scopes = [m for m in modules if not m.get("source_set") and Path(m["module_root"]) == target]
        if tests:
            scopes += [m["test_compiler"] for m in scopes if m.get("test_compiler")]
    roots = dict.fromkeys(root for s in scopes for root in s.get("add_modules", ()))
    if not roots:
        return tuple(result)
    for index, arg in enumerate(arguments):
        key, inline, value = arg.partition("=")
        if key == "--add-modules":
            if not inline and index + 1 < len(arguments):
                value = arguments[index + 1]
            for name in value.split(","):
                roots.pop(name, None)
    if roots:
        result.append("--add-modules=" + ",".join(roots))
    return tuple(result)


@dataclass(frozen=True)
class ModuleRuntime:
    name: str | None
    classpath: tuple[Path, ...]
    module_path: tuple[Path, ...] = ()
    arguments: tuple[str, ...] = ()
    merge_test_output: bool = False


class MergedTestModule:
    """One exploded module with the test descriptor and test-first class lookup."""

    def __init__(self, root, compiler, test_output=None):
        self.directory = root / "merged-test-module"
        self.compiler = compiler
        self.outputs = (test_output or compiler.test_output_directory, compiler.output_directory)
        self.changed = None

    def observe(self, build):
        if not build.compile_ok or build.actual_build_kind != "INCREMENTAL":
            self.changed = None
        elif self.changed is not None:
            for key in (*build.changed_classes, *build.deleted_classes,
                        *build.changed_resources, *build.deleted_resources):
                relative, path = self.compiler.class_file(key)
                if any(path.is_relative_to(root) for root in self.outputs):
                    self.changed.add(relative)

    def materialize(self, module_path):
        # The JVM validates packages before --patch-module is applied. Keep
        # compiler outputs intact, including both original module-info files.
        if self.changed is None:
            if self.directory.exists():
                shutil.rmtree(self.directory)
            files = {p.relative_to(root) for root in self.outputs for p in root.rglob("*") if p.is_file()}
        else:
            files = self.changed
        for relative in files:
            dest = self.directory / relative
            dest.unlink(missing_ok=True)
            for root in self.outputs:
                source = root / relative
                if source.is_file():
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(source, dest)
                    break
        self.changed = set()
        return tuple(dict.fromkeys(self.directory if p in self.outputs else p for p in module_path))


def module_runtime(compiler, classpath, *, resources=(), tests=False, enabled=True, test_access=True,
                   runtime_name=None, runtime_module_path=None):
    entries = tuple(dict.fromkeys(Path(p) for p in classpath))
    if not enabled:
        return ModuleRuntime(None, entries)
    metadata = getattr(compiler, "module_metadata", {})
    if not metadata:
        return ModuleRuntime(None, entries)
    scopes = compiler.module_runtime_scopes()
    target = next((key for key, value in scopes.items()
                   if value["output"] == compiler.output_directory), None)
    test_target = None
    if tests and test_access:
        test_target = next((key for key, scope in scopes.items()
                            if scope["scope"] == "test" and scope["output"] == compiler.test_output_directory), None)
    test_name = metadata.get(test_target, {}).get("module_name")
    main_name = runtime_name or metadata.get(target, {}).get("module_name")
    name = main_name or test_name
    if not name:
        return ModuleRuntime(None, entries)
    modular_entries = ({Path(p) for scope in scopes.values() for p in scope["module_path"]}
                       if runtime_module_path is None else set(map(Path, runtime_module_path)))
    if test_name and runtime_module_path is None:
        # A named test suite also resolves runtime-only dependencies (e.g.
        # test engines), not just the modules required at compile time.
        modular_entries.update(p for p in entries if p.suffix.lower() == ".jar")
    patches = {}
    excluded = set()
    for key, scope in scopes.items():
        info = metadata.get(key, {})
        own_name = info.get("module_name")
        patched = info.get("patched_module_name") if tests else None
        if own_name and not patched and runtime_module_path is None:
            modular_entries.add(scope["output"])
        owner = patched or own_name
        if runtime_module_path is not None and scope["output"] not in modular_entries:
            continue
        if owner and (tests or scope["scope"] != "test"):
            paths = list(scope["resources"])
            if key == target:
                paths.extend(Path(p) for p in resources)
            if patched:
                paths.insert(0, scope["output"])
            if paths:
                # Mirror test-classes before classes when resources overlap.
                if key == test_target:
                    patches.setdefault(owner, [])[:0] = paths
                else:
                    patches.setdefault(owner, []).extend(paths)
                excluded.update(paths)
    module_path = tuple(p for p in entries if p in modular_entries and p not in excluded)
    cp = tuple(p for p in entries if p not in modular_entries and p not in excluded)
    arguments = []
    for owner, paths in patches.items():
        arguments.extend(("--patch-module", owner + "=" + os.pathsep.join(str(p) for p in dict.fromkeys(paths))))
    if tests and test_access:
        arguments.extend(("--add-modules", "ALL-MODULE-PATH" if test_name else name))
        for key, scope in scopes.items():
            owner = metadata.get(key, {}).get("patched_module_name")
            if not owner:
                continue
            arguments.extend(("--add-reads", owner + "=ALL-UNNAMED"))
            source_root = scope["output"].parent / "src"
            packages = (compiler.output_packages(scope["output"]) if hasattr(compiler, "output_packages") else
                        {p.parent.relative_to(source_root).as_posix().replace("/", ".")
                         for p in compiler._source_map.values() if p.is_relative_to(source_root)})
            for package in sorted(packages - {"."}):
                arguments.extend(("--add-opens", owner + "/" + package + "=ALL-UNNAMED"))
    return ModuleRuntime(name, cp, module_path, tuple(arguments), bool(test_name and test_name == main_name))


def module_vm_arguments(arguments, layout, compiler, *, directory, outputs=None):
    """Map native output paths and merge generated resource/test patches once."""
    archives = getattr(compiler, "archives", ())
    mapping = {str(Path(k).resolve()): Path(v) / Path(k).name if Path(k) in archives else Path(v)
               for k, v in getattr(compiler, "_outputs", {}).items()}
    # Explicit outputs can override a compiler path (post-processed tests)
    # as well as a native path. Both forms must reach the same JVM input.
    outputs = outputs or {}
    mapping.update({str(Path(k).resolve()): Path(v) for k, v in outputs.items()})
    module_paths = [outputs.get(p, p) for p in layout.module_path]
    patches = {}
    kept = []

    def paths(value):
        result = []
        for raw in value.split(os.pathsep):
            if not raw:
                continue
            path = Path(raw)
            if not path.is_absolute():
                path = Path(directory) / path
            mapped = mapping.get(str(path.resolve()), path)
            result.append(outputs.get(mapped, mapped))
        return result

    values = list(arguments) + list(layout.arguments)
    index = 0
    while index < len(values):
        value = values[index]
        key, separator, inline = value.partition("=")
        if key not in {"--module-path", "-p", "--patch-module"}:
            kept.append(value)
            index += 1
            continue
        if separator:
            argument = inline
            index += 1
        else:
            if index + 1 == len(values):
                kept.append(value)  # Let the JVM diagnose a missing native argument.
                break
            argument = values[index + 1]
            index += 2
        if key in {"--module-path", "-p"}:
            module_paths.extend(paths(argument))
        else:
            if "=" not in argument:
                kept.extend(("--patch-module", argument))
                continue
            name, _, raw_paths = argument.partition("=")
            patches.setdefault(name, []).extend(paths(raw_paths))
    for name, entries in patches.items():
        kept.extend(("--patch-module", name + "=" + os.pathsep.join(str(p) for p in dict.fromkeys(entries))))
    return tuple(kept), tuple(dict.fromkeys(module_paths))
