"""Run git on a directory we do not trust without running its configured helpers.

A scanned directory can carry its own `.git/config` and `.gitattributes`. Git reads both
and will run a program named there: a text converter for `git show` or `git diff`, an
external diff driver, a filesystem monitor, a hook. None of that may happen on the host.
`git_argv` builds a command that switches those off, and `git_env` drops user and system
config. Anything that runs git on analyzed code goes through them.

Not covered: `filter.<driver>.clean/smudge/process` cannot be switched off with one key,
because the driver name comes from `.gitattributes`. So never run a command that reads or
writes working-tree files through filters (add, status, diff without a commit, checkout,
stash) on a directory that still has its own `.git`; `git apply` runs on a copy without one.
"""

from __future__ import annotations

import os

# Config keys that name a program git would run. Each is forced off on the command line,
# which wins over the repository's own config file.
_OFF = (
    "core.fsmonitor=false",
    f"core.hooksPath={os.devnull}",
    "core.pager=cat",
    "core.sshCommand=false",
    "core.askPass=false",
    "core.editor=false",
    "diff.external=",
    "protocol.ext.allow=never",
    "protocol.allow=never",
    "credential.helper=",
    "core.gitProxy=",
    # `log.showSignature` in the repo config makes `git log` verify signed commits,
    # which runs the program the repo names for gpg.
    "log.showSignature=false",
    "gpg.program=false",
    "gpg.openpgp.program=false",
    "gpg.x509.program=false",
    "gpg.ssh.program=false",
    "gpg.ssh.defaultKeyCommand=",
    "gc.auto=0",
    "maintenance.auto=false",
)

# Options for commands that print a diff: no text converter, no external diff driver.
NO_HELPERS = ("--no-textconv", "--no-ext-diff")


def git_argv(repo: str, *args: str) -> list[str]:
    """`git -C repo` with program-running config switched off, then `args`."""
    argv = ["git"]
    for item in _OFF:
        argv += ["-c", item]
    return [*argv, "-C", str(repo), *args]


def git_env() -> dict[str, str]:
    """A copy of the environment with git's user and system config and prompts removed."""
    env = dict(os.environ)
    for key in [k for k in env if k.startswith("GIT_") and k not in _KEEP]:
        del env[key]
    env.update(
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_TERMINAL_PROMPT="0",
        GIT_OPTIONAL_LOCKS="0",
        GIT_ATTR_NOSYSTEM="1",
    )
    return env


# Variables that only locate things and cannot make git run a program.
_KEEP = frozenset({"GIT_EXEC_PATH"})
