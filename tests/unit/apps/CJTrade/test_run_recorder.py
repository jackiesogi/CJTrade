"""RunRecorder keeps the equity curve and the end-of-run report is assembled from it.

The fill history comes from a fake control plane and the tearsheet renderer is
a fake; files go under a temporary CJTRADE_HOME.
"""
from __future__ import annotations

import json
import pickle
from datetime import datetime
from datetime import timedelta
from types import SimpleNamespace

import pytest
from cjtrade.apps.CJTrade import recorder
from cjtrade.apps.CJTrade.sub_account import RunAccounts
from cjtrade.apps.CJTrade.sub_account import SubAccount
from cjtrade.pkgs import paths
from cjtrade.pkgs.models.backtest import BacktestResult
from cjtrade.pkgs.models.order import Order
from cjtrade.pkgs.models.order import OrderAction
from cjtrade.pkgs.models.order import OrderLot
from cjtrade.pkgs.models.order import OrderType
from cjtrade.pkgs.models.order import PriceType
from cjtrade.pkgs.models.position import Position
from cjtrade.pkgs.models.product import Product

T0 = datetime(2026, 3, 2, 9, 1)


class TestObserve:
    def test_the_first_sample_sets_the_runs_start_in_market_time(self):
        rec = recorder.RunRecorder("s1", 1000)
        rec.observe(T0.replace(second=30), 1000.004)
        assert rec.start_time == "2026-03-02T09:01:30"
        assert rec.equity_curve == [{"time": "2026-03-02T09:01:00", "value": 1000.0}]

    def test_at_most_one_sample_is_kept_per_market_minute(self):
        rec = recorder.RunRecorder("s1", 1000)
        rec.observe(T0, 1)
        rec.observe(T0.replace(second=59), 2)
        rec.observe(T0 + timedelta(minutes=1), 3)
        assert [s["value"] for s in rec.equity_curve] == [1, 3]

    def test_a_sample_without_a_market_time_is_stamped_now(self):
        rec = recorder.RunRecorder("s1", 1000)
        rec.observe(None, 5)
        assert rec.start_time is not None and len(rec.equity_curve) == 1


class TestJournal:
    def test_every_kept_sample_is_appended_to_the_journal(self, tmp_path):
        path = tmp_path / "e.jsonl"
        rec = recorder.RunRecorder("s1", 1000, journal_path=path)
        rec.observe(T0, 1)
        rec.observe(T0, 1)
        rec.observe(T0 + timedelta(minutes=1), 2)
        rec.close()
        assert recorder.RunRecorder.read_journal(path) == rec.equity_curve

    def test_close_is_safe_to_call_twice(self, tmp_path):
        rec = recorder.RunRecorder("s1", 1000, journal_path=tmp_path / "e.jsonl")
        rec.close()
        rec.close()
        assert rec._journal is None

    def test_a_journal_that_cannot_be_opened_still_leaves_a_run(self, tmp_path):
        rec = recorder.RunRecorder("s1", 1000, journal_path=tmp_path)  # a directory
        rec.observe(T0, 1)
        assert rec._journal is None and len(rec.equity_curve) == 1

    def test_a_journal_write_that_fails_drops_the_journal_not_the_sample(self, tmp_path):
        rec = recorder.RunRecorder("s1", 1000, journal_path=tmp_path / "e.jsonl")
        rec._journal.close()

        class Broken:
            def write(self, _):
                raise OSError("disk full")
        rec._journal = Broken()
        rec.observe(T0, 1)
        assert rec._journal is None and len(rec.equity_curve) == 1

    def test_reading_skips_blank_lines_and_a_torn_last_line(self, tmp_path):
        path = tmp_path / "e.jsonl"
        path.write_text(json.dumps({"time": "a", "value": 1}) + "\n\n"
                        + json.dumps({"time": "b", "value": 2}) + "\n"
                        + '{"time": "c", "val')
        assert recorder.RunRecorder.read_journal(path) == \
            [{"time": "a", "value": 1}, {"time": "b", "value": 2}]


class FakeControlPlane:
    def __init__(self, state):
        self.state, self.asked = state, []

    def get_backtest_state(self, session_id):
        self.asked.append(session_id)
        return self.state


def client(ctrl, balance=800.0, positions=()):
    return SimpleNamespace(
        control_plane=ctrl,
        get_account_state=lambda: SimpleNamespace(balance=balance,
                                                  positions=list(positions)))


