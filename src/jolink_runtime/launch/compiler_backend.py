"""One cold compiler choice per resolved build and scope, before publishing a workspace."""

from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path


logger = logging.getLogger(__name__)
JDT_FAILED = "JDT_INITIAL_COMPILE_FAILED"


def remember_backend(model, system, inputs, previous):
    # Only called on a Probe miss. Never hash sources or startup/test arguments.
    engine = Path(__file__).with_name("jdt-product-candidate.json")
    digest = hashlib.sha256(engine.read_bytes())
    identity = [system, model["exportScope"], os.environ.get("JOLINK_WORKER_JAVA_HOME"), inputs]
    digest.update(json.dumps(identity, sort_keys=True, default=str).encode())
    key = digest.hexdigest()
    facts = dict(model, backendSystem=system, selectionKey=key)
    if (isinstance(previous, dict) and previous.get("key") == key
            and previous.get("backend") in ("jdt", system + "_native")):
        facts["verifiedBackend"] = previous["backend"]
    return facts


def backend_selection(model, target):
    """Store only a tried choice. Forced native builds are selected by their model."""
    if not model or not model.get("selectionKey"):
        return None
    native = "native_compile" in target
    if native and JDT_FAILED not in target.get("native_compiler_reasons", ()):
        return None
    return {"key": model["selectionKey"], "backend": model["backendSystem"] + "_native" if native else "jdt"}


def verify_backend(model, start, check_cancelled):
    """One native retry on cold JDT diagnostics, never on a warm edit or tool failure."""
    if not model or model.get("verifiedBackend") or not model.get("modules"):
        return start(model)
    system = model["backendSystem"]
    try:
        return start(model)
    except RuntimeError as first:
        code = getattr(first, "error_code", "")
        if code not in {"JDT_TEST_FULL_COMPILE_FAILED", "JDT_STARTUP_COMPILE_FAILED"} and not (
            code == "LOMBOK_JDT_INCOMPATIBLE" and model.get("retryLombokSetup")
        ):
            raise
        check_cancelled()
        logger.info("%s.backend.retry scope=%s reason=%s jdt_error=%s",
                    system, model["exportScope"], JDT_FAILED, code)
        try:
            return start(dict(model, verifiedBackend=system + "_native"))
        except RuntimeError as second:
            if getattr(second, "error_code", "") != system.upper() + "_NATIVE_COMPILE_FAILED":
                raise
            # Preserve the located JDT diagnostics if javac rejects the source too.
            first.context[system + "_error_code"] = second.error_code
            if log := second.context.get("compile_log"):
                first.context["compile_log"] = log
            raise first from second
