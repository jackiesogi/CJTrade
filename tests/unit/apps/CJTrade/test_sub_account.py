"""Each bot trades its own SubAccount: budget, cash, holdings and fills (#83)."""
from __future__ import annotations

import math
import threading

import pytest
from cjtrade.apps.CJTrade.sub_account import RunAccounts
from cjtrade.apps.CJTrade.sub_account import SubAccount
from cjtrade.pkgs.brokers.account_client import AccountState
from cjtrade.pkgs.models.cost import CostModel
from cjtrade.pkgs.models.order import Order
from cjtrade.pkgs.models.order import OrderAction
from cjtrade.pkgs.models.order import OrderLot
from cjtrade.pkgs.models.order import OrderType
from cjtrade.pkgs.models.order import PriceType
from cjtrade.pkgs.models.position import Position
from cjtrade.pkgs.models.product import Product

COSTS = CostModel()


def order(action="BUY", qty=10, price=100.0, symbol="2330",
          price_type=PriceType.LMT) -> Order:
    return Order(product=Product(symbol=symbol), action=OrderAction(action),
                 price=price, quantity=qty, price_type=price_type,
                 order_type=OrderType.ROD, order_lot=OrderLot.IntraDayOdd)


def filled(sub, o, qty=None, price=None):
    qty = o.quantity if qty is None else qty
    sub.on_executed(o.id, o, qty, qty * (o.price if price is None else price))


def state(balance=0.0, *positions) -> AccountState:
    st = AccountState()
    st.balance, st.positions = balance, list(positions)
    return st


class TestAdmit:
    def test_a_buy_that_fits_the_budget_is_admitted(self):
        assert SubAccount("A", 10_000).admit(order(qty=10, price=100.0)) is None

    def test_a_buy_past_the_budget_with_commission_is_refused(self):
        why = SubAccount("A", 1_000).admit(order(qty=10, price=100.0))
        assert "1,000 of its budget left" in why and "1,020" in why

    def test_resting_buys_count_against_the_budget(self):
        sub = SubAccount("A", 3_000)
        first = order(qty=10, price=100.0)
        sub.hold(first.id, first)
        assert sub.admit(order(qty=10, price=100.0)) is None
        second = order(qty=10, price=100.0)
        sub.hold(second.id, second)
        assert sub.admit(order(qty=10, price=100.0)) is not None

    def test_a_sell_of_shares_it_never_bought_is_refused(self):
        why = SubAccount("A", 10_000).admit(order("SELL", qty=1))
        assert "holds 0 sellable 2330" in why

    def test_a_sell_already_offered_is_not_offered_twice(self):
        sub = SubAccount("A", 10_000, holdings={"2330": (10, 90.0)})
        first = order("SELL", qty=8)
        sub.hold(first.id, first)
        assert sub.admit(order("SELL", qty=2)) is None
        assert "holds 2 sellable" in sub.admit(order("SELL", qty=3))

    @pytest.mark.parametrize("price", [0.0, -1.0, math.nan, math.inf])
    def test_a_price_that_does_not_bound_the_cost_is_refused(self, price):
        assert "limit orders" in SubAccount("A", 10_000).admit(order(price=price))

    def test_a_market_order_is_refused(self):
        assert SubAccount("A", 10_000).admit(order(price_type=PriceType.MKT)) is not None

    def test_a_released_order_frees_its_reservation(self):
        sub = SubAccount("A", 1_100)
        o = order(qty=10, price=100.0)
        sub.hold(o.id, o)
        assert sub.admit(order(qty=1, price=100.0)) is not None
        sub.release(o.id)
        assert sub.admit(order(qty=10, price=100.0)) is None