class TestBuildResult:
    def test_a_broker_without_a_control_plane_has_no_report(self):
        assert recorder.RunRecorder("s1", 1000).build_result(client(None)) is None

    def test_a_server_with_no_fill_history_has_no_report(self):
        assert recorder.RunRecorder("s1", 1000).build_result(
            client(FakeControlPlane(None))) is None

    def test_the_result_carries_this_sessions_fills_and_the_held_value(self):
        fills = [{"time": "t", "symbol": "2330", "action": "BUY", "quantity": 1,
                  "price": 200.0}]
        ctrl = FakeControlPlane({"fill_history": fills})
        rec, _ = real_recorder(("BUY", "2330", 1, 200.0), budget=1000)
        rec.observe(T0, 1000)
        res = rec.build_result(client(ctrl, 800.0, [
            Position("2330", 1, 200.0, 210.0, 210.0)]))
        assert ctrl.asked == ["s1"]
        # The SubAccounts' cash, and their share marked at the account's price.
        assert (res.initial_balance, res.final_balance, res.final_equity,
                res.fill_history, res.session_id, res.start_time) == \
            (1000, 780.0, 990.0, fills, "s1", T0.isoformat())
        assert res.equity_curve == rec.equity_curve
        assert res.equity_curve is not rec.equity_curve


class Raises:
    def get_backtest_state(self, session_id):
        raise ConnectionError("arenaxd gone")
def real_recorder(*executions, budget=10_000):
    """A recorder over one bot's SubAccount, with the executions it booked."""
    sub = SubAccount("Bot_A", budget)
    for action, symbol, qty, value in executions:
        o = Order(product=Product(symbol), action=OrderAction(action), price=value / qty,
                  quantity=qty, price_type=PriceType.LMT, order_type=OrderType.ROD,
                  order_lot=OrderLot.IntraDayOdd)
        sub.on_executed(o.id, o, qty, value)
    accounts = RunAccounts({"Bot_A": sub})
    return recorder.RunRecorder("s1", budget, accounts=accounts), accounts
class TestLedgerFallback:
    """The report survives a server that cannot say what this run traded."""
    def test_a_server_that_returns_nothing_falls_back_to_the_runs_ledger(self):
        rec, accounts = real_recorder(("BUY", "2317", 5, 1000.0))
        res = rec.build_result(client(FakeControlPlane(None), 8_000.0))
        assert res is not None
        assert res.fill_history == accounts.fills
        assert res.final_balance == accounts.cash()     # the ledger's own cash
    def test_a_request_that_raises_falls_back_too(self):
        rec, accounts = real_recorder(("BUY", "2317", 5, 1000.0))
        assert rec.build_result(client(Raises(), 8_000.0)).fill_history == accounts.fills
    def test_a_server_that_recorded_less_than_the_run_booked_is_not_trusted(self):
        """An older arenaxd, or one whose backend restarted mid-run, answers
        with an empty or partial history and still passes the identity check."""
        rec, accounts = real_recorder(("BUY", "2317", 5, 1000.0),
                                   ("SELL", "2317", 5, 1010.0))
        partial = [{"symbol": "2317", "action": "BUY", "quantity": 5, "price": 200.0}]
        for served in ([], partial):
            res = rec.build_result(client(FakeControlPlane({"fill_history": served})))
            assert res.fill_history == accounts.fills
    def test_a_complete_server_history_wins_with_the_brokers_own_costs(self):
        rec, _ = real_recorder(("BUY", "2317", 5, 1000.0))
        served = [{"symbol": "2317", "action": "BUY", "quantity": 5, "price": 200.0,
                   "commission": 20.0}]
        res = rec.build_result(client(FakeControlPlane({"fill_history": served})))
        assert res.fill_history == served
    def test_the_same_shares_split_differently_is_not_a_loss(self):
        rec, _ = real_recorder(("BUY", "2317", 5, 1000.0))
        served = [{"symbol": "2317", "action": "BUY", "quantity": 2, "price": 200.0},
                  {"symbol": "2317", "action": "BUY", "quantity": 3, "price": 200.0}]
        res = rec.build_result(client(FakeControlPlane({"fill_history": served})))
        assert res.fill_history == served
    def test_a_run_that_booked_nothing_still_has_no_report_without_a_server(self):
        """The ledger is the fallback only when it has something to report."""
        rec, _ = real_recorder()
        assert rec.build_result(client(FakeControlPlane(None))) is None
    def test_a_simulated_run_has_no_ledger_to_fall_back_on(self):
        rec = recorder.RunRecorder("s1", 1000)       # not scoped: nothing booked
        assert rec.build_result(client(Raises())) is None
