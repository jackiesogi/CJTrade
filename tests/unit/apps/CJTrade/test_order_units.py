"""One unit end to end: a strategy's shares are sent as lots and booked back as shares."""
import asyncio
from datetime import datetime
from types import SimpleNamespace as NS

import pytest
import shioaji as sj
from cjtrade.apps.CJTrade.bot_runner import build_order
from cjtrade.apps.CJTrade.execution import ExecutionEngine
from cjtrade.apps.CJTrade.protocol import OrderIntent
from cjtrade.apps.CJTrade.sub_account import RunAccounts
from cjtrade.apps.CJTrade.sub_account import SubAccount
from cjtrade.pkgs.brokers.sinopac._internal_func import _from_sinopac_result
from cjtrade.pkgs.brokers.sinopac._internal_func import _to_sinopac_order
from cjtrade.pkgs.models.kbar import Kbar
from cjtrade.pkgs.models.order import OrderLot
from cjtrade.pkgs.models.order import OrderStatus
from cjtrade.pkgs.models.product import Product
from cjtrade.pkgs.strategy.authoring import buy
from cjtrade.pkgs.strategy.authoring import sell
from cjtrade.pkgs.strategy.base_strategy import Signal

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


class TestParentOrders:
    """A request one order cannot carry goes out as children; the bot hears one report."""

    def test_a_sell_of_1200_goes_out_as_a_board_lot_and_200_odd_shares(self):
        broker, sub = SinopacAccount(), SubAccount("Bot_A", 0, holdings={"00919": (1200, 20.0)})
        order = order_for(sell(), shares=1200)
        report = trade(broker, sub, order)
        assert broker.sent == [(sj.StockOrderLot.Common, 1), (sj.StockOrderLot.IntradayOdd, 200)]
        ev = report.event
        assert (ev.order_id, ev.new_status, ev.filled_quantity) == (order.id, OrderStatus.FILLED, 1200)
        assert sub.held("00919") == 0

    def test_a_single_order_keeps_the_bots_id_and_its_book(self):
        broker, sub = SinopacAccount(), SubAccount("Bot_A", 30_000)
        order = order_for(buy(1000))
        report = trade(broker, sub, order)
        assert report.event.order_id == order.id and order.order_lot == OrderLot.Common

    def test_a_forced_book_that_cannot_take_the_size_is_refused_unsent(self):
        broker, sub = SinopacAccount(), SubAccount("Bot_A", 100_000)
        report = trade(broker, sub, order_for(buy(1500, lot="odd")))
        assert report.event.new_status == OrderStatus.REJECTED and "odd-lot" in report.event.message
        assert broker.sent == []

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
