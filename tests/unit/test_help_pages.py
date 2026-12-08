"""`<command> --help` prints its usage and does nothing else.

No log line before it, no config read, no directory created: a help page
that first sets up the program it describes is slow and can fail for
reasons unrelated to the question being asked.
"""
import os
import subprocess
import sys
from pathlib import Path

import pytest

BIN = Path(sys.executable).parent
COMMANDS = ["arenaxd", "aresh", "cjtrade", "cjshell", "backtest", "strategy-tool",
            "insight", "preload-prices", "finhub"]


@pytest.mark.parametrize("command", COMMANDS)
def test_help_prints_only_the_usage_and_touches_nothing(command, tmp_path):
    if not (BIN / command).exists():
        pytest.skip(f"{command} is not installed in this environment")
    home = tmp_path / "home"
    env = {k: v for k, v in os.environ.items() if not k.startswith("AX_")}
    env["CJTRADE_HOME"] = str(home)
    proc = subprocess.run([str(BIN / command), "--help"], stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, timeout=60, env=env)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.startswith("usage:"), proc.stdout[:200]
    assert proc.stderr == "", proc.stderr[:500]
    created = sorted(str(p.relative_to(home)) for p in home.rglob("*")) if home.exists() else []
    assert created == [], f"--help created {created}"


@pytest.mark.parametrize("command", COMMANDS)
def test_version_prints_the_installed_version_and_touches_nothing(command, tmp_path):
    """`<command> --version` names itself, prints cjtrade's version, and exits.

    Like --help: no required option can block it, and no config, data
    directory or broker connection is read on the way to answering.
    """
    import cjtrade

    if not (BIN / command).exists():
        pytest.skip(f"{command} is not installed in this environment")
    home = tmp_path / "home"
    env = {k: v for k, v in os.environ.items() if not k.startswith("AX_")}
    env["CJTRADE_HOME"] = str(home)
    proc = subprocess.run([str(BIN / command), "--version"], stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, timeout=60, env=env)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == f"{command} {cjtrade.__version__}", proc.stdout
    assert proc.stderr == "", proc.stderr[:500]
    created = sorted(str(p.relative_to(home)) for p in home.rglob("*")) if home.exists() else []
    assert created == [], f"--version created {created}"
