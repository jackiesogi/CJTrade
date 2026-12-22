"""RunRecorder: the equity curve of a run, and its end-of-run report.

Usage::

    recorder = RunRecorder(session_id, initial_balance, accounts=accounts)
    recorder.observe(as_of, equity)
    print_run_report(recorder.build_result(client))
"""
import json
from datetime import datetime
from pathlib import Path

from cjtrade.apps.CJTrade.clocks import _at
from cjtrade.apps.CJTrade.sub_account import RunAccounts
from cjtrade.pkgs import paths
from cjtrade.pkgs.analytics.evaluation.quantstats import BacktestReport
from cjtrade.pkgs.brokers.account_client import AccountClient
from cjtrade.pkgs.logger import get_logger
from cjtrade.pkgs.models.backtest import BacktestResult

# ── Logging ───────────────────────────────────────────────────────────────────
log_report = get_logger("engine.report")

# ══════════════════════════════════════════════════════════════════════════════
#  RunRecorder — keeps the one thing a report cannot be asked for afterwards.
# ══════════════════════════════════════════════════════════════════════════════

class RunRecorder:
    """Samples portfolio value per bar so the run can be reported at the end.

    Everything else a BacktestResult wants can be fetched after the fact --
    the fills from the broker, the closing balance from the account -- but what
    the portfolio was worth at bar 400 is gone the moment bar 401 starts. The
    kill switch already computes it every bar, since that is the number it
    compares against the loss limit, so this only keeps what was being thrown
    away.

    Fills come from the server rather than from the OrderReports master
    publishes: the backend applies the CostModel when it settles a fill
    (base_backend._apply_fill), so its fill_history carries the commission and
    tax that never reach master. Asking the server is the only way the report's
    cost lines have numbers in them.
    """

    def __init__(self, session_id: str, initial_balance: float,
                 journal_path: Path | None = None, accounts: RunAccounts | None = None):
        self.session_id = session_id
        self.initial_balance = initial_balance
        # The same SubAccounts the curve was sampled on, so the final numbers are
        # comparable with the initial balance and the curve.
        self.accounts = accounts or RunAccounts({}, unallocated=initial_balance)
        # Market time of the first bar, filled in by the first observe(). Not
        # datetime.now(): under replay that is the wall clock of the machine,
        # which has nothing to do with the period being replayed.
        self.start_time: str | None = None
        self.equity_curve: list[dict] = []
        self._last_minute = ""
        # Append-only copy of the curve on disk. The pickle and the HTML are
        # written once, at the end, so anything that stops the process without
        # reaching the teardown -- a kill, an OOM, a crash in a C extension --
        # used to lose the entire run: the fills survive on the server, but the
        # equity curve exists nowhere else.
        #
        # JSONL rather than re-pickling every N bars: one line per sample is
        # O(1) per bar where a rewrite is O(n), it survives a process dying
        # mid-write with only the last line lost, and it can be read by anything.
        self._journal = None
        self.journal_path = journal_path
        if journal_path is not None:
            try:
                self._journal = open(journal_path, "a", buffering=1)
                log_report.info("equity journal: %s", journal_path)
            except OSError as e:
                # A run that cannot write its journal is still a run worth
                # having; say so and carry on.
                log_report.warning("no equity journal: %s", e)

    def observe(self, as_of: datetime | None, equity: float) -> None:
        """Record one equity sample, at most one per minute of market time.

        Deduped by minute to match how BacktestEngine records
        its own, so the resampling in BacktestResult.to_returns() sees the same
        resolution whichever engine produced the curve.
        """
        stamp = as_of or datetime.now()
        if self.start_time is None:
            self.start_time = stamp.isoformat()
        minute = stamp.replace(second=0, microsecond=0).isoformat()
        if minute == self._last_minute:
            return
        self._last_minute = minute
        sample = {"time": minute, "value": round(equity, 2)}
        self.equity_curve.append(sample)
        if self._journal is not None:
            try:
                # line_buffering=1 above, so this reaches the OS on the newline.
                self._journal.write(json.dumps(sample) + "\n")
            except OSError as e:
                log_report.warning("%sequity journal write failed, dropping "
                                   "it: %s", _at(stamp), e)
                self._journal = None

    def close(self) -> None:
        """Release the journal. Safe to call twice."""
        if self._journal is not None:
            try:
                self._journal.close()
            except OSError:
                pass
            self._journal = None

    @staticmethod
    def read_journal(path: Path) -> list[dict]:
        """The curve from a journal, for rebuilding a report after a crash.

        Skips a trailing partial line rather than raising: the last write is
        exactly the one a kill interrupts.
        """
        curve = []
        with open(path) as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    curve.append(json.loads(line))
                except ValueError:
                    log_report.warning("ignoring incomplete last journal line "
                                       "in %s", path)
        return curve

    def _server_fills(self, client: AccountClient) -> list | None:
        """This session's fill history from the server, or None if it cannot say."""
        ctrl = client.control_plane
        if ctrl is None:
            log_report.warning("broker has no control plane, no fills to report")
            return None
        try:
            raw = ctrl.get_backtest_state(session_id=self.session_id)
        except Exception as e:
            log_report.warning("fill history request failed: %s", e)
            return None
        if raw is None or raw.get("fill_history") is None:
            log_report.warning("server returned no fill history")
            return None
        return raw["fill_history"]
    @staticmethod
    def _short_of(server: list, ledger: list) -> bool:
        """Whether the server recorded fewer shares than the run booked.

        Compared in shares per symbol and side, not by the number of entries:
        the two sides may split one order's executions differently, and that is
        not a loss. Fill quantities are signed on both sides (+ buy, - sell).
        """
        def shares(fills):
            total: dict = {}
            for f in fills:
                qty = f.get("quantity") or 0
                key = (f.get("symbol"), qty > 0)
                total[key] = total.get(key, 0) + abs(qty)
            return total
        have = shares(server)
        return any(have.get(key, 0) < qty for key, qty in shares(ledger).items())
    def build_result(self, client: AccountClient) -> BacktestResult | None:
        """Assemble the result. Blocking HTTP — call it off the loop.

        Must run before disconnect(): the fill history lives on the server, so
        this is a read over the wire, not a look at local state.
        """
        # Fills from the server for every backend, real included: arenaxd
        # records a real order's executions from Sinopac's listing, tagged
        # with this session, so the report, the live round trips and FinHub's
        # fills page all read one history. The bots' SubAccounts
        # books the same executions for its risk checks.
        #
        # The server's record is the one with the broker's costs on it, but it
        # is not the only one: the SubAccounts hold every execution the
        # run saw. So when the server cannot be asked, or answers with less
        # than the run itself booked, the report is built from the ledger and
        # says so, rather than the whole report being lost. Two ways to get
        # there: an arenaxd older than this check, which passes the identity
        # test and records no session fills; and a backend stopped and started
        # inside the same process, which forgets the orders it was tracking
        # without changing the identity the engine checks.
        fills = self._server_fills(client)
        ledger = list(self.accounts.fills)
        if ledger and (fills is None or self._short_of(fills, ledger)):
            log_report.warning(
                "the server's fill history %s; the report uses this run's own "
                "ledger instead (%d execution(s)), whose commission and tax "
                "are the engine's estimate, not the broker's",
                "could not be read" if fills is None
                else f"holds {len(fills)} fill(s), fewer than the run booked",
                len(ledger))
            fills = ledger
        if fills is None:
            return None

        # One sync for both numbers, same reason as _broker_report: a balance
        # and a position list read a round-trip apart is not a state the
        # account was ever in.
        state = client.get_account_state()
        final_equity = self.accounts.equity(state)
        return BacktestResult(
            initial_balance=self.initial_balance,
            final_balance=self.accounts.cash(state),
            equity_curve=list(self.equity_curve),
            fill_history=fills,
            session_id=self.session_id,
            start_time=self.start_time,
            # Left unset, the summary reports uPnL as 0 and understates the
            # total whenever the run ends holding a position. Set it.
            final_equity=final_equity,
        )


