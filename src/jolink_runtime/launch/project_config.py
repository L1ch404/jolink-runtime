"""Local, user-owned launch and test defaults, separate from compiler caches."""

import hashlib
import json
import os

from .jdt_workspace_store import jolink_cache_root, _atomic_json
from .runtime_install import install_lock

ENTRY = ("main_class", "launch_name")
APP = ("app_jdk_home", "ready_port")
BUILD = ("build_jdk_home", "maven_home", "maven_settings")
TEST = ("test_jdk_home", "gradle_test_task")


def entry(fields):
    return {k: fields[k] for k in ENTRY if fields.get(k)}


def _key(fields):
    return json.dumps([fields.get(k) for k in ENTRY], ensure_ascii=True)


def _file(root):
    key = hashlib.sha256(os.fsencode(os.path.normcase(str(root)))).hexdigest()
    return jolink_cache_root() / "project-config" / (key + ".json")


class ProjectConfigError(ValueError):
    """The saved settings are unreadable. Only an explicit reset may replace them."""


def _section(data, key):
    value = data.get(key, {})
    if not isinstance(value, dict):
        raise ProjectConfigError()
    return value


def _load(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ProjectConfigError()
        return data
    except FileNotFoundError:
        return {}
    except (UnicodeError, json.JSONDecodeError) as error:
        raise ProjectConfigError() from error


def build_systems(root):
    return [
        kind
        for kind, names in (
            ("maven", ("pom.xml",)),
            ("gradle", ("build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts")),
        )
        if any((root / f).is_file() for f in names)
    ]


def _resolve(root, disk, session, target=None, system=None):
    """Resolve one view. A disk update never sees temporary session settings."""
    layers = (
        ("remembered", _section(disk, "remembered")),
        ("saved_project", _section(disk, "project")),
        ("session", session),
    )
    values, sources = {}, {}

    def merge(source, fields):
        values.update(fields)
        sources.update(dict.fromkeys(fields, source))

    for source, layer in layers:
        if "build_system" in layer:
            if layer["build_system"] not in ("maven", "gradle"):
                raise ProjectConfigError()
            merge(source, {"build_system": layer["build_system"]})
    system = system or values.get("build_system") or next(iter(build_systems(root)), "auto")
    profiles = [(source, _section(layer, system)) for source, layer in layers]
    selected = {}
    for source, profile in profiles:
        merge(source, _section(profile, "settings"))
        if choice := _section(profile, "entry"):
            selected, selected_source = choice, source
        if source == "saved_project":
            saved = selected
    if target or selected:
        merge("request" if target else selected_source, target or selected)
    choice = target or selected
    key = _key(choice)
    for source, profile in profiles:
        apps = _section(profile, "apps")
        # Old files can still contain settings saved before the first entry was known.
        default = selected if source == "session" else saved
        if choice and (not default or choice == default):
            merge(source, _section(apps, _key({})))
        merge(source, _section(apps, key))
    return values, sources, system


class ProjectSettings:
    def __init__(self):
        self.session = {}

    def effective(self, root, target=None, *, scope="session"):
        overlay = self.session.get(root, {}) if scope == "session" else {}
        values, sources, _ = _resolve(root, _load(_file(root)), overlay, target)
        return values, sources

    def change(self, root, fields, reset=(), *, scope="project", remember=False):
        path = _file(root)
        if scope == "session":
            if "all" in reset:
                self.session.pop(root, None)
                return
            layer = self.session.setdefault(root, {})
            self._update(root, _load(path), fields, reset, session=layer)
            return
        with install_lock(path.with_suffix(".lock"), waiting_phase="project_config"):
            if "all" in reset:
                _atomic_json(path, {})
                return
            disk = _load(path)
            self._update(root, disk, fields, reset, remember=remember)
            _atomic_json(path, disk)

    @staticmethod
    def _update(root, disk, fields, reset, *, session=None, remember=False):
        active, _, system = _resolve(root, disk, session or {}, system=fields.get("build_system"))
        current = entry(active)
        target = entry(fields) or current
        if remember and current and target != current:
            return
        if session is None:
            layer = disk.setdefault("remembered" if remember else "project", {})
            writable = (disk.get("project", {}), disk.get("remembered", {}))
        else:
            layer = session
            writable = (layer,)
        app_key = _key(target)
        for owner in writable:
            if "build_system" in reset:
                owner.pop("build_system", None)
            profile = owner.get(system, {})
            apps = profile.get("apps", {})
            # Bind pending options once. Switching entry must not move them again.
            if (current or target) and (pending := apps.pop(_key({}), None)):
                bound = _key(current or target)
                apps[bound] = {**pending, **_section(apps, bound)}
            for key in reset:
                for record in (
                    profile.get("entry", {}),
                    apps.get(app_key, {}),
                    profile.get("settings", {}),
                ):
                    record.pop(key, None)
        if "build_system" in fields:
            layer["build_system"] = system
        profile = layer.setdefault(system, {})
        if entry(fields) and (not remember or not current):
            profile["entry"] = target
        for key in (*APP, *BUILD, *TEST):
            if key in fields and not (remember and key in active):
                if key in APP:
                    profile.setdefault("apps", {}).setdefault(app_key, {})[key] = fields[key]
                else:
                    profile.setdefault("settings", {})[key] = fields[key]
