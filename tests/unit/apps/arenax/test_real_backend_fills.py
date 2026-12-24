"""The real backend's fill history, recorded from Sinopac's order listing.

It used to poll Sinopac's sync_state(), which lists only open orders, and
only for orders moved to orders_committed, which nothing did: no fill of a
real order was ever recorded, so GET /api/v1/account/fills, the engine's
round trips and FinHub's fills page were all empty on the real backend.
"""
from datetime import datetime
from types import SimpleNamespace as NS

import pytest
from cjtrade.apps.ArenaX.base_backend import ArenaX_AccountState
from cjtrade.apps.ArenaX.real_backend import ArenaX_Backend_RealTrade
from cjtrade.pkgs.models.cost import CostModel
from cjtrade.pkgs.models.order import Order
from cjtrade.pkgs.models.order import OrderAction
from cjtrade.pkgs.models.order import OrderLot
from cjtrade.pkgs.models.order import OrderType
from cjtrade.pkgs.models.order import PriceType
from cjtrade.pkgs.models.product import Product


class FakeAccount:
    def __init__(self):
        self.listing = []
        self.listed = 0

    def list_orders(self):
        self.listed += 1
        return list(self.listing)


def trade(order_id, status, qty=0, value=0.0):
    return NS(id=order_id, status=status, filled_quantity=qty, filled_value=value)


def order(order_id="o1", action=OrderAction.BUY, qty=10, price=100.0, session="s1"):
    o = Order(product=Product(symbol="2330"), action=action, price=price, quantity=qty,
              price_type=PriceType.LMT, order_type=OrderType.ROD,
              order_lot=OrderLot.IntraDayOdd, created_at=datetime(2026, 12, 1, 9, 5),
              opt_field={"session_id": session})
    o.id = order_id
    return o


@pytest.fixture
def backend():
    b = ArenaX_Backend_RealTrade.__new__(ArenaX_Backend_RealTrade)
    b.account_state = ArenaX_AccountState()
    b._cost_model = CostModel()
    b.real_account = FakeAccount()
    return b


def test_an_execution_is_recorded_at_its_own_price_with_the_session(backend):
    o = order()
    backend.account_state.orders_placed.append(o)
    backend.real_account.listing = [trade("o1", "FILLED", 10, 985.0)]
    backend.refresh_fills()
    [f] = backend.account_state.fill_history
    assert (f["order_id"], f["quantity"], f["price"], f["session_id"]) == ("o1", 10, 98.5, "s1")
    assert backend.account_state.orders_filled == [o] and backend.account_state.orders_placed == []


def test_part_fills_are_recorded_once_each(backend):
    backend.account_state.orders_placed.append(order())
    backend.real_account.listing = [trade("o1", "PARTIAL", 3, 297.0)]
    backend.refresh_fills()
    backend.refresh_fills()
    backend.real_account.listing = [trade("o1", "CANCELLED", 8, 792.0)]
    backend.refresh_fills()
    assert [f["quantity"] for f in backend.account_state.fill_history] == [3, 5]
    assert backend.account_state.fill_history[1]["price"] == 99.0
    assert backend.account_state.orders_cancelled[0].id == "o1"


def test_a_sell_is_recorded_negative_with_its_tax(backend):
    backend.account_state.orders_placed.append(order(action=OrderAction.SELL))
    backend.real_account.listing = [trade("o1", "FILLED", 10, 1000.0)]
    backend.refresh_fills()
    [f] = backend.account_state.fill_history
    assert f["quantity"] == -10 and f["tax"] == 3.0


def test_executions_of_orders_this_server_did_not_place_are_not_its_to_report(backend):
    backend.real_account.listing = [trade("someone-elses", "FILLED", 10, 1000.0)]
    backend.refresh_fills()
    assert backend.account_state.fill_history == []


def test_listing_orders_records_them_too(backend):
    backend.account_state.orders_placed.append(order())
    backend.real_account.listing = [trade("o1", "FILLED", 10, 1000.0)]
    backend.list_trades()
    assert len(backend.account_state.fill_history) == 1


def test_a_listed_child_order_keeps_its_parent(backend):
    child = order()
    child.parent_id = "p1"
    backend.account_state.orders_placed.append(child)
    backend.real_account.listing = [trade("o1", "COMMITTED_WAIT_MATCHING"),
                                    trade("not-ours", "FILLED")]
    assert [t.parent_id for t in backend.list_trades()] == ["p1", None]


def test_the_matching_loop_asks_only_while_something_is_open_and_not_too_often(backend):
    assert backend._check_if_any_order_filled() is False
    assert backend.real_account.listed == 0          # nothing open: no round trip
    backend.account_state.orders_placed.append(order())
    assert backend._check_if_any_order_filled() is True
    assert backend._check_if_any_order_filled() is False      # throttled
    assert backend.real_account.listed == 1


def test_a_broker_without_execution_prices_is_recorded_at_the_order_price(backend):
    """Yuanta reports the executed quantity only."""
    backend.account_state.orders_placed.append(order(price=100.0))
    backend.real_account.listing = [trade("o1", "FILLED", 10, 0.0)]
    backend.refresh_fills()
    assert backend.account_state.fill_history[0]["price"] == 100.0


def test_nothing_here_is_specific_to_one_broker():
    import inspect
    from cjtrade.apps.ArenaX import real_backend
    src = inspect.getsource(real_backend).lower()
    assert "shioaji" not in src and "import sj" not in src and "sinopac_broker" not in src
