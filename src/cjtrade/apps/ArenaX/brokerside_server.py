import enum
import logging
import os
import signal
import sys
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Iterable
from typing import Optional


class DataReadiness(enum.Enum):
    """Server-level flag indicating kbar prefetch progress."""
    NONE        = "none"          # No data loaded at all
    PREFETCHING = "prefetching"   # Currently fetching / loading data
    ALL_SET     = "all_set"       # All symbols prefetched and ready
    RESERVED    = "reserved"      # Reserved for future use

from cjtrade.apps.ArenaX.base_backend import ArenaX_BackendBase
from cjtrade.apps.ArenaX.backtest_backend import ArenaX_Backend_Historical
from cjtrade.apps.ArenaX.paper_backend import ArenaX_Backend_PaperTrade
from cjtrade.apps.ArenaX.real_backend import ArenaX_Backend_RealTrade
from cjtrade.apps.ArenaX.demo_backend import ArenaX_Backend_None
from cjtrade.pkgs.models.cost import CostModel
# Explicit, even though the star import below also provides it: the one use
# here is a module-level constant, and a name that only resolves via a star
# import is a name nothing can check.
from cjtrade.pkgs.models.order import OrderStatus
from cjtrade.pkgs.brokers.account_client import *
from cjtrade.pkgs.config.broker_settings import sinopac_config
from cjtrade.pkgs.config.config_loader import load_supported_config_files
from cjtrade.pkgs import paths
from cjtrade.pkgs.logger import get_logger
from cjtrade.pkgs.logger import kv
from cjtrade.pkgs.logger import one_line
from cjtrade.pkgs.logger import setup_logging
from cjtrade.pkgs.marketdata import MarketData
from cjtrade.pkgs.marketdata import build
from cjtrade.pkgs.marketdata import DataStack
from cjtrade.pkgs.marketdata.base import to_window
from cjtrade.apps.ArenaX.base_backend import ReplayDataError
from cjtrade.apps.ArenaX.settings import REPLAY
from cjtrade.apps.ArenaX.settings import resolve
from cjtrade.apps.ArenaX.settings import Settings
from cjtrade.apps.ArenaX.settings import build_parser
from cjtrade.apps.ArenaX.settings import from_args
from cjtrade.apps.ArenaX.settings import SettingsError
from cjtrade.apps.ArenaX.settings import SIMULATED
from apiflask import APIFlask
from flask import g
from flask import jsonify
from flask import request
from flask import send_from_directory
from werkzeug.serving import make_server
# from cjtrade.apps.ArenaX.arenax_account_client import *

# Request header naming the server process a client expects; see
# _require_expected_instance. Also in pkgs/brokers/arenax/arenax_middleware.py.
INSTANCE_HEADER = "X-ArenaX-Instance"

external_config = {}

# Substrings that mark a config value as a secret. Matched, not listed exactly,
# so a key added later (another "*_api_key", a "token") is covered by default
# rather than leaking until someone remembers to add it here.
_SECRET_KEY_MARKERS = ("key", "secret", "password", "passwd", "token", "credential")

_REDACTED = "<redacted>"


def _redact_secrets(cfg: dict) -> dict:
    """Copy of `cfg` with secret values replaced. Key names are kept.

    Never mutates the input: the server reads these dicts to build the backend.
    """
    if not isinstance(cfg, dict):
        return cfg
    return {
        k: (_REDACTED if any(m in str(k).lower() for m in _SECRET_KEY_MARKERS) else v)
        for k, v in cfg.items()
    }

log = get_logger("ArenaX.server")


def _mask(account_id) -> str | None:
    """Enough of an account number to tell accounts apart: the last four."""
    text = str(account_id or "")
    return f"****{text[-4:]}" if len(text) >= 4 else None


def _describe_account(real_account) -> dict | None:
    """The broker session behind a paper or real backend, without secrets.

    None for backends that have no broker session (backtest, demo). Read from
    attributes only: no network call, so /api/v1/info stays cheap and works
    while the session is down.
    """
    if real_account is None:
        return None
    api = getattr(real_account, "broker_api", None)
    try:
        name = real_account.get_broker_name()
    except Exception:
        name = type(api).__name__ if api is not None else None
    connected = False
    try:
        connected = bool(api.is_connected()) if api is not None else False
    except Exception:
        pass
    stock_account = getattr(getattr(api, "api", None), "stock_account", None)
    return {
        "broker": name,
        # Sinopac's own sandbox (True) or the production account (False).
        "simulation": getattr(api, "simulation", None),
        "connected": connected,
        "account": _mask(getattr(stock_account, "account_id", None)),
    }

