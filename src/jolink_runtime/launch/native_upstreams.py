"""Share immutable, native upstream outputs between the test and application consumers."""

import logging
from pathlib import Path

from .jdt_workspace_store import _fingerprint, jolink_cache_root

logger = logging.getLogger(__name__)


def producer_closure(target, native, owners, parents):
    """A binary producer needs its prerequisites, never a dependency back to the consumer."""
    pending = list(native)
    while pending:
        for path in parents[pending.pop()]:
            owner = owners.get(path)
            if owner and owner not in native:
                pending.append(owner)
                native.add(owner)
    return set() if target in native else native


def prepare_binaries(factory, producers, home, execute, *, system, configuration, probe):
    root = jolink_cache_root() / (system + "-artifacts")
    target = Path(producers[0]["module_root"])
    # Keep each input revision separate: Fast Test must not replace a live JVM's files.
    snapshot = factory(root, producers, target, home)
    try:
        inputs = snapshot._inputs()
        trees = [dict(directory=str(p), includes=["**/*" + ext for ext in snapshot.source_suffixes])
                 for p in snapshot.workspace_source_roots() if p not in snapshot.generated_outputs]
        trees.extend(dict(spec, directory=str(path), excluded_outputs=sorted(map(str, excluded)))
                     for path, spec, excluded in snapshot.producer_inputs)
        resources = [*map(str, snapshot.resources), *sorted(getattr(snapshot, "configuration_inputs", ()))]
    finally:
        snapshot.close()
    key = _fingerprint(dict(modules=producers, inputs=inputs, home=str(home),
                            configuration=configuration, probe=probe))
    session = factory(root / key, producers, target, home)
    try:
        paths = {str(p): str(session.runtime_classpath([p])[0]) for p in session._outputs}
        reuse = session.index.is_file() and all(Path(p).exists() for p in paths.values())
        result = session.start(reuse_workspace=reuse, run_operation=execute)
        logger.info("%s.upstream modules=%s tasks=%s reused=%s", system,
                    [p["module_root"] for p in producers], session.tasks, result.actual_build_kind is None)
    finally:
        session.close()
    return dict(paths=paths, inputs=resources, trees=trees)
