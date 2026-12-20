"""Pinned cases and the identical single-source edit used by both test lanes."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SUITES = ROOT / "tests/regression/java"


@dataclass(frozen=True)
class Case:
    suite: str
    repo: str
    commit: str
    build: str
    jdk: int
    test: str
    edit: str = ""  # repo-relative path:line ending with the method's opening brace
    root: str = "."
    module: str = "."
    task: str = ""
    native_task: str = ""
    phase: str = "test"
    flags: tuple[str, ...] = ()
    native_extra_tests: tuple[str, ...] = ()  # upstream selectors for Maven reactors requiring tests in each module
    reference_only: str = ""  # reason for retaining a pin without running it

    @property
    def key(self):
        return f"{self.suite}/{self.repo}"

    def __post_init__(self):
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", self.repo) or not re.fullmatch(r"[0-9a-f]{40}", self.commit):
            raise ValueError(f"Expected owner/repo and full commit: {self.key}")
        if self.build not in ("maven", "gradle") or not self.test or self.jdk < 8:
            raise ValueError(f"Invalid build, JDK or test: {self.key}")
        file, _, line = self.edit.rpartition(":")
        if not self.reference_only and (not file.endswith(".java") or not line.isdigit() or int(line) < 1):
            raise ValueError(f"Expected File.java:line: {self.key}")
        for path in (self.repo, self.root, self.module, file):
            if Path(path).anchor or ".." in Path(path).parts or "\\" in path:
                raise ValueError(f"Expected a relative path in {self.key}: {path}")


def cases(directory=SUITES, suites=(), projects=()):
    result = []
    for path in sorted(directory.glob("*.json")):
        if suites and path.stem not in suites:
            continue
        for item in json.loads(path.read_text(encoding="utf-8")):
            case = Case(suite=path.stem, **item)
            if not projects or case.repo in projects:
                result.append(case)
    missing = (set(suites) - {c.suite for c in result}) | (set(projects) - {c.repo for c in result})
    if not result or missing or len({c.key for c in result}) != len(result):
        raise ValueError(f"Empty or duplicate selection; unmatched: {sorted(missing)}")
    return result


def git(directory, *args):
    return subprocess.run(
        ["git", "-C", str(directory), *args], check=True, capture_output=True, text=True,
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"}, timeout=300,
    ).stdout.strip()


def checkout(case, destination, sources=None):
    """Never test in an existing clone. A local source tree supplies Git objects only."""
    origin = f"https://github.com/{case.repo}.git"
    local = sources / case.repo if sources else None
    destination.mkdir(parents=True)
    git(destination, "init", "-q")
    git(destination, "remote", "add", "origin", origin)
    git(destination, "fetch", "-q", "--no-tags", "--depth=1",
        str(local.resolve()) if local else "origin", case.commit)
    git(destination, "-c", "advice.detachedHead=false", "checkout", "-q", "--detach", "FETCH_HEAD")
    if git(destination, "rev-parse", "HEAD") != case.commit:
        raise ValueError("checkout did not match pin")


def java_home(major):
    explicit = os.getenv(f"JAVA{major}_HOME")
    choices = [explicit] if explicit else [os.getenv("JAVA_HOME")]
    if not explicit:
        if java := shutil.which("java"):
            choices.append(str(Path(java).resolve().parents[1]))
        for folder in (Path("/usr/lib/jvm"), Path("/Library/Java/JavaVirtualMachines"),
                       Path.home() / "Library/Java/JavaVirtualMachines", Path.home() / ".gradle/jdks"):
            # Gradle can keep the JDK bundle under a separate toolchain directory on macOS.
            for pattern in ("*/release", "*/Contents/Home/release", "*/*/Contents/Home/release"):
                choices.extend(str(p.parent) for p in sorted(folder.glob(pattern), reverse=True))
    for choice in filter(None, choices):
        home = Path(choice).expanduser().resolve()
        release = home / "release"
        if release.is_file() and (home / "bin" / ("javac.exe" if os.name == "nt" else "javac")).is_file():
            version = re.search(r'JAVA_VERSION="(?:1\.)?(\d+)', release.read_text(encoding="utf-8"))
            if version and int(version[1]) == major:
                return home
    raise ValueError(f"Set JAVA{major}_HOME to a JDK {major} installation")


def edit_site(case, tree):
    filename, _, number = case.edit.rpartition(":")
    path = (tree / filename).resolve()
    if not path.is_relative_to(tree.resolve()):
        raise ValueError("Edit outside checkout")
    lines = path.read_bytes().splitlines(keepends=True)
    at = int(number)
    if at > len(lines) or not lines[at-1].rstrip().endswith(b"{"):
        raise ValueError(f"Invalid method anchor {case.edit}")
    return path, lines, at


def apply_edit(case, tree, round_no):
    path, lines, at = edit_site(case, tree)
    # Rebuild from the preceding round, never accumulate new statements.
    marker = f"jolink_{case.commit[:12]}_{round_no}"
    if round_no > 1:
        previous = f"jolink_{case.commit[:12]}_{round_no-1}".encode()
        if lines[at].count(previous) != 1:
            raise ValueError("Build rewrote the previous edit")
        lines[at] = lines[at].replace(previous, marker.encode())
    else:
        # Keep ordinary project format checks active in the native lane.
        indent = re.match(rb"[ \t]*", lines[at-1])[0]
        body = next((re.match(rb"[ \t]*", line)[0] for line in lines[at:] if line.strip()), b"")
        step = body[len(indent):] or b"    "
        newline = b"\r\n" if lines[at-1].endswith(b"\r\n") else b"\n"
        lines[at:at] = [
            indent + step + f'if (java.lang.Boolean.getBoolean("{marker}")) {{'.encode("ascii") + newline,
            indent + step * 2 + b"throw new java.lang.AssertionError();" + newline,
            indent + step + b"}" + newline,
        ]
    path.write_bytes(b"".join(lines))
    return marker


def has_marker(directory, case, marker):
    stem = Path(case.edit.rsplit(":", 1)[0]).stem
    return any(marker.encode() in path.read_bytes() for path in directory.rglob(stem + "*.class")
               if (path.stem == stem or path.stem.startswith(stem + "$")) and path.is_file())
