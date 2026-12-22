"""Unit tests for ArenaXBrokerAPI_v2.

Pattern demonstrated here:
  - Inject a StubMiddleWare via the `middleware=` constructor argument.
  - Bypass connect() by setting broker.db and broker._connected directly,
    isolating the method under test from network and filesystem.
  - Use pytest's tmp_path fixture for a real-but-temporary SQLite file.

To run only this file:
    pytest tests/unit/pkgs/brokers/arenax/test_broker_api.py
"""
from datetime import datetime

import pytest
from cjtrade.pkgs.brokers.arenax.arenax_broker_api import ArenaXBrokerAPI_v2
from cjtrade.pkgs.db.db_api import connect_sqlite
from cjtrade.pkgs.db.db_api import prepare_cjtrade_tables
from cjtrade.pkgs.models.order import Order
from cjtrade.pkgs.models.order import OrderAction
from cjtrade.pkgs.models.order import OrderLot
from cjtrade.pkgs.models.order import OrderResult
from cjtrade.pkgs.models.order import OrderStatus
from cjtrade.pkgs.models.order import OrderType
from cjtrade.pkgs.models.order import PriceType
from cjtrade.pkgs.models.product import Exchange
from cjtrade.pkgs.models.product import Product
from cjtrade.pkgs.models.product import ProductType


# ── Stub middleware ───────────────────────────────────────────────────────────
# Extend this class in individual tests when you need different behaviour.

class StubMiddleWare:
    """Minimal in-memory stub for ArenaXMiddleWare.

    Every method returns a safe, predictable value so tests can focus on the
    broker API logic rather than HTTP details.
    """

    def __init__(self):
        self.last_login_key = None

    def login(self, api_key: str):
        self.last_login_key = api_key

    def logout(self):
        pass

    def get_market_time(self) -> dict:
        return {
            "mock_current_time": "2024-01-15T10:30:00",
            "real_current_time": "2026-05-01T10:30:00",
            "mock_init_time":    "2024-01-15T09:00:00",
            "real_init_time":    "2026-05-01T09:00:00",
        }

    def is_market_open(self) -> bool:
        return True

    def account_summary(self) -> dict:
        return {"balance": 1_000_000.0, "positions": [], "orders": []}

    def place_order(self, order, **kwargs) -> OrderResult:
        return OrderResult(
            status=OrderStatus.PLACED,
            message="ok",
            metadata={},
            linked_order="",
            id=order.id,
        )

    def cancel_order(self, order_id: str, **kwargs) -> OrderResult:
        return OrderResult(
            status=OrderStatus.CANCELLED,
            message="cancelled",
            metadata={},
            linked_order=order_id,
            id=order_id,
        )

    def sync_state(self, order_id: str, **kwargs) -> OrderResult:
        return OrderResult(
            status=OrderStatus.COMMITTED_WAIT_MATCHING,
            message="committed",
            metadata={},
            linked_order=order_id,
            id=order_id,
        )


# ── Fixtures ─────────────────────────────────────────────────────────────────

@pytest.fixture
def stub_mw():
    return StubMiddleWare()


@pytest.fixture
def tmp_db(tmp_path):
    """In-file SQLite DB with all cjtrade tables pre-created. Cleaned up automatically."""
    conn = connect_sqlite(database=str(tmp_path / "test.db"))
    prepare_cjtrade_tables(conn)
    return conn


@pytest.fixture
def api(stub_mw, tmp_db):
    """ArenaXBrokerAPI_v2 wired to stub middleware and a temp DB, pre-connected."""
    broker = ArenaXBrokerAPI_v2(middleware=stub_mw, api_key="testkey", username="tester")
    broker.db = tmp_db
    broker._connected = True
    return broker


@pytest.fixture
def sample_order():
    return Order(
        product=Product(type=ProductType.STOCK, exchange=Exchange.TSE, symbol="2330"),
        action=OrderAction.BUY,
        price=500.0,
        quantity=1,
        price_type=PriceType.LMT,
        order_type=OrderType.ROD,
        order_lot=OrderLot.Common,
    )


