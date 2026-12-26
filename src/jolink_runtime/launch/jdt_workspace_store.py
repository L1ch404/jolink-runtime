"""Small local-file store for reusable product JDT workspaces."""

from __future__ import annotations

from collections import Counter
import hashlib
import json
import logging
import os
import re
import shutil
import time
import uuid
from pathlib import Path
from typing import Any

from . import compile_observation as observation
from ..core.diagnostic_logging import log_diagnostic

logger = logging.getLogger(__name__)


class JdtWorkspaceStoreError(RuntimeError):
    def __init__(self, error_code: str, message: str) -> None:
        super().__init__(message)
        self.error_code = error_code


def jolink_cache_root() -> Path:
    if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        base = Path(os.environ["LOCALAPPDATA"])
    elif os.environ.get("XDG_CACHE_HOME"):
        base = Path(os.environ["XDG_CACHE_HOME"])
    else:
        base = Path.home() / ".cache"
    return base / "jolink-runtime"


def _canonical_json(value: dict[str, Any]) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _fingerprint(value: dict[str, Any]) -> str:
    return hashlib.sha256(_canonical_json(value)).hexdigest()


def _changed_fields(previous: dict, current: dict, prefix: str = "") -> list[str]:
    """Report setting names only; do not log processor options or other values."""
    changed = []
    missing = object()
    for key in sorted(set(previous) | set(current)):
        before, after = previous.get(key, missing), current.get(key, missing)
        if before == after:
            continue
        name = prefix + key
        if isinstance(before, dict) and isinstance(after, dict):
            changed.extend(_changed_fields(before, after, name + "."))
        else:
            changed.append(name)
    return changed


_DEPENDENCY_ONLY_FIELD = re.compile(
    r"^(?:(?:test_)?binary_inputs|options\.(?:classpath_entries|test_classpath_entries|module_path)"
    r"|options\.modules\.[^.]+\.(?:test_compiler\.)?(?:classpath|test_classpath|module_path))$"
)
_CLASSPATH_LIST_FIELD = re.compile(
    r"^options\.(?:classpath_entries|test_classpath_entries|module_path"
    r"|modules\.[^.]+\.(?:test_compiler\.)?(?:classpath|test_classpath|module_path))$"
)


def _lookup_field(mapping: dict[str, Any], dotted: str) -> Any:
    current: Any = mapping
    for part in dotted.split("."):
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


def _dependency_only_change(previous: dict[str, Any], current: dict[str, Any], changed_fields: list[str]) -> bool:
    if not changed_fields:
        return False
    if any(m.get("gradle_native") or m.get("maven_native") for m in (previous, current)):
        return False
    return all(_DEPENDENCY_ONLY_FIELD.fullmatch(field) for field in changed_fields)


def _classpath_diff_summary(previous: dict[str, Any], current: dict[str, Any], changed_fields: list[str]) -> dict[str, Any]:
    """Summarize classpath deltas with basenames only; never log full local paths."""
    summary: dict[str, Any] = {}
    for field in changed_fields:
        if not _CLASSPATH_LIST_FIELD.fullmatch(field):
            continue
        before = _lookup_field(previous, field)
        after = _lookup_field(current, field)
        if not isinstance(before, list) or not isinstance(after, list):
            continue
        before_counts = Counter(before)
        after_counts = Counter(after)
        added = list((after_counts - before_counts).elements())
        removed = list((before_counts - after_counts).elements())
        first_diff = next(
            (i for i, (left, right) in enumerate(zip(before, after)) if left != right),
            min(len(before), len(after)),
        )
        entry: dict[str, Any] = {
            "before_count": len(before),
            "after_count": len(after),
            "added_count": len(added),
            "removed_count": len(removed),
            "order_only": not added and not removed,
            "first_diff_index": first_diff,
        }
        if added:
            entry["added_sample"] = [Path(str(item)).name for item in added[:3]]
        if removed:
            entry["removed_sample"] = [Path(str(item)).name for item in removed[:3]]
        summary[field] = entry
    return summary


