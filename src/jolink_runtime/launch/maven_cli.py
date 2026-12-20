"""Maven invocation options shared by discovery, preparation and compilation."""

import os
import shlex


def maven_offline() -> bool:
    # Maven 3.9+ reads MAVEN_ARGS itself. Carry only offline mode explicitly
    # for older installations; never replay arbitrary user options or goals.
    args = shlex.shlex(os.environ.get("MAVEN_ARGS", ""), posix=True)
    args.whitespace_split = True
    args.commenters = ""
    if os.name == "nt":
        args.escape = ""
    return any(arg in ("-o", "--offline") for arg in args)


def repository_arguments(repository, plugins=None, legacy=False):
    if not plugins:
        return ("-Dmaven.repo.local=" + str(repository),)
    # The local plugin bootstrap writes to a private head, never to the user's repository.
    return ("-Dmaven.repo.local=" + str(plugins),
            "-Daether.offline.protocols=file" if legacy else "-Dmaven.repo.local.tail=" + str(repository))


def maven_command(prefix, pom, *, settings=None, repository=None, profiles=(), offline=False,
                  plugin_repository=None):
    """Tool prefix and options only; each operation supplies its own goals and properties."""
    args = [*prefix, "--batch-mode", "--fail-fast", "-Dstyle.color=never", "-f", str(pom)]
    if settings is not None:
        args.extend(("-s", str(settings)))
    if repository is not None:
        args.extend(repository_arguments(repository, **(plugin_repository or {})))
    if profiles:
        args.extend(("-P", ",".join(profiles)))
    if offline:
        args.append("--offline")
    return args