# werkzeug embeds "IP - - [timestamp] " in every access-log message. The log
# prefix already carries a timestamp, so drop werkzeug's (and the IP with it,
# as the old formatter did) to keep one timestamp per line.
import re as _re
class _WerkzeugAccessFilter(logging.Filter):
    _PREFIX = _re.compile(r'^\S+ - - \[[^\]]+\] ')
    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = self._PREFIX.sub('', record.getMessage())
        record.args = None
        return True


# Statuses an order cannot leave. Used by GET /api/v1/orders?open_only=true.
# Spelled out as values because that is what Trade.status carries over the wire.
_FINISHED_ORDER_STATUSES = frozenset((
    OrderStatus.FILLED.value,
    OrderStatus.CANCELLED.value,
    OrderStatus.REJECTED.value,
))


# CJCONF is for the brokers / services configuration (e.g. API keys, certs, etc.)
def load_cjconf():
    load_supported_config_files()
    # The Sinopac login behind the sinopac price source and the paper/real
    # backends: SINOPAC_* settings, or the old unprefixed names.
    external_config.update(sinopac_config())
    for key in ('USERNAME', 'LLM_API_KEY', 'LLM_MODEL', 'GEMINI_API_KEY', 'NEWSAPI_API_KEY'):
        if os.environ.get(key):
            external_config[key.lower()] = os.environ[key]

def _require_loopback(host: str) -> None:
    """Refuse to bind anywhere but this machine.

    The API serves account data and takes orders with no per-route
    authentication, so a wider bind would hand both to the network. To reach
    the server from elsewhere, forward the port over SSH instead:
    ``ssh -L 8801:127.0.0.1:8801 <host>``.
    """
    import ipaddress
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
            self.backend, self.real = self._build_backend(self.settings, market_data)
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

    @staticmethod
    def _build_backend(settings: Settings, market_data: Optional[MarketData] = None):
        """The backend `settings` describe, and the Sinopac account it uses (or None).

        Only the settings that apply to the backend are passed; settings.py has
        already refused the rest, so nothing is accepted and then ignored.
        """
        b = settings.backend
        log.info("settings: %s", kv(settings.public()["settings"]))
        log.info("credentials: %s", kv(_redact_secrets(external_config)))
        if b == "real" and os.environ.get("I_UNDERSTAND_REAL_TRADING_RISKS", "n").lower() not in (
                "y", "yes", "true", "1"):
            raise ValueError("Real trading backend is currently disabled for safety reasons. "
                             "Please enable it by setting the environment variable "
                             "I_UNDERSTAND_REAL_TRADING_RISKS=y")
        names = [n.split(":")[0] for n in settings.data.split(",")]
        # Sinopac is logged in to only when something needs it: the account
        # itself (paper and real trade on it, live seeds from it) or its prices.
        needs_account = b in ("paper", "real") or settings.account_start == "live"
        needs_sinopac_data = market_data is None and "sinopac" in names
        real = (AccountClient(broker_type=BrokerType.SINOPAC, **external_config)
                if needs_account or needs_sinopac_data else None)
        if needs_sinopac_data:
            real.connect()
        if market_data is None:
            stack = build(settings.data, sinopac=real)
        else:
            first_cache = next((e[len("cache:"):] for e in settings.data.split(",")
                                if e.startswith("cache:")), None)
            stack = DataStack.around(market_data, first_cache)
        log.info("market data: %s", stack.spec)
        if not stack.caches:
            log.warning("--data=%s names no cache: every bar is downloaded again on every "
                        "request and kept nowhere; put cache in front to keep them", stack.spec)

        kwargs = dict(data=stack, real_account=real)
        if b in SIMULATED:
            kwargs.update(
                account_start=settings.account_start,
                initial_balance=settings.initial_balance,
                cost_model=CostModel(
                    commission_discount=settings.get("commission_discount", 1.0),
                    slippage_model=settings.get("slippage_model", "none"),
                    slippage_pct=settings.get("slippage_pct", 0.0005)))
        if b in REPLAY:
            kwargs.update(playback_speed=settings.get("speed", 1.0),
                          num_days_preload=settings.get("preload_days", 3),
                          skip_data_preload=settings.get("skip_data_preload", False),
                          start_date=settings.start_date)
        if b == "backtest":
            return ArenaX_Backend_Historical(**kwargs), real
        if b == "demo":
            return ArenaX_Backend_None(**kwargs), real
        if b == "paper":
            return ArenaX_Backend_PaperTrade(**kwargs), real
        return ArenaX_Backend_RealTrade(**kwargs), real

