"""FinHub: the web app, started as `finhub` and used over HTTP.

It points at the offline arenaxd every integration test shares, so the
broker pages read real answers. No run is started: that spawns the engine,
which tests/integration/cjtrade already covers.
"""
import subprocess
import time

import pytest
import requests

from tests.integration.conftest import ARENAX_PORT
from tests.integration.conftest import BIN
from tests.integration.conftest import free_port
from tests.integration.conftest import REPO

USER = {"username": "tester", "email": "tester@example.com", "password": "correct horse battery"}


@pytest.fixture(scope="module")
def finhub(tmp_path_factory, arenax_server):
    if not (BIN / "finhub").exists():
        pytest.skip("finhub is not installed (the finhub extra)")
    port, home = free_port(), tmp_path_factory.mktemp("finhub") / "home"
    log = home.parent / "finhub.log"
    env = {"PATH": "/usr/bin:/bin", "CJTRADE_HOME": str(home), "CJTRADE_OFFLINE": "1",
           "TZ": "Asia/Taipei", "FINHUB_SECRET_KEY": "test-only-secret",
           "FINHUB_ARENAX_PORT": str(ARENAX_PORT)}
    with open(log, "w") as out:
        server = subprocess.Popen([str(BIN / "finhub"), f"--port={port}"], cwd=REPO, env=env,
                                  stdout=out, stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 60
        while True:
            assert server.poll() is None, log.read_text()[-1500:]
            try:
                if requests.get(base + "/login", timeout=2).status_code == 200:
                    break
            except requests.RequestException:
                pass
            assert time.monotonic() < deadline, f"finhub did not come up; see {log}"
            time.sleep(0.5)
        yield base
    finally:
        server.terminate()
        try:
            server.wait(timeout=20)
        except subprocess.TimeoutExpired:
            server.kill()


@pytest.fixture(scope="module")
def auth(finhub):
    """Headers of a registered, logged-in user."""
    assert requests.post(finhub + "/api/v1/auth/register", json=USER, timeout=10).status_code == 200
    token = requests.post(finhub + "/api/v1/auth/login", timeout=10,
                          data={"username": USER["username"], "password": USER["password"]}
                          ).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def get(finhub, path, auth=None):
    return requests.get(finhub + path, headers=auth, timeout=15)


def test_the_pages_are_served(finhub):
    for page in ("/", "/login", "/register"):
        r = get(finhub, page)
        assert r.status_code == 200 and "<html" in r.text.lower(), page


def test_an_api_route_needs_a_login(finhub):
    assert get(finhub, "/api/v1/runs").status_code == 401


def test_a_user_registers_logs_in_and_is_recognised(finhub, auth):
    me = get(finhub, "/api/v1/auth/me", auth).json()
    assert (me["username"], me["email"]) == (USER["username"], USER["email"])


def test_the_same_identity_cannot_register_twice(finhub, auth):
    assert requests.post(finhub + "/api/v1/auth/register", json=USER, timeout=10).status_code == 400


def test_a_wrong_password_is_refused(finhub, auth):
    r = requests.post(finhub + "/api/v1/auth/login", timeout=10,
                      data={"username": USER["username"], "password": "not the password"})
    assert r.status_code == 401


def test_a_new_account_starts_with_example_strategies_and_no_runs(finhub, auth):
    assert len(get(finhub, "/api/v1/strategies", auth).json()) >= 1
    assert get(finhub, "/api/v1/runs", auth).json() == []


def test_the_broker_pages_read_the_arenaxd_it_points_at(finhub, auth):
    health = get(finhub, "/api/v1/broker/health", auth).json()
    assert health["available"] is True and health["running"] is True
    clock = get(finhub, "/api/v1/broker/clock", auth).json()
    assert str(clock["clock"]["mock_init_time"]).startswith("2025-04-14")


def test_a_position_s_history_matches_the_broker_s_holding(finhub, auth):
    body = get(finhub, "/api/v1/positions/2330/history", auth).json()
    positions = get(finhub, "/api/v1/broker/account", auth).json()["positions"]
    held = next((p["quantity"] for p in positions if p["symbol"] == "2330"), 0)
    net = sum(r["quantity"] if r["action"] == "BUY" else -r["quantity"] for r in body["records"])
    assert (body["held"], body["unaccounted"]) == (held, held - net)
    assert [r["timestamp"] for r in body["records"]] == sorted(r["timestamp"] for r in body["records"])
