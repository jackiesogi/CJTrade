"""Run CJShell one command at a time, as a user would from a terminal.

The broker comes from ``--cjshell-broker`` (default ``arenax``):

- ``arenax`` runs ``cjshell.py``. An arenaxd already on :8801 is reused;
  otherwise one is started for the session and stopped afterwards.
- ``sinopac`` runs ``cjshell_legacy.py``, which logs in to Sinopac and places
  real odd-lot orders unless ``SINOPAC_SIMULATION=y``. It is never the
  default, so it only runs when asked for by name.
"""
from __future__ import annotations

import shlex
import subprocess
import sys
import time
from pathlib import Path

import pytest
import requests

REPO = Path(__file__).resolve().parents[3]
BIN = Path(sys.executable).parent
ARENAX_HEALTH = "http://127.0.0.1:8801/health"

SHELLS = {
    "arenax": REPO / "src/cjtrade/apps/CJShell/cjshell.py",
    "sinopac": REPO / "src/cjtrade/apps/CJShell/cjshell_legacy.py",
}
# Sinopac rate-limits logins; each command is a fresh login.
PAUSE_AFTER = {"arenax": 0, "sinopac": 3}


def _arenax_running() -> bool:
    try:
        return requests.get(ARENAX_HEALTH, timeout=3).json().get("running") is True
    except (requests.RequestException, ValueError):
        return False


@pytest.fixture(scope="session")
def cjshell_broker(request) -> str:
    return request.config.getoption("--cjshell-broker")


@pytest.fixture(scope="session")
def arenax_server(cjshell_broker, tmp_path_factory):
    """Make sure an arenaxd (demo backend) answers on :8801."""
    if cjshell_broker != "arenax" or _arenax_running():
        yield
        return
    log = tmp_path_factory.mktemp("arenax") / "arenaxd.log"
    with open(log, "w") as out:
        server = subprocess.Popen([BIN / "arenaxd"], cwd=REPO,
                                  stdout=out, stderr=subprocess.STDOUT)
    try:
        deadline = time.monotonic() + 60
        while not _arenax_running():
            if server.poll() is not None or time.monotonic() > deadline:
                pytest.fail(f"arenaxd did not come up; see {log}")
            time.sleep(1)
        yield
    finally:
        server.terminate()
        try:
            server.wait(timeout=20)
        except subprocess.TimeoutExpired:
            server.kill()


@pytest.fixture
def cjshell(cjshell_broker, arenax_server):
    """Run one CJShell command; returns the CompletedProcess."""
    def run(args: str) -> subprocess.CompletedProcess:
        proc = subprocess.run(
            [sys.executable, SHELLS[cjshell_broker], f"--broker={cjshell_broker}",
             *shlex.split(args)],
            cwd=REPO, capture_output=True, text=True, timeout=300)
        # Shown by pytest only when the test fails.
        print(proc.stdout, proc.stderr, sep="\n")
        return proc

    yield run
    time.sleep(PAUSE_AFTER[cjshell_broker])
