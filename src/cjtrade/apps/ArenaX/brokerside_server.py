"""arenaxd: the ArenaX broker-side server, its lifecycle and its command line.

Routes live in server_routes.py, the backend factory in backend_factory.py,
credentials in server_config.py.

Usage::

    server = ArenaX_BrokerSideServer(settings=resolve("demo"), port=8801)
    server.serve_forever()
"""
import enum
import ipaddress
import logging
import re
import signal
import threading
import uuid
from datetime import datetime
from typing import Iterable
from typing import Optional

from apiflask import APIFlask
from cjtrade.apps.ArenaX.backend_factory import build_backend
from cjtrade.apps.ArenaX.base_backend import ArenaX_BackendBase
from cjtrade.apps.ArenaX.base_backend import ReplayDataError
from cjtrade.apps.ArenaX.server_config import load_cjconf
from cjtrade.apps.ArenaX.server_routes import create_app
from cjtrade.apps.ArenaX.settings import build_parser
from cjtrade.apps.ArenaX.settings import from_args
from cjtrade.apps.ArenaX.settings import resolve
from cjtrade.apps.ArenaX.settings import Settings
from cjtrade.pkgs import paths
from cjtrade.pkgs.logger import get_logger
from cjtrade.pkgs.logger import setup_logging
from cjtrade.pkgs.marketdata import MarketData
from cjtrade.pkgs.models.order import OrderLot
from werkzeug.serving import make_server

log = get_logger("ArenaX.server")


class DataReadiness(enum.Enum):
    """Server-level flag indicating kbar prefetch progress."""
    NONE        = "none"          # No data loaded at all
    PREFETCHING = "prefetching"   # Currently fetching / loading data
    ALL_SET     = "all_set"       # All symbols prefetched and ready
    RESERVED    = "reserved"      # Reserved for future use


# werkzeug embeds "IP - - [timestamp] " in every access-log message. The log
# prefix already carries a timestamp, so drop werkzeug's (and the IP with it)
# to keep one timestamp per line.
class _WerkzeugAccessFilter(logging.Filter):
    _PREFIX = re.compile(r'^\S+ - - \[[^\]]+\] ')

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = self._PREFIX.sub('', record.getMessage())
        record.args = None
        return True


def _require_loopback(host: str) -> None:
    """Refuse to bind anywhere but this machine.

    The API serves account data and takes orders with no per-route
    authentication, so a wider bind would hand both to the network. To reach
    the server from elsewhere, forward the port over SSH instead:
    ``ssh -L 8801:127.0.0.1:8801 <host>``.
    """
    if host == "localhost":
        return
    try:
        if ipaddress.ip_address(host).is_loopback:
            return
    except ValueError:
        pass
    raise SystemExit(f"arenaxd: refusing to listen on {host!r}. The API has no per-route "
                     f"authentication; bind 127.0.0.1 and use an SSH tunnel "
                     f"(ssh -L 8801:127.0.0.1:8801 <host>) to reach it remotely.")


