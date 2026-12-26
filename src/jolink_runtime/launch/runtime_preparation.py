"""One background runtime preparation per stdio MCP process."""

from __future__ import annotations

import logging
import threading
from concurrent.futures import Future, TimeoutError

from ..diagnostics.report import event
from .lombok_agent import ensure_agent
from .runtime_install import PreparationCancelled, check_cancelled, error_details, progress_context

logger = logging.getLogger(__name__)
_active = None


def _preparation_failure(error, progress):
    """One terminal report per preparation, not one per retry or waiting client."""
    details = error_details(error)
    download = progress.get("failed_phase")
    phase = progress.get("phase", "worker_java" if str(getattr(error, "error_code", "")).startswith("JDT_WORKER")
                         else "runtime_preparation")
    stage = "runtime_download" if download else "runtime_preparation"
    cause = details.get("cause_type", details["type"])
    code = getattr(error, "error_code", "RUNTIME_PREPARATION_FAILED")
    context = getattr(error, "context", {})
    if worker := context.get("worker_java"):
        return event("runtime", stage, code, str(error), category="environment",
                     phase=phase, environment={"worker_java": worker},
                     suggested_next_step=context["suggested_next_step"])
    summary = f"{phase} failed: {cause}."
    fields = {k: progress[k] for k in ("current_artifact", "source", "attempt", "failed_phase",
              "downloaded_bytes", "total_bytes") if k in progress}
    if status := details.get("code"):
        fields["http_status"] = status
        summary += f" HTTP {status}."
    fields.update({k: details[k] for k in ("errno", "winerror") if k in details})
    return event("runtime", stage, code, summary, category="environment" if download else "unknown",
                 phase=phase, cause_type=cause, **fields)


class RuntimePreparation:
    def __init__(self):
        self._lock = threading.Lock()
        self.cancelled = threading.Event()
        self._thread = None
        self._future = None
        self._progress = {}
        self._requested = False

    def start(self, *, retry=False):
        global _active
        with self._lock:
            if self.cancelled.is_set():
                raise PreparationCancelled("Runtime preparation was cancelled.")
            if self._future is not None and not (
                retry and self._future.done() and self._future.exception() is not None
            ):
                return self._future
            _active = self
            self._progress = {"state": "preparing"}
            future = self._future = Future()
            self._thread = threading.Thread(
                target=self._run,
                args=(future,),
                name="jolink-runtime-prepare",
                daemon=True,
            )
            self._thread.start()
            return future

    def _run(self, future):
        from .jdt_compile_session import JdtCandidate
        from .main_outputs import cleanup_abandoned_publications

        token = progress_context.set(self)
        logger.info("jdt.preparation.started")
        try:
            candidate = JdtCandidate.load_product()
            # Resolving an installed JVM isn't download progress.
            with self._lock:
                self._progress = {"state": "preparing"}
            runtime = candidate.select_worker_java()
            if self.cancelled.is_set():
                raise PreparationCancelled("Runtime preparation was cancelled.")
            with self._lock:
                self._progress = {"state": "ready"}
            future.set_result((candidate, runtime))
            logger.info("jdt.preparation.ready")
        except PreparationCancelled as error:
            future.set_exception(error)
            logger.info("jdt.preparation.cancelled")
        except Exception as error:
            try:
                diagnostic = _preparation_failure(error, self._progress)
                if isinstance(getattr(error, "context", None), dict):
                    error.context["diagnostic"] = diagnostic
                with self._lock:
                    self._progress.update(state="failed", error=error_details(error), diagnostic=diagnostic)
            finally:
                future.set_exception(error)  # Diagnostic I/O must never strand a waiting client.
            logger.error("jdt.preparation.failed error=%s", type(error).__name__)
        else:
            cleanup_abandoned_publications()
            # The shared JDT/JRE future is already ready. Only a Lombok build
            # needs this optional download and can retry it on demand.
            try:
                check_cancelled()
                ensure_agent()
            except PreparationCancelled:
                logger.info("lombok.prefetch.cancelled")
            except Exception as error:
                # Optional warmup: only an actual Lombok build should consume an archive slot.
                logger.warning("lombok.prefetch.failed; will retry on demand: %s", type(error).__name__)
        finally:
            progress_context.reset(token)

    def update(self, **values):
        with self._lock:
            for key, value in values.items():
                if value is None:
                    self._progress.pop(key, None)
                else:
                    self._progress[key] = value

    def result(self, check_request=None):
        if check_request is not None:
            check_request()
        future = self.start(retry=True)
        with self._lock:
            self._requested = True
        while True:
            if check_request is not None:
                check_request()
            if self.cancelled.is_set():
                raise PreparationCancelled("Runtime preparation was cancelled.")
            try:
                return future.result(timeout=0.1)
            except TimeoutError:
                if future.done():
                    return future.result()

    def snapshot(self, *, requested=False):
        with self._lock:
            state = self._progress.get("state")
            if self.cancelled.is_set() or state == "ready":
                return None
            if state == "preparing" and self._progress.get("phase"):
                return dict(self._progress)
            if state == "failed" and (requested or self._requested):
                return dict(self._progress)
        return None

    def close(self):
        global _active
        self.cancelled.set()
        if _active is self:
            _active = None
        # No join: network reads may still be waiting; the daemon cannot delay
        # MCP exit. Completed JARs already live outside the temporary assembly.


def prepared_runtime(preferred=(), *, check_request=None):
    if check_request is not None:
        check_request()
    preparation = _active
    if preparation is not None:
        return preparation.result(check_request)
    from .jdt_compile_session import JdtCandidate

    candidate = JdtCandidate.load_product()
    return candidate, candidate.select_worker_java(preferred)
