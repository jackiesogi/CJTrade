# tests/integration/conftest.py
#
# Shared fixtures for all integration tests.
# tests/integration/arenax and tests/integration/cjshell share one offline
# arenaxd on :8810 (see arenax_server below); tests/integration/cjtrade starts
# its own on :8802. None of them needs the network.
#
# Run commands:
#   pytest tests/integration/           # all integration tests
#   pytest tests/integration/arenax/   # ArenaX-specific only
#   pytest tests/integration/cjshell/  # every CJShell command, as a subprocess
#   pytest tests/integration/cjtrade/  # the trading engine, offline
import csv
import gzip
import os
import sqlite3
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import requests
from cjtrade.pkgs.brokers.account_client import AccountClient
from cjtrade.pkgs.brokers.account_client import BrokerType
from cjtrade.pkgs.marketdata import PriceCache
from cjtrade.pkgs.models.order import Order
from cjtrade.pkgs.models.order import OrderAction
from cjtrade.pkgs.models.order import OrderLot
from cjtrade.pkgs.models.order import OrderType
from cjtrade.pkgs.models.order import PriceType
from cjtrade.pkgs.models.product import Exchange
from cjtrade.pkgs.models.product import Product
from cjtrade.pkgs.models.product import ProductType


# ── ArenaX server, offline, on recorded bars ──────────────────────────────────
#
# arenaxd --backend=backtest --data=offline replays arenax/fixtures/prices_1m.csv.gz
# (Sinopac 1m bars for 0050, 2330, 2317, 2454, 2412, 2025-04-07 .. 2025-04-18,
# Taipei time) from a temporary price file, with the clock set to
# 2025-04-14 09:00. Nothing reaches the network, so a test gets the same
# prices on every run.
#
# Its own port, not 8801: a developer's arenaxd on 8801 serves other data
# and must not be reused or disturbed. ARENAX_PORT points every client at it,
# including the cjshell subprocesses, which inherit the environment.

REPO = Path(__file__).resolve().parents[2]
PRICES = Path(__file__).parent / "arenax" / "fixtures" / "prices_1m.csv.gz"
ARENAX_PORT = 8810
CLOCK_ORIGIN = "2025-04-14T09:00:00"     # a Monday; the week before is history
ARENAX_SPEED = 120                        # 1 s of test time = 2 min of market time
TZ = ZoneInfo("Asia/Taipei")