# Provide an interface for apps to:
#   start / stop
#   adjust market time / playback speed
#   flush price data cache (don't do this)
#   and all the communication are through the listening of background thread (main thread keep doing things)
# TODO: Consider about how to manage AreanX_Market (Mainly for time management) and ArenaX_Backend
#        because HTTP server starts means time starts to progress fastly but ArenaX_Backend does not
#        automatically starts which will be a bit weird when calling snapshot().
class ArenaX_BrokerSideServer:
    """Minimal broker-side server with REST control endpoints."""

    def __init__(
        self,
        settings: Optional[Settings] = None,
        backend: Optional[ArenaX_BackendBase] = None,
        host: str = "127.0.0.1",
        port: int = 8801,
        match_interval: float = 1.0,   # real seconds between matching sweeps
        market_data: Optional[MarketData] = None,
    ):
        """
        Parameters
        ----------
        settings : Settings, optional
            Resolved by settings.resolve(); every value the backend is built
            from. Defaults to the demo preset alone (no environment).
        backend : ArenaX_BackendBase, optional
            Use this backend instead of building one (tests).
        market_data : MarketData, optional
            Use this as the downloading source, behind the first cache file
            --data names (tests). Takes the place of --data's sources.
        """
        self.settings = settings if settings is not None else (
            Settings(backend="demo") if backend is not None else resolve("demo", env={}))
        if backend is not None:
            self.backend = backend
            self.real = getattr(backend, "real_account", None)
        else:
            self.backend, self.real = build_backend(self.settings, market_data)
        self.host = host
        self.port = port
        self._match_interval = match_interval
        self._stop_event = threading.Event()
        self._matching_thread: Optional[threading.Thread] = None
        self._http_server = None
        self._http_thread: Optional[threading.Thread] = None
        self._running = False
        self._valid_api_keys = set()            # Placeholder for API key management
        self._valid_api_keys.add('testkey123')  # hardcoded API key for testing
        self._data_readiness = DataReadiness.NONE
        self._backend_str = self.settings.backend  # stored to skip keepalive in backtest mode
        # Which server process this is, reported by /health. A client that
        # checked this server before trading on it can tell when something
        # else is answering on the same port.
        self._instance_id = uuid.uuid4().hex
        self._started_at = datetime.now()
        # Guards every touch of self.backend, taken by the request threads and
        # by the matching loop. Re-entrant because the backend calls itself:
        # place_order -> _is_within_trading_limit -> list_trades ->
        # _check_if_any_order_filled, all within one acquisition.
        self._backend_lock = threading.RLock()

        # When enabled, the matching loop automatically jumps over non-trading hours
        # (after 13:30 or weekends) to accelerate backtesting.
        self._skip_non_trading_hours = bool(self.settings.get("skip_non_trading_hours", False))
        self._app = self._create_app()

################################ HTTP Interface ##################################

    def _create_app(self) -> APIFlask:
        return create_app(self)

    def data_warning(self) -> Optional[str]:
        """Why market answers may be inaccurate right now, or None."""
        if self._data_readiness == DataReadiness.ALL_SET:
            return None
        return f"data_readiness={self._data_readiness.value}; result may be inaccurate"


