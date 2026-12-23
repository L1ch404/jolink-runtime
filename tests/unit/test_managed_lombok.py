"""Project processor paths and the compiler's Eclipse agent are separate inputs."""
import hashlib
import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from zipfile import ZipFile

import pytest

from jolink_runtime.launch import lombok_agent as agent
from jolink_runtime.launch import jdt_compilation as compilation
from jolink_runtime.launch.compiler_backend import backend_selection, compile_details, remember_backend, verify_backend
from jolink_runtime.launch.jdt_compile_session import JdtCompileError
from jolink_runtime.launch.runtime_download import DownloadIntegrityError, _download_sources


@pytest.fixture
def artifact(tmp_path, monkeypatch):
    source = tmp_path / "binary.jar"
    with ZipFile(source, "w") as jar:
        for name in ("ConfigurationFile", "ConfigurationFileToSource"):
            jar.writestr("SCL.lombok/lombok/core/configuration/" + name + ".SCL.lombok", "stub")
    data = source.read_bytes()
    monkeypatch.setattr(agent, "SHA256", hashlib.sha256(data).hexdigest())
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    return data


def test_agent_bytes_are_verified_shared_and_repaired(artifact, monkeypatch):
    calls = []
    def download(url, dest, *, mirror_path, expected_sha256):
        calls.append(url)
        assert url.endswith(agent.ARTIFACT) and mirror_path == "maven/" + agent.ARTIFACT
        assert expected_sha256 == hashlib.sha256(artifact).hexdigest()
        time.sleep(.03)
        dest.write_bytes(artifact)

    monkeypatch.setattr(agent, "download_file", download)
    with ThreadPoolExecutor(3) as pool:
        list(pool.map(lambda _: agent.ensure_agent(), range(3)))
    assert len(calls) == 1
    jar = agent.agent_path()
    stamp = jar.stat().st_mtime_ns
    jar.write_bytes(b"x" * len(artifact))
    os.utime(jar, ns=(stamp, stamp))
    agent.ensure_agent()
    assert len(calls) == 2 and jar.read_bytes() == artifact
    assert agent.cached_agent_ready({"lombok": {"policy": agent.POLICY},
                                     "options": {"java_agents": [str(jar) + "=ECJ"]}})
    assert not agent.cached_agent_ready({"lombok": {"policy": "old"}})
    jar.unlink()
    assert not agent.cached_agent_ready({"lombok": {"policy": agent.POLICY},
                                         "options": {"java_agents": [str(jar) + "=ECJ"]}})


@pytest.mark.parametrize("exc", [DownloadIntegrityError("corrupt"), OSError("offline")])
def test_bad_agent_never_claims_workspace(artifact, monkeypatch, exc):
    def fail(*args, **kwargs):
        raise exc
    monkeypatch.setattr(agent, "download_file", fail)
    monkeypatch.setattr(compilation, "compile_session_identity", lambda *a, **kw: {})
    with pytest.raises(JdtCompileError) as caught:
        compilation.open_compile_session({"lombok": {"policy": agent.POLICY,
            "project_versions": ["1.18.20"], "agent_version": agent.VERSION}}, store=None,
            project_root=None, module_root=None, candidate=None, worker_java=None)
    assert caught.value.error_code == agent.UNAVAILABLE and str(exc) in str(caught.value)
    assert not agent.agent_path().exists()


def test_no_lombok_or_native_requires_no_agent(monkeypatch):
    monkeypatch.setattr(agent, "agent_path", lambda: pytest.fail("unexpected agent access"))
    assert agent.worker_agents([], ["/tmp/other.jar=options"]) == (["/tmp/other.jar=options"], None)
    assert agent.cached_agent_ready({"maven_native": True})


@pytest.mark.parametrize("versions", [["1.18.34"], [agent.VERSION]])
def test_cached_agent_warning_is_rendered_from_versions_not_old_prose(versions):
    cached = {"project_versions": versions, "agent_version": agent.VERSION,
              "policy": agent.POLICY, "warning": "old Jackson advice"}
    choice = {"backend": "maven_native", "jdt_failure": {"lombok": cached}}
    direct = compile_details({"lombok": cached}, None)["lombok"]
    fallback = compile_details({}, choice)["jdt_failure"]["lombok"]
    assert direct == fallback and direct["policy"] == cached["policy"]
    assert ("warning" in direct) == (versions != [agent.VERSION])
    assert "Jackson" not in str(direct) and cached["warning"] == "old Jackson advice"


def test_cn_chain_uses_maven_mirrors_not_eclipse(monkeypatch):
    monkeypatch.setenv("JOLINK_DOWNLOAD_MIRROR", "cn")
    sources = _download_sources("official", "maven/" + agent.ARTIFACT)
    assert sources[-1] == ("official", "official") and len(sources) > 1
    assert all(url.endswith(agent.ARTIFACT) for _, url in sources[:-1])


@pytest.mark.parametrize("system", ["maven", "gradle"])
def test_missing_agent_falls_back_even_after_verified_jdt_and_keeps_cause(system):
    model = dict(modules=[{}], backendSystem=system, selectionKey="key",
                 verifiedBackend="jdt", exportScope="runtime")
    def start(facts):
        if facts["verifiedBackend"] == "jdt":
            raise JdtCompileError(agent.UNAVAILABLE, "offline")
        return backend_selection(facts, {"native_compile": {}})
    choice = verify_backend(model, start, lambda: None)
    assert choice["backend"] == system + "_native"
    assert choice["jdt_failure"] == {"error_code": agent.UNAVAILABLE, "message": "offline"}


def test_preserve_cold_diagnostics_across_cached_native_choice():
    model = dict(modules=[{}], exportScope="test")
    diagnostic = {"message": "Map.get ambiguous", "line": 134}
    def start(facts):
        if not facts.get("verifiedBackend"):
            raise JdtCompileError("JDT_TEST_FULL_COMPILE_FAILED", "failed",
                                  context={"diagnostics": [diagnostic], "error_count": 1})
        return backend_selection(facts, {"native_compile": {}})
    def run(previous):
        return verify_backend(remember_backend(model, "maven", [], previous), start, lambda: None)
    first = run(None)
    assert first["jdt_failure"]["diagnostics"] == [diagnostic]
    assert run(first) == first
