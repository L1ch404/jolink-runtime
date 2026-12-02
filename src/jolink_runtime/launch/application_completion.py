"""Completed Java commands are different from ready, long-running services."""

from copy import copy


class ApplicationCompleted(RuntimeError):
    def __init__(self, process, log_file):
        super().__init__("The application finished with exit code 0.")
        self.data = {
            "status": "completed", "process_state": "exited", "running": False,
            "startup_state": "completed", "debug_state": "detached",
            "exit_code": 0, "pid": process.pid, "log_file": log_file,
            "readiness_configured": False,
        }
        if log_file:
            from ..adapters.java.log_manager import read_log_tail_snapshot
            try:
                tail = read_log_tail_snapshot(log_file, 50, max_scan_bytes=512 * 1024,
                                              max_return_bytes=32 * 1024)
                self.data["output"] = "".join(tail["lines"])
                self.data["output_truncated"] = tail["has_more_before"] or tail["truncated"]
            except OSError:
                self.data["output_unavailable"] = True


def direct_completion(runtime, action, completion):
    from ..core.models import RuntimeResult
    runtime._last_direct_action = copy(action)
    runtime._last_project_request = None
    return RuntimeResult(ok=True, data=completion.data)