################################ Core logic ##################################

    def start_backend(self) -> None:
        if self._running:
            return
        # login() reports failure by returning False, and that used to be
        # ignored: the server would mark itself running and serve a backend
        # whose account state was never loaded. It became reachable once
        # state_file started meaning "snapshot to resume from", since naming a
        # snapshot that does not exist is now a real error rather than a cue to
        # create one. Refuse to come up instead.
        if not self.backend.login():
            raise RuntimeError(
                "backend login failed — refusing to start. See the error above; "
                "a missing account-state snapshot is the usual cause."
            )
        self._stop_event.clear()
        # In backtest mode the Sinopac connection is only needed for the initial
        # data preload (done in __init__).  Starting the keepalive loop would
        # immediately call shioaji.logout() which triggers a C++ terminate()
        # (known pybind11 bug) and crashes the process.  Skip it for backtest.
        if self._backend_str != "backtest":
            self._keepalive_thread = threading.Thread(
                target=self._real_account_keepalive_loop,
                name="ArenaXKeepAliveLoop",
                daemon=True,
            )
            self._keepalive_thread.start()  # <------- this will re-connect to broker every 2 hours
        self._matching_thread = threading.Thread(
            target=self._matching_loop,
            name="ArenaXMatchingLoop",
            daemon=True,
        )
        self._matching_thread.start()
        self._running = True

    def stop_backend(self) -> None:
        if not self._running:
            return
        self._stop_event.set()
        if self._matching_thread:
            self._matching_thread.join(timeout=5)
        self.backend.logout()
        self._running = False

    def start_http(self) -> None:
        if self._http_server:
            return
        # threaded=True: werkzeug's default is one request at a time, so any
        # slow handler queued every other request behind it. A preload fetching
        # a month of 1m bars from yfinance takes seconds, and /health would time
        # out behind it while the server was in fact perfectly alive.
        #
        # Concurrency stops at the socket: _backend_lock still serialises
        # anything that touches the backend (see _create_app), so the simulated
        # exchange remains single-threaded while /health and /docs stay
        # answerable. That is deliberate -- there is one order book.
        self._http_server = make_server(self.host, self.port, self._app,
                                        threaded=True)
        self._http_thread = threading.Thread(
            target=self._http_server.serve_forever,
            name="ArenaXHttpServer",
            daemon=True,
        )
        self._http_thread.start()
        self.start_backend()      # TODO: Consider about disable auto-start (this may cause side-effect)

    def stop_http(self) -> None:
        if not self._http_server:
            return
        self._http_server.shutdown()
        self._http_server = None

    def serve_forever(self) -> None:
        self.start_http()
        if self._http_thread:
            self._http_thread.join()

    # NOTE: What if we call set_timeline_origin() when backend is not running? (haven't triggered backend.login())
    #   ANS: The system time start to progress once the `ArenaX_Backend_Historical`
    #        calls `_initialize_market_time()` in its `__init__`.
    #        and the `ArenaX_Backend_Historical` instance is created when
    #        `ArenaX_BrokerSideServer` is created, so it does not affect anything!
    #        The `backend` and `backend.market` is still accessible,
    #        `backend.login()`` (or calling `start_backend()`) only affects
    #        whether account state is synced, and all the functions in `ArenaX_BackendBase`
    #        that required `_connected` flag set.
    #
    # NOTE: What if set_timeline_origin() is called and the `auto_preload_data` is set when backend is not running?
    #   ANS: Because the price data preload process requires account info (e.g. positions),
    #        and the `real_account` is connected when the `ArenaX_BackendBase` is initialized,
    #        and then `ArenaX_Backend_Historical` passes the `real_account` to `ArenaX_Market`,
    #        so it is possible that the preload process can fetch data from real broker.
    #        However, this is only for current behavior of `ArenaX_BackendBase`, so this is not
    #        guaranteed that setting `auto_preload_data` will always work as expected.
    #
    def set_timeline_origin(
        self,
        mock_init_time: datetime,
        real_init_time: Optional[datetime] = None,
        auto_start_progress: bool = True,
        auto_preload_data: bool = True
    ) -> bool:
        try:
            if real_init_time is None:
                real_init_time = datetime.now()
            self.backend.market.set_historical_time_abs(real_init_time, mock_init_time)
            if not auto_start_progress:
                self.backend.market.pause_time_progress()

            if auto_preload_data:
                # Clear previously loaded in-memory data so create_historical_market()
                # re-fetches for the new time window instead of early-returning.
                if hasattr(self.backend, "market") and hasattr(self.backend.market, "historical_data"):
                    self.backend.market.historical_data.clear()
                self._data_readiness = DataReadiness.PREFETCHING
                self._preload_data(None, None)
                self._data_readiness = DataReadiness.ALL_SET
            return True
        except Exception as e:
            log.error("set_timeline_origin failed: %s", e)
            return False

    # TODO: Need to verify functionality and carify data flow (whom to consume the symbols to preload)
    # NOTE: What if in the future `start_backend()` will not be automatically called when `start_http()`,
    #       and especially when `playback_speed` is really high, and then user call `set_timeline_origin()`
    #       with `auto_preload_data=True` but backend is not running, will the preloaded data still be
    #       available when backend is started? (Currently, when data is not enough, the `ArenaX_BackendBase`
    #       will circularly reuse the existing data, so on the surface it does not really matter, but from
    #       the backtesting point of view, it is really bad.)
    #
    # TODO: Consider about whether to:
    #       1. Reset another random system time and preload data when backend is connected on the time
    #          that all data has expired.
    #       2. ......?
    #
    # NOTE: Because this `_preload_data()` function requires caller to know which symbols to preload,
    #       but the `ArenaX_BrokerSideServer` itself only know `WATCH_LIST` from config, it does not
    #       know about what positions the account has, although by current behavior, the `real_account`
    #       is automatically connected when `ArenaX_BackendBase` is initialized, so it is possible for
    #       `server._preload_data()` to ask the backend real_account what symbols to prealod. But this
    #       data flow is a bit weird, so consider to bind the `_preload_data()` with backend life cycle,
    #       so that there won't be any ambiguity about when and who to call the `_preload_data()`.
    def _preload_data(
        self,
        preload_symbols: Optional[Iterable[str]],
        preload_days: Optional[int],
    ) -> list[str]:
        if not hasattr(self.backend, "market"):
            return []

        symbols = [symbol for symbol in (preload_symbols or []) if symbol]

        if not symbols and not self.backend.real_account:
            log.warning("preload aborted: no symbols given and no real account to read positions from")
            return []

        if not self.backend.is_connected():
            log.warning("_preload_data() called while backend not connected; "
                        "symbols may be outdated (only backend.login() syncs account state)")
        # NOTE: Weird data flow occurs here!
        if not symbols:
            try:
                symbols = [s.symbol for s in self.backend.real_account.get_positions()]
            except Exception as exc:
                # Preloading is an optimisation; an unreadable inventory only
                # means nothing is preloaded.
                log.warning("preload skipped: positions unreadable: %s", exc)
                return []
        days = preload_days or getattr(self.backend, "num_days_preload", 3)

        log.info("preload %s, days=%s", symbols, preload_days)
        for symbol in symbols:
            self.backend.market.create_historical_market(symbol, days)
        return sorted(symbols)


    def _real_account_keepalive_loop(self):
        if self.real is not None:
            while not self._stop_event.is_set():
                try:
                    if self.real.is_connected():
                        self.real.disconnect()
                    self.real.connect()
                except Exception as e:
                    log.exception(e)

                self._stop_event.wait(7200)  # <------  auto logout/login every 2 hours (real world)

    # Matching loop is responsible for:
    #   1. Check if any order is filled and update account state.
    #   2. Other periodic checks that need to be done frequently.
    def _matching_loop(self) -> None:
        """Background sweep: notice fills, expire what its TIF says to expire.

        `_match_interval` is REAL seconds, not virtual. It does not change
        results -- _check_if_any_order_filled scans the whole range since its
        last pass, so a longer interval only means a fill is noticed later,
        never missed. It used to have an AX_ORDER_MATCHING_INTERVAL config key
        that was parsed and discarded, documented as "seconds in virtual
        environment" -- which described the legacy client-driven matching that
        scaled its sleep by playback speed, not this loop.
        """
        while not self._stop_event.is_set():
            # No clock until a start time is set (a backtest whose random start
            # found no data waits for the client's set_timeline_origin).
            if not getattr(getattr(self.backend, "market", None), "clock_started", True):
                self._stop_event.wait(self._match_interval)
                continue
            # Same lock the request threads take, and released before the wait
            # below -- holding it across the sleep would stall every request for
            # a whole interval.
            with self._backend_lock:
                if hasattr(self.backend, "_check_if_any_order_filled"):
                    self.backend._check_if_any_order_filled()  # NOTE: logs each fill

                # Expiry is the backend's business, keyed on each order's own
                # time-in-force. The server used to run a date-latched EOD sweep
                # here and cancel everything committed regardless of TIF.
                if hasattr(self.backend, "expire_resting_orders"):
                    self.backend.expire_resting_orders()

                # NOTE: Time skipping logic is here because high frequency of calling _matching_loop.
                #       It might be a bit weird but just a trade-off (we don't want to create a specific
                #       high-frequency background thread just to manage the time skipping.)
                # Auto-skip non-trading hours (after 13:30 / weekends) for backtest acceleration.
                # Server manages this internally; clients do NOT need to call adjust_time().
                if self._skip_non_trading_hours:
                    self._skip_to_trading_hours()

            self._stop_event.wait(self._match_interval)

    def _skip_to_trading_hours(self):
        # adjust_time() only exists on ArenaX_Market (backtest/demo); real/paper mode
        # uses wall-clock time and needs no artificial jump.
        if not hasattr(self.backend.market, 'adjust_time'):
            return
        # adjust_time() is a no-op while the clock is frozen (the paused branch
        # of get_market_time never reads manual_time_offset), so jumping would
        # silently pile up an offset that lands all at once on resume. A replay
        # driver owns the timeline and does its own skipping.
        if self.backend.market.get_market_time().get("paused"):
            return
        if not self.backend.market.is_market_open():
            mock_time = self.backend.market.get_market_time()["mock_current_time"]
            next_open = self.backend.market.calendar.next_open(OrderLot.Common, mock_time)
            hours_to_jump = (next_open - mock_time).total_seconds() / 3600
            # log.info(
            #     f"⏭️  Market closed ({mock_time:%Y-%m-%d %H:%M}), "
            #     f"jumping {hours_to_jump:.1f}h → {next_open:%Y-%m-%d %H:%M}"
            # )
            self.backend.market.adjust_time(hours_to_jump)

