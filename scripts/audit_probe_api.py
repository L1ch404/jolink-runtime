"""Compare shipped Probe bytecode with local build-tool distributions, without loading Java code."""
from __future__ import annotations

import argparse
import base64
import io
import os
import re
from collections import defaultdict
from contextlib import ExitStack
from functools import lru_cache
from pathlib import Path
from zipfile import ZipFile

from jolink_runtime.adapters.java.classfile import _Reader, _parse_constant_pool, parse_class_file

PRODUCT = Path(__file__).resolve().parents[1] / "src/jolink_runtime/launch"
PREFIXES = {
    "gradle": ("org/gradle/",),
    "maven": ("org/apache/maven/", "org/eclipse/aether/", "org/codehaus/plexus/"),
}


def references(data, model, prefixes):
    """Symbolic owner and exact JVM name+descriptor. An empty member denotes a type."""
    reader = _Reader(data)
    reader.take(8)  # magic and version
    pool = _parse_constant_pool(reader)
    descriptors = {m.descriptor for m in (*model.methods, *model.fields)}
    for entry in pool.entries:
        if entry is None:
            continue
        tag, value = entry
        if tag == 7:
            name = pool.utf8(value)
            if name.startswith(prefixes):
                yield name, ""
            elif name.startswith("["):
                descriptors.add(name)
        elif tag in (9, 10, 11):
            owner = pool.class_internal_name(value[0])
            if owner.startswith(prefixes):
                name, descriptor = pool.name_and_type(value[1])
                yield owner, name + descriptor
        elif tag == 12:
            descriptors.add(pool.utf8(value[1]))
    # Use descriptors, not arbitrary UTF8 constants (e.g. build-only annotations).
    for descriptor in descriptors:
        for name in re.findall(r"L([\w$/]+);", descriptor):
            if name.startswith(prefixes):
                yield name, ""


def probe(tool):
    asset = PRODUCT / f"{tool}-build-world-probe.jar.b64"
    uses = defaultdict(set)
    classes = {}
    with ZipFile(io.BytesIO(base64.b64decode(asset.read_bytes()))) as jar:
        for path in jar.namelist():
            if not path.endswith(".class"):
                continue
            data = jar.read(path)
            caller = path.removesuffix(".class")
            model = parse_class_file(data)
            classes[caller] = model
            for ref in references(data, model, PREFIXES[tool]):
                uses[ref].add(caller)
    return uses, classes


def layout(model):
    parents = (model.super_binary_name, *model.interfaces)
    bases = tuple(p.replace(".", "/") for p in parents if p)
    members = {m.name + m.descriptor: m.access_flags for m in (*model.methods, *model.fields)}
    return bases, members


@lru_cache(maxsize=1024)
def signatures(data):
    return layout(parse_class_file(data))


def differences(home, uses, classes, prefixes, java_base):
    with ExitStack() as opened:
        yield from _scan(home, uses, classes, prefixes, java_base, opened)


def _scan(home, uses, classes, prefixes, java_base, opened):
    index = {}
    for path in sorted([*(home / "lib").rglob("*.jar"), *(home / "boot").glob("*.jar")]):
        with ZipFile(path) as jar:
            for name in jar.namelist():
                if name.startswith(prefixes) and name.endswith(".class"):
                    index.setdefault(name[:-6], path)
    if not index:
        raise ValueError(f"No matching build tool classes under {home}/lib")

    @lru_cache(maxsize=None)
    def archive(path):
        return opened.enter_context(ZipFile(path))

    def declared(owner):
        if owner in classes:
            return layout(classes[owner])
        if owner.startswith("java/"):
            try:
                return signatures(java_base.read(f"classes/{owner}.class"))
            except KeyError:
                return (), {}  # Outside java.base.
        if owner not in index:
            return (), {}
        return signatures(archive(index[owner]).read(owner + ".class"))

    @lru_cache(maxsize=None)
    def inherited(owner):
        bases, members = declared(owner)
        available = {}
        for base in reversed(bases):
            available.update({k: v for k, v in inherited(base).items()
                              if not k.startswith("<") and not v & 0x0002})
        available.update(members)
        return available

    for (owner, member), callers in uses.items():
        if owner in classes:
            continue
        if owner not in index:
            if not member:
                yield "type", owner, callers
        elif member and member not in inherited(owner):
            yield "member", f"{owner}.{member}", callers
    for name, model in classes.items():
        if model.access_flags & 0x0400:
            continue  # abstract class or interface
        for member, flags in inherited(name).items():
            if flags & 0x0400:
                yield "abstract callback", f"{name}.{member}", {name}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tool", choices=PREFIXES)
    parser.add_argument("--java-home", type=Path, default=os.environ.get("JAVA_HOME"),
                        help="JDK with jmods for inherited JDK methods (default: JAVA_HOME)")
    parser.add_argument("homes", nargs="+", type=Path, help="Distribution roots containing lib/")
    args = parser.parse_args()
    if not args.java_home or not (args.java_home / "jmods/java.base.jmod").is_file():
        parser.error("provide a JDK with jmods via --java-home or JAVA_HOME")
    uses, classes = probe(args.tool)
    types = sum(not member for owner, member in uses)
    print(f"{args.tool}: {types} types, {len(uses) - types} member references; candidates, not verdicts")
    grouped = defaultdict(list)
    with ZipFile(args.java_home / "jmods/java.base.jmod") as java_base:
        for home in dict.fromkeys(args.homes):
            results = differences(home, uses, classes, PREFIXES[args.tool], java_base)
            findings = tuple(sorted((kind, symbol, tuple(sorted(callers))) for kind, symbol, callers in results))
            grouped[findings].append(home.name)
    for findings, names in grouped.items():
        print(f"\n{', '.join(names)}: {len(findings)} candidates")
        for kind, symbol, callers in findings:
            print(f"  {kind}: {symbol} <- {', '.join(callers)}")


if __name__ == "__main__":
    main()