################################ HTTP Interface ##################################

    def _create_app(self) -> APIFlask:
        # APIFlask rather than Flask: it is a Flask subclass, so it is still a
        # WSGI app and make_server / the thread / stop_http are untouched, but
        # it derives an OpenAPI spec from the routes and serves Swagger UI at
        # /docs. Each route's docstring becomes its summary there, so the
        # endpoint documentation and the endpoint cannot drift apart.
        app = APIFlask(
            __name__,
            title="ArenaX broker-side API",
            version="1.0.0",
            docs_path="/docs",
            spec_path="/openapi.json",
        )
        app.description = (
            "Simulated broker for CJTrade. Every datetime on this API is an "
            "ISO 8601 **naive Asia/Taipei** value — do not apply any timezone "
            "conversion.\n\n"
            "Served on loopback only. There is no per-route authentication yet: "
            "`POST /api/v1/session` validates an API key but nothing enforces a "
            "session, so do not bind this beyond 127.0.0.1."
        )
        app.tags = [
            {"name": "Health", "description": "Liveness and readiness."},
            {"name": "Session", "description": "API-key login."},
            {"name": "Backend", "description": "Start and stop the simulated backend."},
            {"name": "Clock", "description": "The simulated market clock and its timeline."},
            {"name": "Account", "description": "Balance, positions, fills."},
            {"name": "Orders", "description": "Place, inspect and cancel orders."},
            {"name": "Market", "description": "Snapshots and historical bars."},
        ]

        # Return 503 for all trading/account/market endpoints while the backend
        # is still initialising (login + price-DB preload not yet complete).
        # /health and /favicon.ico are always served so callers can poll readiness.
        # Routes that answer without the backend lock, so a long preload cannot
        # make the server look dead.
        #
        # /health is in here on purpose. It reads three flags -- self._running,
        # backend.is_connected() and self._data_readiness -- and mutates
        # nothing, so a single attribute read is already atomic. Queueing a
        # liveness probe behind the work it is meant to report on defeats the
        # probe: every harness here polls /health to decide the server is up.
        lock_free = frozenset((
            '/health', '/api/v1/info', '/favicon.ico', app.docs_path, app.spec_path,
            app.spec_path.rstrip('/') + '/',
        ))

        @app.before_request
        def _serialise_backend_access():
            """One thread in the backend at a time.

            The backend was written single-threaded: place_order appends to
            orders_committed while the matching loop iterates and mutates the
            same lists, and both move `balance`. That race already existed with
            one request thread; threaded=True would widen it. Holding the lock
            for the whole request keeps the backend's own code unchanged, which
            matters because paper/real override place_order, cancel_order and
            list_trades -- a lock inside the base class would be bypassed by
            exactly the subclasses that need it.
            """
            if request.path in lock_free:
                return None
            self._backend_lock.acquire()
            g._arenax_lock_held = True
            return None

        @app.teardown_request
        def _release_backend_access(exc=None):
            # teardown runs even when the handler raised, so the lock cannot be
            # leaked by a 500.
            if getattr(g, "_arenax_lock_held", False):
                g._arenax_lock_held = False
                self._backend_lock.release()

        @app.before_request
        def _require_backend_ready():
            # /api/v1/backend is exempt because it is how you start a stopped one;
            # /health so liveness is answerable while the backend warms up.
            exempt = ('/health', '/api/v1/backend') + tuple(lock_free)
            if request.path not in exempt and not self._running:
                return jsonify({"ok": False, "error": "backend initializing, please retry"}), 503

        @app.before_request
        def _require_expected_instance():
            # A client that checked this server before trading on it names it
            # on every request. A request meant for another server process --
            # the one that held this port before -- is refused before it can
            # place, cancel or read anything here.
            # /health and /api/v1/info are exempt: they are how a client
            # finds out who is here.
            expected = request.headers.get(INSTANCE_HEADER)
            if (expected and expected != self._instance_id
                    and request.path not in ("/health", "/api/v1/info")):
                return jsonify({"ok": False, "error":
                                f"instance mismatch: this is ArenaX {self._instance_id}, "
                                f"the request is for {expected}"}), 409

        BASE_DIR = os.path.dirname(os.path.abspath(__file__))
        @app.route('/favicon.ico')
        @app.doc(hide=True)
        def favicon():
            return send_from_directory(
                os.path.join(BASE_DIR, 'static'),  # folder for static files
                'cj.ico',  # filename
                mimetype='image/vnd.microsoft.icon'
            )

        @app.get("/health")
        @app.doc(tags=["Health"])
        def health():
            """Liveness and readiness.

            `running` is the backend; `data_readiness` is the price-cache
            preload. Always served, even while the backend is still warming up.
            """
            return jsonify({
                "ok": True,
                "running": self._running,
                # Which backend this is, so a caller reusing a server it
                # found already listening can tell it is the one it wants.
                "backend": getattr(self, "_backend_str", None),
                "instance": getattr(self, "_instance_id", None),
                "backend_connected": self.backend.is_connected() if hasattr(self.backend, "is_connected") else False,
                "data_readiness": self._data_readiness.value,
            })

        @app.put("/api/v1/backend")
        @app.doc(tags=["Backend"])
        def set_backend_running():
            """Start or stop the simulated backend.

            Body: {"running": true|false}
            """
            payload = request.get_json(silent=True) or {}
            if "running" not in payload:
                return jsonify({"ok": False, "error": "running is required"}), 400
            want = bool(payload["running"])
            try:
                if want:
                    self.start_backend()
                else:
                    self.stop_backend()
            except Exception as e:
                # start_backend refuses to come up on a failed login, so answer
                # with the reason instead of a bare 500 traceback.
                return jsonify({"ok": False, "running": self._running,
                                "error": str(e)}), 500
            return jsonify({"ok": True, "running": self._running})

        # Note: for user, they only care about setting "mock current time" / "mock init time"
        # server should record the anchor time (real init time) when receiving requests.
        # User: want to backtest for another period -> set system time -> set playback speed -> start! -> backtest finished -> pause
        # there are 3 levels of stop
        #   1. Only stop time progress (mock current time would stop at a specific point)
        #   2. Kill the backend (endpoint `/control/stop` do this)
        #   3. Stop the whole server (kill the process at OS-level, there will be a systemd service file for this in the future)
        @app.put("/api/v1/clock/origin")
        @app.doc(tags=["Clock"])
        def set_clock_origin():
            """Set where the simulated timeline BEGINS, not the current moment.

            Snaps to 09:00 and, unless told otherwise, also starts the clock and
            refetches the data cache. To move the current moment within an
            existing timeline, PATCH /api/v1/clock instead.

            Body: {"mock_init_time": ISO8601,
                   "auto_start_progress": bool, "auto_preload_data": bool}
            """
            payload = request.get_json(silent=True) or {}
            raw = payload.get("mock_init_time")
            if not raw:
                return jsonify({"ok": False, "error": "mock_init_time is required"}), 400
            try:
                parsed_time = datetime.fromisoformat(raw)
            except (TypeError, ValueError) as exc:
                return jsonify({"ok": False, "error": f"bad mock_init_time: {exc}"}), 400
            # Forward both flags. They used to be dropped here (and commented out
            # in the middleware payload), so a caller asking to set the start date
            # without starting the clock or refetching data silently got both.
            success = self.set_timeline_origin(
                parsed_time,
                auto_start_progress=bool(payload.get("auto_start_progress", True)),
                auto_preload_data=bool(payload.get("auto_preload_data", True)),
            )
            return jsonify({"ok": success})

        @app.patch("/api/v1/clock")
        @app.doc(tags=["Clock"])
        def patch_clock():
            """Move the clock, freeze it, or let it run.

            Body may carry either or both:
              {"mock_current_time": ISO8601}  step to an exact moment. Freezing
                   is part of the semantics -- a derived value cannot be "set"
                   without pinning it, or it drifts away immediately.
              {"paused": true|false}          freeze / resume.

            Both given: the time is applied first, then `paused`. Repeatable,
            which is what makes it usable once per replayed bar.
            """
            payload = request.get_json(silent=True) or {}
            market = getattr(self.backend, "market", None)
            if market is None:
                return jsonify({"ok": False, "error": "no clock on this backend"}), 400
            if "mock_current_time" not in payload and "paused" not in payload:
                return jsonify({"ok": False,
                                "error": "mock_current_time or paused is required"}), 400

            resp = {"ok": True}
            try:
                if "mock_current_time" in payload:
                    if not hasattr(market, "set_market_time"):
                        return jsonify({"ok": False,
                                        "error": "steppable clock not supported"}), 400
                    try:
                        parsed = datetime.fromisoformat(payload["mock_current_time"])
                    except (TypeError, ValueError) as exc:
                        return jsonify({"ok": False,
                                        "error": f"bad mock_current_time: {exc}"}), 400
                    resp["mock_current_time"] = market.set_market_time(parsed).isoformat()

                if "paused" in payload:
                    want_paused = bool(payload["paused"])
                    method = "pause_time_progress" if want_paused else "resume_time_progress"
                    if not hasattr(market, method):
                        return jsonify({"ok": False,
                                        "error": f"{method} not supported"}), 400
                    moment = getattr(market, method)()
                    resp["paused"] = want_paused
                    resp["mock_current_time"] = moment.isoformat()
                return jsonify(resp), 200
            except Exception as e:
                return jsonify({"ok": False, "error": str(e)}), 500

        @app.get("/api/v1/clock")
        @app.doc(tags=["Clock"])
        def get_clock():
            """Read the simulated clock.

            All datetime fields are ISO 8601 naive datetimes representing
            Asia/Taipei local time; callers must NOT apply any timezone
            conversion.
            """
            t = self.backend.market.get_market_time()

            if self._skip_non_trading_hours:
                self._skip_to_trading_hours()

            # All datetime fields are serialised as ISO 8601 strings.
            # They are naive datetimes representing Asia/Taipei local time;
            # callers must NOT apply any timezone conversion.
            return jsonify({
                "real_init_time":    t["real_init_time"].isoformat(),
                "real_current_time": t["real_current_time"].isoformat(),
                "mock_init_time":    t["mock_init_time"].isoformat(),
                "mock_current_time": t["mock_current_time"].isoformat(),
                "playback_speed": t["playback_speed"],
                "paused": t.get("paused", False),
                "paused_time": t["paused_time"].isoformat() if t.get("paused_time") else None,
            })

        @app.get("/api/v1/clock/timeline")
        @app.doc(tags=["Clock"])
        def get_clock_timeline():
            """The moments a replay steps through. Query: symbols, start, end, interval.

            The union of the symbols' bar timestamps in the half-open window
            [start, end), sorted, as ISO 8601. Timestamps only, no prices, and
            not limited by the clock: a replay driver has to know where the
            bars are before it can step to them, while the bars themselves
            (GET /api/v1/market/<symbol>/kbars) stay hidden until the clock
            reaches them.
            """
            symbols = [s.strip() for s in (request.args.get("symbols") or "").split(",")
                       if s.strip()]
            interval = request.args.get("interval", "1m")
            if not symbols:
                return jsonify({"ok": False, "error": "symbols is required"}), 400
            try:
                start, end = to_window(request.args.get("start"), request.args.get("end"))
            except (TypeError, ValueError):
                return jsonify({"ok": False,
                                "error": "start and end must be ISO dates or datetimes"}), 400
            try:
                stamps = sorted({k.timestamp for sym in symbols
                                 for k in self.backend.data.get_kbars(sym, start, end, interval)})
            except Exception:
                # Details stay in the server log; a client gets no stack trace.
                log.exception("timeline %s failed", one_line(",".join(symbols)))
                return jsonify({"ok": False, "error": "could not read the timeline"}), 500
            return jsonify({"ok": True, "result": [t.isoformat() for t in stamps]}), 200

        @app.get("/api/v1/info")
        @app.doc(tags=["Health"])
        def get_info():
            """Which server this is and what it trades on. Read-only, no secrets.

            For a person or a tool checking the environment before trading:
            the CJTrade version and commit, this process, the backend, every
            setting with where it came from (flag, environment, .cjsys or
            default), and for paper and real the Sinopac session behind it --
            simulation or production, and which account. Always served, even
            while the backend is still warming up, like /health.
            """
            from cjtrade.pkgs import version
            return jsonify({
                "ok": True,
                "server": {
                    **version.describe(),
                    "instance": self._instance_id,
                    "pid": os.getpid(),
                    "started_at": self._started_at.isoformat(timespec="seconds"),
                    "python": sys.version.split()[0],
                    "host": self.host,
                    "port": self.port,
                },
                "backend": {
                    "name": self._backend_str,
                    "running": self._running,
                    "connected": (self.backend.is_connected()
                                  if hasattr(self.backend, "is_connected") else False),
                    "data_readiness": self._data_readiness.value,
                },
                "settings": self.settings.public()["settings"],
                "broker_account": _describe_account(getattr(self.backend, "real_account", None)),
            })

        @app.get("/api/v1/config")
        @app.doc(tags=["Health"])
        def get_config():
            """The server's resolved configuration, with secrets withheld.

            external_config is the broker credential set loaded from *.cjconf
            (API key, secret key, CA password, news API key). This route used to
            return it verbatim and is not behind any authentication, so a plain
            GET handed out live Sinopac credentials. Secret values are replaced
            with "<redacted>" and only their key names are reported, which is
            all the admin shell ever displayed them for.
            """
            return jsonify({
                **self.settings.public(),
                "credentials": _redact_secrets(external_config),
            })

        @app.post("/api/v1/session")
        @app.doc(tags=["Session"])
        def open_session():
            """Authenticate. Body: {"api_key": "..."}"""
            payload = request.get_json(silent=True) or {}
            api_key = payload.get("api_key")
            if api_key in self._valid_api_keys:
                # Never the key, not even part of it.
                log.info("login ok")
                return jsonify({"ok": True, "message": "Login successful"})
            else:
                log.warning("login failed: invalid api key")
                return jsonify({"ok": False, "message": "Invalid API key"}), 401

        @app.delete("/api/v1/session")
        @app.doc(tags=["Session"])
        def close_session():
            """Log out."""
            return jsonify({"ok": True, "message": "Logout successful"})

        @app.get("/api/v1/account")
        @app.doc(tags=["Account"])
        def get_account():
            """Balance, positions and orders in one read.

            One representation rather than three endpoints because every caller
            wants them from the same instant -- fetching them separately gives
            views taken a round-trip apart.
            """
            b = self.backend.account_balance()
            p = self.backend.list_positions()
            o = self.backend.list_trades()
            return jsonify({
                "ok": True,
                "balance": b if b is not None else None,
                "positions": p if p is not None else None,
                "orders": o if o is not None else None,
            })

        @app.get("/api/v1/account/fills")
        @app.doc(tags=["Account"])
        def get_account_fills():
            """Everything needed to build a BacktestResult client-side.

            The backend only records; the client decides how to analyse. The
            two balances ride along because a fill history is meaningless
            without the bracket it sits in.

            NOTE: equity_curve is intentionally NOT here. The client
            (the CJTrade app) records it locally during the run so the server
            does not accumulate unbounded in-memory data across sessions.

            Query (both optional, and omitting both is the old behaviour):
              session_id  only this run's fills. Clients filtered this
                          themselves, which meant downloading every other
                          run's fills in order to discard them.
              limit       the most recent N only. fill_history only ever grows,
                          so a client polling this during a long run was
                          fetching a body that got bigger all day.
            """
            # A backend whose fills happen elsewhere (real: at Sinopac)
            # records them on demand; the simulated ones record as they match.
            stale = False
            refresh = getattr(self.backend, "refresh_fills", None)
            if refresh is not None:
                try:
                    refresh()
                except Exception as exc:
                    log.warning("refresh fills failed, serving what is recorded: %s", exc)
                    stale = True
            state = self.backend.account_state
            fills = state.fill_history
            wanted = request.args.get("session_id")
            if wanted is not None:
                fills = [f for f in fills if f.get("session_id") == wanted]
            raw_limit = request.args.get("limit")
            total = len(fills)
            if raw_limit is not None:
                try:
                    limit = int(raw_limit)
                except ValueError:
                    return jsonify({"ok": False,
                                    "error": f"bad limit: {raw_limit!r}"}), 400
                if limit > 0:
                    fills = fills[-limit:]
            return jsonify({
                "ok": True,
                "initial_balance": state.initial_balance,
                "final_balance": state.balance,
                "fill_history": fills,
                # So a caller can tell a truncated answer from a complete one
                # instead of inferring it from the length it asked for.
                "total": total,
                "truncated": len(fills) < total,
                # True when the broker could not be asked: these are the fills
                # recorded so far, and there may be newer ones.
                "stale": stale,
            })

        @app.get("/api/v1/orders")
        @app.doc(tags=["Orders"])
        def list_orders():
            """Every order this session knows about, resting ones included.

            Query:
              open_only=true   only orders that are not finished.

            Worth knowing why that option exists: the full list is built fresh
            on every call, one object per order the session has ever seen, so
            its cost grows for the whole life of the server. A caller that only
            wants to know what is still resting -- which is what polling for
            fills actually needs -- can ask for that instead and pay for the
            resting orders alone.
            """
            o = self.backend.list_trades() or []
            if request.args.get("open_only", "").lower() in ("1", "true", "yes"):
                o = [t for t in o if t.status not in _FINISHED_ORDER_STATUSES]
            return jsonify({"ok": True, "orders": o})

        @app.post("/api/v1/orders")
        @app.doc(tags=["Orders"])
        def place_order():
            """Place an order.

            `id` is the caller's: it is kept as-is so the client and the server
            can talk about the same order afterwards, instead of the factory
            minting a second identity for it.
            """
            payload = request.get_json(silent=True) or {}
            product_payload = payload.get("product") or {}
            action = payload.get("action")
            price = payload.get("price")
            quantity = payload.get("quantity")
            price_type = payload.get("price_type")
            order_type = payload.get("order_type")
            created_at = payload.get("created_at")
            order_lot = payload.get("order_lot")
            opt_field = payload.get("opt_field")
            id = payload.get("id")   # <-- REALLY IMPORTANT bcuz we don't want to let factory method generate a new ID
            if not all([product_payload, action, price is not None, quantity is not None, price_type, order_type, order_lot]):
                return jsonify({"ok": False, "error": "Missing required order fields"}), 400
            try:
                # Build Product from incoming dict
                product = Product(**product_payload) if isinstance(product_payload, dict) else Product(symbol=product_payload)

                # Normalize order_lot: could be string or already enum name
                try:
                    # TODO: to-check, should be OrderLot(order_lot) or order_lot directly
                    order_lot_enum = OrderLot(order_lot) if isinstance(order_lot, str) else OrderLot(order_lot)
                except Exception:
                    # Fallback: try boolean mapping
                    order_lot_enum = OrderLot.IntraDayOdd if str(order_lot).lower() in ["1", "true", "yes"] else OrderLot.Common

                order = Order(
                    product=product,
                    action=OrderAction(action),
                    price=float(price),
                    quantity=int(quantity),
                    price_type=PriceType(price_type),
                    order_type=OrderType(order_type),
                    order_lot=order_lot_enum,
                    created_at=datetime.fromisoformat(created_at),
                    id=id,
                    opt_field=opt_field,
                )
                result = self.backend.place_order(order)
                log.info("@%s order %s %s %s.%s x%d px=%s %s/%s/%s opt={%s} -> %s",
                         f"{order.created_at:%Y-%m-%d %H:%M}", order.id,
                         order.action.value, product.symbol, product.exchange,
                         order.quantity, order.price, order.price_type.value,
                         order.order_type.value, order.order_lot.value,
                         kv(order.opt_field),
                         (f"{result.status.value} ({result.message})"
                          # linked_order is usually the order's own id; only a
                          # different one says something.
                          + (f" linked={result.linked_order}"
                             if result.linked_order and result.linked_order != order.id else "")
                          if result else None))
                return jsonify({"ok":True, "result": result.to_dict() if result else None}), 200
            except Exception as e:
                return jsonify({"ok": False, "error": str(e)}), 500

        @app.delete("/api/v1/orders/<string:order_id>")
        @app.doc(tags=["Orders"])
        def cancel_order(order_id: str):
            """Cancel a resting order."""
            try:
                result = self.backend.cancel_order(order_id)
                log.info("cancel order %s -> %s", order_id, result.__dict__ if result else None)
                return jsonify({"ok": True, "result": result.to_dict() if result else None}), 200
            except Exception as e:
                return jsonify({"ok": False, "error": str(e)}), 500

        @app.get("/api/v1/orders/<string:order_id>")
        @app.doc(tags=["Orders"])
        def get_order(order_id: str):
            """Current status of one order, refreshed against the market.

            A read, which is why it is a GET: the backend re-runs the fill check
            and reports, it performs no transition of its own. It used to be
            POST /trade/sync-state, which read like a mutation.
            """
            try:
                result = self.backend.sync_state(order_id)
                return jsonify({"ok": True, "result": result.to_dict() if result else None}), 200
            except Exception as e:
                return jsonify({"ok": False, "error": str(e)}), 500

        @app.get("/api/v1/market/<string:symbol>/snapshot")
        @app.doc(tags=["Market"])
        def market_snapshot(symbol: str):
            """Latest OHLCV snapshot for one symbol."""
            try:
                price = self.backend.snapshot(symbol)
            except Exception as e:
                # A broker whose session dropped is an upstream failure, not a
                # bug in this route. Unwrapped, it came out as a 500 carrying a
                # Flask traceback for every snapshot for the rest of the
                # session -- which buries the one line that says what broke.
                log.warning("snapshot for %s failed: %s", symbol, e)
                return jsonify({"ok": False, "symbol": symbol,
                                "error": str(e)}), 503
            resp = {"ok": True, "symbol": symbol, "price": price.to_dict() if price else None}
            if self._data_readiness != DataReadiness.ALL_SET:
                resp["warning"] = f"data_readiness={self._data_readiness.value}; result may be inaccurate"
            return jsonify(resp)

        @app.get("/api/v1/market/data-availability")
        @app.doc(tags=["Market"])
        def market_data_availability():
            """How far back the price source reaches, per interval. Informational.

            ``earliest`` maps each interval the source serves to the first
            moment its downloading sources can serve it (ISO 8601), or null
            when nothing limits it, as the sources declare in their
            Capabilities. Cache files are not counted: what one holds is
            asked for with the kbars route. Clients should NOT use this to
            decide whether to call kbars, which handles source selection.
            """
            source = getattr(self.backend, "market_data", None)
            caps = source.capabilities if source is not None else None
            intervals = sorted(caps.intervals) if caps else []
            earliest = {}
            for interval in intervals:
                moment = source.earliest_bar(interval)
                earliest[interval] = moment.isoformat() if moment else None
            return jsonify({
                "ok": True,
                "source": source.name if source is not None else None,
                "intervals": intervals,
                "earliest": earliest,
                "has_real_broker": self.backend.real_account is not None,
            }), 200

        @app.get("/api/v1/market/<string:symbol>/kbars")
        @app.doc(tags=["Market"])
        def market_kbars(symbol: str):
            """Closed bars. Query: start, end, interval (1m|5m|1h|1d).

            start/end are whole dates (end inclusive) or ISO datetimes (a
            half-open window). Bars that have not closed on the simulated
            clock are left out. The source is the one the server was started
            with (--data), behind its price cache; there is deliberately no way
            to ask for one, so callers cannot depend on where bars came from.
            """
            start = request.args.get("start")
            end = request.args.get("end")
            interval = request.args.get("interval", "1m")
            _SUPPORTED_INTERVALS = {"1m", "5m", "1h", "1d"}
            if interval not in _SUPPORTED_INTERVALS:
                return jsonify({
                    "ok": False,
                    "error": f"Unsupported interval '{interval}'. Supported: {sorted(_SUPPORTED_INTERVALS)}"
                }), 400
            try:
                kbars = self.backend.kbars(symbol, start, end, interval)
                log.debug("kbars %s n=%d first=%s", symbol, len(kbars),
                          kbars[0].__dict__ if kbars else None)
                resp = {"ok": True, "result": [kb.__dict__ for kb in kbars]}
                if self._data_readiness != DataReadiness.ALL_SET:
                    resp["warning"] = f"data_readiness={self._data_readiness.value}; result may be inaccurate"
                return jsonify(resp), 200
            except Exception as e:
                return jsonify({"ok": False, "error": str(e)}), 500

        # Deliberately absent, all four had no client and were removed with the
        # move to /api/v1:
        #   GET  /control/get-price            duplicate of the snapshot route,
        #                                      and it returned str(Snapshot)
        #   GET  /market/kbars_yfinance        named its data source in the URL
        #   GET  /trade/get-broker-name        read backend.broker_name, which
        #                                      does not exist -> always "unknown"
        #   POST /trade/register-order-callback a 501 stub. A callback is a local
        #                                      function; it cannot be POSTed. The
        #                                      REST shape for this is an event
        #                                      log the adapter polls -- see the
        #                                      note in arenax_broker_api.
        return app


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
