import os
import pytest
from jolink_runtime.launch.toolchain import wrapper_argv


@pytest.mark.skipif(os.name == "nt", reason="POSIX execute permission bits")
def test_wrapper_without_execute_bit_is_not_mutated(tmp_path, monkeypatch):
    monkeypatch.setattr('jolink_runtime.launch.toolchain._IS_WINDOWS', False)
    wrapper = tmp_path / "gradlew"
    wrapper.write_text('#!/bin/sh\nexit 0\n')
    wrapper.chmod(0o644)
    assert wrapper_argv(wrapper) == ('/bin/sh', str(wrapper))
    assert wrapper.stat().st_mode & 0o777 == 0o644
    wrapper.chmod(0o755)
    assert wrapper_argv(wrapper) == (str(wrapper),)


@pytest.mark.parametrize("name", ["mvnw.cmd", "gradlew.bat"])
def test_windows_wrappers_do_not_use_posix_shell(tmp_path, monkeypatch, name):
    monkeypatch.setattr('jolink_runtime.launch.toolchain._IS_WINDOWS', True)
    wrapper = tmp_path / name
    assert wrapper_argv(wrapper) == (str(wrapper),)
