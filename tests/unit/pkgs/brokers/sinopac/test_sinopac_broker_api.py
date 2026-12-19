"""Unit tests for SinopacBrokerAPI and sinopac internal conversion functions.

Patterns demonstrated:
  - monkeypatch sj.Shioaji before construction, so no real Shioaji starts.
  - Use types.SimpleNamespace to build fake Shioaji objects cheaply.
  - Pure-function tests (_from_sinopac_kbar) need no fake at all.

To run only this file:
    pytest tests/unit/pkgs/brokers/sinopac/test_sinopac_broker_api.py
"""
import types
from datetime import datetime

import pytest
import shioaji as sj
from cjtrade.pkgs.brokers.sinopac import sinopac_broker_api
from cjtrade.pkgs.brokers.sinopac._internal_func import _from_sinopac_kbar
from cjtrade.pkgs.brokers.sinopac.sinopac_broker_api import SinopacBrokerAPI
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


# ── Helpers ───────────────────────────────────────────────────────────────────

@pytest.fixture
def tmp_db(tmp_path):
    conn = connect_sqlite(database=str(tmp_path / "test.db"))
    prepare_cjtrade_tables(conn)
    return conn


@pytest.fixture
def sample_order():
    return Order(
        product=Product(type=ProductType.STOCK, exchange=Exchange.TSE, symbol="2330"),
        action=OrderAction.BUY,
        price=500.0,
        quantity=1,
        price_type=PriceType.LMT,
        order_type=OrderType.ROD,
        order_lot=OrderLot.IntraDayOdd,
    )


@pytest.fixture
def broker(tmp_db, monkeypatch):
    """SinopacBrokerAPI over a do-nothing Shioaji and a temp DB, pre-connected."""
    monkeypatch.setattr(
        sj,
        "Shioaji",
        lambda **kw: types.SimpleNamespace(
            quote=types.SimpleNamespace(set_event_callback=lambda cb: None)
        ),
    )
    b = SinopacBrokerAPI(
        api_key="k", secret_key="s", ca_path="p", ca_passwd="pw"
    )
    b.db = tmp_db
    b._connected = True
    return b


# ── Pure function: kbar timestamp correction ──────────────────────────────────

class TestFromSinopacKbar:
    """_from_sinopac_kbar must subtract 8 hours from every raw Shioaji timestamp."""

    def test_timestamp_offset_applied(self):
        """Returned datetime must equal datetime.fromtimestamp(ts_ns/1e9 - 8*3600)."""
        raw_ns = 1_705_291_200_000_000_000  # arbitrary nanosecond epoch value

        fake_kbar = types.SimpleNamespace(
            ts=[raw_ns],
            Open=[100.0], High=[105.0], Low=[99.0], Close=[103.0], Volume=[1000],
        )

        result = _from_sinopac_kbar(fake_kbar)

        expected_dt = datetime.fromtimestamp(raw_ns / 1_000_000_000 - 8 * 3600)
        assert len(result) == 1
        assert result[0].timestamp == expected_dt

    def test_ohlcv_values_preserved(self):
        """Open/High/Low/Close/Volume must survive the conversion unchanged."""
        fake_kbar = types.SimpleNamespace(
            ts=[0],
            Open=[111.0], High=[222.0], Low=[99.5], Close=[200.0], Volume=[9999],
        )

        result = _from_sinopac_kbar(fake_kbar)

        assert result[0].open  == 111.0
        assert result[0].high  == 222.0
        assert result[0].low   == 99.5
        assert result[0].close == 200.0
        assert result[0].volume == 9999


# ── SinopacBrokerAPI: guard-clause tests ─────────────────────────────────────

class TestNotConnectedGuards:
    """Methods that require a connection must raise ConnectionError immediately."""

    def test_get_positions_raises_when_not_connected(self, broker):
        broker._connected = False
        with pytest.raises(ConnectionError):
            broker.get_positions()

    def test_get_balance_raises_when_not_connected(self, broker):
        broker._connected = False
        with pytest.raises(ConnectionError):
            broker.get_balance()


# ── SinopacBrokerAPI: place_order exception path ─────────────────────────────

class TestPlaceOrder:
    def test_shioaji_exception_returns_rejected_result(self, broker, sample_order, monkeypatch):
        """Any exception from the Shioaji layer must be caught and returned as REJECTED."""
        def dropped(*args):
            raise RuntimeError("Shioaji connection dropped")

        monkeypatch.setattr(sinopac_broker_api, "_to_sinopac_product", lambda api, product: object())
        monkeypatch.setattr(sinopac_broker_api, "_to_sinopac_order", lambda api, order: object())
        broker.api.place_order = dropped

        result = broker.place_order(sample_order)

        assert isinstance(result, OrderResult)
        assert result.status == OrderStatus.REJECTED
        assert "Order failed" in result.message


# ── SinopacBrokerAPI: re-login after a lost session ──────────────────────────

_LOST = "Session error SolClient send request, code: NotReady, SubCode(SessionNotEstablished)"


