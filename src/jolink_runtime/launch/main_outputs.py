"""Publish compiled main classes without putting a mutable test bin on the JVM path."""
from __future__ import annotations

from dataclasses import replace
import logging
import os
from pathlib import Path
import shutil
import tempfile
from weakref import WeakSet

import psutil

from . import compile_observation as observation
from .jdt_compile_session import JdtCompileError
from .jdt_compilation import compile_project_changes, compile_session_identity
from .jdt_modules import module_name, RuntimeClasspath, main_projects
from .jdt_workspace_store import same_main

logger = logging.getLogger(__name__)
_PREFIX = "jolink-main-"
_MARKER = ".jolink-publication"


def cleanup_abandoned_publications():
    """A killed MCP cannot run shutdown. Leave live and unmarked views alone."""
    for path in Path(tempfile.gettempdir()).glob(_PREFIX + "*"):
        pid = path.name.removeprefix(_PREFIX).partition("-")[0]
        try:
            if not pid.isdecimal() or path.is_symlink() or not (path / _MARKER).is_file():
                continue
            if os.name != "nt" and path.stat().st_uid != os.getuid():
                continue
            if not psutil.pid_exists(int(pid)):
                shutil.rmtree(path)
        except (OSError, OverflowError):
            continue


class MainPublications:
    """Track live views for shutdown without pinning discarded projects."""

    def __init__(self):
        self._active = WeakSet()

    def create(self):
        directory = tempfile.TemporaryDirectory(prefix=f"{_PREFIX}{os.getpid()}-", ignore_cleanup_errors=True)
        (Path(directory.name) / _MARKER).touch()
        self._active.add(directory)
        return directory

    def close(self):
        for directory in list(self._active):
            directory.cleanup()
        self._active.clear()


def shared_configuration(plan):
    """A compile-only graph cannot supply additional runtime-only producers."""
    config = plan.compilation_configuration
    options = config.get("options", {})
    modules = options.get("modules", {})
    if not modules or any(m.get("maven_post") for m in plan.modules):
        return None
    if len(modules) > 1:
        projects = [dict(m, name=name) for name, m in modules.items()]
        if len(main_projects(projects, module_name(plan.module_root))) != len(modules):
            return None
    return dict(config, options=dict(options, split_tests=True))


def matches_main(saved, launch, plan):
    options = launch.get("options", {})
    return (options.get("target_module") == str(plan.module_root)
            and same_main(saved, dict(launch, options=dict(options, split_tests=True))))


class MainOutputs:
    """A JVM reads its own classes, never a bin that a later test can rewrite."""

    def __init__(self, manager, project, plan):
        self.manager = manager
        self.producer = project.compiler
        self.pending = {}
        self.project = project
        self.names = self.producer._main_projects
        self.directory = project.published_main
        self._set_runtime(plan)

    def _set_runtime(self, plan):
        self._runtime = RuntimeClasspath(plan.modules)
        self._modules = {str(Path(m["output_directory"])): module_name(m["module_root"], m.get("source_set", ""))
                         for m in plan.modules}

    @property
    def ready(self):
        project = self.manager._project
        return project is not None and project.compiler is self.producer and self.producer.ready

    @property
    def output_directory(self):
        return Path(self.directory.name) / self.producer.target_name

    def refresh_plan(self, plan, candidate, worker_java, build_home):
        identity = compile_session_identity(plan.compilation_configuration, candidate=candidate,
            worker_java=worker_java, build_java_home=build_home)
        if not self.ready or not matches_main(self.project.workspace_lease.identity, identity, plan):
            return False
        self._set_runtime(plan)
        return True

    def runtime_classpath(self, entries):
        root = Path(self.directory.name)
        outputs = {path: root / name for path, name in self._modules.items() if name in self.names}
        return self._runtime.resolve(entries, outputs)

    def class_file(self, key):
        return key.split("/", 1)[1], Path(self.directory.name) / key

    def publish(self, result):
        if not result.compile_ok:
            return result
        mode = "initial" if self.directory is None else "delta"
        with observation.measure("publish_main"):
            self._publish_files()
        if details := observation.current():
            logger.info("jdt.main.published mode=%s publish_main_ms=%.2f",
                        mode, details["timing_ms"]["publish_main"])
        # Changes compiled while JDWP is responding belong to the NEXT apply.
        self.producer.mark_published()
        return replace(result, output_directory=self.output_directory,
                       **self.producer.publication_delta(self.pending))

    def _publish_files(self):
        producer = self.producer
        if self.directory is None:
            # The first view owns its bytes: JavaBuilder can overwrite files
            # in-place, including any hard links. Subsequent starts use deltas.
            directory = self.manager.publications.create()
            for name in self.names:
                shutil.copytree(producer.private_project / name / "bin", Path(directory.name) / name)
            self.directory = self.project.published_main = directory
        else:
            for key, deleted in producer._pending_outputs.items():
                if key.partition("/")[0] not in self.names:
                    continue
                _, target = self.class_file(key)
                if deleted:
                    target.unlink(missing_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(producer.class_file(key)[1], target)
                self.pending[key] = deleted

    def compile_update(self, session, sources, check_cancelled):
        # Scan after the wait and hold the same lock until publication. A
        # test may have changed the compiler or already built these edits.
        with self.manager.application_workspace(session, check_cancelled) as check:
            if not self.ready:
                raise JdtCompileError("JDT_SESSION_NOT_READY", "The shared compiler changed.")
            self.producer.main_only = True
            if sources is None:
                sources = self.producer.workspace_source_changes()
            check()
            result = compile_project_changes(self.manager._project, sources)
            check()
            return sources, self.publish(result)

    def mark_published(self):
        self.pending.clear()

    def reset_publication_baseline(self, _):
        self.mark_published()

    def close(self):
        # The Fast Test manager owns the compiler and can reuse this view.
        return True
