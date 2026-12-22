"""Unit failures are synthetic; never retain them in the developer's diagnostic history."""
import pytest


@pytest.fixture(scope="session", autouse=True)
def isolated_diagnostics(tmp_path_factory):
    from jolink_runtime.diagnostics import store

    root = tmp_path_factory.mktemp("diagnostics-cache")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(store, "private_diagnostic_log_path", lambda: root / "logs/mcp.log")
        yield
