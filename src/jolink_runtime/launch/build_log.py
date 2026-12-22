"""Shared bounded diagnostic output from native build tools."""
from ..diagnostics.logs import tail as redacted_build_log_tail

__all__ = ["redacted_build_log_tail"]
