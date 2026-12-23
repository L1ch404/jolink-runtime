"""Lombok's Eclipse agent belongs to the Worker, not to the project classpath."""

import hashlib
import http.client
from functools import lru_cache
from pathlib import Path

from .lombok_capabilities import lombok_artifacts, native_lombok_reason
from .runtime_download import download_file
from .runtime_install import install_lock, install_staging

VERSION = "1.18.48"
SHA256 = "85477a4655ebb2c074a9099cfb749be454449fee564d4282610df1b85f7c508b"
POLICY = f"ecj-agent-v1:{VERSION}:{SHA256}"
ARTIFACT = f"org/projectlombok/lombok/{VERSION}/lombok-{VERSION}.jar"
UNAVAILABLE = "LOMBOK_AGENT_UNAVAILABLE"


def agent_path():
    return Path.home() / ".cache/jolink-runtime/lombok" / VERSION / SHA256 / "lombok.jar"


def worker_agents(project, agents):
    if not project:
        return agents, None
    versions = list(dict.fromkeys(a["version"] or "unknown" for a in lombok_artifacts(project)))
    details = {"project_versions": versions, "agent_version": VERSION, "policy": POLICY}
    return [*agents, f"{agent_path()}=ECJ"], details


def lombok_details(info):
    """Render the current warning even when the build model predates this version."""
    details = dict(info)
    details.pop("warning", None)
    if info.get("agent_version") and info.get("project_versions") != [info["agent_version"]]:
        details["warning"] = "Worker Lombok differs from the project. Generated code may differ."
    return details


@lru_cache(maxsize=8)
def _verified(path, stamp):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == SHA256


def _valid(path):
    try:
        st = path.stat()
        return _verified(path, (st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino))
    except OSError:
        return False


def cached_agent_ready(configuration, choice=None):
    info = configuration.get("lombok")
    if not info:
        # A remembered javac fallback also belongs to the agent that failed.
        previous = (choice or {}).get("jdt_failure", {}).get("lombok")
        return not previous or previous.get("policy") == POLICY
    path = agent_path()
    return (info.get("policy") == POLICY and f"{path}=ECJ" in configuration["options"]["java_agents"]
            and _valid(path))


def ensure_agent():
    from .jdt_compile_session import JdtCompileError

    path = agent_path()
    try:
        if not _valid(path):
            with install_lock(path.parent / ".install.lock", waiting_phase="waiting_for_lombok"):
                if not _valid(path):
                    stage = install_staging(path)
                    jar = stage / "lombok.jar"
                    download_file("https://repo.maven.apache.org/maven2/" + ARTIFACT, jar,
                                  mirror_path="maven/" + ARTIFACT, expected_sha256=SHA256)
                    jar.replace(path)
        if not _valid(path) or native_lombok_reason((path,)):
            raise ValueError("Agent integrity or configuration API check failed")
    except (OSError, http.client.HTTPException, ValueError) as error:
        raise JdtCompileError(UNAVAILABLE, f"Worker Lombok {VERSION} unavailable: {error}") from error
