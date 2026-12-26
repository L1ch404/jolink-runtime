"""Resolve one public intent before dispatch. No Java, Probe or build is started here."""

from __future__ import annotations

import os
import socket
from pathlib import Path

from ..launch.application_wait import MAX_WAIT_SECONDS
from ..launch.idea_importer import IdeaLaunchImporter, IdeaLaunchImportError
from ..launch.project_config import APP, BUILD, ENTRY, TEST, build_systems, entry
from ..launch.toolchain import JavaToolchainCandidate
from .tool_schema import SCHEMAS, VALIDATORS

CONFIG = "java_project_config"
RUN = "java_run_tests"
COMPILE = "java_compile"
START = "java_start_app"
APPLY = "java_apply_changes"
RESTART = "java_restart_app"
STOP = "java_stop_app"

# Only the public action selects applicable parameters. A stray field must never
# change the operation (in particular, removing a single breakpoint vs all).
_DEBUG = {
    "attach": ("pid", "jdwp_port"),
    "detach": (),
    "set_breakpoint": ("class_name", "line", "include_proxy", "include_generated"),
    "remove_breakpoint": ("breakpoint_id",),
    "list_breakpoints": (),
    "watch_exception": ("exception_class", "break_on", "allow_broad_caught"),
    "remove_exception": ("exception_id",),
    "list_exceptions": (),
    "wait_event": ("wait_mode", "wait_handle", "http_trigger", "timeout_seconds"),
    "threads": ("suspension_id",),
    "stack": ("suspension_id", "thread_name"),
    "variables": ("suspension_id", "thread_name", "frame_index"),
    "evaluate": ("suspension_id", "thread_name", "frame_index", "expression", "timeout_seconds"),
    "resume": ("suspension_id",),
    "cleanup": (),
}
_REQUIRED = {
    "attach": ("pid",),
    "set_breakpoint": ("class_name", "line"),
    "remove_breakpoint": ("breakpoint_id",),
    "watch_exception": ("exception_class",),
    "remove_exception": ("exception_id",),
    "evaluate": ("suspension_id", "expression"),
    **{a: ("suspension_id",) for a in ("threads", "stack", "variables", "resume")},
}
_ACTIONS = {
    "set_breakpoint": ("breakpoint", "set"),
    "remove_breakpoint": ("breakpoint", "remove"),
    "list_breakpoints": ("breakpoint", "list"),
    "watch_exception": ("exception", "set"),
    "remove_exception": ("exception", "remove"),
    "list_exceptions": ("exception", "list"),
}
_TEST_KEYS = {"test_jdk_home": "java_home", "gradle_test_task": "test_task"}
_BUILD_KEYS = {
    "build_jdk_home": "build_java_home",
    "maven_home": "maven_home",
    "maven_settings": "maven_settings",
    "build_system": "build_system",
}


def _debug_command(args):
    args = dict(args)
    action = args["action"]
    if action in _ACTIONS:
        command, mode = _ACTIONS[action]
        args["action"] = command
        args["bp_action" if command == "breakpoint" else "exception_action"] = mode
    if action == "cleanup":
        args["action"] = "cleanup_debug_state"
    if action == "watch_exception":
        mode = args.pop("break_on", "both")
        args.update(caught=mode != "uncaught", uncaught=mode != "caught")
    if args.pop("detail", False) and action in ("stack", "variables", "evaluate"):
        args.update(
            max_frames=100, max_value_depth=2, item_limit=32, map_entry_limit=32, include_this=True
        )
    for public, internal in (
        ("timeout_seconds", "timeout"),
        ("class_name", "class_pattern"),
        ("exception_id", "request_id"),
    ):
        if public in args:
            args[internal] = args.pop(public)
    return "java_debugger", args


def _missing_home(key, value):
    try:
        path = Path(value).expanduser().resolve()
        if key == "maven_settings":
            if not path.is_file() or not os.access(path, os.R_OK):
                return "Readable Maven settings.xml file."
        elif key == "maven_home":
            if not (path / "bin" / ("mvn.cmd" if os.name == "nt" else "mvn")).is_file():
                return "Maven installation with bin/mvn."
        else:
            candidate = JavaToolchainCandidate.from_home(path, key)
            build = key == "build_jdk_home"
            if not candidate.has_runtime or (build and not candidate.has_compiler):
                return (
                    "JDK directory with bin/java and bin/javac." if build else "Java home with bin/java."
                )
    except (OSError, RuntimeError, ValueError):
        return "Accessible local path."


def _allocate_local_jdwp_port(*, exclude: int = 0) -> int:
    """Pick an unused loopback port so concurrent sessions never collide on 5005."""
    for _ in range(8):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                sock.bind(("127.0.0.1", 0))
                port = int(sock.getsockname()[1])
        except OSError:
            break
        if port >= 1024 and port != exclude:
            return port
    return 5005 if exclude != 5005 else 5006