def print_run_report(result: BacktestResult, open_browser: bool = True) -> None:
    """Print the summary and the round-trip table, then write the tearsheet.

    All of it comes from pkgs/analytics/evaluation/quantstats.py -- the same
    reporting layer the oneshot backtester uses. Sharing it
    rather than hand-rolling a summary here is the only way a run through this
    engine and a run through those are comparable: one definition of realised
    P&L, one FIFO round-trip matcher, one annualisation factor.
    """
    report = BacktestReport(result)
    report.summary()
    report.print_round_trips()

    sid = (result.session_id or "run")[:8]
    stem = paths.reports_dir() / f"engine_{sid}"

    # Pickle first: it is the cheap one, and it is what lets you re-render a
    # report later without re-running the session.
    try:
        result.save(f"{stem}.pkl")
        log_report.info("result saved: %s.pkl", stem)
    except Exception as e:
        log_report.warning("result save failed: %s", e)

    try:
        # Needs at least two equity samples to have a return series at all;
        # BacktestReport raises rather than drawing a flat line.
        report.full_report(path=f"{stem}.html", open_browser=open_browser,
                           title=f"Trading engine — {sid}")
    except Exception as e:
        log_report.warning("no HTML tearsheet: %s", e)


# ── per-bot results ─────────────────────────────────────────────────────────

def bot_results(accounts: RunAccounts, latest: dict, names: dict, symbols: dict,
                stopped: dict) -> list[dict]:
    """One row per bot: its SubAccount at the end, marked at its last close."""
    prices = {symbols[b]: s.close for b, s in latest.items()
              if b in symbols and getattr(s, "close", 0)}
    rows = []
    for bot_id, sub in accounts.accounts.items():
        status = latest.get(bot_id)
        mon = (getattr(status, "monitors", None) or {}) if status else {}
        row = {"bot_id": bot_id, "name": names.get(bot_id, bot_id),
               "symbol": symbols.get(bot_id, ""),
               "bars_seen": getattr(status, "bars_seen", 0) if status else 0,
               "signals": mon.get("signals_emitted"),
               "stopped": stopped.get(bot_id)}
        row.update(sub.summary(prices))
        rows.append(row)
    return rows


def write_bot_results(session_id: str, rows: list[dict]) -> Path | None:
    """Log one line per bot and save the rows as ``engine_<sid>.bots.json``."""
    for r in rows:
        log_report.info(
            "bot %s (%s, %s): pnl=%.2f realised=%.2f unrealised=%.2f equity=%.2f "
            "start=%.2f fills=%d round_trips=%d signals=%s",
            r["bot_id"], r["name"], r["symbol"], r["pnl"], r["realised_pnl"],
            r["unrealised_pnl"], r["equity"], r["start_value"], r["fills"],
            r["round_trips"], "-" if r["signals"] is None else r["signals"])
    path = paths.reports_dir() / f"engine_{session_id[:8]}.bots.json"
    try:
        path.write_text(json.dumps({"session_id": session_id, "bots": rows}, indent=2),
                        encoding="utf-8")
    except OSError as e:
        log_report.warning("per-bot results not saved: %s", e)
        return None
    log_report.info("per-bot results: %s", path)
    return path