class _FakeShioaji:
    """Shioaji stand-in that counts logins and serves a fixed balance."""

    instances = []

    def __init__(self, **kw):
        self.logins = 0
        self.logged_out = False
        self.on_down = None
        self.balance_calls = 0
        self.quote = types.SimpleNamespace(set_event_callback=lambda cb: None)
        _FakeShioaji.instances.append(self)

    def login(self, **kw):
        self.logins += 1

    def activate_ca(self, **kw):
        pass

    def logout(self):
        self.logged_out = True

    def set_session_down_callback(self, cb):
        self.on_down = cb

    def set_order_callback(self, cb):
        self.order_cb = cb

    def account_balance(self):
        self.balance_calls += 1
        return types.SimpleNamespace(acc_balance=1234.0)

    def place_order(self, contract, order):
        raise sj.ShioajiConnectionError(_LOST)


@pytest.fixture
def live_broker(tmp_db, monkeypatch):
    """A broker connected through _FakeShioaji."""
    _FakeShioaji.instances = []
    monkeypatch.setattr(sj, "Shioaji", _FakeShioaji)
    b = SinopacBrokerAPI(api_key="k", secret_key="s", ca_path="p", ca_passwd="pw")
    assert b.connect()
    return b


def _lose_session(api):
    def lost():
        raise sj.ShioajiConnectionError(_LOST)
    api.account_balance = lost


class TestRelogin:
    def test_a_call_on_a_lost_session_relogs_in_and_retries(self, live_broker):
        first = live_broker.api
        _lose_session(first)

        assert live_broker.get_balance() == 1234.0
        assert live_broker.api is not first
        assert first.logged_out
        assert live_broker.api.logins == 1

    def test_session_down_event_relogs_in_before_the_next_call(self, live_broker):
        first = live_broker.api
        first.on_down()

        assert live_broker.get_balance() == 1234.0
        assert live_broker.api is not first
        assert first.balance_calls == 0

    def test_session_down_from_a_replaced_session_is_ignored(self, live_broker):
        first = live_broker.api
        first.on_down()
        live_broker.get_balance()

        first.on_down()

        assert live_broker._session_lost is False

    def test_relogin_is_not_retried_inside_the_backoff_window(self, live_broker, monkeypatch):
        def refuse(self, **kw):
            raise RuntimeError("login refused")
        monkeypatch.setattr(_FakeShioaji, "login", refuse)
        _lose_session(live_broker.api)

        with pytest.raises(ConnectionError, match="re-login failed"):
            live_broker.get_balance()
        with pytest.raises(ConnectionError, match="next re-login in"):
            live_broker.get_balance()
        assert len(_FakeShioaji.instances) == 2

    def test_an_order_on_a_lost_session_is_rejected_not_resent(self, live_broker, sample_order, monkeypatch):
        monkeypatch.setattr(sinopac_broker_api, "_to_sinopac_product", lambda api, product: object())
        monkeypatch.setattr(sinopac_broker_api, "_to_sinopac_order", lambda api, order: object())

        result = live_broker.place_order(sample_order)

        assert result.status == OrderStatus.REJECTED
        assert len(_FakeShioaji.instances) == 1
        assert live_broker._session_lost is True

    def test_order_callback_is_registered_again_on_the_new_session(self, live_broker):
        live_broker.register_order_callback(lambda event: None)
        live_broker.api.on_down()

        live_broker.get_balance()

        assert hasattr(live_broker.api, "order_cb")

    def test_other_errors_do_not_trigger_relogin(self, live_broker):
        def broken():
            raise ValueError("bad request")
        live_broker.api.account_balance = broken

        with pytest.raises(ValueError):
            live_broker.get_balance()
        assert len(_FakeShioaji.instances) == 1

    def test_a_retry_that_fails_on_the_new_session_marks_it_lost(self, live_broker, monkeypatch):
        def lost(self):
            raise sj.ShioajiConnectionError(_LOST)
        monkeypatch.setattr(_FakeShioaji, "account_balance", lost)

        with pytest.raises(sj.ShioajiConnectionError):
            live_broker.get_balance()

        assert live_broker._session_lost is True

    def test_a_login_onto_a_session_still_down_keeps_the_backoff(self, live_broker, monkeypatch):
        def lost(self):
            raise sj.ShioajiConnectionError(_LOST)
        monkeypatch.setattr(_FakeShioaji, "account_balance", lost)

        with pytest.raises(sj.ShioajiConnectionError):
            live_broker.get_balance()
        with pytest.raises(ConnectionError, match="next re-login in"):
            live_broker.get_balance()

        assert len(_FakeShioaji.instances) == 2      # one re-login, not one per call

    def test_the_backoff_resets_once_a_call_goes_through(self, live_broker):
        _lose_session(live_broker.api)

        assert live_broker.get_balance() == 1234.0

        assert live_broker._next_relogin == 0.0
        assert live_broker._relogin_backoff == live_broker._RELOGIN_MIN_S