def load_price_fixture(csv_gz: Path, db: Path) -> None:
    """Write a fixture's 1m bars into a price file, as preload-prices would."""
    PriceCache(str(db)).conn            # creates the tables
    with gzip.open(csv_gz, "rt", newline="") as f:
        rows = [(r["symbol"], "1m",
                 int(datetime.strptime(r["time"], "%Y-%m-%d %H:%M").replace(tzinfo=TZ).timestamp()),
                 float(r["open"]), float(r["high"]), float(r["low"]),
                 float(r["close"]), float(r["volume"]), "fixture")
                for r in csv.DictReader(f)]
    span: dict[str, list[int]] = {}
    for sym, _, ts, *_ in rows:
        lo, hi = span.setdefault(sym, [ts, ts])
        span[sym] = [min(lo, ts), max(hi, ts)]
    with sqlite3.connect(db) as conn:
        conn.executemany(
            "INSERT INTO arenax_prices (symbol, timeframe, ts, open, high, low, close, volume, source)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
        conn.executemany(
            "INSERT INTO arenax_symbol_coverage (symbol, timeframe, start_ts, end_ts, source)"
            " VALUES (?, '1m', ?, ?, 'fixture')",
            [(sym, lo - 60, hi) for sym, (lo, hi) in span.items()])


def _health(port: int) -> dict:
    try:
        return requests.get(f"http://127.0.0.1:{port}/health", timeout=3).json()
    except (requests.RequestException, ValueError):
        return {}


@pytest.fixture(scope="session")
def arenax_server(tmp_path_factory):
    """An offline arenaxd on ARENAX_PORT for the whole session."""
    if _health(ARENAX_PORT):
        pytest.fail(f"port {ARENAX_PORT} is taken; stop whatever listens there")
    work = tmp_path_factory.mktemp("arenax")
    db = work / "prices.db"
    load_price_fixture(PRICES, db)
    env = {**os.environ, "CJTRADE_HOME": str(work / "home"), "CJTRADE_OFFLINE": "1",
           "TZ": "Asia/Taipei", "AX_BACKTEST_PLAYBACK_SPEED": str(ARENAX_SPEED),
           "AX_BACKTEST_DURATION_DAYS": "5"}
    log = work / "arenaxd.log"
    with open(log, "w") as out:
        server = subprocess.Popen(
            [Path(sys.executable).parent / "arenaxd", "--backend=backtest",
             f"--port={ARENAX_PORT}", "--data=offline", f"--price-db={db}"],
            cwd=REPO, env=env, stdout=out, stderr=subprocess.STDOUT)
    old_port = os.environ.get("ARENAX_PORT")
    os.environ["ARENAX_PORT"] = str(ARENAX_PORT)
    try:
        deadline = time.monotonic() + 120
        while not _health(ARENAX_PORT).get("running"):
            if server.poll() is not None or time.monotonic() > deadline:
                pytest.fail(f"arenaxd did not come up; see {log}")
            time.sleep(1)
        r = requests.put(f"http://127.0.0.1:{ARENAX_PORT}/api/v1/clock/origin",
                         json={"mock_init_time": CLOCK_ORIGIN}, timeout=60)
        assert r.ok and r.json().get("ok"), f"setting the clock failed: {r.text}; see {log}"
        yield
    finally:
        if old_port is None:
            os.environ.pop("ARENAX_PORT", None)
        else:
            os.environ["ARENAX_PORT"] = old_port
        server.terminate()
        try:
            server.wait(timeout=20)
        except subprocess.TimeoutExpired:
            server.kill()


# ── Client fixture ────────────────────────────────────────────────────────────

@pytest.fixture
def client(tmp_path):
    """Connected AccountClient with isolated temp DB and state file per test."""
    config = {
        "username": "test_user",
        "mirror_db_path": str(tmp_path / "test.db"),
        "speed": 120.0,
        "api_key": "testkey123",
        "state_file": str(tmp_path / "state.json"),
    }
    c = AccountClient(BrokerType.ARENAX, **config)
    c.connect()
    yield c
    c.disconnect()


@pytest.fixture
def bad_api_key_client(tmp_path):
    """AccountClient with an intentionally invalid API key — NOT connected.
    Use this to assert that authentication errors raise the expected exception.

    Example::

        def test_bad_key_raises(bad_api_key_client):
            with pytest.raises(SomeAuthError):
                bad_api_key_client.connect()
    """
    config = {
        "username": "test_user",
        "mirror_db_path": str(tmp_path / "bad_key_test.db"),
        "speed": 120.0,
        "api_key": "INVALID_KEY_00000000",
        "state_file": str(tmp_path / "state.json"),
    }
    return AccountClient(BrokerType.ARENAX, **config)


# ── Order factory ─────────────────────────────────────────────────────────────

def make_order(
    symbol: str = "0050",
    action: OrderAction = OrderAction.BUY,
    price: float = 50.0,
    quantity: int = 2,
) -> Order:
    return Order(
        product=Product(type=ProductType.STOCK, exchange=Exchange.TSE, symbol=symbol),
        action=action,
        price_type=PriceType.LMT,
        order_type=OrderType.ROD,
        order_lot=OrderLot.IntraDayOdd,
        quantity=quantity,
        price=price,
    )


# ── DB query helpers ──────────────────────────────────────────────────────────

_ORDER_COLUMNS = [
    "order_id", "user_id", "broker", "product_id", "side",
    "order_type", "price_type", "price", "quantity", "status",
    "created_at", "updated_at",
]


def get_order_from_db(client: AccountClient, order_id: str) -> dict | None:
    result = client.broker_api.db.execute(
        "SELECT * FROM orders WHERE order_id = ?", (order_id,)
    )
    if result:
        return dict(zip(_ORDER_COLUMNS, result[0]))
    return None


def get_all_orders_from_db(client: AccountClient) -> list[dict]:
    results = client.broker_api.db.execute("SELECT * FROM orders")
    return [dict(zip(_ORDER_COLUMNS, row)) for row in results] if results else []


def unlikely_fill_buy_price(client: AccountClient, symbol: str) -> float:
    return round(client.get_snapshots([Product(symbol)])[0].close * 0.91, 2)


def unlikely_fill_sell_price(client: AccountClient, symbol: str) -> float:
    return round(client.get_snapshots([Product(symbol)])[0].close * 1.09, 2)


def likely_fill_buy_price(client: AccountClient, symbol: str) -> float:
    """Price high enough that the simulated exchange should match it immediately."""
    return round(client.get_snapshots([Product(symbol)])[0].buy_price * 1.08, 2)

def likely_fill_sell_price(client: AccountClient, symbol: str) -> float:
    """Price low enough that the simulated exchange should match it immediately."""
    return round(client.get_snapshots([Product(symbol)])[0].sell_price * 0.92, 2)
