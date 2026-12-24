"""Protocol snapshots a slow CI machine can expose between a request and its result."""
from types import SimpleNamespace

import anyio
import pytest

from java_support import call_workflow


class Session:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.calls = []

    async def call_tool(self, tool, arguments):
        self.calls.append((tool, arguments))
        return SimpleNamespace(structuredContent=next(self.responses))


@pytest.mark.parametrize("tool,fields,kind,status", [
    ("app", {"action":"launch"}, "attempt_id", "starting"),
    ("app", {"action":"restart"}, "reload_id", "updating"),
    ("tests", {"tests":["Foo"]}, "test_run_id", "running"),
])
@pytest.mark.parametrize("successful", [True,False])
def test_poll_exact_id_without_repeating_side_effects(tool, fields, kind, status, successful):
    pending = {"status":status, kind:"example", "next_action":{"tool":"java_status","arguments":{kind:"example"}}}
    terminal = {"ok":successful, "status":"completed" if successful else "failed",kind:"example"}
    session = Session([pending,pending,terminal])
    assert anyio.run(call_workflow, session, tool, fields) == terminal
    assert session.calls[1:] == [("java_status",{kind:"example","detail":True})] * 2
