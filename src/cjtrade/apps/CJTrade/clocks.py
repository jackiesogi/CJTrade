"""The engine's clocks: how much real time N market seconds cost.

Usage::

    clock = build_clock(client, "replay", cfg)
    await clock.sleep(BAR_INTERVAL_SEC)
"""
import asyncio
import time
from datetime import datetime
from datetime import timedelta

from cjtrade.apps.CJTrade.config import EngineConfig
from cjtrade.pkgs.brokers.account_client import AccountClient
from cjtrade.pkgs.logger import get_logger

# ── Logging ───────────────────────────────────────────────────────────────────
log_clock = get_logger("engine.clock")

def _at(ts: datetime | None) -> str:
    """``"@YYYY-MM-DD HH:MM "`` for a simulated moment, to open a log message;
    empty when the moment is unknown."""
    return f"@{ts:%Y-%m-%d %H:%M} " if ts else ""


BAR_INTERVAL_SEC = 60        # market seconds between polls == 1m bars


# ══════════════════════════════════════════════════════════════════════════════
#  Clocks.  Each one answers: "the engine wants N market seconds to pass -- what
#  does that cost in real time, and does anything need to be told?"
# ══════════════════════════════════════════════════════════════════════════════

class RealtimeClock:
    """Market time is real time."""

    finished = False

    async def sleep(self, market_seconds: float) -> None:
        await asyncio.sleep(market_seconds)

    def release(self) -> None:
        """Nothing to give back: this clock never held the server's."""


class ScaledClock:
    """
    ArenaX advances its own clock at `speed`x; we only pace our sampling.
    #   How?
    #     1. Ask ArenaX config: playback speed
    #     2. Set scaled speed for this clock
    """

    finished = False

    def __init__(self, speed: float):
        self.speed = speed
        self._deadline: float | None = None

    @classmethod
    def for_server(cls, mw) -> "ScaledClock":
        t = mw.get_market_time()
        if not t:
            raise RuntimeError("ArenaX GET /api/v1/clock returned nothing — is the server up?")
        speed = float(t["playback_speed"])
        log_clock.info("scaled: server playback_speed=%sx", speed)
        return cls(speed)

    async def sleep(self, market_seconds: float) -> None:
        wall = market_seconds / self.speed
        now = time.monotonic()
        if self._deadline is None:
            self._deadline = now
        self._deadline += wall

        slack = self._deadline - now
        if slack > 0:
            await asyncio.sleep(slack)
        else:
            skipped = -slack * self.speed / market_seconds
            log_clock.warning(
                "behind by %.0fms (~%.1f bars skipped): cycle exceeds %.1fms "
                "budget at playback_speed=%sx",
                -slack * 1000, skipped, wall * 1000, self.speed)
            self._deadline = time.monotonic()      # re-baseline, don't accrue debt

    def release(self) -> None:
        """Nothing to give back: the server drove its own clock throughout."""