class TestBooking:
    def test_a_buy_moves_cash_and_holdings_with_commission(self):
        sub = SubAccount("A", 10_000)
        o = order(qty=10, price=100.0)
        filled(sub, o)
        assert sub.cash == pytest.approx(10_000 - 1_000 - 20)          # min commission
        assert sub.held("2330") == 10
        [pos] = sub.positions({"2330": 105.0})
        assert (pos.avg_cost, pos.market_value) == (100.0, 1_050.0)

    def test_cumulative_executions_are_booked_once(self):
        sub = SubAccount("A", 10_000)
        o = order(qty=10, price=100.0)
        assert sub.on_executed(o.id, o, 4, 400.0) == 4
        assert sub.on_executed(o.id, o, 4, 400.0) == 0
        assert sub.on_executed(o.id, o, 10, 1_000.0) == 6
        assert sub.held("2330") == 10
        assert [f["quantity"] for f in sub.fills] == [4, 6]

    def test_a_sell_pays_commission_and_tax_and_realises_the_profit(self):
        sub = SubAccount("A", 10_000)
        buy, sell = order(qty=10, price=100.0), order("SELL", qty=10, price=110.0)
        filled(sub, buy)
        filled(sub, sell)
        proceeds = 1_100 - 20 - COSTS.calc_tax(1_100, "SELL", "2330")
        assert sub.held("2330") == 0
        assert sub.cash == pytest.approx(10_000 - 1_020 + proceeds)
        summary = sub.summary({})
        assert summary["realised_pnl"] == pytest.approx(proceeds - 1_020)
        assert summary["round_trips"] == 1 and summary["fills"] == 2

    def test_pnl_is_realised_plus_unrealised(self):
        sub = SubAccount("A", 100_000)
        filled(sub, order(qty=100, price=100.0))
        filled(sub, order("SELL", qty=40, price=120.0))
        s = sub.summary({"2330": 90.0})
        assert s["pnl"] == pytest.approx(s["realised_pnl"] + s["unrealised_pnl"])
        assert s["pnl"] == pytest.approx(s["equity"] - 100_000)

    def test_assigned_holdings_are_sellable_and_part_of_the_start_value(self):
        sub = SubAccount("A", 5_000, holdings={"2330": (20, 50.0)})
        assert sub.admit(order("SELL", qty=20)) is None
        assert sub.start_value == 6_000
        assert sub.summary({"2330": 50.0})["pnl"] == 0

    def test_a_rekeyed_order_keeps_its_reservation_and_bookings(self):
        sub = SubAccount("A", 10_000)
        o = order(qty=10, price=100.0)
        sub.hold(o.id, o)
        sub.on_executed(o.id, o, 4, 400.0)
        sub.rekey(o.id, "broker-1")
        assert sub.booked("broker-1") == 4
        assert sub.on_executed("broker-1", o, 4, 400.0) == 0
        sub.release("broker-1")
        assert sub.reserved == 0

    def test_concurrent_bookings_do_not_lose_an_execution(self):
        sub = SubAccount("A", 10_000_000)
        orders = [order(qty=1, price=10.0) for _ in range(200)]
        threads = [threading.Thread(target=filled, args=(sub, o)) for o in orders]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert sub.held("2330") == 200


class TestRunAccounts:
    def run(self):
        a, b = SubAccount("A", 6_000), SubAccount("B", 4_000)
        return RunAccounts({"A": a, "B": b}, unallocated=1_000), a, b

    def test_the_run_is_the_sum_of_its_sub_accounts(self):
        run, a, b = self.run()
        filled(a, order(qty=10, price=100.0))
        filled(b, order(qty=5, price=100.0))
        now = state(0.0, Position("2330", 999, 1.0, 110.0, 0.0))
        [pos] = run.positions(now)
        assert pos.quantity == 15                 # not the account's 999
        assert run.cash() == pytest.approx(11_000 - 1_020 - 520)
        assert run.equity(now) == pytest.approx(run.cash() + 15 * 110.0)
        assert run.budget == 11_000

    def test_fills_from_every_bot_come_back_in_time_order(self):
        run, a, b = self.run()
        filled(a, order(qty=1))
        filled(b, order(qty=1))
        assert [f["bot_id"] for f in run.fills] == ["A", "B"]

    def test_no_drift_when_the_broker_moved_as_the_ledger_did(self):
        run, a, _b = self.run()
        start = state(11_000.0, Position("2317", 50, 10.0, 10.0, 500.0))
        filled(a, order(qty=10, price=100.0))
        now = state(11_000 - 1_020, Position("2317", 50, 10.0, 10.0, 500.0),
                    Position("2330", 10, 100.0, 100.0, 1_000.0))
        assert run.drift(start, now) == []

    def test_drift_names_the_cash_and_the_symbol_that_disagree(self):
        run, a, _b = self.run()
        start = state(11_000.0)
        filled(a, order(qty=10, price=100.0))
        now = state(11_000 - 1_000, Position("2330", 9, 100.0, 100.0, 900.0))
        drift = run.drift(start, now)
        assert any(d.startswith("cash moved") for d in drift)
        assert "2330: +9 at the broker, +10 in the SubAccounts" in drift

    def test_assigned_shares_are_not_drift(self):
        a = SubAccount("A", 1_000, holdings={"2330": (20, 50.0)})
        run = RunAccounts({"A": a})
        held = state(1_000.0, Position("2330", 20, 50.0, 50.0, 1_000.0))
        assert run.drift(held, held) == []
