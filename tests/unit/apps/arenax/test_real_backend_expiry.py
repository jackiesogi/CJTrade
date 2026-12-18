"""The real backend lets the exchange expire ROD orders and settles them itself.

It used to ask Sinopac to cancel each expired order, which the broker refuses
after the close, so the order stayed resting and the matching loop asked again
on every pass.
"""
from datetime import datetime
from types import SimpleNamespace as NS

import pytest
from cjtrade.apps.ArenaX.base_backend import ArenaX_AccountState
from cjtrade.apps.ArenaX.real_backend import ArenaX_Backend_RealTrade
from cjtrade.apps.ArenaX.trading_calendar import TradingCalendar
from cjtrade.pkgs.models.cost import CostModel
from cjtrade.pkgs.models.order import Order
from cjtrade.pkgs.models.order import OrderAction
from cjtrade.pkgs.models.order import OrderLot
from cjtrade.pkgs.models.order import OrderStatus
from cjtrade.pkgs.models.order import OrderType
from cjtrade.pkgs.models.order import PriceType
from cjtrade.pkgs.models.product import Product

PLACED_AT = datetime(2026, 12, 14, 12, 52)
BEFORE_CLOSE = datetime(2026, 12, 14, 13, 29)
AFTER_CLOSE = datetime(2026, 12, 14, 13, 31)


class FakeAccount:
    def __init__(self):
        self.listing = []
        self.cancelled = []

    def list_orders(self):
        return list(self.listing)

    def cancel_order(self, order_id):
        self.cancelled.append(order_id)
        raise AssertionError("no cancel may be sent for an expired order")


def trade(order_id, status, qty=0, value=0.0):
    return NS(id=order_id, status=status, filled_quantity=qty, filled_value=value)


def order(order_type=OrderType.ROD, lot=OrderLot.IntraDayOdd):
    o = Order(product=Product(symbol="2357"), action=OrderAction.BUY, price=680.0,
              quantity=20, price_type=PriceType.LMT, order_type=order_type,
              order_lot=lot, created_at=PLACED_AT, opt_field={"session_id": "s1"})
    o.id = "o1"
    return o


@pytest.fixture
def backend():
    b = ArenaX_Backend_RealTrade.__new__(ArenaX_Backend_RealTrade)
    b.account_state = ArenaX_AccountState()
    b._cost_model = CostModel()
    b.real_account = FakeAccount()
    b.market = NS(calendar=TradingCalendar())
    return b


def resting(b, o):
    b.account_state.orders_placed.append(o)
    b.account_state.all_order_status[o.id] = OrderStatus.COMMITTED_WAIT_MATCHING
    b.real_account.listing = [trade(o.id, "COMMITTED_WAIT_MATCHING")]


def test_an_unfilled_rod_is_settled_at_the_close_without_a_cancel(backend):
    o = order()
    resting(backend, o)

    assert backend.expire_resting_orders(AFTER_CLOSE) == ["o1"]

    assert backend.real_account.cancelled == []
    assert backend.account_state.orders_cancelled == [o]
    assert backend.account_state.all_order_status["o1"] == OrderStatus.CANCELLED


def test_nothing_expires_before_the_close(backend):
    resting(backend, order())
    assert backend.expire_resting_orders(BEFORE_CLOSE) == []
    assert backend.account_state.orders_placed


def test_a_fill_before_the_close_is_recorded_rather_than_expired(backend):
    o = order()
    resting(backend, o)
    backend.real_account.listing = [trade("o1", "FILLED", 20, 13_600.0)]

    assert backend.expire_resting_orders(AFTER_CLOSE) == []

    assert backend.account_state.orders_filled == [o]
    assert [f["quantity"] for f in backend.account_state.fill_history] == [20]


def test_a_listing_that_still_says_resting_reports_the_order_cancelled(backend):
    resting(backend, order())
    backend.expire_resting_orders(AFTER_CLOSE)

    [listed] = backend.list_trades()

    assert listed.status == OrderStatus.CANCELLED.value
    assert backend.account_state.all_order_status["o1"] == OrderStatus.CANCELLED


def test_a_gtc_order_has_no_deadline_and_keeps_resting(backend):
    resting(backend, order(order_type=OrderType.GTC))
    assert backend.expire_resting_orders(AFTER_CLOSE) == []


def test_an_unreadable_listing_defers_expiry(backend):
    resting(backend, order())

    def down():
        raise ConnectionError("session down")
    backend.real_account.list_orders = down

    assert backend.expire_resting_orders(AFTER_CLOSE) == []
    assert backend.account_state.orders_placed
