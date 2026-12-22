"""Short-lived diagnostic archives, separate from the mutable build workspace."""
from __future__ import annotations

import json
import logging
import platform
import re
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from .. import __version__
from ..core.diagnostic_logging import private_diagnostic_log_path
from .logs import redact_line

_MAX_REPORTS = 50
_MAX_BYTES = 100 * 1024 * 1024
logger = logging.getLogger(__name__)


def _prune(root):
    total = 0
    entries = sorted((p for p in root.iterdir() if re.fullmatch(r"\d{8}T\d{12}Z-[\w-]+", p.name)
                      and not p.is_symlink() and (p / "summary.json").is_file()), reverse=True)
    for index, path in enumerate(entries):
        try:
            total += sum(item.stat().st_size for item in path.iterdir())
            if index >= _MAX_REPORTS or total > _MAX_BYTES:
                shutil.rmtree(path)
        except OSError:
            continue  # Another process may have removed this archive already.


def _safe(value):
    if isinstance(value, dict):
        return {k: _safe(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [_safe(v) for v in value]
    if isinstance(value, (str, Path)):
        return "\n".join(redact_line(line) for line in str(value).splitlines())
    return value


def save(operation_id, report, logs):
    """Publish the index last. A failed write must not turn the original failure into another one."""
    root = private_diagnostic_log_path().parent.parent / "diagnostics"
    directory = None
    try:
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        now = datetime.now(timezone.utc)
        label = re.sub(r"[^\w-]", "_", operation_id)[:80]
        directory = Path(tempfile.mkdtemp(dir=root, prefix=f"{now:%Y%m%dT%H%M%S%fZ}-{label}-"))
        for name, data in logs.items():
            (directory / name).write_bytes(data)
        index = directory / "summary.json"
        snapshot = {"created_at": now.isoformat(), "jolink_version": __version__,
                    "os": platform.system(), "arch": platform.machine(),
                    **report, "logs": list(logs)}
        index.write_text(json.dumps(_safe(snapshot), ensure_ascii=False, indent=2), encoding="utf-8")
    except (OSError, ValueError, TypeError):
        if directory:
            shutil.rmtree(directory, ignore_errors=True)
        logger.warning("Could not save diagnostic evidence for %s", operation_id)
        return None
    try:
        _prune(root)
    except OSError:
        pass
    return index
