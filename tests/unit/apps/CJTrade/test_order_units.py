"""One unit end to end: a strategy's shares are sent as lots and booked back as shares."""
import asyncio
from datetime import datetime
from types import SimpleNamespace as NS

import pytest
import shioaji as sj
from cjtrade.apps.CJTrade.bot_runner import build_order
from cjtrade.apps.CJTrade.bot_runner import is_one_order
from cjtrade.apps.CJTrade.execution import ExecutionEngine
from cjtrade.apps.CJTrade.protocol import OrderIntent
from cjtrade.apps.CJTrade.sub_account import RunAccounts
from cjtrade.apps.CJTrade.sub_account import SubAccount
from cjtrade.pkgs.brokers.sinopac._internal_func import _from_sinopac_result
from cjtrade.pkgs.brokers.sinopac._internal_func import _to_sinopac_order
from cjtrade.pkgs.models.kbar import Kbar
from cjtrade.pkgs.models.order import OrderLot
from cjtrade.pkgs.models.order import pick_lot
from cjtrade.pkgs.models.order import tradable_quantity
from cjtrade.pkgs.models.product import Product
from cjtrade.pkgs.strategy.authoring import buy
from cjtrade.pkgs.strategy.authoring import sell
from cjtrade.pkgs.strategy.base_strategy import Signal
from cjtrade.pkgs.strategy.base_strategy import StrategyContext

BAR = Kbar(datetime(2026, 12, 1, 9, 1), 20.0, 20.0, 20.0, 20.0, 5, symbol="00919")


class SinopacAccount:
    """Places through the real Sinopac conversions; every order fills at its limit."""

    def __init__(self):
        self.sent = []

    def place_order(self, order):
        sj_order = _to_sinopac_order(None, order)
        self.sent.append((sj_order.order_lot, sj_order.quantity))
        deal = NS(seq="1", price=sj_order.price, quantity=sj_order.quantity, ts=0)
        status = NS(status=sj.OrderStatus.Filled, deals=[deal], id=f"s{len(self.sent)}")
        return _from_sinopac_result(NS(order=sj_order, status=status))

    def get_account_state(self):
        return NS(balance=0.0, positions=[])

    def list_orders(self):
        return []


def order_for(intent, shares=None):
    return build_order("Bot_A", "s1", Signal(intent.action, BAR.symbol, shares or intent.shares,
                                             BAR.close, lot=intent.lot), BAR)


def trade(broker, sub, order):
    engine = ExecutionEngine(broker, RunAccounts({"Bot_A": sub}))
    return asyncio.run(engine.execute(OrderIntent(bot_id="Bot_A", order=order, reason="t")))


class TestOneBoardLotRoundTrip:
    def test_buying_and_selling_1000_shares_is_one_lot_each_way(self):
        broker, sub = SinopacAccount(), SubAccount("Bot_A", 30_000)
        trade(broker, sub, order_for(buy(1000)))
        assert sub.held("00919") == 1000
        assert sub.cash == pytest.approx(30_000 - 20_000 - 28.5, abs=1)

        trade(broker, sub, order_for(sell(), shares=sub.held("00919")))
        assert sub.held("00919") == 0
        assert broker.sent == [(sj.StockOrderLot.Common, 1)] * 2

    def test_a_lot_the_budget_cannot_pay_for_is_not_sent(self):
        broker, sub = SinopacAccount(), SubAccount("Bot_A", 10_000)
        trade(broker, sub, order_for(buy(1000)))
        assert broker.sent == [] and sub.held("00919") == 0


class TestLotChoice:
    @pytest.mark.parametrize("shares, lot, expected", [
        (1000, "auto", OrderLot.Common), (2000, "auto", OrderLot.Common),
        (999, "auto", OrderLot.IntraDayOdd),
        (1000, "odd", OrderLot.IntraDayOdd), (500, "board", OrderLot.Common),
    ])
    def test_the_lot_picks_the_book_and_never_the_size(self, shares, lot, expected):
        order = order_for(buy(shares, lot=lot))
        assert (order.order_lot, order.quantity) == (expected, shares)

    @pytest.mark.parametrize("shares, lot, sent", [
        (999, "auto", True), (2000, "auto", True), (1500, "auto", False),
        (1500, "odd", True), (1500, "board", True),
    ])
    def test_the_engine_refuses_an_auto_size_that_is_not_one_order(self, shares, lot, sent):
        assert is_one_order(Signal("BUY", BAR.symbol, shares, BAR.close, lot=lot)) is sent

    def test_a_computed_size_is_made_tradable_by_the_strategy(self):
        ctx = StrategyContext(timestamp=BAR.timestamp, balance=0.0, equity=0.0, positions=[],
                              price_history={}, bar_index=0, params={})
        assert [ctx.tradable("2330", q) for q in (999, 1200, 4255)] == [999, 1000, 4000]

    def test_the_lot_size_comes_from_the_product(self):
        assert pick_lot(100, Product("X", lot_size=100)) == OrderLot.Common

    @pytest.mark.parametrize("quantity, lot_size, expected", [
        (999, 1000, 999), (1000, 1000, 1000), (1200, 1000, 1000), (7, 1, 7),
    ])
    def test_a_tradable_size_is_whole_lots_or_under_one(self, quantity, lot_size, expected):
        assert tradable_quantity(quantity, Product("X", lot_size=lot_size)) == expected

    @pytest.mark.parametrize("bad", [0, -1000, "1000", 1000.0, True])
    def test_a_product_refuses_a_lot_size_that_is_not_a_positive_int(self, bad):
        with pytest.raises(ValueError, match="lot_size"):
            Product("X", lot_size=bad)

    def test_a_twse_adapter_refuses_a_product_with_another_lot_size(self):
        order = order_for(buy(1000))
        order.product = Product("2330", lot_size=100)
        with pytest.raises(ValueError, match="a TWSE lot is 1000"):
            _to_sinopac_order(None, order)

    @pytest.mark.parametrize("make", [buy, sell])
    def test_an_unknown_lot_is_refused_where_it_is_written(self, make):
        with pytest.raises(ValueError, match="lot must be one of"):
            make(1000, lot="zhang")
