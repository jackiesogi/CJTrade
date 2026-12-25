"""The run's signal history: a row per signal, kept up to date and on disk."""
from __future__ import annotations

import json
from datetime import datetime
from datetime import timedelta

import pytest
from cjtrade.apps.CJTrade import protocol
from cjtrade.apps.CJTrade.signal_log import SignalLog
from cjtrade.pkgs.models.event import OrderEvent
from cjtrade.pkgs.models.order import Order
from cjtrade.pkgs.models.order import OrderAction
from cjtrade.pkgs.models.order import OrderLot
from cjtrade.pkgs.models.order import OrderStatus
from cjtrade.pkgs.models.order import OrderType
from cjtrade.pkgs.models.order import PriceType
from cjtrade.pkgs.models.product import Product

T0 = datetime(2026, 3, 2, 9, 1)


def intent(order_id="o1", bot="Bot_A"):
    return protocol.OrderIntent(bot_id=bot, reason="new low", order=Order(
        id=order_id, product=Product("2330"), action=OrderAction.BUY, price=10.0, quantity=1000,
        price_type=PriceType.LMT, order_type=OrderType.ROD, order_lot=OrderLot.Common,
        created_at=T0))


def report(status, order_id="o1", filled=0, price=None, message="", minutes=1):
    return protocol.OrderReport(bot_id="Bot_A", balance=0.0, event=OrderEvent(
        event_type=protocol.event_type_for(status), timestamp=T0 + timedelta(minutes=minutes),
        order_id=order_id, symbol="2330", action=OrderAction.BUY, quantity=1000, price=10.0,
        old_status=OrderStatus.PLACED, new_status=status, filled_quantity=filled,
        filled_price=price, message=message))


def unsent(why="size came out 0", action="BUY"):
    return {"symbol": "2330", "action": action, "quantity": 0, "price": 10.0,
            "reason": "dip", "why": why}


@pytest.fixture
def path(tmp_path):
    return tmp_path / "engine_sess.signals.jsonl"


def saved(path):
    """The file's rows as a reader sees them: the last line of each id."""
    lines = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]
    assert lines[0] == {"session_id": "sess-1"}
    return list({r["id"]: r for r in lines[1:]}.values())


class TestOrders:
    def test_a_row_follows_its_order_to_the_fill(self, path):
        log = SignalLog("sess-1", path)
        log.sent(intent())
        assert log.rows("Bot_A")[0]["status"] == "SENT"
        log.reported(report(OrderStatus.COMMITTED_WAIT_MATCHING))
        log.reported(report(OrderStatus.FILLED, filled=1000, price=9.9, minutes=5))
        [row] = log.rows("Bot_A")
        assert (row["time"], row["updated_at"]) == ("2026-03-02T09:01:00", "2026-03-02T09:06:00")
        assert (row["reason"], row["status"], row["filled_quantity"], row["filled_price"]) == \
            ("new low", "FILLED", 1000, 9.9)
        assert saved(path) == [row]             # on disk before close()

    def test_a_rejection_keeps_its_message(self):
        log = SignalLog("sess-1")
        log.sent(intent())
        log.reported(report(OrderStatus.REJECTED, message="not enough cash"))
        assert log.rows("Bot_A")[0]["message"] == "not enough cash"

    def test_a_report_for_an_order_never_sent_is_ignored(self):
        log = SignalLog("sess-1")
        log.reported(report(OrderStatus.FILLED, order_id="other"))
        assert log.rows("Bot_A") == []

    def test_a_reused_order_id_does_not_add_a_second_row(self):
        log = SignalLog("sess-1")
        log.sent(intent())
        log.sent(intent())
        assert log.total("Bot_A") == 1


class TestNotSent:
    def test_repeats_in_a_row_are_counted_on_one_row(self, path):
        log = SignalLog("sess-1", path)
        for m in range(3):
            log.not_sent("Bot_A", unsent(), T0 + timedelta(minutes=m))
        [row] = log.rows("Bot_A")
        assert (row["count"], row["time"], row["updated_at"]) == \
            (3, "2026-03-02T09:01:00", "2026-03-02T09:03:00")
        log.close()
        assert saved(path)[0]["count"] == 3

    def test_another_signal_in_between_starts_a_new_row_and_saves_the_count(self, path):
        log = SignalLog("sess-1", path)
        log.not_sent("Bot_A", unsent(), T0)
        log.not_sent("Bot_A", unsent(), T0)
        log.sent(intent())
        log.not_sent("Bot_A", unsent(), T0)
        assert [r["count"] for r in log.rows("Bot_A")] == [2, 1, 1]
        assert [r["count"] for r in saved(path)] == [2, 1, 1]

    def test_a_different_reason_or_side_is_a_row_of_its_own(self):
        log = SignalLog("sess-1")
        log.not_sent("Bot_A", unsent(), T0)
        log.not_sent("Bot_A", unsent(why="waiting"), T0)
        log.not_sent("Bot_A", unsent(why="waiting", action="SELL"), T0)
        assert len(log.rows("Bot_A")) == 3


def test_memory_is_bounded_and_the_file_keeps_everything(path):
    log = SignalLog("sess-1", path, max_rows=2)
    for i in range(4):
        log.sent(intent(f"o{i}"))
    assert [r["id"] for r in log.rows("Bot_A")] == ["o2", "o3"]
    assert log.total("Bot_A") == 4 and len(saved(path)) == 4


def test_bots_do_not_share_rows():
    log = SignalLog("sess-1")
    log.sent(intent("a", "Bot_A"))
    log.sent(intent("b", "Bot_B"))
    assert [r["id"] for r in log.rows("Bot_B")] == ["b"] and log.rows("nobody") == []


def test_a_file_that_cannot_be_opened_does_not_stop_the_run(tmp_path):
    log = SignalLog("sess-1", tmp_path / "missing" / "x.jsonl")
    log.sent(intent())
    log.close()
    assert log.total("Bot_A") == 1
