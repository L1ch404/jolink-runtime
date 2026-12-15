"""Run the offline audit on two tiny API generations, not a real build distribution."""
import base64
import shutil
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts import audit_probe_api as audit


def test_scan_packaged_references_against_inherited_and_changed_apis(tmp_path, monkeypatch):
    javac = shutil.which("javac")
    if not javac:
        pytest.skip("javac required for the bytecode fixture")
    api = tmp_path / "Api.java"
    client = tmp_path / "Client.java"
    api.write_text("""package org.gradle;
        interface Event { void started(); }
        class Parent { public int value() {return 1;} }
        public class Api extends Parent { public int field; }
    """)
    client.write_text("""package org.gradle;
        class Client implements Event {
            public void started() {}
            int read(Api obj) { return obj.value() + obj.field; }
        }
    """)
    subprocess.run([javac, "-d", tmp_path, api, client], check=True)
    jar = tmp_path / "probe.jar"
    with ZipFile(jar, "w") as z:
        z.write(tmp_path / "org/gradle/Client.class", "org/gradle/Client.class")
    monkeypatch.setattr(audit, "PRODUCT", tmp_path)
    (tmp_path / "gradle-build-world-probe.jar.b64").write_bytes(base64.b64encode(jar.read_bytes()))
    uses, models = audit.probe("gradle")
    assert ("org/gradle/Api", "fieldI") in uses
    assert ("org/gradle/Api", "value()I") in uses

    def scan():
        with ZipFile(tmp_path / "boot/api.jar", "w") as z:
            for name in ("Api", "Parent", "Event"):
                z.write(tmp_path / f"org/gradle/{name}.class", f"org/gradle/{name}.class")
        with ZipFile(jar) as empty_base:
            return {(kind, name) for kind, name, _ in audit.differences(
                tmp_path, uses, models, audit.PREFIXES["gradle"], empty_base)}

    (tmp_path / "boot").mkdir()
    assert not scan()
    api.write_text("""package org.gradle;
        interface Event { void started(); void ended(); }
        class Parent { public long value() {return 1L;} }
        public class Api extends Parent { public long field; }
    """)
    subprocess.run([javac, "-d", tmp_path, api], check=True)
    assert scan() == {("member", "org/gradle/Api.value()I"), ("member", "org/gradle/Api.fieldI"),
                      ("abstract callback", "org/gradle/Client.ended()V")}
