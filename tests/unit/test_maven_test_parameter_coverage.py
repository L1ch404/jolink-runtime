"""Audit Maven goals without adding descriptor reads to the runtime hot path."""
import json
import os
from pathlib import Path
import xml.etree.ElementTree as ET
from zipfile import ZipFile

import pytest

from jolink_runtime.launch import maven_test_parameters as policy

GOALS = {"surefire": "test", "failsafe": "integration-test"}
CATALOG = Path(__file__).parents[1] / "fixtures/maven-test-parameters.json"


def _editable(jar, goal):
    with ZipFile(jar) as plugin:
        root = ET.fromstring(plugin.read("META-INF/maven/plugin.xml"))
    mojo = next(m for m in root.findall("mojos/mojo") if m.findtext("goal") == goal)
    return {p.findtext("name") for p in mojo.findall("parameters/parameter")
            if p.findtext("editable") == "true"}


def _audit(names, source):
    unknown = set(names) - policy.DIRECT - policy.RESOLVED.keys() - policy.NATIVE_ONLY
    assert not unknown, f"{source}: classify Maven test parameters by behavior: {sorted(unknown)}"


def test_offline_catalog_and_distinct_policies():
    # Union of editable names extracted from the real descriptors listed in the
    # fixture, so clean CI does not depend on a populated Maven repository.
    catalog = json.loads(CATALOG.read_text())
    assert set(catalog["versions"]) == set(GOALS)
    assert {"jdkToolchain", "useManifestOnlyJar", "suiteXmlFiles"} <= set(catalog["names"])
    _audit(catalog["names"], CATALOG)
    groups = [policy.SELECTION, policy.RUNTIME, policy.PROVIDER_HINTS, policy.REPORTING,
              policy.DEVELOPMENT, policy.RESOLVED.keys(), policy.NATIVE_ONLY]
    assert sum(map(len, groups)) == len(set().union(*groups))


def test_locally_available_plugin_versions_have_no_unclassified_parameters():
    # A newly downloaded release participates automatically. No downloads here.
    repo = Path(os.environ.get("JOLINK_TEST_MAVEN_REPO", Path.home() / ".m2/repository"))
    for kind, goal in GOALS.items():
        name = f"maven-{kind}-plugin"
        for jar in (repo / "org/apache/maven/plugins" / name).glob("*/*.jar"):
            if jar.name == f"{name}-{jar.parent.name}.jar" and jar.parent.name[:1].isdigit():
                _audit(_editable(jar, goal), jar)


def test_unfamiliar_editable_parameter_is_not_silently_accepted(tmp_path):
    jar = tmp_path / "plugin.jar"
    with ZipFile(jar, "w") as archive:
        archive.writestr("META-INF/maven/plugin.xml", """<plugin><mojos>
          <mojo><goal>help</goal></mojo><mojo><goal>test</goal><parameters>
          <parameter><name>project</name><editable>false</editable></parameter>
          <parameter><name>novelRuntimeSetting</name><editable>true</editable></parameter>
          </parameters></mojo></mojos></plugin>""")
    names = _editable(jar, "test")
    assert names == {"novelRuntimeSetting"}
    with pytest.raises(AssertionError, match="novelRuntimeSetting"):
        _audit(names, jar)
