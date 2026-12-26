"""Per-request build facts. Probe facts are cached; timings and launched JVMs never are."""
from __future__ import annotations

import os
import time
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from .toolchain import JavaToolchainCandidate

_current = ContextVar("compile_observation", default=None)


@contextmanager
def observe(details):
    token = _current.set(details)
    try:
        yield
    finally:
        _current.reset(token)


@contextmanager
def measure(stage):
    details = _current.get()
    if details is None:
        yield
        return
    start = time.monotonic()
    try:
        yield
    finally:
        elapsed = (time.monotonic() - start) * 1000
        times = details.setdefault("timing_ms", {})
        times[stage] = round(times.get(stage, 0) + elapsed, 2)


def current():
    return _current.get()


def publication_timing(details):
    """Reload results carry timings, not a second copy of the session's compile details."""
    elapsed = (details or {}).get("timing_ms", {}).get("publish_main")
    return {"publish_main_ms": elapsed} if elapsed is not None else {}


def record(**facts):
    details = _current.get()
    if details is not None:
        details.update(facts)


def environment(**facts):
    details = _current.get()
    if details is not None:
        details.setdefault("environment", {}).update(facts)


def _major(version):
    return JavaToolchainCandidate.parse_major_version_output(f'java version "{version}"') if version else None


def java_info(home, source, major=None):
    return {"home": str(home), "major": major, "source": source}


def probe_facts(model, modules, native, system):
    """Project compiler settings, captured once in the same Probe as dependency resolution."""
    versions = {}

    def scope(settings):
        compiler = settings.get("compiler_java_home")
        target = settings.get("target_java_home")
        if compiler and settings.get("compiler_jdk_major"):
            versions[compiler] = settings["compiler_jdk_major"]
        for home in (compiler, target):
            if home and home not in versions:
                versions[home] = JavaToolchainCandidate.from_home(Path(home), "probe").major_version
        return {"compiler_jdk": versions.get(compiler), "compiler_home": compiler,
                "compiler_source": settings.get("compiler_jdk_source"),
                **({"fork": settings["compiler_fork"]} if "compiler_fork" in settings else {}),
                "target_jdk": versions.get(target), "target_java_home": target,
                "source": settings.get("source_level"), "target": settings.get("target_level"),
                "release": settings.get("declared_release", settings.get("release_level"))}

    facts = {}
    prefix = "gradleDaemon" if system == "gradle" else "maven"
    if native.get(prefix + "JavaHome"):
        facts["build_jvm"] = java_info(native[prefix + "JavaHome"], system + "_probe",
                                       _major(native.get(prefix + "JavaVersion")))
    scopes = []
    for module in modules:
        item = {"module": module["module_root"], "main": scope(module)}
        if module.get("source_set"):
            item["source_set"] = module["source_set"]
        if module.get("test_compiler"):
            item["test"] = scope(module["test_compiler"])
        scopes.append(item)
        if Path(item["module"]) == model.module_root and not module.get("source_set"):
            facts.update({k: item[k] for k in ("main", "test") if k in item})
    if len(scopes) > 1:
        facts["modules"] = scopes
    return facts


def worker_environment(worker):
    if worker is None:
        return {}
    source = "JOLINK_WORKER_JAVA_HOME" if os.environ.get("JOLINK_WORKER_JAVA_HOME") else "managed"
    return {"worker_java": java_info(worker.home, source, worker.major)}


def worker_selected(worker):
    environment(**worker_environment(worker))


def build_selected(candidate, preferences=None):
    if _current.get() is None:
        return
    source = candidate.source
    selected = (preferences or {}).get("build_jdk")
    if selected and selected["home"] == os.path.normcase(str(candidate.home)):
        source = selected["source"]
    environment(build_jdk=java_info(candidate.home, source, candidate.major_version))


def cache_check(previous, current):
    """Only expose paths, not PATH, environment values or the cache fingerprint."""
    old = (previous or {}).get("build_jdk")
    new = (current or {}).get("build_jdk")
    if old and (not new or any(new.get(k) != v for k, v in old.items() if k != "source")):
        record(cache_reason="build_jdk_changed", previous_build_java_home=old["home"])
    else:
        record(cache_reason="preferences_changed")


def reused_session(details):
    return {**{k: details[k] for k in ("backend", "jdt_failure", "lombok") if k in details},
            "environment": dict(details.get("environment", {})),
            "probe_cache_reused": True, "cache_reason": "memory",
            "workspace_reused": True, "workspace_reason": "live_session"}


def workspace_claimed(reused, reason, *, source_mirror_reused=False):
    details = _current.get()
    if details is None:
        return
    # A native retry claims a second workspace. Keep the original JDT decision visible.
    extra = {"source_mirror_reused": True} if source_mirror_reused else {}
    if "workspace_reason" in details:
        details["fallback_workspace"] = {"reused": reused, "reason": reason, **extra}
    else:
        details.update(workspace_reused=reused, workspace_reason=reason, **extra)


def runner_planned(executable, source, execution):
    details = _current.get()
    if details is None:
        return
    info = {"executable": str(executable), "source": source, "started": False}
    if execution:
        info["execution"] = execution["id"]
    env = details.setdefault("environment", {})
    if env.get("test_jvm", {}).get("started"):
        env.setdefault("test_executions", [env["test_jvm"]]).append(info)
    env["test_jvm"] = info


def runner_started(frame):
    details = _current.get()
    if details is None:
        return
    info = details.setdefault("environment", {}).setdefault("test_jvm", {})
    info.update(started=True, home=frame.get("java_home"), major=_major(frame.get("java_version")))
