"""
cjtrade/apps/CJTrade/main.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~
The trading engine's master: one broker session, a price feed to N bot
processes, and the only place orders are placed. This module is the run
itself (main) and the command line; the parts live beside it:
config, clocks, feed (EventHub), execution, recorder and fleet (the bots).

Each bar, master asks the broker for every watched symbol's closed 1m bars
since the last one it published (client.market.get_kbars) and publishes each
one as a Kbar. The broker decides which bars have closed -- the simulated
clock for ArenaX, the wall clock for a live broker -- so the same loop serves
a replay and a live run, and a bar is never published while it is still
forming. A minute in which a symbol did not trade has no bar, and nothing is
published for it.

Then it waits:

    await self.clock.sleep(BAR_INTERVAL_SEC)

`clock.sleep(60)` means "advance 60 seconds of MARKET time". How much real time
that costs is the clock's business, not the engine's. So the engine holds no
playback speed, no mode flag, and never calls the backend to set a time --
but the loop still reads like a loop that waits and goes round again.

Three clocks, same interface:

    RealtimeClock   60 market seconds = 60 real seconds. Touches no broker, so
                    every live broker shares it (sinopac / yuanta / cathay /
                    ArenaX real+paper). Runs today.

    ScaledClock     ArenaX keeps driving its own clock; we just sample it. Reads
                    playback_speed FROM THE SERVER so the two cannot disagree,
                    and sleeps to an absolute deadline so per-cycle work does
                    not silently thin the series. Runs today, no server change.

    ReplayClock     Single time authority: logical time is timestamps[cursor],
                    and it moves only when the engine sleeps. Nothing else
                    advances it, so no bar can be missed and two runs over the
                    same data are identical. The timestamps come from the
                    server's GET /api/v1/clock/timeline, because the bars
                    themselves stay hidden until the clock reaches them.

Pick one with CLOCK below.
"""
import argparse
import asyncio
import copy
import json
import logging
import os
import secrets
import signal
import sys
import uuid
from datetime import datetime
from pathlib import Path

import zmq.asyncio
from cjtrade.apps.CJTrade import protocol
from cjtrade.apps.CJTrade import status_api
from cjtrade.apps.CJTrade.clocks import build_clock
from cjtrade.apps.CJTrade.clocks import ReplayClock
from cjtrade.apps.CJTrade.config import arenax_port
from cjtrade.apps.CJTrade.config import assign_budgets
from cjtrade.apps.CJTrade.config import assign_holdings
from cjtrade.apps.CJTrade.config import bot_name
from cjtrade.apps.CJTrade.config import BOT_ROSTER
from cjtrade.apps.CJTrade.config import BotSpec
from cjtrade.apps.CJTrade.config import build_parser
from cjtrade.apps.CJTrade.config import load_config
from cjtrade.apps.CJTrade.config import load_roster
from cjtrade.apps.CJTrade.execution import ExecutionEngine
from cjtrade.apps.CJTrade.feed import EventHub
from cjtrade.apps.CJTrade.fleet import await_bots
from cjtrade.apps.CJTrade.fleet import BotRegistry
from cjtrade.apps.CJTrade.fleet import handle_bot_messages
from cjtrade.apps.CJTrade.fleet import publish_report
from cjtrade.apps.CJTrade.recorder import bot_results
from cjtrade.apps.CJTrade.recorder import print_run_report
from cjtrade.apps.CJTrade.recorder import RunRecorder
from cjtrade.apps.CJTrade.recorder import write_bot_results
from cjtrade.apps.CJTrade.signal_log import SignalLog
from cjtrade.apps.CJTrade.sub_account import RunAccounts
from cjtrade.apps.CJTrade.sub_account import SubAccount
from cjtrade.pkgs import paths
from cjtrade.pkgs.brokers.account_client import AccountClient
from cjtrade.pkgs.brokers.account_client import BrokerType
from cjtrade.pkgs.logger import at
from cjtrade.pkgs.logger import get_console
from cjtrade.pkgs.logger import get_logger
from cjtrade.pkgs.logger import set_market_clock
from cjtrade.pkgs.logger import setup_logging
from cjtrade.pkgs.models.cost import CostModel
from cjtrade.pkgs.risk import RiskGate
from cjtrade.pkgs.risk import RiskLimits

# ── Logging ───────────────────────────────────────────────────────────────────
log = get_logger("engine")
log_risk = get_logger("engine.risk")
log_report = get_logger("engine.report")
log_bots = get_logger("engine.bots")

