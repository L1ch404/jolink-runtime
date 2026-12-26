"""Published classes outlive compiler switches, but not the owning MCP."""
import os
from pathlib import Path
import tempfile

from jolink_runtime.launch.main_outputs import MainPublications, cleanup_abandoned_publications


def test_shutdown_only_releases_own_views(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    first, second = MainPublications(), MainPublications()
    # Keep references throughout: cleanup must work without a GC pass.
    a, b, other = first.create(), first.create(), second.create()
    first.close()
    assert not Path(a.name).exists() and not Path(b.name).exists()
    assert Path(other.name).is_dir()
    second.close()


def test_recovery_skips_live_and_unmarked_directories(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    publications = MainPublications()
    live = publications.create()
    unmarked = tmp_path / "jolink-main-12345-unrelated"
    unmarked.mkdir()
    monkeypatch.setattr("psutil.pid_exists", lambda pid: pid == os.getpid())
    cleanup_abandoned_publications()
    assert Path(live.name).is_dir() and unmarked.is_dir()
    publications.close()
