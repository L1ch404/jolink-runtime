"""stdio entry point for the joLink Runtime MCP server."""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys

import anyio
import mcp.server.stdio
import psutil
from mcp.server.lowlevel import NotificationOptions

from ..core.diagnostic_logging import (
    configure_private_diagnostic_logging,
    diagnostic_log_level,
)
from ..discovery_hook import sync_installed_hooks
from ..launch.runtime_preparation import RuntimePreparation
from ..server.mcp_server import create_mcp_server

logger = logging.getLogger(__name__)
_PARENT_POLL_SECONDS = 1.0


def _configure_stderr_logging() -> None:
    """Keep stdout exclusively reserved for MCP protocol messages."""
    level = diagnostic_log_level()
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        stream=sys.stderr,
        force=True,
    )
    for handler in logging.getLogger().handlers:
        handler.setLevel(level)
    # HTTP trigger URLs and headers may contain application-specific data.
    for name in ("httpx", "httpcore", "mcp"):
        logging.getLogger(name).setLevel(max(level, logging.WARNING))
    diagnostics = configure_private_diagnostic_logging()
    logger.info(
        "jolink.stdio.logging.ready private_log_status=%s private_log=%s",
        diagnostics.get("status"),
        diagnostics.get("log_file") or "-",
    )


def _capture_parent_identity() -> tuple[int, float | None]:
    """Capture the MCP host PID and create_time when observable."""
    ppid = os.getppid()
    if ppid <= 1:
        return 0, None
    try:
        return ppid, float(psutil.Process(ppid).create_time())
    except (psutil.NoSuchProcess, psutil.ZombieProcess):
        return 0, None
    except (psutil.AccessDenied, OSError):
        return ppid, None


def _parent_has_exited(initial_ppid: int, initial_create_time: float | None) -> bool:
    """Return True only when the original MCP host process is definitely gone."""
    if initial_ppid <= 1:
        return False
    if os.name != "nt" and os.getppid() != initial_ppid:
        return True
    try:
        parent = psutil.Process(initial_ppid)
        if parent.status() == psutil.STATUS_ZOMBIE:
            return True
        if initial_create_time is not None:
            return float(parent.create_time()) != initial_create_time
        return False
    except (psutil.NoSuchProcess, psutil.ZombieProcess):
        return True
    except (psutil.AccessDenied, OSError):
        return False


def _termination_signals() -> tuple[signal.Signals, ...]:
    names = ("SIGTERM", "SIGINT", "SIGHUP", "SIGBREAK")
    found: list[signal.Signals] = []
    for name in names:
        sig = getattr(signal, name, None)
        if sig is not None:
            found.append(sig)
    return tuple(found)


async def run_stdio() -> int | None:
    """Run MCP over stdio.

    Returns ``None`` on a normal stdin-EOF disconnect, or an exit code when
    shutdown was forced by a termination signal or parent-process exit (where
    ``mcp.server.stdio``'s blocking stdin thread would otherwise keep the
    process hung after cleanup).
    """
    sync_installed_hooks()
    server = create_mcp_server(preparation=RuntimePreparation())
    initial_ppid, initial_create_time = _capture_parent_identity()
    loop = asyncio.get_running_loop()
    stop_event = anyio.Event()
    stop_info: dict[str, int | str | None] = {"reason": None, "exit_code": None}

    def request_shutdown(reason: str, exit_code: int) -> None:
        if stop_info["reason"] is None:
            stop_info["reason"] = reason
            stop_info["exit_code"] = exit_code
            logger.info("jolink.stdio.shutdown_requested reason=%s", reason)
        stop_event.set()

    previous_handlers: list[tuple[signal.Signals, object]] = []
    for sig in _termination_signals():
        try:
            def _handle_signal(signum: int, _frame: object, _sig: signal.Signals = sig) -> None:
                code = 0 if os.name == "nt" else 128 + int(signum)
                loop.call_soon_threadsafe(request_shutdown, f"signal:{_sig.name}", code)

            previous_handlers.append((sig, signal.getsignal(sig)))
            signal.signal(sig, _handle_signal)
        except (OSError, RuntimeError, ValueError):
            pass

    async def watch_parent() -> None:
        if initial_ppid <= 1:
            return
        while not stop_event.is_set():
            await anyio.sleep(_PARENT_POLL_SECONDS)
            if _parent_has_exited(initial_ppid, initial_create_time):
                request_shutdown("parent_exited", 0)
                return

    try:
        async with mcp.server.stdio.stdio_server() as (
            read_stream,
            write_stream,
        ):
            server_scope = anyio.CancelScope()

            async def watch_stop() -> None:
                await stop_event.wait()
                server_scope.cancel()

            async def serve() -> None:
                with server_scope:
                    await server.run(
                        read_stream,
                        write_stream,
                        server.create_initialization_options(
                            notification_options=NotificationOptions(),
                            experimental_capabilities={},
                        ),
                    )

            async with anyio.create_task_group() as tg:
                tg.start_soon(watch_parent)
                tg.start_soon(watch_stop)
                try:
                    await serve()
                finally:
                    tg.cancel_scope.cancel()

            if stop_info["reason"] is not None:
                # Server lifespan + boundary.shutdown() have already completed.
                # Avoid blocking in stdio_server().__aexit__ on an open stdin
                # readline thread.
                logging.shutdown()
                os._exit(int(stop_info["exit_code"] or 0))
    finally:
        for sig, previous in previous_handlers:
            try:
                signal.signal(sig, previous)
            except (OSError, RuntimeError, ValueError):
                pass
    return None


def main() -> None:
    _configure_stderr_logging()
    anyio.run(run_stdio)


if __name__ == "__main__":
    main()


__all__ = ["main", "run_stdio"]
