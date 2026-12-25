"""Master's side of the bots: their registry, handshake and order intents.

Usage::

    registry = BotRegistry(history=500)
    missing = await await_bots(pub_socket, pull_socket, registry, bots, timeout)
"""
import asyncio
import hmac
from collections import deque
from datetime import datetime

from cjtrade.apps.CJTrade import protocol
from cjtrade.apps.CJTrade.execution import ExecutionEngine
from cjtrade.apps.CJTrade.feed import EventHub
from cjtrade.apps.CJTrade.protocol import OrderIntent
from cjtrade.apps.CJTrade.protocol import OrderReport
from cjtrade.apps.CJTrade.signal_log import SignalLog
from cjtrade.pkgs.logger import at
from cjtrade.pkgs.logger import get_logger

# ── Logging ───────────────────────────────────────────────────────────────────
log = get_logger("engine")
log_risk = get_logger("engine.risk")

async def publish_report(pub_socket, report: OrderReport,
                         signals: SignalLog | None = None) -> None:
    """Send an OrderReport to its bot. Topic is the bot id."""
    ev = report.event
    if signals is not None:
        signals.reported(report)
    log.info("%s %s %s x%d/%d px=%s for %s (%s) balance=%.0f",
             ev.new_status.value, ev.action.value,
             ev.symbol, ev.filled_quantity, ev.quantity, ev.price,
             report.bot_id, ev.message, report.balance, extra=at(ev.timestamp))
    await pub_socket.send_multipart(
        [report.bot_id.encode('utf-8'), protocol.encode(report)]
    )


class BotRegistry:
    """What master knows about each bot, and how recently it said so.

    Master is the only process that talks to every bot, so this is the only
    place a view of "all bots" can exist. It is also how a dead or wandering
    bot gets noticed: a bot that stops reporting has either exited or is
    talking to a different master, and either way its orders should not be
    trusted.

    History is bounded. A year-long replay is ~64,000 bars per bot, and the
    point of keeping any history at all is to answer "what was it doing just
    before that", not to accumulate the run.
    """

    def __init__(self, history: int = 500):
        self._latest: dict[str, protocol.BotStatus] = {}
        self._heard_at_bar: dict[str, int] = {}
        self._reported_silent: set[str] = set()
        # Bots master told to stop, and why. They stay in `latest` and in the
        # status API's bot list: a bot that was switched off should still show
        # its last state and say that it was switched off, not disappear and
        # not be reported as stalled.
        self._stopped: dict[str, str] = {}
        self.history: deque = deque(maxlen=history)
        # The last PriceUpdate.seq each bot has reported, and a wake-up for
        # anything waiting on one. See wait_for().
        self._seq: dict[str, int] = {}
        self._changed = asyncio.Event()

    def expect(self, bot_ids: list[str], engine_bar: int) -> None:
        """Start the silence clock for bots that have been spawned.

        Without this, silence is only ever noticed for a bot that reported at
        least once, so the case this is most meant to catch -- a bot that dies
        during startup, before its first bar -- would pass unremarked.
        """
        for bot_id in bot_ids:
            self._heard_at_bar.setdefault(bot_id, engine_bar)

    def record(self, status: protocol.BotStatus, engine_bar: int) -> None:
        self._latest[status.bot_id] = status
        self._heard_at_bar[status.bot_id] = engine_bar
        self._reported_silent.discard(status.bot_id)
        self._seq[status.bot_id] = status.seq
        # A startup handshake carries no bar, so it is not part of the run.
        if status.market_time is not None:
            self.history.append(status)
        self._changed.set()

    def heard_from(self) -> set[str]:
        return set(self._seq)

    def behind(self, wanted: dict[str, int]) -> list[str]:
        """Bots that have not yet reported the seq `wanted` asks of them."""
        return [b for b, seq in wanted.items()
                if b not in self._stopped and self._seq.get(b, -2) < seq]

    def excuse_caught_up(self, wanted: dict[str, int], engine_bar: int) -> None:
        """Count bots that have answered every bar they were sent as heard from.

        A bot only reports when its symbol has a bar, and a symbol that does
        not trade for a while has none. That bot is waiting, not silent, so
        it must not trip newly_silent. A bot that never answered at all is
        still behind (its seq is unknown) and stays on the clock.
        """
        for bot_id, seq in wanted.items():
            if not self.behind({bot_id: seq}):
                self._heard_at_bar[bot_id] = engine_bar

    async def wait_for(self, done, timeout: float) -> bool:
        """Wait until done() is true or `timeout` seconds pass.

        record() runs on the same event loop, so checking done() after
        clearing the event cannot miss a report that arrives in between.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while not done():
            remaining = deadline - loop.time()
            if remaining <= 0:
                return False
            self._changed.clear()
            if done():
                return True
            try:
                await asyncio.wait_for(self._changed.wait(), remaining)
            except asyncio.TimeoutError:
                return done()
        return True

    @property
    def latest(self) -> dict[str, protocol.BotStatus]:
        return dict(self._latest)

    def mark_stopped(self, bot_id: str, reason: str) -> None:
        """Record that this bot was told to stop, so its silence is expected."""
        self._stopped[bot_id] = reason

    def is_stopped(self, bot_id: str) -> bool:
        return bot_id in self._stopped

    def stop_reason(self, bot_id: str) -> str | None:
        return self._stopped.get(bot_id)

    @property
    def stopped(self) -> dict[str, str]:
        return dict(self._stopped)

    def newly_silent(self, engine_bar: int, max_silent_bars: int) -> list[str]:
        """Bots that have gone quiet, each reported once rather than per bar.

        A bot master stopped on purpose is not silent in the sense this is
        looking for. Without the exclusion, switching one off would log "it has
        exited, stalled, or is listening to another master. Its orders are
        stale." once per run -- an alarm about the thing the operator just
        asked for, which is how people learn to ignore alarms.
        """
        out = []
        for bot_id, bar in self._heard_at_bar.items():
            if (engine_bar - bar < max_silent_bars
                    or bot_id in self._reported_silent
                    or bot_id in self._stopped):
                continue
            self._reported_silent.add(bot_id)
            out.append(bot_id)
        return out

    def summary_line(self, bot_id: str) -> str:
        s = self._latest.get(bot_id)
        if s is None:
            return f"{bot_id}: nothing heard yet"
        mon = s.monitors or {}
        keys = ("regime", "volatility", "lower_touches", "upper_touches",
                "mid_crossings", "signals_emitted")
        shown = "  ".join(f"{k}={mon[k]}" for k in keys if k in mon)
        inflight = ",".join(f"{k}:{v}" for k, v in (s.inflight or {}).items())
        return (f"{bot_id}: bar {s.bar_index} dropped={s.bars_dropped} "
                f"balance={s.balance:.0f}"
                + (f" inflight[{inflight}]" if inflight else "")
                + (f"  {shown}" if shown else "")
                + (f"\n{' ' * 10}why: {mon['last_decision']}"
                   if "last_decision" in mon else ""))


async def await_bots(pub_socket, pull_socket, registry: "BotRegistry",
                     bot_ids: list[str], timeout: float) -> list[str]:
    """Wait for every bot to hear the feed, before any bar is published.

    PUB/SUB drops what is published before a subscriber has joined, so a
    bot slower to start than a fixed sleep missed the first bars with
    nothing to show for it. Master publishes FEED_SYNC_REASON until every
    bot has answered with a BotStatus. Returns the bots that never did.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    waiting = set(bot_ids)
    while waiting and loop.time() < deadline:
        await pub_socket.send_multipart([
            protocol.FEED_STATUS_TOPIC.encode('utf-8'),
            protocol.encode(protocol.FeedStatus(
                market_open=True, reason=protocol.FEED_SYNC_REASON,
                bars_served=0, sent_at=datetime.now())),
        ])
        # Read the intent socket directly: the message loop has not started,
        # and before bar 0 a bot has nothing else to send.
        while await pull_socket.poll(timeout=100):
            msg = protocol.decode(await pull_socket.recv())
            if isinstance(msg, protocol.BotStatus):
                registry.record(msg, 0)
                waiting.discard(msg.bot_id)
            else:
                log.warning("ignoring %s from a bot before the first bar",
                            type(msg).__name__)
    if not waiting:
        log.info("all %d bot(s) listening", len(bot_ids))
    return sorted(waiting)