class FakeReport:
    made: list = []

    def __init__(self, result):
        self.result, self.calls = result, []
        FakeReport.made.append(self)

    def summary(self):
        self.calls.append("summary")

    def print_round_trips(self):
        self.calls.append("round_trips")

    def full_report(self, path, open_browser, title):
        self.calls.append(("html", path, open_browser, title))
        if self.result.equity_curve == []:
            raise ValueError("needs two samples")


@pytest.fixture
def reports(tmp_path, monkeypatch):
    monkeypatch.setenv("CJTRADE_HOME", str(tmp_path))
    FakeReport.made = []
    monkeypatch.setattr(recorder, "BacktestReport", FakeReport)
    return paths.reports_dir()


def backtest(session_id="abcdef1234", curve=({"time": "t", "value": 1},)):
    return BacktestResult(initial_balance=1000, final_balance=1000,
                          equity_curve=list(curve), fill_history=[],
                          session_id=session_id)


class TestPrintRunReport:
    def test_the_summary_round_trips_pickle_and_tearsheet_are_all_produced(self, reports):
        recorder.print_run_report(backtest(), open_browser=False)
        [report] = FakeReport.made
        stem = reports / "engine_abcdef12"
        assert report.calls == ["summary", "round_trips",
                                ("html", f"{stem}.html", False,
                                 "Trading engine — abcdef12")]
        with open(f"{stem}.pkl", "rb") as fh:
            assert pickle.load(fh).session_id == "abcdef1234"

    def test_a_result_without_a_session_is_filed_as_run(self, reports):
        recorder.print_run_report(backtest(session_id=None), open_browser=False)
        assert (reports / "engine_run.pkl").exists()

    def test_a_tearsheet_that_cannot_be_drawn_does_not_lose_the_pickle(self, reports):
        recorder.print_run_report(backtest(curve=()), open_browser=False)
        assert (reports / "engine_abcdef12.pkl").exists()

    def test_a_pickle_that_cannot_be_written_still_draws_the_tearsheet(self, reports):
        res = backtest()
        res.save = lambda path: (_ for _ in ()).throw(OSError("read-only"))
        recorder.print_run_report(res, open_browser=False)
        assert FakeReport.made[0].calls[-1][0] == "html"


class TestBotResults:
    def test_each_bot_is_marked_at_its_last_close_with_its_name_and_signals(self):
        _rec, accounts = real_recorder(("BUY", "2317", 10, 1000.0))
        latest = {"Bot_A": SimpleNamespace(close=110.0, bars_seen=42,
                                           monitors={"signals_emitted": 3})}
        [row] = recorder.bot_results(accounts, latest, {"Bot_A": "Grid"},
                                     {"Bot_A": "2317"}, {})
        assert (row["name"], row["symbol"], row["bars_seen"], row["signals"]) == \
            ("Grid", "2317", 42, 3)
        assert row["equity"] == pytest.approx(10_000 - 1_020 + 1_100)
        assert row["unrealised_pnl"] == pytest.approx(1_100 - 1_020)

    def test_a_bot_that_never_reported_is_still_listed(self):
        _rec, accounts = real_recorder()
        stopped = {"Bot_A": "by request"}
        [row] = recorder.bot_results(accounts, {}, {}, {"Bot_A": "2317"}, stopped)
        assert (row["name"], row["signals"], row["stopped"]) == ("Bot_A", None, "by request")

    def test_the_results_are_saved_beside_the_report(self, tmp_path, monkeypatch):
        monkeypatch.setenv("CJTRADE_HOME", str(tmp_path))
        _rec, accounts = real_recorder()
        rows = recorder.bot_results(accounts, {}, {}, {}, {})
        path = recorder.write_bot_results("abcdef0123456789", rows)
        assert path.name == "engine_abcdef01.bots.json"
        body = json.loads(path.read_text())
        assert body["session_id"] == "abcdef0123456789" and body["bots"][0]["bot_id"] == "Bot_A"
