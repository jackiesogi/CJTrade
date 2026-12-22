"""EventHub: publishes each closed bar to the bots and runs the bar loop.

Usage::

    hub = EventHub(client, clock, on_bar_end=..., after_publish=...)
    await hub.start(pub_socket, symbols)
"""
import asyncio
import logging
import random
import time
from datetime import datetime
from datetime import timedelta
from typing import Awaitable
from typing import Callable

from cjtrade.apps.CJTrade import protocol
from cjtrade.apps.CJTrade.clocks import BAR_INTERVAL_SEC
from cjtrade.apps.CJTrade.protocol import PriceUpdate
from cjtrade.pkgs.brokers.account_client import AccountClient
from cjtrade.pkgs.logger import at
from cjtrade.pkgs.logger import get_logger
from cjtrade.pkgs.logger import set_market_clock
from cjtrade.pkgs.models.kbar import Kbar

# ── Logging ───────────────────────────────────────────────────────────────────
log = get_logger("engine")

# The per-bar feed has its own logger so it can be muted on its own.
FEED_LOG_LEVEL = logging.DEBUG   # one line per symbol per bar; raise to INFO to mute
log_feed = get_logger("engine.feed")
log_feed.setLevel(FEED_LOG_LEVEL)

# A session is 270 1m bars (09:01-13:30).
SESSION_BARS = 270


