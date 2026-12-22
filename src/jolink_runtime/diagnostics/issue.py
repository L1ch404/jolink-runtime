"""Render a local diagnostic index as a minimal public Issue draft. No network calls."""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

from .jdwp import jdwp_fields


_FRAME = re.compile(
    r"jolink_runtime(?:\.[A-Za-z_][A-Za-z0-9_]*)+:"
    r"(?:[A-Za-z_][A-Za-z0-9_]*|<(?:lambda|module|genexpr|listcomp|setcomp|dictcomp)>):[1-9][0-9]*"
)


def _tag(value):
    # Only short machine labels, never error text, coordinates, URLs or filesystem paths.
    if isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_+-]{1,80}", value):
        return value
    return None


def _labels(data, names):
    return {k: tag for k in names if (tag := _tag(data.get(k)))}


def _numbers(data, names):
    return {k: data[k] for k in names if type(data.get(k)) in (int, float, bool)}


def public_facts(record):
    """Construct from an allowlist rather than trying to redact arbitrary log content."""
    diagnostic = record["diagnostic"]
    facts = _labels(record, ("os", "arch", "operation", "error_code", "outcome"))
    version = record.get("jolink_version", "")
    if re.fullmatch(r"\d+(?:\.\d+)+(?:[a-z]+\d+)?", version):
        facts["jolink_version"] = version
    # Build snapshots keep some facts at the root; live events put them in diagnostic.
    fields = {**record, **diagnostic}
    facts.update(_labels(fields, ("stage", "category", "action", "phase", "failed_phase", "source",
                                  "cause_type", "error_type", "gradle_reason", "gradle_stage", "failure_type",
                                  "apply_method", "post_apply_error_type", "debug_state")))
    facts.update(_numbers(fields, ("http_status", "attempt", "downloaded_bytes", "total_bytes", "errno",
                                   "winerror", "error_count", "exit_code", "jdwp_error_code")))
    if type(facts.get("jdwp_error_code")) is int:
        facts.update(jdwp_fields(facts["jdwp_error_code"]))
    for key in ("applied", "execution_completed", "valid_while_suspended", "retryable"):
        if key in fields and (fields[key] is None or isinstance(fields[key], bool)):
            facts[key] = fields[key]
    frames = fields.get("frames")
    if isinstance(frames, list):
        safe = [f for f in frames if isinstance(f, str) and _FRAME.fullmatch(f)]
        if safe:
            facts["frames"] = safe[-10:]
    compiler = record.get("compile_details", {})
    facts.update(_labels(compiler, ("backend", "cache_reason", "workspace_reason")))
    facts.update(_numbers(compiler, ("probe_cache_reused", "workspace_reused")))
    for key in ("main", "test", "build_jdk", "build_jvm", "test_jvm", "application_jvm", "worker_java"):
        scope = compiler.get("environment", {}).get(key) or diagnostic.get("environment", {}).get(key, {})
        if scope:
            facts[key] = {**_labels(scope, ("source", "compiler_source")),
                          **_numbers(scope, ("major", "required_minimum", "started", "source", "target", "release",
                                             "compiler_jdk", "target_jdk"))}
    if times := _numbers(compiler.get("timing_ms", {}), ("workspace_cleanup", "source_prepare",
                          "worker_start", "jdt_compile", "native_fallback", "native_compile")):
        facts["timing_ms"] = times
    for key, source in (("jdt", compiler.get("jdt_failure", {})),
                        ("native", diagnostic.get("native_failure", {}))):
        if source:
            facts[key] = {**_labels(source, ("error_code",)), **_numbers(source, ("error_count", "return_code"))}
    return facts


def render(record):
    facts = public_facts(record)
    return (
        "## joLink: " + facts.get("error_code", "diagnostic") + "\n\n"
        "### Steps to reproduce\n\n<!-- Add minimal public steps; remove private project details. -->\n\n"
        "### Expected behavior\n\n<!-- Describe the intended result. -->\n\n"
        "### Observed behavior\n\n" +
        ("The operation's outcome is unknown. Do not assume it failed or repeat it blindly.\n\n"
         if facts.get("outcome") == "unknown" else "") +
        "```json\n" + json.dumps(facts, indent=2, allow_nan=False) + "\n```\n\n"
        "Logs, source, runtime values and local paths omitted. Review before sharing.\n"
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("diagnostic_file", type=Path, help="Local diagnostic_file (summary.json)")
    parser.add_argument("--output", type=Path, help="Write a new Markdown file instead of stdout")
    args = parser.parse_args(argv)
    try:
        record = json.loads(args.diagnostic_file.read_text(encoding="utf-8"))
        draft = render(record)
        if args.output:
            with args.output.open("x", encoding="utf-8") as stream:
                stream.write(draft)
        else:
            print(draft, end="")
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
        parser.error(f"Cannot read the diagnostic or write the draft: {type(error).__name__}")


if __name__ == "__main__":
    main()
