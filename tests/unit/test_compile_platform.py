"""Unit tests for Java source/target vs --release platform semantics."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace
import zipfile

import pytest

from jolink_runtime.launch.compiler_profile import classify_compiler_arguments
from jolink_runtime.launch.gradle_module_world import _compiler_settings, _native_reason
from jolink_runtime.launch.jdt_compile_session import (
    JdtCompileError,
    ct_sym_modules,
    ct_sym_release_supported,
    discover_target_system_entries,
    resolve_compile_platform,
)
from jolink_runtime.launch.maven import MavenBuildSystemAdapter, MavenResolutionError
from jolink_runtime.launch.toolchain import JavaToolchainCandidate


def _make_jdk(
    root: Path,
    version: int,
    *,
    ct_sym_entries: tuple[str, ...] | None = None,
    modules: tuple[str, ...] = ("java.base", "java.logging"),
) -> Path:
    (root / "bin").mkdir(parents=True, exist_ok=True)
    (root / "bin/java").touch()
    (root / "bin/javac").touch()
    if version == 8:
        (root / "jre/lib").mkdir(parents=True, exist_ok=True)
        (root / "jre/lib/rt.jar").write_bytes(b"rt")
        (root / "release").write_text('JAVA_VERSION="1.8.0_402"\n', encoding="utf-8")
    else:
        (root / "lib").mkdir(parents=True, exist_ok=True)
        (root / "lib/jrt-fs.jar").write_bytes(b"jrt")
        (root / "release").write_text(
            f'JAVA_VERSION="{version}.0.1"\nMODULES="{" ".join(modules)}"\n',
            encoding="utf-8",
        )
        if ct_sym_entries is not None:
            with zipfile.ZipFile(root / "lib/ct.sym", "w") as archive:
                for entry in ct_sym_entries:
                    archive.writestr(entry, b"sig")
    return root


def _toolchain(home: Path, version: int) -> JavaToolchainCandidate:
    return JavaToolchainCandidate(
        home=home,
        java_executable=home / "bin/java",
        javac_executable=home / "bin/javac",
        source="fixture",
        detected_major_version=version,
        detected_compiler_major_version=version,
    )


def test_discover_target_system_entries_uses_jdk_image_not_bytecode_target(tmp_path):
    jdk17 = _make_jdk(tmp_path / "jdk17", 17)
    jdk8 = _make_jdk(tmp_path / "jdk8", 8)

    # JDK 17 compiling target 8 uses its own jrt-fs.jar, never looking for rt.jar.
    assert discover_target_system_entries(jdk17, 8) == ((jdk17 / "lib/jrt-fs.jar").resolve(),)
    assert discover_target_system_entries(jdk17, 17) == ((jdk17 / "lib/jrt-fs.jar").resolve(),)
    # JDK 8 compiles target 8 using rt.jar, and cannot supply a Java 11 system image.
    assert discover_target_system_entries(jdk8, 8) == ((jdk8 / "jre/lib/rt.jar").resolve(),)
    with pytest.raises(JdtCompileError) as exc:
        discover_target_system_entries(jdk8, 11)
    assert exc.value.error_code == "JDT_TARGET_PLATFORM_UNAVAILABLE"


def test_ct_sym_inspection_and_module_discovery(tmp_path):
    jdk17 = _make_jdk(
        tmp_path / "jdk17",
        17,
        ct_sym_entries=(
            "8/java/lang/Object.sig",
            "89B/java.base/module-info.sig",
            "B/java.net.http/module-info.sig",
        ),
    )
    assert ct_sym_release_supported(jdk17, 8) is True
    assert ct_sym_release_supported(jdk17, 11) is True
    assert ct_sym_release_supported(jdk17, 16) is False
    assert ct_sym_modules(jdk17, 11) == frozenset({"java.base", "java.net.http"})
    assert ct_sym_modules(jdk17, 16) is None

    no_ct = _make_jdk(tmp_path / "no-ct", 17, ct_sym_entries=None)
    assert ct_sym_release_supported(no_ct, 8) is False
    assert ct_sym_modules(no_ct, 11) is None


def test_resolve_compile_platform_distinguishes_source_target_and_release(tmp_path, monkeypatch):
    jdk17 = _make_jdk(
        tmp_path / "jdk17",
        17,
        ct_sym_entries=("8/java/lang/Object.sig", "B/java.base/module-info.sig"),
    )
    jdk8 = _make_jdk(tmp_path / "jdk8", 8)
    jdk17_no_ct = _make_jdk(tmp_path / "jdk17-no-ct", 17, ct_sym_entries=None)

    def fail_search(*_args, **_kwargs):
        raise AssertionError("select_target_system_home should not be called")

    monkeypatch.setattr("jolink_runtime.launch.jdt_compile_session.select_target_system_home", fail_search)

    # source/target=8 without --release uses compiler JDK 17 directly, no JDK 8 lookup.
    assert resolve_compile_platform(jdk17, compiler_major=17, target_level=8, release_level=None) == (jdk17.resolve(), None)
    # source=8, target=11 without --release uses compiler JDK 17 directly.
    assert resolve_compile_platform(jdk17, compiler_major=17, target_level=11, release_level=None) == (jdk17.resolve(), None)
    # --release 8 with ct.sym uses JDK 17 + JDT --release=8, no JDK 8 lookup.
    assert resolve_compile_platform(jdk17, compiler_major=17, target_level=8, release_level=8) == (jdk17.resolve(), 8)
    # --release 11 with ct.sym uses JDK 17 + JDT --release=11.
    assert resolve_compile_platform(jdk17, compiler_major=17, target_level=11, release_level=11) == (jdk17.resolve(), 11)
    # --release 17 on JDK 17 needs no ct.sym indirection.
    assert resolve_compile_platform(jdk17, compiler_major=17, target_level=17, release_level=17) == (jdk17.resolve(), None)

    # Without ct.sym, --release 8 falls back to select_target_system_home.
    calls = []
    monkeypatch.setattr(
        "jolink_runtime.launch.jdt_compile_session.select_target_system_home",
        lambda preferred, level: calls.append((preferred, level)) or jdk8.resolve(),
    )
    assert resolve_compile_platform(jdk17_no_ct, compiler_major=17, target_level=8, release_level=8) == (jdk8.resolve(), None)
    assert calls == [((jdk17_no_ct.resolve(),), 8)]


def test_add_modules_checks_ct_sym_modules_for_release_and_jdk_release_without(tmp_path):
    jdk17 = _make_jdk(
        tmp_path / "jdk17",
        17,
        ct_sym_entries=(
            "B/java.base/module-info.sig",
            "B/java.net.http/module-info.sig",
        ),
        modules=("java.base", "java.net.http", "jdk.incubator.vector"),
    )
    only_17 = classify_compiler_arguments(["--add-modules", "jdk.incubator.vector"])
    in_11 = classify_compiler_arguments(["--add-modules", "java.net.http"])

    # Without --release, JDK 17's own modules are visible even at target 11.
    assert only_17.native_reason(level=11, java_home=jdk17, jpms={}, release_level=None) is None
    # With --release 11 (ct.sym), a Java 17-only module is rejected while a Java 11 module is accepted.
    assert only_17.native_reason(level=11, java_home=jdk17, jpms={}, release_level=11) == "JAVAC_MODULE_RESOLUTION"
    assert in_11.native_reason(level=11, java_home=jdk17, jpms={}, release_level=11) is None


def test_maven_compiler_model_distinguishes_source_target_and_release(tmp_path):
    jdk17 = _toolchain(_make_jdk(tmp_path / "jdk17", 17), 17)
    maven = MavenBuildSystemAdapter()

    # source=8, target=11 without release is valid and emits -source/-target.
    pom_split = ET.fromstring(
        "<project><properties>"
        "<maven.compiler.source>1.8</maven.compiler.source>"
        "<maven.compiler.target>11</maven.compiler.target>"
        "</properties></project>"
    )
    model = maven._compiler_model(pom_split, build_jdk=jdk17, runtime_jdk=jdk17)
    assert model["source_level"] == 8
    assert model["target_level"] == 11
    assert model["release_level"] is None
    assert model["javac_platform_args"] == ("-source", "8", "-target", "11")

    # source=8, target=8 without release keeps release_level=None.
    pom_st = ET.fromstring(
        "<project><properties>"
        "<maven.compiler.source>8</maven.compiler.source>"
        "<maven.compiler.target>8</maven.compiler.target>"
        "</properties></project>"
    )
    model_st = maven._compiler_model(pom_st, build_jdk=jdk17, runtime_jdk=jdk17)
    assert model_st["source_level"] == 8
    assert model_st["target_level"] == 8
    assert model_st["release_level"] is None
    assert model_st["javac_platform_args"] == ("-source", "8", "-target", "8")

    # release=8 sets all three to 8 and emits --release 8.
    pom_rel = ET.fromstring(
        "<project><properties><maven.compiler.release>8</maven.compiler.release></properties></project>"
    )
    model_rel = maven._compiler_model(pom_rel, build_jdk=jdk17, runtime_jdk=jdk17)
    assert model_rel["source_level"] == 8
    assert model_rel["target_level"] == 8
    assert model_rel["release_level"] == 8
    assert model_rel["javac_platform_args"] == ("--release", "8")

    # source > target remains invalid.
    pom_bad = ET.fromstring(
        "<project><properties>"
        "<maven.compiler.source>11</maven.compiler.source>"
        "<maven.compiler.target>8</maven.compiler.target>"
        "</properties></project>"
    )
    with pytest.raises(MavenResolutionError):
        maven._compiler_model(pom_bad, build_jdk=jdk17, runtime_jdk=jdk17)


def test_gradle_compiler_settings_distinguishes_source_target_and_release(tmp_path):
    jdk17 = _make_jdk(tmp_path / "jdk17", 17, ct_sym_entries=("8/java/lang/Object.sig",))

    def make_task(source, target, release):
        return {
            "projectDirectory": str(tmp_path),
            "sourceCompatibility": source,
            "targetCompatibility": target,
            "release": release,
            "compilerJavaHome": str(jdk17),
            "compilerJavaVersion": 17,
            "compilerArgsPrivate": [],
            "annotationProcessorPath": [],
            "destinationDirectory": str(tmp_path / "classes"),
            "encoding": "UTF-8",
            "sourceFiles": [],
            "jpms": {},
        }

    st = _compiler_settings(make_task("1.8", "1.8", None))
    assert st["source_level"] == 8
    assert st["target_level"] == 8
    assert st["release_level"] is None
    assert Path(st["target_java_home"]) == jdk17.resolve()

    split = _compiler_settings(make_task("1.8", "11", None))
    assert split["source_level"] == 8
    assert split["target_level"] == 11
    assert split["release_level"] is None
    assert Path(split["target_java_home"]) == jdk17.resolve()

    rel = _compiler_settings(make_task("17", "17", 8))
    assert rel["source_level"] == 8
    assert rel["target_level"] == 8
    assert rel["release_level"] == 8
    assert Path(rel["target_java_home"]) == jdk17.resolve()

    # Legacy Java 7 routes to native rather than crashing JDT level checks.
    source_set = {"javaSourceDirectories": [str(tmp_path / "src")], "classesDirectories": [str(tmp_path / "classes")]}
    assert _native_reason({}, [(source_set, make_task("1.7", "1.7", None))], {}) == "LEGACY_JAVA_LEVEL"