# Two independent knobs, because the two kinds of noise have nothing to do with
# each other: LOG_LEVEL here, FEED_LOG_LEVEL in feed.py.
LOG_LEVEL = logging.DEBUG        # the engine's own chatter

# Which clock implementation to exercise. Deliberately NOT a form field: the
# form asks which ArenaX backend to run against (backtest / paper / demo), which
# is a question about the market being simulated. This is a question about the
# engine, and "replay" additionally needs a server that implements
# set_market_time, so it cannot be derived from the backend mode alone.
CLOCK = "replay"             # "scaled" | "replay" | "realtime"

# ── Risk limits ───────────────────────────────────────────────────────────────
# The master's own controls, not the broker's. Module constants rather than form
# fields because they are properties of this engine, not of the market being
# simulated. None switches a control off.
RISK_MAX_ORDERS_PER_BAR = 3      # a strategy firing more than this per bar is a bug
RISK_MAX_LOSS_PCT = 0.25         # equity down this far halts new orders
RISK_DUPLICATE_WINDOW_BARS = 3   # identical order within this many bars is refused

# Consecutive bars the account can be unreadable before the gate halts. In
# bars rather than seconds because the quantity that matters is how many bars
# the bots traded while the kill switch was blind.
ACCOUNT_READ_MAX_FAILURES = 5

# Closed 1m bars sent to each bot as history before the first bar (#78),
# a little over one session. --warmup-bars overrides; 0 starts cold.
WARMUP_BARS = 300
# ── Bot monitoring ────────────────────────────────────────────────────────────
# A bot reports once per bar, so silence is measured in bars here (the bot's own
# side measures it in seconds, because it cannot know the playback rate).
BOT_SILENT_BARS = 20             # no status for this many bars -> say so
BOT_STATUS_HISTORY = 500         # per-bar snapshots kept, across all bots
BOT_STATUS_EVERY = 500           # log a status line this often, with bars served
# Before bar 0: how long to wait for every spawned bot to prove it is
# subscribed. Under replay, after each bar: how long to wait for every bot to
# answer it before stepping on without the ones that did not.
BOT_HANDSHAKE_TIMEOUT_S = 30.0
BAR_BARRIER_TIMEOUT_S = 30.0

# Where the read-only status API listens. The host is not settable -- see
# status_api's module docstring. The port is, so two engines can coexist.
STATUS_PORT = int(os.environ.get("CJ_ENGINE_STATUS_PORT", status_api.DEFAULT_STATUS_PORT))


ctx = zmq.asyncio.Context()

# Printed once at start, so a run log shows where the engine's part begins.
ENGINE_BANNER = "\n".join([
    '   █████████        █████ ███████████                         █████             ██████████                      ███',
    '  ███▒▒▒▒▒███      ▒▒███ ▒█▒▒▒███▒▒▒█                        ▒▒███             ▒▒███▒▒▒▒▒█                     ▒▒▒',
    ' ███     ▒▒▒        ▒███ ▒   ▒███  ▒  ████████   ██████    ███████   ██████     ▒███  █ ▒  ████████    ███████ ████  ████████    ██████',
    '▒███                ▒███     ▒███    ▒▒███▒▒███ ▒▒▒▒▒███  ███▒▒███  ███▒▒███    ▒██████   ▒▒███▒▒███  ███▒▒███▒▒███ ▒▒███▒▒███  ███▒▒███',
    '▒███                ▒███     ▒███     ▒███ ▒▒▒   ███████ ▒███ ▒███ ▒███████     ▒███▒▒█    ▒███ ▒███ ▒███ ▒███ ▒███  ▒███ ▒███ ▒███████',
    '▒▒███     ███ ███   ▒███     ▒███     ▒███      ███▒▒███ ▒███ ▒███ ▒███▒▒▒      ▒███ ▒   █ ▒███ ▒███ ▒███ ▒███ ▒███  ▒███ ▒███ ▒███▒▒▒',
    ' ▒▒█████████ ▒▒████████      █████    █████    ▒▒████████▒▒████████▒▒██████     ██████████ ████ █████▒▒███████ █████ ████ █████▒▒██████',
    '  ▒▒▒▒▒▒▒▒▒   ▒▒▒▒▒▒▒▒      ▒▒▒▒▒    ▒▒▒▒▒      ▒▒▒▒▒▒▒▒  ▒▒▒▒▒▒▒▒  ▒▒▒▒▒▒     ▒▒▒▒▒▒▒▒▒▒ ▒▒▒▒ ▒▒▒▒▒  ▒▒▒▒▒███▒▒▒▒▒ ▒▒▒▒ ▒▒▒▒▒  ▒▒▒▒▒▒',
    '                                                                                                      ███ ▒███',
    '                                                                                                     ▒▒██████',
    '                                                                                                      ▒▒▒▒▒▒',
])


