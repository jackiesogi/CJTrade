"""Bots start with recent closed bars as history instead of an empty window (#78)."""
from __future__ import annotations

import asyncio
from datetime import datetime
from datetime import timedelta

import pytest
from cjtrade.apps.CJTrade import bot_runner
from cjtrade.apps.CJTrade import config
from cjtrade.apps.CJTrade import feed
from cjtrade.apps.CJTrade import protocol
from cjtrade.pkgs.models.kbar import Kbar
from cjtrade.pkgs.strategy import user_strategy as us
from cjtrade.pkgs.strategy.base_strategy import BaseStrategy
from cjtrade.pkgs.strategy.base_strategy import StrategyContext

T0 = datetime(2026, 3, 2, 9, 1)
SYM = "2330"


def bar(minute, close=100.0, symbol=SYM) -> Kbar:
    return Kbar(T0 + timedelta(minutes=minute), close, close + 1, close - 1,
                close, 5, symbol)


def ctx(prices=None) -> StrategyContext:
    return StrategyContext(timestamp=T0, balance=100_000.0, equity=100_000.0,
                           positions=[], price_history=prices if prices is not None else {},
                           params={"risk__max_position_pct": 0.2})


class FakeMarket:
    def __init__(self, bars, fail=False):
        self.bars, self.fail, self.calls = bars, fail, []

    def get_kbars(self, symbol, start, end, interval="1m"):
        self.calls.append((symbol, start, end, interval))
        if self.fail:
            raise RuntimeError("no such window")
        return [b for b in self.bars if b.symbol == symbol and start <= b.timestamp < end]


class FakeClient:
    def __init__(self, bars, fail=False):
        self.market = FakeMarket(bars, fail)


class NowClock:
    def __init__(self, now):
        self.now = now


class FakeSocket:
    def __init__(self):
        self.sent = []

    async def send_multipart(self, parts):
        topic, payload = parts
        self.sent.append((topic.decode(), protocol.decode(payload)))


class Recording(BaseStrategy):
    name = "REC"

    def __init__(self):
        self.history, self.bars = None, 0

    def on_history(self, bars, ctx):
        self.history = (len(bars), list(ctx.prices(SYM)))

    def on_bar(self, bar, ctx):
        self.bars += 1
        return []