# ── Tests ─────────────────────────────────────────────────────────────────────

class TestGetMarketTime:
    def test_returns_datetime_objects(self, api):
        """get_market_time() must parse ISO strings from middleware into datetime objects."""
        t = api.get_market_time()

        assert isinstance(t["mock_current_time"], datetime)
        assert isinstance(t["real_current_time"], datetime)
        assert t["mock_current_time"] == datetime(2024, 1, 15, 10, 30, 0)
        assert t["real_current_time"] == datetime(2026, 5, 1, 10, 30, 0)

    def test_get_system_time_alias_still_works(self, api):
        """The old name is deprecated but must keep returning the same thing."""
        assert api.get_system_time() == api.get_market_time()


# ── An unanswered account read ───────────────────────────────────────────────

class _SilentMiddleWare(StubMiddleWare):
    """A middleware that cannot reach the server.

    This is exactly what ArenaXMiddleWare does on any transport failure: it
    catches requests.exceptions.RequestException, prints, and returns None.
    """

    def account_summary(self):
        return None


class _HalfAnswerMiddleWare(StubMiddleWare):
    """The server answered, but without a balance in it."""

    def account_summary(self):
        return {"positions": [], "orders": []}


class TestUnreachableAccountRead:
    """A read that got no answer must not look like a zero balance.

    The engine samples the account every bar to feed its loss limit. When the
    server went away this used to surface two frames deep as
    `AttributeError: 'NoneType' object has no attribute 'get'`, which named
    nothing useful and which no caller could catch by type -- so one unanswered
    read ended an entire run.
    """

    def test_get_balance_raises_a_connection_error(self, tmp_db):
        broker = ArenaXBrokerAPI_v2(middleware=_SilentMiddleWare(),
                                    api_key="testkey", username="tester")
        broker.db, broker._connected = tmp_db, True
        with pytest.raises(ConnectionError) as excinfo:
            broker.get_balance()
        # The message has to say where, or it is no better than the
        # AttributeError it replaced.
        assert "did not answer" in str(excinfo.value)
        assert "/api/v1/account" in str(excinfo.value)

    def test_get_positions_raises_a_connection_error(self, tmp_db):
        broker = ArenaXBrokerAPI_v2(middleware=_SilentMiddleWare(),
                                    api_key="testkey", username="tester")
        broker.db, broker._connected = tmp_db, True
        with pytest.raises(ConnectionError):
            broker.get_positions()

    def test_it_is_not_an_attribute_error(self, tmp_db):
        """Guards the specific regression: AttributeError is what a caller
        cannot reasonably catch, so it must not come back."""
        broker = ArenaXBrokerAPI_v2(middleware=_SilentMiddleWare(),
                                    api_key="testkey", username="tester")
        broker.db, broker._connected = tmp_db, True
        for call in (broker.get_balance, broker.get_positions):
            try:
                call()
            except ConnectionError:
                pass
            except AttributeError as exc:            # pragma: no cover
                pytest.fail(f"{call.__name__} still raises AttributeError: {exc}")

    def test_balance_is_never_defaulted_to_zero(self, tmp_db):
        """0.0 would be acted on: it is below every loss limit, so the engine's
        kill switch would trip on a network blip."""
        broker = ArenaXBrokerAPI_v2(middleware=_HalfAnswerMiddleWare(),
                                    api_key="testkey", username="tester")
        broker.db, broker._connected = tmp_db, True
        with pytest.raises(ConnectionError) as excinfo:
            broker.get_balance()
        assert "no balance" in str(excinfo.value)

    def test_a_missing_position_list_is_empty_not_a_crash(self, tmp_db):
        """Positions are different from balance: "the account holds nothing" is
        a real answer a server can give, and `None` for the list is how it
        says so."""
        broker = ArenaXBrokerAPI_v2(middleware=_HalfAnswerMiddleWare(),
                                    api_key="testkey", username="tester")
        broker.db, broker._connected = tmp_db, True
        assert broker.get_positions() == []

    def test_a_good_answer_still_works(self, api):
        assert api.get_balance() == 1_000_000.0
        assert api.get_positions() == []