def server_costs(client: AccountClient, backend: str) -> CostModel:
    """The CostModel the server settles fills with, so the SubAccounts agree with it.

    A real backend settles at Sinopac's prices; the default model stands in.
    """
    if backend == "real" or client.control_plane is None:
        return CostModel()
    try:
        cfg = client.control_plane.get_config() or {}
        discount = (cfg.get("settings", {}).get("commission_discount") or {}).get("value")
    except Exception as e:
        log.warning("server cost settings unreadable (%s); using the default costs", e)
        return CostModel()
    return CostModel(commission_discount=float(discount)) if discount else CostModel()


async def main(args: argparse.Namespace | None = None):
    setup_logging(LOG_LEVEL)
    # Ask before binding anything: the form blocks on stdin, and there is no
    # point holding sockets or a broker session open while it waits.
    cfg = await asyncio.to_thread(load_config, args)
    if not cfg.symbols:
        log.error("no symbols: set a watch list in the form or pass "
                  "--watch-list=0050,2317")
        return

    clock_name = "realtime" if cfg.is_live else CLOCK
    log.info("broker=%s backend=%s clock=%s symbols=%s fund=%.0f days=%d",
             cfg.broker, cfg.backend_mode, clock_name, ",".join(cfg.symbols),
             cfg.initial_balance, cfg.duration_days)

    pub_socket = ctx.socket(zmq.PUB)
    pub_socket.bind(protocol.price_feed_address())
    pull_socket = ctx.socket(zmq.PULL)
    pull_socket.bind(protocol.order_intent_address())

    if cfg.broker != "arenax":
        # The engine drives a simulated exchange through ArenaX's control
        # plane; a live broker is reached through ArenaX's paper/real backend.
        log.error("--broker=%s is not supported; the engine runs on arenax "
                  "(use --backend=paper for live prices)", cfg.broker)
        return
    port = arenax_port(cfg.backend_mode)
    account_client = AccountClient(broker_type=BrokerType.ARENAX,
                                   arenax_port=port, api_key="testkey123")
    if not await asyncio.to_thread(account_client.connect):
        log.error("ArenaX broker conn failed (port %s), aborting", port)
        return

    # The run trades on whatever answers this port, so check what that is
    # before anything else: the backend --backend names, and which server
    # process it is. Every later request is bound to that process
    # (bind_instance), so if another arenaxd takes the port mid-run -- a
    # backtest swapped for a paper or real one included -- it refuses this
    # run's orders, cancels and reads. Done here, not in FinHub, so a run
    # started from the command line gets the same check.
    real = cfg.backend_mode == "real"
    try:
        identity = await asyncio.to_thread(account_client.broker_api.server_identity)
    except Exception as e:
        if real:
            log.error("ArenaX on port %s unreadable, aborting: %s", port, e)
            account_client.disconnect()
            return
        log.warning("ArenaX on port %s did not say who it is (%s); running "
                    "without the server check", port, e)
        identity = {}
    backend, server_instance = identity.get("backend"), identity.get("instance")
    if (backend or real) and backend != cfg.backend_mode:
        log.error("--backend=%s, but the server on port %s runs backend %r; "
                  "aborting", cfg.backend_mode, port, backend)
        account_client.disconnect()
        return
    if server_instance:
        account_client.broker_api.bind_instance(server_instance)
    elif real:
        # A daemon from before instance ids. Without one nothing can tell a
        # replacement from the server this run checked.
        log.error("the real server on port %s reports no instance id; restart "
                  "arenaxd with this version of CJTrade. Aborting", port)
        account_client.disconnect()
        return
    elif identity:
        log.warning("the server on port %s reports no instance id; restart it "
                    "to have this run bound to it", port)

    # Before spawning bots: ReplayClock does its kbar fetch and clock alignment
    # here, and there is no point feeding bots if that fails.
    try:
        clock = await asyncio.to_thread(build_clock, account_client, clock_name, cfg)
    except Exception as e:
        log.error("build %r clock failed: %s", clock_name, e)
        account_client.disconnect()
        return

    # Cash and holdings from ONE read, which must succeed: every later number
    # is measured from it, and drift is checked against it.
    try:
        # A copy: the client updates one state object in place on every read,
        # and drift is measured from this one.
        start = copy.deepcopy(await asyncio.to_thread(account_client.get_account_state))
    except Exception as e:
        log.error("account unreadable at start, aborting: %s", e)
        account_client.disconnect()
        return
    if cfg.backend_mode == "real":
        # Not all of a real account's cash is this run's: --fund is the most it
        # may use, and less cash than --fund makes the cash the limit.
        bot_balance = min(start.balance, cfg.initial_balance)
        log.info("real account holds %.0f cash and %d position(s); this run "
                 "may use %.0f", start.balance, len(start.positions), bot_balance)
    else:
        # The broker's balance, not --fund: the backend may hold something else.
        bot_balance = start.balance
        if abs(bot_balance - cfg.initial_balance) > 1e-6:
            log.warning("broker balance %.0f != requested fund=%.0f; the bots share "
                        "the broker's. Start arenaxd with --initial-balance=%.0f to "
                        "match", bot_balance, cfg.initial_balance, cfg.initial_balance)
    costs = await asyncio.to_thread(server_costs, account_client, cfg.backend_mode)
    # Stamped on every order the bots place, so the server tags this run's
    # fills with it and the end-of-run report can ask for exactly them.
    session_id = uuid.uuid4().hex
    bot_registry = BotRegistry(history=BOT_STATUS_HISTORY)
    # Wall clock, for the status API's uptime (not the form's wait).
    run_started_at = datetime.now()
    log.info("session %s", session_id)
    try:
        roster = load_roster(getattr(args, "roster", None)) or BOT_ROSTER
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        # Aborted rather than falling back: the default roster would be a
        # successful run of the wrong thing.
        log.error("--roster unreadable: %s", exc)
        account_client.disconnect()
        return
    if cfg.backend_mode == "real" and roster is BOT_ROSTER:
        # The built-in roster is a demo of the engine, not a choice anybody
        # made for a real account.
        log.error("--backend=real needs --roster: a real run trades only the "
                  "bots you name, never the built-in ones")
        account_client.disconnect()
        return
    specs = [BotSpec(*entry) for entry in roster]
    if roster is not BOT_ROSTER:
        log.info("roster from --roster: %s",
                 ", ".join(f"{s.bot_id}({s.symbol})" for s in specs))
    # A bot whose symbol nobody publishes would wait for bars and exit, which
    # looks like a crash; say so instead and leave it out.
    for spec in specs:
        if spec.symbol not in cfg.symbols:
            log.error("%s not started: its sym %s is not in the watch list "
                      "(%s), it would never get a bar", spec.bot_id, spec.symbol,
                      ",".join(cfg.symbols))
    starting = [s for s in specs if s.symbol in cfg.symbols]
    if not starting:
        log.error("no bots started, aborting: roster trades %s, none in the "
                  "watch list (%s)", ",".join(sorted({s.symbol for s in specs})),
                  ",".join(cfg.symbols))
        account_client.disconnect()
        return
    # One SubAccount per bot (#83). Budgets are split from what this run may
    # use, over the bots that start; a bot holds no shares unless assigned.
    try:
        budgets = assign_budgets(starting, bot_balance)
        holdings = assign_holdings(starting, {p.symbol: (p.quantity, p.avg_cost)
                                              for p in start.positions})
    except ValueError as exc:
        log.error("roster refused: %s", exc)
        account_client.disconnect()
        return
    accounts = RunAccounts(
        {s.bot_id: SubAccount(s.bot_id, budgets[s.bot_id], costs, holdings[s.bot_id])
         for s in starting},
        unallocated=bot_balance - sum(budgets.values()))
    run_start = sum(a.start_value for a in accounts.accounts.values()) + accounts.unallocated
    for spec in starting:
        assigned = holdings[spec.bot_id]
        log.info("%s SubAccount: budget %s%s", spec.bot_id, f"{budgets[spec.bot_id]:,.0f}",
                 "".join(f", {q} {sym} assigned" for sym, (q, _c) in assigned.items()))
    recorder = RunRecorder(
        session_id=session_id, initial_balance=run_start,
        journal_path=paths.reports_dir() / f"engine_{session_id[:8]}.equity.jsonl",
        accounts=accounts)
    signals = SignalLog(session_id, paths.reports_dir() / f"engine_{session_id[:8]}.signals.jsonl")
    procs: list[asyncio.subprocess.Process] = []
    # Each bot's secret for this run, checked on every order intent.
    bot_tokens: dict[str, str] = {}
    bots: list[str] = []
    bot_symbols: dict[str, str] = {}
    for spec in starting:
        # As a module, so the bot imports this package the same way the
        # engine does, from a checkout or an installed wheel alike. Its own
        # budget in argv, so it sizes against what it may spend.
        bot_tokens[spec.bot_id] = secrets.token_urlsafe(32)
        procs.append(await asyncio.create_subprocess_exec(
            sys.executable, '-u', '-m', f"{__package__}.{Path(spec.script).stem}",
            spec.bot_id, str(budgets[spec.bot_id]), session_id, spec.symbol, *spec.extra,
            env={**os.environ, protocol.BOT_TOKEN_ENV: bot_tokens[spec.bot_id],
                 protocol.BOT_HOLDINGS_ENV: protocol.encode_holdings(holdings[spec.bot_id])}))
        bots.append(spec.bot_id)
        bot_symbols[spec.bot_id] = spec.symbol
        log.info("spawned %s (%s, %s%s)", spec.bot_id, spec.script, spec.symbol,
                 f", {' '.join(spec.extra)}" if spec.extra else "")
    missing = await await_bots(pub_socket, pull_socket, bot_registry, bots,
                               BOT_HANDSHAKE_TIMEOUT_S)
    if missing:
        log.error("%s no answer within %.0fs: may miss the first bars, "
                  "replay not reproducible", ",".join(missing),
                  BOT_HANDSHAKE_TIMEOUT_S)
    # Bar 0: bots are spawned before the hub exists, so no bar has been served.
    bot_registry.expect(bots, 0)
    # The gate keeps the run-level controls; each bot's budget is its SubAccount.
    gate = RiskGate(
        RiskLimits(
            max_orders_per_bar=RISK_MAX_ORDERS_PER_BAR,
            max_loss_pct=RISK_MAX_LOSS_PCT,
            duplicate_window_bars=RISK_DUPLICATE_WINDOW_BARS,
        ),
        initial_equity=run_start,
    )
    log_risk.info("max %d order(s)/bar, halt at -%s of %s, duplicate window %d "
                  "bar(s)", RISK_MAX_ORDERS_PER_BAR, f"{RISK_MAX_LOSS_PCT:.0%}",
                  f"{run_start:,.0f}", RISK_DUPLICATE_WINDOW_BARS)
    engine = ExecutionEngine(account_client, accounts, gate=gate)

    async def stop_bot(bot_id: str, reason: str) -> dict:
        """Stop one bot without ending the run. The engine's only write path.

        Three things have to happen, in this order:

        1. Mark it stopped, BEFORE the command goes out. A status report
           already in flight would otherwise arrive and clear the mark.
        2. Tell the bot, on its own topic. It leaves its loop through the same
           shutdown path as any other exit, so on_end runs and its final state
           is still reported.
        3. Cancel its resting orders. Once the bot is gone nothing mirrors the
           reports, so an order that fills later would move the account with no
           strategy aware of it.

        Two things deliberately do NOT happen:

        * The position is not flattened. Stopping a strategy and liquidating
          what it holds are different decisions, and the second one sells at
          whatever price happens to be there. Whoever wants that has to ask
          for it.
        * The other bots' budgets are not widened: the stopped bot keeps its
          SubAccount, cash and shares included.
        """
        if bot_id not in bots:
            return {"ok": False,
                    "error": f"no bot {bot_id!r} in this run",
                    "bots": list(bots)}

        if bot_registry.is_stopped(bot_id):
            # Idempotent: pressing it twice is the same as pressing it once,
            # which matters because the first press may have looked like it
            # did nothing while the bot finished its bar.
            return {"ok": True, "bot_id": bot_id, "already_stopped": True,
                    "reason": bot_registry.stop_reason(bot_id),
                    "orders_unresolved": engine.open_order_ids(bot_id)}

        bot_registry.mark_stopped(bot_id, reason)
        # No new orders from it, and wait for any already on their way: the
        # cancel pass below only sees orders the broker has answered for.
        engine.fence(bot_id)
        if not await engine.drain(bot_id):
            log.error("%s: a placement did not come back before its orders were "
                      "cancelled; check the broker", bot_id, extra=at(hub.market_time))
        await pub_socket.send_multipart([
            bot_id.encode('utf-8'),
            protocol.encode(protocol.BotCommand(
                bot_id=bot_id, action=protocol.BOT_STOP, reason=reason,
                sent_at=datetime.now())),
        ])

        cancelled: list[str] = []
        try:
            for report in await engine.cancel_open_orders(
                    hub.market_time, reason=f"{bot_id} stopped: {reason}",
                    only_bot=bot_id):
                await publish_report(pub_socket, report, signals)
                cancelled.append(report.event.order_id)
        except Exception as e:
            # Said loudly and not raised: the bot is already stopping, and the
            # worst outcome here is a resting order nobody is watching, which
            # the operator needs to know about rather than see as a 500.
            log.error("%s stopped, but cancel of its resting orders failed; "
                      "still live at broker: %s", bot_id, e, extra=at(hub.market_time))

        asyncio.create_task(_reap_bot(bot_id))
        log.warning("%s stopped on req: %s (%d resting order(s) cancelled, "
                    "position kept)", bot_id, reason,
                    len(cancelled), extra=at(hub.market_time))
        # Orders a cancel could not settle are still live: the stop is done,
        # the cleanup is not, and whoever pressed it needs to know which.
        unresolved = engine.open_order_ids(bot_id)
        return {"ok": True, "bot_id": bot_id, "reason": reason,
                "orders_cancelled": cancelled, "orders_unresolved": unresolved,
                "position_flattened": False}

    async def _reap_bot(bot_id: str, grace_s: float = 10.0) -> None:
        """Make sure a stopped bot's process actually goes away.

        A bot wedged inside its own strategy -- an infinite loop in on_bar, say
        -- never reads the socket and so never sees the command. Signalling it
        is the only thing left. Bounded by `grace_s` and then escalated,
        because a stop that silently does not stop is worse than a kill.
        """
        try:
            proc = procs[bots.index(bot_id)]
        except (ValueError, IndexError):
            return
        try:
            await asyncio.wait_for(proc.wait(), timeout=grace_s)
            return
        except asyncio.TimeoutError:
            pass
        log.warning("%s not exited %.0fs after stop, sending SIGTERM",
                    bot_id, grace_s)
        try:
            proc.terminate()
            await asyncio.wait_for(proc.wait(), timeout=grace_s)
        except asyncio.TimeoutError:
            log.error("%s ignored SIGTERM, killing it", bot_id)
            try:
                proc.kill()
            except Exception:
                pass
        except Exception:
            pass

    # Consecutive failed account reads. Lives out here so report_resolved_orders
    # can keep a count across bars.
    account_read_failures = 0
    last_drift: list[str] = []

    async def report_resolved_orders(as_of: datetime | None) -> None:
        """Tell each bot about any of its resting orders that just resolved,
        then let the risk gate see the bar.

        Expect one bar of latency on fills: an order placed while handling bar
        t is only checked for a fill over (t, t+1], so the earliest it can be
        reported is the end of bar t+1. That is the market's behaviour, not an
        artefact -- a fill cannot be observed before the prices that caused it.
        """
        for report in await engine.poll_open_orders(as_of):
            await publish_report(pub_socket, report, signals)

        gate.start_bar(hub.bars)

        # -1 for a symbol with no bar yet: a bot that answered the startup
        # handshake reports seq -1 and is caught up.
        bot_registry.excuse_caught_up(
            {b: hub.seq_of(sym) for b, sym in bot_symbols.items()}, hub.bars)
        for bot_id in bot_registry.newly_silent(hub.bars, BOT_SILENT_BARS):
            log.error("%s silent for %d bars (exited, stalled or on another "
                      "engine); its orders are stale", bot_id,
                      BOT_SILENT_BARS, extra=at(as_of))
        if hub.bars % BOT_STATUS_EVERY == 0:
            for bot_id in bots:
                log_bots.info("%s", bot_registry.summary_line(bot_id), extra=at(as_of))

        # Guarded, because this used to be the most fragile line in the engine:
        # a single unanswered read ended the run. The broker going away for one
        # bar raised out of here, out of _reload_loop, out of main(), and the
        # whole run's equity curve went with it. Verified by killing the server
        # mid-run -- it died on `account_summary().get("balance")`.
        #
        # A failure is skipped rather than retried: the next bar is one more
        # attempt, sixty market seconds later, and a tight retry loop inside a
        # bar would just hold the loop while the server is down.
        nonlocal account_read_failures
        try:
            # Live runs only: under replay the bound requests already refuse
            # a replacement, and a /health per replayed bar would slow it.
            if server_instance and cfg.is_live:
                now_serving = (await asyncio.to_thread(
                    account_client.broker_api.server_identity)).get("instance")
                if now_serving != server_instance and not gate.halted:
                    gate.halt(f"the ArenaX server on port {port} is not the one "
                              f"this run started on — refusing new orders")
                    log_risk.error("KILL SWITCH: %s", gate.halt_reason, extra=at(as_of))
            state = await asyncio.to_thread(account_client.get_account_state)
        except Exception as e:
            account_read_failures += 1
            log.warning("account read failed on bar %d (%d in a row): %s",
                        hub.bars, account_read_failures, e, extra=at(as_of))
            # Counted in bars, not seconds, because what the number measures is
            # how many bars the bots have traded with nobody watching the
            # account -- and bars are what they trade on.
            if account_read_failures >= ACCOUNT_READ_MAX_FAILURES and not gate.halted:
                # Halt rather than carry on. The kill switch is the only thing
                # standing between a losing strategy and the whole account, and
                # it cannot see anything without this read. Refusing new orders
                # while blind is the conservative failure, and it is visible in
                # /status instead of being a gap in a log.
                gate.halt(f"the account has been unreadable for "
                          f"{account_read_failures} bars — refusing new orders "
                          f"until it can be seen again")
                log_risk.error("KILL SWITCH: %s", gate.halt_reason, extra=at(as_of))
                for report in await engine.cancel_open_orders(as_of, "account unreadable"):
                    await publish_report(pub_socket, report, signals)
            return
        if account_read_failures:
            log.info("account readable again after %d bar(s)", account_read_failures, extra=at(as_of))
            account_read_failures = 0

        equity = accounts.equity(state)
        if cfg.backend_mode != "real":
            # Nothing but this run trades a simulated account, so the broker
            # and the SubAccounts must move together. Said when it changes.
            nonlocal last_drift
            drift = accounts.drift(start, state)
            if drift != last_drift:
                if drift:
                    log_risk.error("SubAccounts disagree with the broker: %s",
                                   "; ".join(drift), extra=at(as_of))
                else:
                    log_risk.info("SubAccounts agree with the broker again", extra=at(as_of))
                last_drift = drift
        # Record before the gate looks at it: a bar that trips the kill switch
        # is the most interesting point on the curve, so it has to be on it.
        recorder.observe(as_of, equity)
        tripped = gate.observe_equity(equity)
        if tripped:
            # A halt that leaves working orders out there is not a halt, so pull
            # them before refusing anything new.
            log_risk.error("KILL SWITCH: %s", tripped, extra=at(as_of))
            for report in await engine.cancel_open_orders(as_of, "risk halt"):
                await publish_report(pub_socket, report, signals)

    # Replay only: after each bar, wait for every bot to answer it before the
    # clock moves. A bot sends its orders for a bar and then its BotStatus on
    # one PUSH socket, which keeps them in order, and handle_bot_messages
    # executes each intent before it reads the next message. So once a bot's
    # status for this bar is recorded, its orders for this bar have been
    # placed at this bar's market time. Without the wait they landed on a
    # later bar whenever the bot was slower than the stepping, which made
    # two --speed=0 runs disagree about orders and fills.
    unresponsive: set[str] = set()

    async def wait_for_bots(published: dict[str, int]) -> None:
        wanted = {b: published[sym] for b, sym in bot_symbols.items()
                  if sym in published and b not in unresponsive}
        answered = await bot_registry.wait_for(
            lambda: not bot_registry.behind(wanted), BAR_BARRIER_TIMEOUT_S)
        if answered:
            return
        late = bot_registry.behind(wanted)
        unresponsive.update(late)
        log.error("%s no answer to bar %d within %.0fs; no longer waited "
                  "for, replay not reproducible", ",".join(late), hub.bars, BAR_BARRIER_TIMEOUT_S, extra=at(hub.market_time))

    # Only the live path consults the trading session. Under replay the bars
    # themselves came from real sessions, so there is nothing to gate and the
    # check would only cost a round trip per bar.
    hub = EventHub(account_client=account_client, clock=clock,
                   on_bar_end=report_resolved_orders,
                   session_check=(account_client.is_market_open
                                  if cfg.is_live else None),
                   after_publish=(wait_for_bots
                                  if isinstance(clock, ReplayClock) else None))
    for s in cfg.symbols:
        hub.subscribe_price_feed(s)

    asyncio.create_task(handle_bot_messages(pull_socket, pub_socket, engine,
                                            bot_registry, hub, bot_tokens, signals))

    # Read-only HTTP view of the run, loopback only — see status_api's module
    # docstring for why it is HTTP, why nothing here renders, and what the
    # security posture is. Started last, so everything it reads already exists.
    #
    # A real run's equity, P&L and exposure are a real account's, and reads
    # are open on loopback unless a token is set. So a real run serves them
    # only behind one: FinHub always sets it; started by hand, set
    # CJ_ENGINE_CONTROL_TOKEN to get the status API.
    # Stripped, as status_api reads it: a whitespace-only token would start
    # the listener with reads open.
    if cfg.backend_mode == "real" and not os.environ.get(status_api.CONTROL_TOKEN_ENV, "").strip():
        log.info("status API off for this real run: set %s to serve it, "
                 "token-gated", status_api.CONTROL_TOKEN_ENV)
        status_runner = None
    else:
        status_runner = await status_api.start(
            status_api.EngineView(
                session_id=session_id, started_at=run_started_at, cfg=cfg,
                clock_name=clock_name, clock=clock, hub=hub, recorder=recorder,
                registry=bot_registry, gate=gate, account_client=account_client,
                bots=bots, accounts=accounts, bot_symbols=bot_symbols,
                bot_names={s.bot_id: bot_name(s) for s in starting},
                stop_bot=stop_bot, signals=signals,
            ),
            STATUS_PORT,
        )

    # SIGTERM -- how FinHub's Stop and most process managers end a process --
    # would otherwise kill it outright and skip the teardown below, leaving
    # resting orders live at the broker. Cancelling the main task turns it
    # into the same path a finished run or Ctrl-C takes.
    stopping = asyncio.current_task()
    try:
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stopping.cancel)
    except (NotImplementedError, RuntimeError, ValueError):
        pass        # Windows, or not the main thread: no handler to install

    warmup = getattr(args, "warmup_bars", None)
    travels = isinstance(clock, ReplayClock)
    if travels:
        # The last line on the wall clock; from here every line is market time.
        log.info("Let's take the time machine back to %s 🚀", f"{clock.now:%Y-%m-%d %H:%M}")
        set_market_clock(clock.now)
    await hub.publish_history(pub_socket, WARMUP_BARS if warmup is None else warmup)
    try:
        await hub.start(pub_socket)
    except asyncio.CancelledError:
        log.info("stop requested; cancelling resting orders before exiting")
    finally:
        if travels:
            log.info("Back to the present 🕰️")
            set_market_clock(None)
        # First, so a poller cannot catch the engine half dismantled: what
        # follows cancels orders and kills the bots, and a /status answered
        # mid-teardown would describe a run that no longer exists.
        if status_runner is not None:
            await status_runner.cleanup()

        # Before anything else: the broker still holds whatever was resting,
        # and it outlives this process. Fence first and wait for placements
        # already on their way, or one that lands after the cancel pass is
        # left live with nobody tracking it.
        engine.fence()
        if not await engine.drain():
            log.error("a placement did not come back before shutdown; it may be "
                      "live at the broker", extra=at(hub.market_time))
        try:
            for report in await engine.cancel_open_orders(hub.market_time):
                await publish_report(pub_socket, report, signals)
        except Exception as e:
            log.error("shutdown cancel failed, orders may be live at "
                      "broker: %s", e, extra=at(hub.market_time))

        log.info("terminating all bots")
        for proc in procs:
            # Each in its own try: one bot that is already gone must not stop
            # the others being reaped, or they outlive master and go on
            # trading against a mirror nobody updates.
            try:
                proc.terminate()
                await proc.wait()
            except Exception:
                pass

        # What each bot last said. Worth printing even on a clean run: a bot
        # whose last word was 400 bars ago stopped reporting while master kept
        # going, and the fill count alone would not show that.
        for bot_id in bots:
            log_bots.info("%s", bot_registry.summary_line(bot_id))
        # Each bot's own result, kept after the run (#83's SubAccounts).
        try:
            write_bot_results(session_id, bot_results(
                accounts, bot_registry.latest, {s.bot_id: bot_name(s) for s in starting},
                bot_symbols, dict(getattr(bot_registry, "stopped", {}) or {})))
        except Exception as e:
            log_report.error("per-bot results failed: %s", e)
        log.info("engine terminated")

        # After the bots are gone so the report is not interleaved with their
        # output, and before disconnect() because the fills are a server read.
        try:
            result = await asyncio.to_thread(recorder.build_result, account_client)
            if result is not None:
                print_run_report(result)
        except Exception as e:
            log_report.error("run report build failed: %s", e)

        # After the cancel pass and the report, so nothing of the run can
        # fill or expire on the clock once it runs on its own again.
        try:
            await asyncio.to_thread(clock.release)
        except Exception as e:
            log.warning("server clock not handed back, it stays frozen: %s", e)

        # After the report, so a failure above still leaves the journal intact
        # on disk rather than half-flushed.
        recorder.close()
        signals.close()
        account_client.disconnect()


def cli(argv=None) -> None:
    """The ``cjtrade`` command.

    The command line is parsed first, so --help and an unknown or misspelt
    option answer at once: the form used to ignore both and start prompting.
    """
    args = build_parser().parse_args(argv)
    get_console("engine").info(ENGINE_BANNER)
    try:
        asyncio.run(main(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    cli()
