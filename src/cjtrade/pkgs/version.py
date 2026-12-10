"""Which CJTrade is running: the installed version, and the commit when the
package runs from a git checkout.

One definition so every tool reports the same thing: ``cjshell info``,
arenaxd's ``GET /api/v1/info`` and FinHub's Environment page. Two processes
that both say 0.7.1 can still be different code when one runs from a
checkout, which is what the commit is for.
"""
import subprocess
from functools import lru_cache
from pathlib import Path

import cjtrade


@lru_cache(maxsize=1)
def describe() -> dict:
    """``{"version", "commit", "dirty"}``. commit and dirty are None outside a
    git checkout (an installed wheel).

    Cached: a process's code does not change while it runs.
    """
    here = Path(cjtrade.__file__).resolve().parent
    commit = dirty = None
    try:
        commit = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"], cwd=here,
            stderr=subprocess.DEVNULL, timeout=5).decode().strip() or None
        if commit:
            dirty = bool(subprocess.check_output(
                ["git", "status", "--porcelain", "--untracked-files=no"], cwd=here,
                stderr=subprocess.DEVNULL, timeout=5).strip())
    except (OSError, subprocess.SubprocessError):
        pass
    return {"version": cjtrade.__version__, "commit": commit, "dirty": dirty}


def version_string() -> str:
    """``0.7.1``, or ``0.7.1 (8076203)`` / ``0.7.1 (8076203, modified)`` from a checkout."""
    d = describe()
    if not d["commit"]:
        return d["version"]
    return f"{d['version']} ({d['commit']}{', modified' if d['dirty'] else ''})"