def _remove_path(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink(missing_ok=True)
    elif path.is_dir():
        shutil.rmtree(path)


def _clean_workspace_preserving_sources(root: Path) -> bool:
    """Drop Eclipse metadata, launch inputs, and all outputs; keep only mirrored src/test-src."""
    workspace = root / "workspace"
    index_file = root / "source-index.json"
    if not workspace.is_dir() or not index_file.is_file():
        return False
    try:
        saved = json.loads(index_file.read_text(encoding="utf-8"))
        if saved.get("source_layout") != "package-v1" or not isinstance(saved.get("sources"), dict):
            return False
        for child in list(root.iterdir()):
            if child.name in {"workspace", "source-index.json"}:
                continue
            _remove_path(child)
        for item in list(workspace.iterdir()):
            if item.name == ".metadata" or not item.is_dir() or item.is_symlink():
                _remove_path(item)
                continue
            if not ((item / "src").is_dir() or (item / "test-src").is_dir()):
                _remove_path(item)
                continue
            for member in list(item.iterdir()):
                if member.name in {"src", "test-src"} and member.is_dir() and not member.is_symlink():
                    continue
                _remove_path(member)
        return True
    except (OSError, json.JSONDecodeError):
        return False


def _atomic_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("wb") as stream:
            stream.write(_canonical_json(value) + b"\n")
            stream.flush()
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def main_identity(identity):
    """The project references, not the aggregate launcher classpath, feed JavaBuilder."""
    options = identity.get("options", {})
    modules = options.get("modules")
    if not modules or not options.get("split_tests"):
        return None
    if any(m.get("module_name") or m.get("generation_stage") or
           m.get("test_compiler", {}).get("generation_stage") for m in modules.values()):
        return None
    main = {k: v for k, v in options.items() if not k.startswith("test_")
            and k not in ("modules", "classpath_entries")}
    main["modules"] = {name: {k: v for k, v in m.items() if not k.startswith("test_")}
                       for name, m in modules.items()}
    return {**{k: v for k, v in identity.items() if k not in ("options", "test_binary_inputs")},
            "options": main}


def same_main(previous, current):
    main = main_identity(current)
    return main is not None and main == main_identity(previous)


class JdtWorkspaceLease:
    _SCHEMA = "jolink.jdt-workspace-state.v1"

    def __init__(
        self,
        *,
        root: Path,
        state_file: Path,
        identity: dict[str, Any],
        reusable: bool,
        source_mirror_reusable: bool = False,
    ) -> None:
        self.root = root
        self.state_file = state_file
        self.identity = dict(identity)
        self.identity_fingerprint = _fingerprint(self.identity)
        self.reusable = bool(reusable)
        self.source_mirror_reusable = bool(source_mirror_reusable)
        self._initialized = reusable
        self._released = False
        self.refresh_tests = False

    def update_identity(self, identity):
        self.identity = identity
        self.identity_fingerprint = _fingerprint(identity)
        self.mark_initialized()

    def _write_state(self, *, clean_shutdown: bool) -> None:
        _atomic_json(
            self.state_file,
            {
                "schema": self._SCHEMA,
                "identity_fingerprint": self.identity_fingerprint,
                "identity": self.identity,
                "clean_shutdown": bool(clean_shutdown),
                "updated_at": time.time(),
            },
        )

    def reset_for_full(self) -> None:
        with observation.measure("workspace_cleanup"):
            shutil.rmtree(self.root, ignore_errors=True)
        self.reusable = False
        self.source_mirror_reusable = False
        self._initialized = False

    def mark_initialized(self) -> None:
        if not self.root.is_dir():
            raise JdtWorkspaceStoreError(
                "JDT_WORKSPACE_UNAVAILABLE",
                "The local JDT workspace is unavailable.",
            )
        self._write_state(clean_shutdown=False)
        self._initialized = True

    def mark_dirty(self) -> None:
        if self._initialized and self.root.is_dir():
            self._write_state(clean_shutdown=False)

    def checkpoint(self) -> None:
        if not self._initialized or not self.root.is_dir():
            raise JdtWorkspaceStoreError(
                "JDT_WORKSPACE_UNAVAILABLE",
                "The local JDT workspace is unavailable.",
            )
        self._write_state(clean_shutdown=True)

    def release(self, *, clean: bool) -> None:
        if self._released:
            return
        self._released = True
        if self._initialized and self.root.is_dir():
            self._write_state(clean_shutdown=clean)


class JdtWorkspaceStore:
    def __init__(self, root: Path | None = None) -> None:
        self.root = (
            root.expanduser().resolve(strict=False)
            if root is not None
            else jolink_cache_root() / "jdt-workspaces"
        )

    def workspace_root(self, project_root: Path, module_root: Path) -> Path:
        project_key = hashlib.sha256(
            (
                os.path.normcase(str(project_root.resolve(strict=False)))
                + "\0"
                + os.path.normcase(str(module_root.resolve(strict=False)))
            ).encode("utf-8", errors="surrogateescape")
        ).hexdigest()[:24]
        return self.root / project_key

    def source_index(self, project_root: Path, module_root: Path) -> dict:
        saved = self._read_json(self.workspace_root(project_root, module_root) / "source-index.json")
        return saved.get("sources", {}) if saved.get("source_layout") == "package-v1" else {}

    def claim(
        self,
        *,
        project_root: Path,
        module_root: Path,
        identity: dict[str, Any],
        existing_only: bool = False,
    ) -> JdtWorkspaceLease | None:
        root = self.workspace_root(project_root, module_root)
        state_file = root / "state.json"
        identity_fingerprint = _fingerprint(identity)
        state = self._read_json(state_file)
        available = bool(
            state.get("schema") == JdtWorkspaceLease._SCHEMA
            and root.joinpath("workspace").is_dir()
        )
        exact = available and state.get("identity_fingerprint") == identity_fingerprint
        refresh_tests = available and not exact and same_main(state.get("identity") or {}, identity)
        reusable = exact or refresh_tests
        if existing_only and not reusable:
            return None  # A consumer must not reset another workflow's workspace.
        if refresh_tests:
            reason = "test_configuration_changed"
        elif reusable:
            reason = "identity_matched"
        elif not state:
            reason = "state_unavailable"
        elif state.get("schema") != JdtWorkspaceLease._SCHEMA:
            reason = "schema_changed"
        elif state.get("identity_fingerprint") != identity_fingerprint:
            reason = "identity_changed"
        else:
            reason = "workspace_missing"
        previous_fields = state.get("identity")
        if not isinstance(previous_fields, dict):
            previous_fields = {}
        changed_fields = [] if reusable else _changed_fields(previous_fields, identity)
        source_mirror_reusable = False
        if not reusable:
            can_preserve_sources = (
                reason == "identity_changed"
                and _dependency_only_change(previous_fields, identity, changed_fields)
            )
            with observation.measure("workspace_cleanup"):
                if can_preserve_sources and _clean_workspace_preserving_sources(root):
                    source_mirror_reusable = True
                else:
                    shutil.rmtree(root, ignore_errors=True)
        log_diagnostic(
            logger, logging.INFO,
            "jdt.workspace.claim workspace=%r reusable=%s source_mirror_reusable=%s reason=%s "
            "previous_identity=%s current_identity=%s changed_identity_fields=%s classpath_diff=%s",
            str(root), reusable, source_mirror_reusable, reason,
            state.get("identity_fingerprint"), identity_fingerprint,
            lambda: json.dumps(changed_fields, ensure_ascii=True),
            lambda: json.dumps(_classpath_diff_summary(previous_fields, identity, changed_fields), ensure_ascii=True),
        )
        observation.workspace_claimed(reusable, reason, source_mirror_reused=source_mirror_reusable)
        lease = JdtWorkspaceLease(
            root=root,
            state_file=state_file,
            identity=identity,
            reusable=reusable,
            source_mirror_reusable=source_mirror_reusable,
        )
        lease.refresh_tests = refresh_tests
        return lease

    @staticmethod
    def _read_json(path: Path) -> dict[str, Any]:
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
            return value if isinstance(value, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}


__all__ = [
    "JdtWorkspaceLease",
    "JdtWorkspaceStore",
    "JdtWorkspaceStoreError",
    "jolink_cache_root",
]