class _CountingMiddleWare(StubMiddleWare):
    def __init__(self):
        super().__init__()
        self.reads = 0

    def account_summary(self):
        self.reads += 1
        return {"balance": 500.0, "positions": [
            {"symbol": "2330", "quantity": 2, "avg_cost": 100.0,
             "current_price": 110.0, "market_value": 220.0}], "orders": []}


class TestAccountSnapshot:
    """Balance and positions measured against each other must come from the
    same instant."""

    def test_one_read_gives_both(self, tmp_db):
        mw = _CountingMiddleWare()
        broker = ArenaXBrokerAPI_v2(middleware=mw, api_key="testkey", username="tester")
        broker.db, broker._connected = tmp_db, True
        balance, positions = broker.account_snapshot()
        assert (balance, [p.symbol for p in positions], mw.reads) == (500.0, ["2330"], 1)

    def test_the_account_client_syncs_from_one_read(self, tmp_db):
        from cjtrade.pkgs.brokers.account_client import AccountClient
        mw = _CountingMiddleWare()
        broker = ArenaXBrokerAPI_v2(middleware=mw, api_key="testkey", username="tester")
        broker.db, broker._connected = tmp_db, True
        client = AccountClient.__new__(AccountClient)
        client.broker_api = broker
        from cjtrade.pkgs.brokers.account_client import AccountState
        client.account_state = AccountState()
        state = client.get_account_state()
        assert (state.balance, len(state.positions), mw.reads) == (500.0, 1, 1)

    def test_an_unanswered_read_raises(self, tmp_db):
        broker = ArenaXBrokerAPI_v2(middleware=_SilentMiddleWare(),
                                    api_key="testkey", username="tester")
        broker.db, broker._connected = tmp_db, True
        with pytest.raises(ConnectionError):
            broker.account_snapshot()


class TestPlaceOrderMirror:
    def test_an_accepted_order_is_returned_even_if_the_mirror_write_fails(
            self, api, sample_order, monkeypatch):
        """The server already has the order. Raising here made a live order
        look like one that was never placed."""
        from cjtrade.pkgs.brokers.arenax import arenax_broker_api as mod

        def broken(*a, **k):
            raise RuntimeError("database is locked")
        monkeypatch.setattr(mod, "insert_new_order_to_db", broken)
        assert api.place_order(sample_order).status == OrderStatus.PLACED


class TestServerIdentity:
    def test_backend_and_instance_come_from_health(self, api):
        api.middleware.check_health = lambda: {"backend": "real", "instance": "abc"}
        assert api.server_identity() == {"backend": "real", "instance": "abc"}

    def test_no_answer_raises(self, api):
        api.middleware.check_health = lambda: None
        with pytest.raises(ConnectionError):
            api.server_identity()


class TestInstanceBinding:
    def test_a_bound_middleware_names_the_server_on_every_request(self, monkeypatch):
        from cjtrade.pkgs.brokers.arenax import arenax_middleware as mw_mod
        seen = []

        class Res:
            def raise_for_status(self):
                pass

            def json(self):
                return {"ok": True}

        def fake_get(url, timeout=None, headers=None):
            seen.append(headers)
            return Res()

        def fake_request(method, url, json=None, headers=None, timeout=None):
            seen.append(headers)
            return Res()
        monkeypatch.setattr(mw_mod.requests, "get", fake_get)
        monkeypatch.setattr(mw_mod.requests, "request", fake_request)
        mw = mw_mod.ArenaXMiddleWare.__new__(mw_mod.ArenaXMiddleWare)
        mw.base_url = "http://127.0.0.1:1"
        mw._get("api/v1/account")
        assert "X-ArenaX-Instance" not in (seen[-1] or {})
        broker = ArenaXBrokerAPI_v2(middleware=mw, api_key="k", username="t")
        broker.bind_instance("abc")
        mw._get("api/v1/account")
        mw._post("api/v1/orders", {})
        assert seen[-2]["X-ArenaX-Instance"] == "abc"
        assert seen[-1]["X-ArenaX-Instance"] == "abc"