def _intent_is_authentic(msg: OrderIntent, tokens: dict[str, str]) -> bool:
    """Is `msg` from the bot it names: a bot this run spawned, with its token?

    Both checks, in this order. Comparing first would let a bot_id nobody
    spawned through with an empty token, since a missing entry and an empty
    token are both "".
    """
    expected = tokens.get(msg.bot_id)
    if not expected or not msg.token:
        return False
    return hmac.compare_digest(msg.token, expected)


async def handle_bot_messages(pull_socket, pub_socket, engine: ExecutionEngine,
                              registry: BotRegistry, hub: "EventHub",
                              tokens: dict[str, str] | None = None,
                              signals: SignalLog | None = None):
    """The one reader of the PULL socket. Two message types arrive on it.

    Was handle_orders: bots now also report their own state, and it comes up
    the same socket because the alternative -- a listener per bot -- is N ports
    to secure for data master needs anyway.
    """
    log.info("bot msg loop started")
    while True:
        try:
            msg = protocol.decode(await pull_socket.recv())
            if isinstance(msg, protocol.BotStatus):
                registry.record(msg, hub.bars)
                if signals is not None and (tokens is None or msg.bot_id in tokens):
                    for signal in msg.not_sent:
                        signals.not_sent(msg.bot_id, signal, msg.market_time)
                continue
            if isinstance(msg, OrderIntent):
                # Only from a bot this run spawned: the socket is loopback but
                # open to every local process, and an intent with a known
                # bot_id would otherwise trade as that bot.
                if tokens is not None and not _intent_is_authentic(msg, tokens):
                    log_risk.warning("dropped an order intent claiming to be %s: "
                                     "it does not carry that bot's token",
                                     msg.bot_id, extra=at(hub.market_time))
                    continue
                if signals is not None:
                    signals.sent(msg)
                await publish_report(pub_socket, await engine.execute(msg), signals)
                continue
            log.warning("ignoring unexpected msg %s on intent socket",
                        type(msg).__name__, extra=at(hub.market_time))
        except Exception as e:
            log.info("bot msg handling failed: %s", e, extra=at(hub.market_time))
