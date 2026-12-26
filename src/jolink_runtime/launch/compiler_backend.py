"""One cold compiler choice per resolved build and scope, before publishing a workspace."""

from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path

from ..diagnostics import report
from . import compile_observation as observation
from .lombok_agent import POLICY, UNAVAILABLE, lombok_details


logger = logging.getLogger(__name__)
JDT_FAILED = "JDT_INITIAL_COMPILE_FAILED"


def remember_backend(model, system, inputs, previous):
    # Only called on a Probe miss. Never hash sources or startup/test arguments.
    engine = Path(__file__).with_name("jdt-product-candidate.json")
    digest = hashlib.sha256(engine.read_bytes())
    digest.update(POLICY.encode())
    identity = [system, model["exportScope"], os.environ.get("JOLINK_WORKER_JAVA_HOME"), inputs]
    digest.update(json.dumps(identity, sort_keys=True, default=str).encode())
    key = digest.hexdigest()
    facts = dict(model, backendSystem=system, selectionKey=key)
    if (isinstance(previous, dict) and previous.get("key") == key
            and previous.get("backend") in ("jdt", system + "_native")):
        facts["verifiedBackend"] = previous["backend"]
        if previous.get("jdt_failure"):
            facts["jdt_failure"] = previous["jdt_failure"]
    return facts


def backend_selection(model, target):
    """Store only a tried choice. Forced native builds are selected by their model."""
    if not model or not model.get("selectionKey"):
        return None
    native = "native_compile" in target
    if native and not model.get("jdt_failure") and JDT_FAILED not in target.get("native_compiler_reasons", ()):
        return None
    choice = {"key": model["selectionKey"], "backend": model["backendSystem"] + "_native" if native else "jdt"}
    if native and model.get("jdt_failure"):
        choice["jdt_failure"] = model["jdt_failure"]
    return choice


def compile_details(configuration, choice):
    if failure := (choice or {}).get("jdt_failure"):
        if lombok := failure.get("lombok"):
            failure = {**failure, "lombok": lombok_details(lombok)}
        return {"backend": choice["backend"], "jdt_failure": failure}
    backend = next((name for name in ("gradle_native", "maven_native") if configuration.get(name)), "jdt")
    details = {"backend": backend}
    if lombok := configuration.get("lombok"):
        details["lombok"] = lombok_details(lombok)
    return details


def temporary_fallback(choice):
    return (choice or {}).get("jdt_failure", {}).get("error_code") == UNAVAILABLE


def fallback_reason(model):
    return UNAVAILABLE if temporary_fallback(model) else JDT_FAILED


def verify_backend(model, start, check_cancelled):
    """Retry cold JDT diagnostics once. A missing managed agent is retryable, not sticky."""
    if not model or not model.get("modules"):
        return start(model)
    system = model["backendSystem"]
    try:
        return start(model)
    except RuntimeError as first:
        code = getattr(first, "error_code", "")
        context = getattr(first, "context", {}) or {}
        cold_failure = code in {"JDT_FULL_COMPILE_FAILED", "JDT_TEST_FULL_COMPILE_FAILED", "JDT_STARTUP_COMPILE_FAILED"}
        if code == "LOMBOK_JDT_INCOMPATIBLE":
            cold_failure = bool(context.get("lombok") or model.get("retryLombokSetup"))
        if code != UNAVAILABLE and (model.get("verifiedBackend") or not cold_failure):
            raise
        check_cancelled()
        logger.info("%s.backend.retry scope=%s reason=%s jdt_error=%s",
                    system, model["exportScope"], UNAVAILABLE if code == UNAVAILABLE else JDT_FAILED, code)
        try:
            failure = {"error_code": code, "message": str(first),
                       **{k: context[k] for k in ("error_count", "diagnostics", "diagnostics_truncated", "lombok")
                          if k in context}}
            if lombok := failure.get("lombok"):
                failure["lombok"] = {k: v for k, v in lombok.items() if k != "warning"}
            with observation.measure("native_fallback"):
                result = start(dict(model, verifiedBackend=system + "_native", jdt_failure=failure))
            report.recovered(observation.current(), failure)
            return result
        except RuntimeError as second:
            if getattr(second, "error_code", "") != system.upper() + "_NATIVE_COMPILE_FAILED":
                raise
            if code == UNAVAILABLE:
                second.context["jdt_failure"] = failure
                raise
            # Preserve the located JDT diagnostics if javac rejects the source too.
            first.context[system + "_error_code"] = second.error_code
            first.context["native_failure"] = {"error_code": second.error_code,
                **{k: second.context[k] for k in ("return_code", "gradle_stage", "gradle_reason", "gradle_task")
                   if k in second.context}}
            if log := second.context.get("compile_log"):
                first.context["compile_log"] = log
            raise first from second