class Request:
    def __init__(self, name, arguments):
        self.name = name
        self.stage = ""
        schema = SCHEMAS[name]
        allowed = schema["properties"].keys()
        action = arguments.get("action")
        if name == "java_debugger" and isinstance(action, str) and action in _DEBUG:
            allowed = {"action", "detail", *_DEBUG[action]}
        self.ignored = sorted(arguments.keys() - allowed)
        self.args = {k: v for k, v in arguments.items() if k in allowed}
        self.detail = self.args.get("detail") is True
        self.remembered = False
        self.issues = []
        self.deferred = []
        self.root = None
        self.target = None
        self.config = {}
        self.sources = {}
        self._validate(schema)

    def issue(self, field, reason, expected, *, tool=None, **extra):
        if not any(i["field"] == field for i in self.issues):
            self.issues.append(
                dict(tool=tool or self.name, field=field, reason=reason, expected=expected, **extra)
            )

    def _validate(self, schema):
        args = self.args
        action = args.get("action")
        required = list(schema.get("required", ()))
        if self.name == "java_debugger" and isinstance(action, str):
            required.extend(_REQUIRED.get(action, ()))
            if action == "wait_event" and args.get("wait_mode") == "await":
                required.append("wait_handle")
        for key in required:
            if key not in args:
                field = schema["properties"][key]
                self.issue(
                    key, "missing", field.get("description") or field.get("enum") or field["type"]
                )
        for error in VALIDATORS[self.name].iter_errors(args):
            parts = list(error.absolute_path)
            if not parts:
                continue
            if parts[:2] == ["http_trigger", "headers"]:
                parts = parts[:2]
            field = "".join(f"[{p}]" if isinstance(p, int) else "." + p for p in parts).lstrip(".")
            if error.validator == "required":
                for key in error.validator_value:
                    if key not in error.instance:
                        self.issue(
                            field + "." + key,
                            "missing",
                            error.schema["properties"][key].get("enum", "string"),
                        )
            else:
                self.issue(field, "invalid", {error.validator: error.validator_value})
        for key, value in args.items():
            if isinstance(value, str) and not value.strip():
                self.issue(key, "invalid", "Non-empty string.")
        if self.name == "java_status":
            ids = [key for key in ("attempt_id", "reload_id", "test_run_id", "compile_id") if key in args]
            if len(ids) > 1:
                self.issue("target", "conflict", "Query one ID at a time.", conflicts_with=ids)
        if self.name == "java_logs" and "test_run_id" in args and args.get("source") != "test":
            self.issue("source", "conflict", "Use source=test with test_run_id.")
        if self.name == START:
            targets = [k for k in ("project_path", "jar_path", "classpath") if k in args]
            if not targets:
                self.issue(
                    "target",
                    "missing",
                    "Choose one launch target.",
                    alternatives=[["project_path"], ["jar_path"], ["main_class", "classpath"]],
                )
            if "jar_path" in args and "main_class" in args:
                targets.append("main_class")
            if len(targets) > 1:
                self.issue("target", "conflict", "Choose one launch target.", conflicts_with=targets)
            if "classpath" in args and "main_class" not in args:
                self.issue("main_class", "missing", "Fully qualified entry class.")
            if "launch_name" in args and "project_path" not in args:
                self.issue("project_path", "missing", "Project containing the named IDEA launch.")
        if self.name == RUN and isinstance(args.get("tests"), list):
            for n, selector in enumerate(args["tests"]):
                if isinstance(selector, str) and not selector.strip():
                    self.issue(f"tests[{n}]", "invalid", "Non-empty class or class#method.")
        if self.name == APPLY and "hotswap" in self.ignored:
            self.issue("hotswap", "conflict", "Use java_restart_app for a new JVM; apply may restart.")

    def error(self):
        first = self.issues[0]
        message = f"{len(self.issues)} input issue(s). Operation not started."
        result = {
            "ok": False,
            "error_code": "INVALID_ARGUMENT",
            "error": message,
            "argument": first["field"],
            "retryable": True,
            "issues": self.issues,
        }
        if self.deferred:
            result["deferred"] = self.deferred
        if len(self.issues) == 1 and first.get("path") and first["field"].endswith("jdk_home"):
            result.update(
                error_code="JAVA_TOOLCHAIN_NOT_FOUND",
                error=f"{first['field']}: {first['expected']} Got: {first['path']}",
                diagnostic={
                    "category": "environment",
                    "stage": "toolchain",
                    "summary": first["expected"],
                },
            )
        return result

    def _paths(self, fields, source=None):
        for key in ("build_jdk_home", "app_jdk_home", "test_jdk_home", "maven_home", "maven_settings"):
            path = fields.get(key)
            if isinstance(path, str) and not path.strip() and source == "launch_options":
                self.issue("launch_options." + key, "invalid", "Java home with bin/java.")
            if not isinstance(path, str) or not path.strip():
                continue
            if problem := _missing_home(key, path):
                self.issue(
                    "launch_options." + key if source == "launch_options" else key,
                    "invalid",
                    problem,
                    path=path,
                    source=source or self.sources.get(key, "request"),
                    tool=self.name if source else CONFIG,
                )
            else:
                fields[key] = str(Path(path).expanduser().resolve())

    def configure(self, settings):
        fields = {
            k: v for k, v in self.args.items() if k not in ("scope", "project_path", "detail", "reset")
        }
        reset = self.args.get("reset", [])
        scope = self.args.get("scope", "project")
        self._paths(fields, "request")
        if self.root and self.root.is_dir() and fields:
            saved, _ = settings.effective(self.root, scope=scope)
            systems = build_systems(self.root)
            if len(systems) > 1 and not (fields.get("build_system") or saved.get("build_system")):
                self.issue(
                    "build_system",
                    "ambiguous",
                    "Select a build system for these settings.",
                    candidates=[{"value": s} for s in systems],
                )
            if not (entry(fields) or entry(saved)) and fields.keys() & set(APP):
                candidates = IdeaLaunchImporter().discover(self.root)
                if len(candidates) > 1:
                    self.issue(
                        "launch_name",
                        "ambiguous",
                        "Identify the application for these settings.",
                        candidates=[
                            dict(c.redacted_summary(), value=c.intent.launch_name) for c in candidates
                        ],
                    )
        if reset and (fields or isinstance(reset, list) and "all" in reset and len(reset) != 1):
            self.issue("reset", "conflict", "Reset named keys or all, without setting values.")
        if self.issues:
            return self.error()
        if fields or reset:
            settings.change(self.root, fields, reset, scope=scope)
        values, sources = settings.effective(self.root)
        status = "saved" if fields else "reset" if reset else "configured"
        data = dict(ok=True, status=status, scope=scope, project_path=str(self.root))
        if fields or reset:
            data.update(changed=sorted(fields) or reset, applied_to_running_app=False)
        if self.detail or not fields:
            data["config"] = values
        if not fields and not reset and scope == "session":
            data["config"] = {k: v for k, v in values.items() if sources[k] == "session"}
        if self.detail or not fields:
            data["sources"] = {k: sources[k] for k in data["config"]}
        return data

    def prepare(self, settings, runtime):
        args, name = self.args, self.name
        last = getattr(runtime, "_last_project_request", None)
        raw = args.get("project_path")
        if isinstance(raw, str) and raw.strip():
            try:
                self.root = Path(raw).expanduser().resolve()
                if name not in (STOP, APPLY, RESTART) and not self.root.is_dir():
                    self.issue("project_path", "invalid", "Existing local project directory.")
            except (ValueError, OSError, RuntimeError):
                self.issue("project_path", "invalid", "Accessible project directory.")
        if name == CONFIG:
            return self.configure(settings)
        if name in (STOP, APPLY, RESTART):
            self.target = last
            if self.root and (not last or self.root != last.project_path):
                self.issue("project_path", "conflict", "Path must match the current project session.")
            if last:
                self.root = last.project_path
            proc = getattr(getattr(runtime, "_proc", None), "current", None)
            if proc and not proc.owned:
                self.issue("target", "conflict", "Externally attached JVM. Use java_debugger detach.")
            if name == APPLY and (not last or not proc or not proc.is_alive()):
                self.issue("target", "missing", "An active joLink project launch is required.")
            if name == STOP:
                return self.error() if self.issues else ("java_application", {"action": "stop"})
        if name == "java_debugger" and not self.issues:
            return _debug_command(args)
        if name == "java_cancel_tests" and not self.issues:
            return "java_fast_test", {"action": "cancel", "test_run_id": args["test_run_id"]}
        if name == "java_list_processes" and not self.issues:
            return "java_status", {"action": "processes", "filter": args.get("filter"), "detail": self.detail}
        if name == "java_logs" and not self.issues:
            return "java_status", {
                "action": "logs",
                "source": args.get("source", "application"),
                "tail": args.get("tail", 50),
            }
        if name == "java_status" and not self.issues:
            return "java_status", {"action": "status", "details": True}
        if name not in (START, RUN, COMPILE, APPLY, RESTART):
            return self.error()

        opts = args.get("launch_options", {})
        if not isinstance(opts, dict):
            opts = {}
        opts = dict(opts)
        defaults = (None, 0)
        selected = entry(args)
        if last and name in (RESTART, APPLY):
            selected = {k: getattr(last, k) for k in ENTRY if getattr(last, k)}
        self._paths(opts, "launch_options")
        if self.root and self.root.is_dir():
            values, self.sources = settings.effective(self.root, selected)
            defaults = (values.get("app_jdk_home"), values.get("ready_port", 0))
            systems = build_systems(self.root)
            if len(systems) > 1 and not values.get("build_system"):
                self.issue(
                    "build_system",
                    "ambiguous",
                    "Choose a build system.",
                    tool=CONFIG,
                    candidates=[{"value": s} for s in systems],
                )
                self.deferred.append({"check": "compiler_target", "depends_on": ["build_system"]})
            if (
                name == START
                and not entry(values)
                and not any(i["field"] == "project_path" for i in self.issues)
            ):
                try:
                    idea = IdeaLaunchImporter().select(self.root)
                    values["launch_name"] = idea.intent.launch_name
                    self.sources["launch_name"] = "idea"
                except IdeaLaunchImportError as error:
                    candidates = error.context.get("candidates") or []
                    if candidates:
                        self.issue(
                            "launch_name",
                            "ambiguous",
                            str(error),
                            candidates=[dict(c, value=c["launch_name"]) for c in candidates],
                            **{k: v for k, v in error.context.items() if k == "conflicting_fields"},
                        )
                    elif error.error_code == "LAUNCH_CONFIGURATION_NOT_FOUND":
                        self.issue("main_class", "missing", "Fully qualified application entry class.")
                    else:
                        self.issue("launch_name", "invalid", str(error))
            specific = {RUN: TEST, COMPILE: ("gradle_test_task",)}.get(name, (*APP, *ENTRY))
            keys = (*BUILD, "build_system", *specific)
            self.config = {k: values[k] for k in keys if k in values and k not in opts and k not in args}
            self._paths(self.config)
            self.config.update(selected)
        for key in ("ready_port", "gradle_test_task"):
            if key in args:
                self.config[key] = args[key]
                self.sources[key] = "request"
        if "app_jdk_home" in opts:
            self.config["app_jdk_home"] = opts.pop("app_jdk_home")
            self.sources["app_jdk_home"] = "request"
        explicit_jdwp = opts.get(
            "jdwp_port", getattr(last, "jdwp_port", None) if name != START else None
        )
        if self.config.get("ready_port") and explicit_jdwp and self.config["ready_port"] == explicit_jdwp:
            self.issue("ready_port", "conflict", "Use an application port distinct from jdwp_port.")
        if self.issues:
            return self.error()

        command = {"timeout": args.get("wait_seconds", MAX_WAIT_SECONDS)}
        if self.root:
            command["project_path"] = str(self.root)
        if name in (RUN, COMPILE):
            command.update(action="run", tests=args.get("tests", []))
            if name == COMPILE:
                command["compile_scope"] = args.get("scope", "main")
            for key, internal in {**_BUILD_KEYS, **_TEST_KEYS}.items():
                if key in self.config:
                    command[internal] = self.config[key]
            return "java_fast_test", command
        command.update(opts)
        if name == START:
            command.setdefault(
                "jdwp_port",
                _allocate_local_jdwp_port(exclude=int(self.config.get("ready_port") or 0)),
            )
            command.update(
                action="launch",
                _app_defaults=defaults,
                **{k: args[k] for k in ("jar_path", "classpath") if k in args},
            )
            command.update(entry(self.config) or selected)
            for key, internal in _BUILD_KEYS.items():
                if key in self.config:
                    command[internal] = self.config[key]
        else:
            command.update(action="restart", hotswap=name == APPLY)
            if last:
                updates = {}
                for key, internal in _BUILD_KEYS.items():
                    value = self.config.get(key)
                    updates[internal] = (
                        (value or "") if key == "build_system" else Path(value) if value else None
                    )
                # Keep a deliberate one-off launch override until its project default changes.
                updates["app_defaults"] = defaults
                if defaults[0] != last.app_defaults[0]:
                    updates["java_home"] = Path(defaults[0]) if defaults[0] else None
                if defaults[1] != last.app_defaults[1]:
                    updates["ready_port"] = defaults[1]
                command["_project_overrides"] = {
                    k: v for k, v in updates.items() if getattr(last, k) != v
                }
        for key, internal in (("ready_port", "ready_port"), ("app_jdk_home", "java_home")):
            if key in self.config and (
                name == START or key in args or key in args.get("launch_options", {})
            ):
                command[internal] = self.config[key]
        return "java_application", command