def _raise_keyboard_interrupt(signum, frame):
    raise KeyboardInterrupt


def main():
    # The command line first, before anything is logged, read or created, so
    # --help, --version and --list-session answer at once and touch nothing.
    args = build_parser().parse_args()
    if args.list_session:
        _print_session_list()
        return
    setup_logging()
    # setup_logging() holds werkzeug at WARNING; the server shows its HTTP
    # access lines, minus werkzeug's own "IP - - [time]" prefix.
    _wz = logging.getLogger("werkzeug")
    _wz.setLevel(logging.INFO)
    _wz.addFilter(_WerkzeugAccessFilter())
    # Where this instance keeps its data, so a bug report can say so instead of
    # guessing, and so CJTRADE_HOME being set (or not) is visible immediately.
    log.info("Storage locations:\n%s", paths.describe())
    _legacy = paths.legacy_data_warning()
    if _legacy:
        log.warning(_legacy)
    load_cjconf()
    try:
        settings = from_args(args)
        _require_loopback(settings.host)
        server = ArenaX_BrokerSideServer(settings=settings, host=settings.host,
                                         port=settings.port)
    except (ValueError, ReplayDataError) as e:   # SettingsError and DataSpecError are ValueErrors
        log.error("%s", e)
        raise SystemExit(2)
    host, port = settings.host, settings.port
    log.info("starting on %s:%s, backend=%s", host, port, settings.backend)
    # SIGTERM (kill, Popen.terminate(), FinHub stopping a run) shuts down
    # like Ctrl-C, so the account snapshot is written either way. It used to
    # be written on Ctrl-C only, which left nothing to --account-start from.
    signal.signal(signal.SIGTERM, _raise_keyboard_interrupt)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log.info("shutting down")
        server.stop_http()
        server.stop_backend()
        session_id = getattr(server.backend, "session_id", None)
        if session_id:
            print(f"use `uv run arenaxd --resume {session_id[:7]}` to resume this session")


def _print_session_list() -> None:
    """List every saved account snapshot: short id, saved time, fills, balance.

    Reads straight off disk; starts nothing, needs no backend or settings, so
    it works the same for every --backend and never fails on a settings error
    unrelated to this. The "date" a session covers is not recorded -- only
    when its snapshot was written -- so that is what is shown; a run's own
    mock_current_time is gone once the process exits.
    """
    import json

    files = sorted(paths.account_states_dir().glob("*.json"))
    if not files:
        print(f"no saved sessions in {paths.account_states_dir()}")
        return

    sessions = []
    for path in files:
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError) as exc:
            print(f"{path.stem[:7]}  (unreadable: {exc})")
            continue
        meta = data.get("_meta", {})
        sessions.append((
            path.stem[:7],
            meta.get("created_at", "?")[:19],
            len(data.get("fill_history", [])),
            data.get("balance"),
        ))
    if not sessions:
        return
    print(f"{'session':9}{'saved':21}{'fills':7}balance")
    for short_id, created_at, n_fills, balance in sessions:
        bal = f"{balance:,.2f}" if isinstance(balance, (int, float)) else "?"
        print(f"{short_id:9}{created_at:21}{n_fills:<7}{bal}")


if __name__ == "__main__":
    main()