class ReplayClock:
    """
    Logical time is `timestamps[cursor]`, and only sleep() moves the cursor.
    #   How?
    #     1. Engine finish broadcasting prices at this ts.
    #     2. Call ArenaX mw api.
    #     3. ArenaX server time advances.
    #   auto_preload_data=False is REQUIRED -- True clears historical_data
    """

    def __init__(self, mw, timestamps: list[datetime], speed: float | None = None):
        self.mw = mw
        self.timestamps = timestamps
        # None means flat out. Any positive number is market seconds per real
        # second, so 1.0 replays at the speed the market actually moved.
        self.speed = speed
        self.i = 0
        # Pacing is deadline-based rather than "sleep the budget each bar".
        # Sleeping the budget adds the time the bar's own work took on top of
        # it, so the error compounds: at 1200x the budget is 50ms and a bar
        # costs ~16ms, which is a third of the requested rate lost. Tracking a
        # deadline spends the work out of the budget instead of after it.
        #
        # ScaledClock has its own copy of this. Not shared, because it is not
        # reachable on any current path (CLOCK is "replay" and live modes take
        # RealtimeClock), and extracting a helper that only one caller uses is
        # not worth touching code nothing exercises.
        self._deadline: float | None = None
        self._behind_bars = 0
        self._behind_worst_ms = 0.0
        self._last_behind_log = 0.0
        mw.set_market_time(timestamps[0])         # park the server on bar 0

    @property
    def finished(self) -> bool:
        return self.i >= len(self.timestamps) - 1

    def release(self) -> None:
        """Hand the server its clock back, running again from where the run left it.

        The run held it frozen and stepped it bar by bar; without this a reused
        server stays frozen, so nothing placed on it afterwards fills or expires.
        """
        self.mw.resume_time_progress()
        log_clock.info("replay: clock handed back to the server @%s", f"{self.now:%Y-%m-%d %H:%M}")

    @property
    def now(self) -> datetime:
        return self.timestamps[self.i]

    async def sleep(self, market_seconds: float) -> None:
        # Advance to the first real bar at or after now + market_seconds.
        target = self.now + timedelta(seconds=market_seconds)
        while not self.finished and self.timestamps[self.i] < target:
            self.i += 1

        # Blocking wait
        await asyncio.to_thread(self.mw.set_market_time, self.now)
        if not self.speed:
            return                         # flat out: no pacing at all

        # Charged per bar, not per market second, so `speed` is a WITHIN-SESSION
        # rate. Inside a trading session the two are the same thing -- measured
        # on 2317, 3958 of 3989 consecutive bars are exactly 60s apart -- so one
        # market minute really does cost 60/speed real seconds there.
        #
        # Between sessions they are not. The cursor crosses 19.5 hours
        # overnight, and 67.5 hours over a weekend, for the price of one bar.
        # That is deliberate: pacing those faithfully would have a 60x replay
        # sit idle for 19.5 real minutes every simulated night. The consequence
        # is that end-to-end acceleration is higher than the number asked for --
        # 3.9x higher over a 2-day window, 7.3x over 20 days -- which for_server
        # reports at startup rather than leaving it to be discovered.
        wall = market_seconds / self.speed
        now = time.monotonic()
        if self._deadline is None:
            self._deadline = now
        self._deadline += wall

        slack = self._deadline - now
        if slack > 0:
            await asyncio.sleep(slack)
            return

        # Asked for more than the machine can deliver. Said out loud, because
        # the alternative is a run that silently goes at whatever rate it can
        # and reports the speed you asked for.
        self._behind_bars += 1
        self._behind_worst_ms = max(self._behind_worst_ms, -slack * 1000)
        # Rate-limited: at 30000x the budget is 2ms and every bar would be
        # late, which is thousands of identical lines.
        if now - self._last_behind_log >= 5.0:
            self._last_behind_log = now
            log_clock.warning(
                "@%s cannot keep up with %gx: %d bar(s) late, worst %.0fms vs "
                "%.1fms budget; running flat out, slower than requested",
                f"{self.now:%Y-%m-%d %H:%M}", self.speed, self._behind_bars,
                self._behind_worst_ms, wall * 1000)
            self._behind_bars = 0
            self._behind_worst_ms = 0.0
        self._deadline = time.monotonic()      # re-baseline, don't accrue debt

    @classmethod
    def for_server(cls, mw, symbols, start, end, interval="1m", speed=None) -> "ReplayClock":
        if not hasattr(mw, "set_market_time"):
            raise RuntimeError(
                "ArenaXMiddleWare.set_market_time() is missing — ReplayClock cannot "
                "step the server clock without it. Use CLOCK='scaled' instead."
            )

        if not hasattr(mw, "get_timeline"):
            raise RuntimeError("ArenaXMiddleWare.get_timeline() is missing — "
                               "ReplayClock cannot find the bars to step to.")
        timestamps = _bar_timestamps(mw, symbols, start, end, interval)
        if not timestamps:
            raise ValueError(f"ArenaX has no bars for {symbols} in [{start}, {end})")

        # Set ArenaX server time.
        mw.set_timeline_origin(mock_init_time=timestamps[0].isoformat(),
                           auto_start_progress=False, auto_preload_data=False)

        # After set_timeline_origin, because that is the call that moves the
        # server's start_date, and its price window is measured from it.
        _assert_server_data_covers(mw, timestamps)

        log_clock.info("replay: %d bars, %s .. %s, %s", len(timestamps),
                       timestamps[0], timestamps[-1],
                       _pace_summary(timestamps, speed))
        return cls(mw, timestamps, speed)


def _human_duration(seconds: float) -> str:
    """Rough wall-clock duration, for telling someone what they just asked for."""
    if seconds < 90:
        return f"{seconds:.0f}s"
    if seconds < 90 * 60:
        return f"{seconds / 60:.1f} min"
    if seconds < 48 * 3600:
        return f"{seconds / 3600:.1f} hours"
    return f"{seconds / 86400:.1f} days"


def _pace_summary(timestamps: list[datetime], speed: float | None) -> str:
    """What a requested speed actually means for this timeline.

    Reports two numbers because they differ and only one of them is the one on
    the label. `speed` is a within-session rate: it buys 60 market seconds for
    60/speed real seconds, which is exact while the market is open. Over the
    whole replay it understates the acceleration, because the hours the market
    is shut are crossed for the price of one bar -- 19.5 of them overnight,
    67.5 over a weekend.

    A 20-day replay of 2317 spans 484 hours of market time in 3,989 bars, so
    asking for 600x gets you about 4,400x end to end. Printing only the first
    number would be the kind of true-but-misleading that costs an afternoon.
    """
    if not speed:
        return "flat out (no pacing)"
    wall_s = len(timestamps) * BAR_INTERVAL_SEC / speed
    out = (f"{speed:g}x within a session → about {_human_duration(wall_s)} "
           f"of wall clock")
    if len(timestamps) >= 2 and wall_s > 0:
        spanned_s = (timestamps[-1] - timestamps[0]).total_seconds()
        # Only worth saying when the timeline actually crosses a closed market.
        if spanned_s > len(timestamps) * BAR_INTERVAL_SEC * 1.05:
            out += (f"; spans {spanned_s / 3600:.0f}h of market time, "
                    f"so ~{spanned_s / wall_s:,.0f}x end to end "
                    f"(closed sessions cost one bar each)")
    return out