class TestHistoryDays:
    @pytest.mark.parametrize("count", [1, 270, 300, 1000])
    def test_the_window_has_room_for_the_sessions_asked_for(self, count):
        sessions = -(-count // feed.SESSION_BARS)
        assert feed.history_days(count) * 5 // 7 >= sessions


class TestHistoryBars:
    def test_history_stops_before_the_first_bar_the_loop_publishes(self):
        hub = feed.EventHub(account_client=FakeClient([bar(m) for m in range(10)]), clock=None)
        now = T0 + timedelta(minutes=9)
        got = hub._history_bars(SYM, now, 100)
        # The loop's first round publishes the bar stamped `now`.
        assert [b.timestamp for b in got] == [T0 + timedelta(minutes=m) for m in range(9)]

    def test_only_the_last_count_bars_are_kept(self):
        hub = feed.EventHub(account_client=FakeClient([bar(m) for m in range(10)]), clock=None)
        got = hub._history_bars(SYM, T0 + timedelta(minutes=9), 3)
        assert [b.timestamp.minute for b in got] == [7, 8, 9]

    def test_the_request_is_for_1m_bars_reaching_back_several_days(self):
        client = FakeClient([])
        hub = feed.EventHub(account_client=client, clock=None)
        hub._history_bars(SYM, T0, 300)
        (_sym, start, end, interval), = client.market.calls
        assert interval == "1m"
        assert end - start == timedelta(days=feed.history_days(300))


class TestPublishHistory:
    def _publish(self, client, count=300, symbols=(SYM,)):
        hub = feed.EventHub(account_client=client, clock=NowClock(T0 + timedelta(minutes=5)))
        for s in symbols:
            hub.subscribe_price_feed(s)
        sock = FakeSocket()
        sent = asyncio.run(hub.publish_history(sock, count))
        return sent, sock.sent

    def test_each_symbol_gets_one_history_on_its_own_topic(self):
        bars = [bar(m) for m in range(5)] + [bar(m, symbol="2357") for m in range(2)]
        sent, msgs = self._publish(FakeClient(bars), symbols=(SYM, "2357"))
        assert sent == {SYM: 5, "2357": 2}
        assert [(t, type(m).__name__, len(m.bars)) for t, m in msgs] == \
            [("2330", "PriceHistory", 5), ("2357", "PriceHistory", 2)]

    def test_a_source_that_fails_sends_an_empty_history(self):
        sent, msgs = self._publish(FakeClient([], fail=True))
        assert sent == {SYM: 0}
        assert msgs[0][1].bars == []

    def test_zero_bars_sends_nothing(self):
        sent, msgs = self._publish(FakeClient([bar(0)]), count=0)
        assert sent == {} and msgs == []

    def test_the_history_round_trips_as_kbars(self):
        msg = protocol.PriceHistory(symbol=SYM, bars=[bar(0, 101.5), bar(1, 102.0)])
        back = protocol.decode(protocol.encode(msg))
        assert isinstance(back.bars[0], Kbar)
        assert [(b.timestamp, b.close, b.symbol) for b in back.bars] == \
            [(T0, 101.5, SYM), (T0 + timedelta(minutes=1), 102.0, SYM)]


class TestWarmUp:
    def test_history_seeds_the_closes_and_never_reaches_on_bar(self):
        strategy, prices, price_map = Recording(), {}, {}
        n = bot_runner.warm_up(strategy, [bar(m, 100 + m) for m in range(3)],
                               prices, price_map, ctx(prices))
        assert n == 3
        assert strategy.history == (3, [100, 101, 102])
        assert strategy.bars == 0
        assert price_map == {SYM: 102}

    def test_no_bars_leaves_the_strategy_alone(self):
        strategy = Recording()
        assert bot_runner.warm_up(strategy, [], {}, {}, ctx()) == 0
        assert strategy.history is None


class TestUserStrategyHistory:
    BODY = ("from cjtrade.pkgs.strategy.authoring import *\n"
            "def on_bar(bar, account):\n"
            "    watch(seen=bar.bars_seen, highs=len(bar.highs), lows=len(bar.lows),\n"
            "          day_high=bar.day_high)\n"
            "    if bar.bars_seen < 5:\n"
            "        return hold('warming up')\n"
            "    return buy(1)\n")

    def test_the_first_live_bar_sees_the_history_in_every_series(self):
        strategy = us.load(self.BODY)
        prices = {}
        strategy.on_start(ctx(prices))
        history = [bar(m, 100 + m) for m in range(4)]
        bot_runner.warm_up(strategy, history, prices, {}, ctx(prices))
        prices[SYM].append(90.0)
        signals = strategy.on_bar(bar(4, 90.0), ctx(prices))
        mon = strategy.monitors()
        assert (mon["seen"], mon["highs"], mon["lows"]) == (5, 5, 5)
        assert mon["day_high"] == 104.0          # 103's high, from the history
        assert [s.action for s in signals] == ["BUY"]

    def test_history_runs_none_of_the_users_code(self):
        strategy = us.load(self.BODY)
        prices = {}
        strategy.on_start(ctx(prices))
        bot_runner.warm_up(strategy, [bar(m) for m in range(10)], prices, {}, ctx(prices))
        assert strategy.monitors()["signals_emitted"] == 0
        assert "seen" not in strategy.monitors()


class TestWarmupOption:
    def test_the_option_takes_a_count(self):
        args = config.build_parser().parse_args(["--warmup-bars=0"])
        assert args.warmup_bars == 0

    def test_a_negative_count_is_refused(self):
        with pytest.raises(SystemExit):
            config.build_parser().parse_args(["--warmup-bars=-1"])


class TestDecisionLog:
    def test_a_decision_is_logged_only_when_it_changes(self):
        seen, last = [], None
        for d in ["warming up", "warming up", "buy: touch", "buy: touch", "hold"]:
            changed = bot_runner.decision_changed({"last_decision": d}, last)
            if changed is not None:
                seen.append(changed)
                last = changed
        assert seen == ["warming up", "buy: touch", "hold"]

    def test_numbers_alone_do_not_count_as_a_change(self):
        assert bot_runner.decision_changed(
            {"last_decision": "warming up: 4 of 19 bars"}, "warming up: 3 of 19 bars") is None
        assert bot_runner.decision_changed(
            {"last_decision": "NEUTRAL (strength=25.0): price 424.50"},
            "TREND (strength=42.9): price 424.00") == "NEUTRAL (strength=25.0): price 424.50"

    def test_no_decision_logs_nothing(self):
        assert bot_runner.decision_changed({}, None) is None
