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
import socket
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
# arenaxd --backend=backtest --data=cache:<tmp>/prices.db --start-date=2025-04-14
# replays arenax/fixtures/prices_1m.csv.gz (Sinopac 1m bars for 0050, 2330,
# 2317, 2454, 2412, 2025-04-07 .. 2025-04-18, Taipei time) from a temporary
# price file. Nothing reaches the network, so a test gets the same prices on
# every run.
#
# Its own port, not 8801: a developer's arenaxd on 8801 serves other data
# and must not be reused or disturbed. Clients are pointed at it explicitly
# (the client fixtures' arenax_port, ARENAX_PORT in a subprocess's env), never
# through os.environ, which every later subprocess in the session inherits.

REPO = Path(__file__).resolve().parents[2]
PRICES = Path(__file__).parent / "arenax" / "fixtures" / "prices_1m.csv.gz"
ARENAX_PORT = 8810
START_DATE = "2025-04-14"                 # a Monday; the week before is history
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
           "TZ": "Asia/Taipei"}
    log = work / "arenaxd.log"
    with open(log, "w") as out:
        server = subprocess.Popen(
            [Path(sys.executable).parent / "arenaxd", "--backend=backtest",
             f"--port={ARENAX_PORT}", f"--data=cache:{db}", f"--start-date={START_DATE}",
             f"--speed={ARENAX_SPEED}", "--preload-days=5"],
            cwd=REPO, env=env, stdout=out, stderr=subprocess.STDOUT)
    try:
        deadline = time.monotonic() + 60
        while not _health(ARENAX_PORT).get("running"):
            if server.poll() is not None or time.monotonic() > deadline:
                pytest.fail(f"arenaxd did not come up; see {log}:\n{log.read_text()[-2000:]}")
            time.sleep(0.5)
        yield
    finally:
        server.terminate()
        try:
            server.wait(timeout=20)
        except subprocess.TimeoutExpired:
            server.kill()


# ── Console scripts, run as a user would ──────────────────────────────────────

BIN = Path(sys.executable).parent


def free_port() -> int:
    """A TCP port nothing is listening on right now."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def make_tool_runner(home: Path):
    """``run(name, *args)`` for a console script of this checkout.

    Offline and in a throwaway CJTRADE_HOME (``run.home``), with no ``AX_``
    variable from the caller's shell. Skips when the script is not installed
    (an extra that was not synced). Returns the CompletedProcess.
    """
    def run(name: str, *args, stdin: str | None = None, env: dict | None = None,
            timeout: float = 300) -> subprocess.CompletedProcess:
        if not (BIN / name).exists():
            pytest.skip(f"{name} is not installed in this environment")
        full = {k: v for k, v in os.environ.items() if not k.startswith("AX_")}
        full.update(CJTRADE_HOME=str(home), CJTRADE_OFFLINE="1", TZ="Asia/Taipei",
                    **(env or {}))
        return subprocess.run(
            [str(BIN / name), *map(str, args)], cwd=REPO, env=full, text=True,
            capture_output=True, timeout=timeout,
            **({"input": stdin} if stdin is not None else {"stdin": subprocess.DEVNULL}))

    run.home = home
    return run


@pytest.fixture
def run_tool(tmp_path):
    return make_tool_runner(tmp_path / "home")


# ── Client fixture ────────────────────────────────────────────────────────────

@pytest.fixture
def client(tmp_path):
    """Connected AccountClient with isolated temp DB and state file per test."""
    config = {
        "username": "test_user",
        "mirror_db_path": str(tmp_path / "test.db"),
        "speed": 120.0,
        "api_key": "testkey123",
        "arenax_port": ARENAX_PORT,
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
        "arenax_port": ARENAX_PORT,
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
