"""stdio entry point for the joLink Runtime MCP server."""

from __future__ import annotations

import logging
import sys

import anyio
import mcp.server.stdio
from mcp.server.lowlevel import NotificationOptions

from ..core.diagnostic_logging import (
    configure_private_diagnostic_logging,
    diagnostic_log_level,
)
from ..discovery_hook import sync_installed_hooks
from ..launch.runtime_preparation import RuntimePreparation
from ..server.mcp_server import create_mcp_server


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
    logging.getLogger(__name__).info(
        "jolink.stdio.logging.ready private_log_status=%s private_log=%s",
        diagnostics.get("status"),
        diagnostics.get("log_file") or "-",
    )


async def run_stdio() -> None:
    sync_installed_hooks()
    server = create_mcp_server(preparation=RuntimePreparation())
    async with mcp.server.stdio.stdio_server() as (
        read_stream,
        write_stream,
    ):
        await server.run(
            read_stream,
            write_stream,
            server.create_initialization_options(
                notification_options=NotificationOptions(),
                experimental_capabilities={},
            ),
        )


def main() -> None:
    _configure_stderr_logging()
    anyio.run(run_stdio)


if __name__ == "__main__":
    main()


__all__ = ["main", "run_stdio"]