# ── get_history: executed legs from fill_history ──────────────────────────────

class _HistoryMiddleWare(StubMiddleWare):
    """Serves a fixed fill_history for get_history tests."""

    FILLS = [
        {"id": "fill_1", "order_id": "o1", "symbol": "2330", "action": "BUY",
         "quantity": 2, "price": 500.0, "commission": 20.0, "tax": 0.0,
         "time": "2024-01-15T09:05:00", "session_id": "s1",
         "bot_id": "Bot_A", "source": "bot"},
        {"id": "fill_2", "order_id": "o2", "symbol": "2330", "action": "SELL",
         "quantity": -2, "price": 510.0, "commission": 20.0, "tax": 3.0,
         "time": "2024-01-16T10:00:00", "session_id": "s1",
         "bot_id": None, "source": "finhub-manual"},
        {"id": "fill_3", "order_id": "o3", "symbol": "2317", "action": "BUY",
         "quantity": 1, "price": 100.0, "commission": 20.0, "tax": 0.0,
         "time": "2024-02-01T09:30:00", "session_id": None,
         "bot_id": None, "source": None},
        {"id": "init_x", "order_id": "manual_sync", "symbol": "2454",
         "action": "BUY", "quantity": 3, "price": 900.0, "time": "initial_sync"},
    ]

    def get_backtest_state(self, session_id=None, **kwargs):
        return {"initial_balance": 0.0, "final_balance": 0.0,
                "fill_history": list(self.FILLS)}


@pytest.fixture
def hist_api(tmp_db):
    broker = ArenaXBrokerAPI_v2(middleware=_HistoryMiddleWare(),
                               api_key="k", username="t")
    broker.db = tmp_db
    broker._connected = True
    return broker


class TestGetHistory:
    def test_window_filters_dated_legs_but_keeps_undated_seed(self, hist_api):
        recs = hist_api.get_history("2024-01-01", "2024-01-31")
        syms = sorted(r.symbol for r in recs)
        # fill_1, fill_2 (January) and the undated seed init_x; fill_3 is Feb.
        assert syms == ["2330", "2330", "2454"]

    def test_a_wider_window_includes_the_february_leg(self, hist_api):
        recs = hist_api.get_history("2024-01-01", "2024-02-28")
        assert any(r.symbol == "2317" for r in recs)

    def test_quantity_is_unsigned_and_action_kept(self, hist_api):
        recs = hist_api.get_history("2024-01-01", "2024-01-31")
        sells = [r for r in recs if r.action == "SELL"]
        assert len(sells) == 1
        assert sells[0].quantity == 2          # abs of the signed -2

    def test_source_is_recovered_per_fill(self, hist_api):
        recs = {r.ref: r for r in hist_api.get_history("2024-01-01", "2024-02-28")}
        assert recs["fill_1"].source == "bot"          # explicit source
        assert recs["fill_2"].source == "manual"       # finhub-manual normalised
        assert recs["fill_3"].source == "unknown"      # nothing recorded
        assert recs["init_x"].source == "unknown"      # live-sync seed

    def test_fees_tax_and_ref_mapped(self, hist_api):
        rec = next(r for r in hist_api.get_history("2024-01-01", "2024-01-31")
                   if r.ref == "fill_2")
        assert rec.fee == 20.0 and rec.tax == 3.0 and rec.price == 510.0

    def test_sorted_ascending_with_undated_first(self, hist_api):
        recs = hist_api.get_history("2024-01-01", "2024-02-28")
        assert recs[0].ref == "init_x"                 # undated sorts first
        dated = [r for r in recs if r.timestamp is not None]
        assert dated == sorted(dated, key=lambda r: r.timestamp)
