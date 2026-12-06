"""Run CJShell one command at a time, as a user would from a terminal.

The broker comes from ``--cjshell-broker`` (default ``arenax``):

- ``arenax`` runs ``cjshell.py`` against the offline arenaxd that
  ``arenax_server`` in tests/integration/conftest.py starts (recorded bars,
  clock at 2025-04-14 09:00).
- ``sinopac`` runs ``cjshell.py --broker=sinopac``, which logs in to Sinopac and places
  real odd-lot orders unless ``SINOPAC_SIMULATION=y``. It is never the
  default, so it only runs when asked for by name.
"""
from __future__ import annotations

import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.integration.conftest import ARENAX_PORT

REPO = Path(__file__).resolve().parents[3]

SHELLS = {
    "arenax": REPO / "src/cjtrade/apps/CJShell/cjshell.py",
    "sinopac": REPO / "src/cjtrade/apps/CJShell/cjshell.py",
}
# Sinopac rate-limits logins; each command is a fresh login.
PAUSE_AFTER = {"arenax": 0, "sinopac": 3}


@pytest.fixture(scope="session")
def cjshell_broker(request) -> str:
    return request.config.getoption("--cjshell-broker")


@pytest.fixture
def cjshell(cjshell_broker, request):
    """Run one CJShell command; returns the CompletedProcess."""
    env = dict(os.environ)
    if cjshell_broker == "arenax":
        request.getfixturevalue("arenax_server")
        env["ARENAX_PORT"] = str(ARENAX_PORT)

    def run(args: str) -> subprocess.CompletedProcess:
        proc = subprocess.run(
            [sys.executable, SHELLS[cjshell_broker], f"--broker={cjshell_broker}",
             *shlex.split(args)],
            cwd=REPO, env=env, capture_output=True, text=True, timeout=300)
        # Shown by pytest only when the test fails.
        print(proc.stdout, proc.stderr, sep="\n")
        return proc

    yield run
    time.sleep(PAUSE_AFTER[cjshell_broker])