def _bar_timestamps(mw, symbols, start, end, interval) -> list[datetime]:
    """Union of every symbol's bar timestamps in ``[start, end)``, sorted.

    Union, not intersection: a symbol halted for a day should not delete that day
    from everyone else's timeline.

    Asked of the server's timeline route rather than read off the bars: the
    kbars route only returns bars the server clock has already reached, and
    the timeline is needed before the replay starts.
    """
    return mw.get_timeline(list(symbols), start, end, interval)


def _assert_server_data_covers(mw, timestamps: list[datetime]) -> None:
    """Refuse to replay past the end of the server's price data.

    The two ranges are built independently: the engine replays
    `start + --days`, the server loads `start_date + --preload-days`
    (AX_PRELOAD_DAYS, or its .cjsys preset), and nothing passes --days along. When the engine's is
    larger the overrun is silent: the server matches orders and prices
    positions against the bars it preloaded, and past their end it keeps
    using the last one. Session 738a640c, back when the feed was snapshots,
    replayed 365 days against a 300-day server and broadcast an unchanged
    709.0 for its final 11,799 bars, which the strategy read as a
    zero-volatility market and the tearsheet priced a held position at.

    Raises rather than warns: a warning lets the run finish and write a report
    that looks like any other, with the flat tail findable only by hand.
    """
    cfg = mw.get_config()
    days = (((cfg or {}).get("settings") or {}).get("preload_days") or {}).get("value")
    if not isinstance(days, int):
        # Not evidence of a mismatch, so not fatal -- but say the check was
        # skipped rather than pass silently.
        log_clock.warning("server did not report preload_days; "
                          "cannot verify it covers the replay")
        return

    # Mirrors the server: set_historical_time_abs snaps start_date to 09:00,
    # create_historical_market loads start_date + days_preload.
    server_end = timestamps[0].replace(hour=9, minute=0, second=0,
                                       microsecond=0) + timedelta(days=days)
    if timestamps[-1] <= server_end:
        log_clock.info("server holds %d day(s) of prices %s..%s, covers replay",
                       days, f"{timestamps[0]:%Y-%m-%d}",
                       f"{server_end:%Y-%m-%d}")
        return

    needed = (timestamps[-1] - timestamps[0]).days + 1
    raise RuntimeError(
        f"the server holds {days} day(s) of prices from "
        f"{timestamps[0]:%Y-%m-%d}, ending {server_end:%Y-%m-%d}, but this "
        f"replay runs to {timestamps[-1]:%Y-%m-%d} — "
        f"{(timestamps[-1] - server_end).days} day(s) past it. Every bar past "
        f"the server's end would silently repeat its last price.\n"
        f"Fix either side:\n"
        f"  - replay less: --days={days} or lower, or\n"
        f"  - load more: restart arenaxd with --preload-days={needed} "
        f"(or AX_PRELOAD_DAYS={needed}) — it reads that only at startup."
    )


def build_clock(client: AccountClient, clock: str, cfg: EngineConfig):
    """Choose the time regime. Everything downstream is broker-agnostic.

    This `if` is the entire broker/mode-specific surface. Putting sinopac here
    means returning RealtimeClock() and changing nothing else.
    """
    if clock == "realtime":
        return RealtimeClock()           # note: never touches `client`

    mw = client.control_plane            # None for a live broker
    if mw is None:
        raise RuntimeError(f"broker {client.get_broker_name()!r} has no control "
                           f"plane — clock={clock!r} needs a simulated exchange")

    if clock == "scaled":
        return ScaledClock.for_server(mw)

    if clock == "replay":
        # The form's start_date is optional. When blank, take the server's own
        # timeline origin rather than inventing one: the backtest backend has
        # already picked a start date (possibly at random) and preloaded data
        # around it, so any other guess would ask for bars that do not exist.
        start = cfg.start_date or client.get_market_time()["mock_init_time"].date().isoformat()
        # Half-open, [start, end): --days=30 from 09-01 replays through 09-30
        # and stops before 10-01, the same window the server's
        # backtest_duration_days describes. The kbars route this used to read
        # took the end date inclusively, so a run ending on a trading day
        # also asked for that day and failed _assert_server_data_covers.
        end = (datetime.fromisoformat(start)
               + timedelta(days=cfg.duration_days)).date().isoformat()
        # The requested speed is honoured in every replayed mode, backtest
        # included. It used to be discarded for backtest and the replay always
        # ran flat out, so asking for 60x and asking for 30000x produced the
        # identical run and neither was the speed on the label.
        #
        # 0 means flat out, matching the "0 == no limit" this codebase already
        # uses for the status API's `limit`. There is no other sentinel: a mode
        # cannot opt out of its own setting, which is what the branch here did.
        speed = cfg.playback_speed if cfg.playback_speed > 0 else None
        return ReplayClock.for_server(mw, cfg.symbols, start, end,
                                      interval="1m", speed=speed)

    raise ValueError(f"unknown clock: {clock!r}")
