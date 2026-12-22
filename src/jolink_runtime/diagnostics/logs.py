"""Bounded, redacted excerpts. Never attach the entire process environment or command."""
from __future__ import annotations

import locale
import re
from pathlib import Path

_ANSI_ESCAPE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_BUILD_SECRET_NAME = (
    r"(?:password|passwd|secret|token|api[_-]?key|access[_-]?key|"
    r"private[_-]?key|credential|cookie|authorization)"
)
_BUILD_SECRET_ASSIGNMENT = re.compile(
    r"(?i)(?<![A-Za-z0-9_])"
    r"((?:-D)?[\"']?[A-Za-z0-9_.-]*"
    + _BUILD_SECRET_NAME
    + r"[A-Za-z0-9_.-]*[\"']?)"
    r"(\s*[:=]\s*)"
    r"[^\r\n]*"
)
_BUILD_SECRET_FLAG = re.compile(
    r"(?i)(?<![A-Za-z0-9_])"
    r"(--[A-Za-z0-9_.-]*"
    + _BUILD_SECRET_NAME
    + r"[A-Za-z0-9_.-]*)"
    r"(\s+)"
    r"[^\r\n]*"
)
_BUILD_SECRET_HEADER = re.compile(
    r"(?i)^((?:.*?)\b(?:authorization|cookie)\s*:\s*).*$"
)
_URL_USERINFO = re.compile(r"(://)([^/@\s]+)@")

_ERROR = re.compile(r"(?i)\[ERROR\]|^Caused by:|Exception in thread|"
                    r"\b[\w.$]*(?:Exception|Error):|^\s*(?:error|错误)\s*[:：]|\b(?:ERROR|FATAL)\b")
_LOCATION = re.compile(r"\.java:(?:\d+:|\[\d+,\d+\])")
_LIMIT = 1024 * 1024
_SCAN = 16 * _LIMIT


def redact_line(line: str) -> str:
    clean = _ANSI_ESCAPE.sub("", line)
    clean = _BUILD_SECRET_HEADER.sub(r"\1<redacted>", clean)
    clean = _BUILD_SECRET_ASSIGNMENT.sub(r"\1\2<redacted>", clean)
    clean = _BUILD_SECRET_FLAG.sub(r"\1\2<redacted>", clean)
    return _URL_USERINFO.sub(r"\1<redacted>@", clean)


def tail(path: Path) -> list[str]:
    try:
        with path.open("rb") as stream:
            start = max(0, stream.seek(0, 2) - 32 * 1024)
            stream.seek(start)
            raw = stream.read(32 * 1024)
    except OSError:
        return []
    # A cut assignment must never be returned without its sensitive key.
    if start:
        raw = raw.partition(b"\n")[2]
    return [redact_line(line) for line in raw.decode(locale.getencoding(), errors="replace").splitlines()[-80:]]


def excerpt(path, offset=0, encoding=None):
    """Read only this invocation. Preserve first error context and tail even for long stacks."""
    with Path(path).open("rb") as stream:
        size = stream.seek(0, 2) - offset
        stream.seek(offset)
        data = stream.read(_SCAN)
        if size > _SCAN:
            stream.seek(-32768, 2)
            data = data.rpartition(b"\n")[0] + b"\n...\n" + stream.read().partition(b"\n")[2]
    text = data.decode(encoding or locale.getencoding(), errors="replace")
    # Exclude oversized lines (e.g. classpaths, binary output), not partial secrets.
    lines = [redact_line(line) if len(line) <= 8192 else "<long line omitted>"
             for line in text.splitlines()]
    # javac locations survive localization. Gradle prints them before its generic
    # FAILURE banner; Maven often prints a heading and a separator before them.
    first = next((i for i, line in enumerate(lines) if _LOCATION.search(line)), None)
    if first is None:
        first = next((i for i, line in enumerate(lines) if _ERROR.search(line)
                      or line.startswith("* What went wrong:")), None)
    errors = lines[first:first + 5] if first is not None else []
    if errors and errors[0].startswith("* What went wrong:"):
        errors = errors[1:]
    if errors and _LOCATION.search(errors[0]) and len(errors) > 2 and errors[2].strip() == "^":
        del errors[1:3]  # Do not echo a javac source line into the compact summary.
    # JVM wrappers can hide the cause several stack frames below the first error.
    cause = next((line for line in reversed(lines) if line.lstrip().startswith("Caused by:")), None)
    if cause and cause not in errors:
        errors.append(cause)
    output = "\n".join(lines).encode("utf-8")
    truncated = size > _SCAN or len(output) > _LIMIT or "<long line omitted>" in lines
    if len(output) > _LIMIT:
        marker = b"\n... [truncated] ...\n"
        window = (_LIMIT - len(marker)) // 2
        output = (output[:window].rpartition(b"\n")[0] + marker
                  + output[-window:].partition(b"\n")[2])
    return output, {"first_errors": [line[:300] for line in errors],
                    "tail": [line[:300] for line in lines[-4:]], "truncated": truncated}