def history_days(count: int) -> int:
    """Calendar days to ask for so `count` bars are covered across weekends and holidays."""
    sessions = -(-count // SESSION_BARS)
    return sessions * 7 // 5 + 7


class EventHub:
    def __init__(self, account_client: AccountClient, clock,
                 on_bar_end: Callable[[datetime | None], Awaitable[None]] | None = None,
                 session_check: Callable[[], bool] | None = None,
                 after_publish: Callable[[dict[str, int]], Awaitable[None]] | None = None):
        self.client = account_client
        self.clock = clock
        # Asked once per bar, on the live path only: "is the market open?".
        #
        # None means publish every bar, which is what replay wants and what
        # this used to do unconditionally. That mattered: a replay's bars come
        # from real trading sessions, so they are all inside market hours
        # anyway, and consulting the broker would add a fifth HTTP round trip
        # to a loop that already makes four per bar.
        #
        # It is a callable rather than a mode flag because the engine owns no
        # clock and makes no time judgements -- the broker is asked, and which
        # broker it is does not appear here.
        self.session_check = session_check
        self._market_closed = False
        self.watch_list = set()
        self.pub_socket = None
        self._last_price: dict[str, float] = {}
        self._seq: dict[str, int] = {}
        # Timestamp of the last bar published per symbol. The next request
        # starts after it, so a bar that arrives late is published one round
        # later rather than lost, and none is published twice.
        self._last_bar: dict[str, datetime] = {}
        self.bars = 0
        # Called once per bar, after every symbol has been published and before
        # the clock moves. The hub does not know or care what it does; it exists
        # so order-status polling happens at a point where the server's market
        # time still matches the bar the bots were just given.
        self.on_bar_end = on_bar_end
        # Called once per bar right after the publish, with each symbol's seq.
        # Replay uses it to wait until every bot has answered the bar, so the
        # bots' orders are placed before the clock moves and not whenever
        # their process happens to get scheduled. None on the live path,
        # where the market does not wait for anyone.
        self.after_publish = after_publish
        # Market time of the most recent bar, for anything that needs to stamp
        # an event with "now" without owning a clock.
        self.market_time: datetime | None = None

    async def _broadcast(self, bar: Kbar):
        self._seq[bar.symbol] = self._seq.get(bar.symbol, -1) + 1
        update = PriceUpdate(seq=self._seq[bar.symbol], bar=bar)
        await self.pub_socket.send_multipart(
            [bar.symbol.encode('utf-8'), protocol.encode(update)]
        )
        log_feed.debug("%s O=%s H=%s L=%s C=%s V=%s seq=%d",
                       bar.symbol, bar.open,
                       bar.high, bar.low, bar.close, bar.volume, update.seq, extra=at(bar.timestamp))

    def _market_now(self) -> datetime:
        """Market time this round. The replay clock's own when it has one.

        Otherwise the broker's: a scaled ArenaX clock runs on its own, and a
        live broker answers with the wall clock. One round trip per bar.
        """
        now = getattr(self.clock, "now", None)
        if isinstance(now, datetime):
            return now
        if self.client is None:
            return datetime.now()
        return self.client.get_market_time()["mock_current_time"]

    def _new_bars(self, symbol: str, now: datetime) -> list[Kbar]:
        """The symbol's closed 1m bars after the last one published.

        The window ends past `now` on purpose: which bars have closed is the
        broker's call (MarketData.get_kbars returns closed bars only), so the
        engine never needs to agree with the broker to the second. On the
        first round it reaches back just under one bar, so the run starts
        with the bar that closed at `now` and not with the day's history.
        """
        if self.client is None:
            return [self._bar_mock(symbol, now)]
        last = self._last_bar.get(symbol)
        start = (last + timedelta(seconds=1) if last is not None
                 else now - timedelta(seconds=BAR_INTERVAL_SEC - 1))
        bars = self.client.market.get_kbars(
            symbol, start, now + timedelta(seconds=BAR_INTERVAL_SEC), "1m")
        return [b for b in bars if last is None or b.timestamp > last]

    def _history_bars(self, symbol: str, now: datetime, count: int) -> list[Kbar]:
        """The last `count` closed 1m bars before the first one the loop publishes."""
        end = now - timedelta(seconds=BAR_INTERVAL_SEC - 1)   # where _new_bars starts
        start = end - timedelta(days=history_days(count))
        bars = self.client.market.get_kbars(symbol, start, end, "1m")
        return [b for b in bars if b.timestamp < end][-count:]

    async def publish_history(self, pub_socket, count: int) -> dict[str, int]:
        """Send each watched symbol's recent bars as a PriceHistory, before bar 0.

        Best effort: a source that has nothing (an offline file that starts at
        the replay's first day) or fails means that symbol starts cold.
        Returns how many bars each symbol got.
        """
        self.pub_socket = pub_socket
        sent: dict[str, int] = {}
        if count <= 0 or self.client is None:
            return sent
        try:
            now = await asyncio.to_thread(self._market_now)
        except Exception as e:
            log.warning("warm-up skipped, market time unreadable: %s", e)
            return sent
        for symbol in sorted(self.watch_list):
            try:
                bars = await asyncio.to_thread(self._history_bars, symbol, now, count)
            except Exception as e:
                log.warning("warm-up %s: no history (%s), starting cold",
                            symbol, e, extra=at(now))
                bars = []
            await self.pub_socket.send_multipart([
                symbol.encode('utf-8'),
                protocol.encode(protocol.PriceHistory(symbol=symbol, bars=bars))])
            sent[symbol] = len(bars)
            if bars:
                log.info("warm-up %s: %d bar(s) %s .. %s", symbol, len(bars), f"{bars[0].timestamp:%Y-%m-%d %H:%M}",
                         f"{bars[-1].timestamp:%Y-%m-%d %H:%M}", extra=at(now))
        return sent

    def _bar_mock(self, symbol: str, now: datetime) -> Kbar:
        # Unseeded — fine for eyeballing the plumbing, but don't build a
        # reproducibility baseline on this path.
        prev = self._last_price.get(symbol, 100.0)
        price = round(max(50.0, min(200.0, prev + random.gauss(0, 1.2))), 2)
        self._last_price[symbol] = price
        return Kbar(timestamp=now.replace(second=0, microsecond=0), open=prev,
                    high=max(prev, price), low=min(prev, price), close=price,
                    volume=0, symbol=symbol)

    async def _reload_loop(self):
        """Publish every watched symbol's new closed bars, wait one bar, repeat.

        `self.clock.sleep(60)` waits 60 seconds of MARKET time. Under
        RealtimeClock that is 60 real seconds; under ScaledClock it is
        60/speed; under ReplayClock it costs nothing at all and just steps to
        the next bar. Same line either way -- that is the only reason this loop
        needs no mode branch.
        """
        started = time.monotonic()
        while not self.clock.finished:
            # Read before _market_is_open(), which clears it on the flip.
            was_closed = self._market_closed
            if not await self._market_is_open():
                # Hold the feed. Nothing downstream has a session of its own:
                # when the feed was snapshots the hub published one every 60s
                # around the clock, so a bot spent the night running on_bar
                # against the broker's cached closing snapshot -- the same
                # price, repeated, which a strategy reads as a real series and
                # can signal on. A closed market has no new bars either, so
                # skipping the round now mostly saves the requests.
                #
                # The whole bar is skipped, not just the publish: there is no
                # point polling orders or sampling equity on a market that has
                # not moved, and `bars` counts bars served, so it correctly
                # does not advance.
                #
                # One consequence worth knowing: a bot holding an in-flight
                # order keeps holding it until the morning, because its own
                # timeout is measured in bars and bars have stopped. It clears
                # within UNACKED_MAX_BARS of the open.
                #
                # Said out loud rather than simply held. A bot reads silence as
                # a dead master and exits -- correctly, because it cannot tell
                # the difference and acting on a stale mirror is worse. In a
                # real paper run that cost the whole session: the bot started
                # at 01:46, this branch held the feed, and the bot gave up 185s
                # later. Seven hours on, 169 bars went out to nobody.
                await self._publish_feed_status(False, "market closed")
                await self.clock.sleep(BAR_INTERVAL_SEC)
                continue

            if was_closed:
                # One message on the way back, so a bot's log shows the gap
                # ending rather than just bars reappearing.
                await self._publish_feed_status(True, "market open")

            try:
                now = await asyncio.to_thread(self._market_now)
            except Exception as e:
                log.warning("market time read failed (%s), skipping bar", e)
                await self.clock.sleep(BAR_INTERVAL_SEC)
                continue
            self.market_time = now
            set_market_clock(now)        # every log line from here carries it

            # sorted(), not list(): fixed symbol order per bar, so a multi-symbol
            # run is reproducible instead of following set iteration order.
            quiet: list[str] = []
            for symbol in sorted(self.watch_list):
                try:
                    # Blocking network I/O — keep it off the loop.
                    bars = await asyncio.to_thread(self._new_bars, symbol, now)
                except Exception as e:
                    # Nothing is lost: the next round asks again from the last
                    # bar that was published.
                    log.warning("kbars %s failed: %s",
                                symbol, e, extra=at(now))
                    continue
                if not bars:
                    quiet.append(symbol)
                    continue
                for bar in bars:
                    await self._broadcast(bar)
                self._last_bar[symbol] = bars[-1].timestamp

            if quiet:
                # A symbol that did not trade this minute has no bar, so its
                # bots hear nothing. Say why, or a bot on a thinly traded
                # stock reads a few quiet minutes as a dead master and exits.
                await self._publish_feed_status(
                    True, f"no trade this bar: {','.join(quiet)}")

            if self.after_publish is not None:
                await self.after_publish(dict(self._seq))

            self.bars += 1
            if self.bars % 500 == 0:
                log.info("%d bars served",
                         self.bars, extra=at(self.market_time))

            # Check resting orders here rather than in a task of its own: a
            # separate task would run on wall-clock time and could land
            # mid-step, asking the server about a bar it has already left.
            if self.on_bar_end is not None:
                await self.on_bar_end(self.market_time)

            await self.clock.sleep(BAR_INTERVAL_SEC)

        # Only reachable with ReplayClock; the live clocks never finish.
        elapsed = time.monotonic() - started
        log.info("replay done: %d bars in %.1fs (%.0f bars/s)", self.bars,
                 elapsed, self.bars / max(elapsed, 1e-9))

    async def _publish_feed_status(self, market_open: bool, reason: str) -> None:
        """Tell every bot why the feed looks the way it does.

        On its own topic, so master does not have to know which bots exist --
        the same reason PriceUpdate goes out on the symbol rather than per
        subscriber.
        """
        if self.pub_socket is None:
            return
        await self.pub_socket.send_multipart([
            protocol.FEED_STATUS_TOPIC.encode('utf-8'),
            protocol.encode(protocol.FeedStatus(
                market_open=market_open, reason=reason,
                bars_served=self.bars, sent_at=datetime.now())),
        ])

    async def _market_is_open(self) -> bool:
        """Is the market trading? True whenever there is no check configured.

        An unanswerable check is treated as open rather than closed. Refusing
        to publish because the broker did not reply would turn a transient
        network error into a silently stalled feed; carrying on sends the loop
        into the kbar fetch, which already handles a dead broker by logging
        and skipping the symbol.
        """
        if self.session_check is None:
            return True
        try:
            is_open = await asyncio.to_thread(self.session_check)
        except Exception as e:
            log.warning("market-open check failed (%s), assuming open", e)
            return True
        if is_open:
            if self._market_closed:
                log.info("market open, resuming feed")
                self._market_closed = False
            return True
        if not self._market_closed:
            # Logged on the transition, not every minute: a closed market is
            # the normal state for two thirds of every weekday.
            log.info("market closed, holding feed (%d bars served)", self.bars)
            self._market_closed = True
        return False

    def seq_of(self, symbol: str) -> int:
        """Seq of the last bar published for `symbol`; -1 before the first."""
        return self._seq.get(symbol, -1)

    def subscribe_price_feed(self, symbol: str):
        self.watch_list.add(symbol)

    def start(self, pub_socket):
        self.pub_socket = pub_socket
        return asyncio.create_task(self._reload_loop())
