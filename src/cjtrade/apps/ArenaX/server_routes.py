"""The HTTP face of ArenaX_BrokerSideServer: routes, request guards, payload parsing.

Usage::

    app = create_app(server)      # server: ArenaX_BrokerSideServer
    app.test_client().get("/health")
"""
import os
import sys
from datetime import datetime

from apiflask import APIFlask
from cjtrade.apps.ArenaX.server_config import _describe_account
from cjtrade.apps.ArenaX.server_config import _redact_secrets
from cjtrade.apps.ArenaX.server_config import external_config
from cjtrade.pkgs.logger import at
from cjtrade.pkgs.logger import get_logger
from cjtrade.pkgs.logger import kv
from cjtrade.pkgs.logger import one_line
from cjtrade.pkgs.marketdata.base import to_window
from cjtrade.pkgs.models.order import Order
from cjtrade.pkgs.models.order import OrderAction
from cjtrade.pkgs.models.order import OrderLot
from cjtrade.pkgs.models.order import OrderStatus
from cjtrade.pkgs.models.order import OrderType
from cjtrade.pkgs.models.order import PriceType
from cjtrade.pkgs.models.product import Product
from flask import g
from flask import jsonify
from flask import request
from flask import send_from_directory

log = get_logger("ArenaX.server")

_HERE = os.path.dirname(os.path.abspath(__file__))

# Request header naming the server process a client expects; see _guard.
# Also in pkgs/brokers/arenax/arenax_middleware.py.
INSTANCE_HEADER = "X-ArenaX-Instance"

# Statuses an order cannot leave. Used by GET /api/v1/orders?open_only=true.
# Spelled out as values because that is what Trade.status carries over the wire.
_FINISHED_ORDER_STATUSES = frozenset((
    OrderStatus.FILLED.value,
    OrderStatus.CANCELLED.value,
    OrderStatus.REJECTED.value,
))

_ORDER_FIELDS = ("product", "action", "price", "quantity", "price_type",
                 "order_type", "order_lot")


def _has_order_fields(payload: dict) -> bool:
    """Every field an order needs is present (price and quantity may be 0)."""
    return all(payload.get(k) is not None if k in ("price", "quantity") else payload.get(k)
               for k in _ORDER_FIELDS)


def _order_from_payload(payload: dict) -> Order:
    """The Order a POST /api/v1/orders body describes, keeping the caller's id."""
    product_payload = payload["product"]
    product = (Product(**product_payload) if isinstance(product_payload, dict)
               else Product(symbol=product_payload))
    order_lot = payload["order_lot"]
    try:
        order_lot_enum = OrderLot(order_lot)
    except Exception:
        # Older clients sent a boolean for "odd lot".
        order_lot_enum = (OrderLot.IntraDayOdd if str(order_lot).lower() in ["1", "true", "yes"]
                          else OrderLot.Common)
    return Order(
        product=product,
        action=OrderAction(payload["action"]),
        price=float(payload["price"]),
        quantity=int(payload["quantity"]),
        price_type=PriceType(payload["price_type"]),
        order_type=OrderType(payload["order_type"]),
        order_lot=order_lot_enum,
        created_at=datetime.fromisoformat(payload.get("created_at")),
        # The caller's id, kept so client and server talk about the same order.
        id=payload.get("id"),
        lot_policy=payload.get("lot_policy") or "auto",
        parent_id=payload.get("parent_id"),
        opt_field=payload.get("opt_field") or {},
    )


def create_app(server) -> APIFlask:
    """The Flask app serving `server` (an ArenaX_BrokerSideServer)."""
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

    # Which guard each path skips. Every other path gets all three.
    #   unlocked:      answered without the backend lock, so a long preload cannot
    #                  make the server look dead. /health reads flags only.
    #   before_start:  served while the backend is not running yet; PUT
    #                  /api/v1/backend is how a stopped one is started.
    #   any_instance:  how a client finds out which server process is here.
    unlocked = frozenset((
        '/health', '/api/v1/info', '/favicon.ico', app.docs_path, app.spec_path,
        app.spec_path.rstrip('/') + '/',
    ))
    before_start = unlocked | {'/api/v1/backend'}
    any_instance = frozenset(('/health', '/api/v1/info'))

    @app.before_request
    def _guard():
        """Serialise backend access, refuse while starting, refuse another instance's request.

        One thread in the backend at a time: the backend was written
        single-threaded (place_order appends to orders_committed while the
        matching loop iterates the same lists). Holding the lock for the whole
        request keeps it that way, including in the paper/real overrides.
        """
        path = request.path
        if path not in unlocked:
            server._backend_lock.acquire()
            g._arenax_lock_held = True
        if path not in before_start and not server._running:
            return jsonify({"ok": False, "error": "backend initializing, please retry"}), 503
        # A client that checked this server names it on every request, so a
        # request meant for the process that held this port before is refused.
        expected = request.headers.get(INSTANCE_HEADER)
        if expected and expected != server._instance_id and path not in any_instance:
            return jsonify({"ok": False, "error":
                            f"instance mismatch: this is ArenaX {server._instance_id}, "
                            f"the request is for {expected}"}), 409
        return None

    @app.teardown_request
    def _release_backend_access(exc=None):
        # teardown runs even when the handler raised, so the lock cannot be
        # leaked by a 500.
        if getattr(g, "_arenax_lock_held", False):
            g._arenax_lock_held = False
            server._backend_lock.release()

    @app.route('/favicon.ico')
    @app.doc(hide=True)
    def favicon():
        return send_from_directory(
            os.path.join(_HERE, 'static'),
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
            "running": server._running,
            # Which backend this is, so a caller reusing a server it
            # found already listening can tell it is the one it wants.
            "backend": getattr(server, "_backend_str", None),
            "instance": getattr(server, "_instance_id", None),
            "backend_connected": server.backend.is_connected() if hasattr(server.backend, "is_connected") else False,
            "data_readiness": server._data_readiness.value,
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
                server.start_backend()
            else:
                server.stop_backend()
        except Exception as e:
            # start_backend refuses to come up on a failed login, so answer
            # with the reason instead of a bare 500 traceback.
            return jsonify({"ok": False, "running": server._running,
                            "error": str(e)}), 500
        return jsonify({"ok": True, "running": server._running})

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
        success = server.set_timeline_origin(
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
        market = getattr(server.backend, "market", None)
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
                except (TypeError, ValueError):
                    log.warning("Invalid mock_current_time in patch_clock payload")
                    return jsonify({"ok": False,
                                    "error": "bad mock_current_time format"}), 400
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
        except Exception:
            log.exception("Unexpected error while patching clock")
            return jsonify({"ok": False, "error": "internal error"}), 500

    @app.get("/api/v1/clock")
    @app.doc(tags=["Clock"])
    def get_clock():
        """Read the simulated clock.

        All datetime fields are ISO 8601 naive datetimes representing
        Asia/Taipei local time; callers must NOT apply any timezone
        conversion.
        """
        t = server.backend.market.get_market_time()

        if server._skip_non_trading_hours:
            server._skip_to_trading_hours()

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
                             for k in server.backend.data.get_kbars(sym, start, end, interval)})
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
                "instance": server._instance_id,
                "pid": os.getpid(),
                "started_at": server._started_at.isoformat(timespec="seconds"),
                "python": sys.version.split()[0],
                "host": server.host,
                "port": server.port,
            },
            "backend": {
                "name": server._backend_str,
                "running": server._running,
                "connected": (server.backend.is_connected()
                              if hasattr(server.backend, "is_connected") else False),
                "data_readiness": server._data_readiness.value,
            },
            "settings": server.settings.public()["settings"],
            "broker_account": _describe_account(getattr(server.backend, "real_account", None)),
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
            **server.settings.public(),
            "credentials": _redact_secrets(external_config),
        })

    @app.post("/api/v1/session")
    @app.doc(tags=["Session"])
    def open_session():
        """Authenticate. Body: {"api_key": "..."}"""
        payload = request.get_json(silent=True) or {}
        api_key = payload.get("api_key")
        if api_key in server._valid_api_keys:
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
        b = server.backend.account_balance()
        p = server.backend.list_positions()
        o = server.backend.list_trades()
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
        refresh = getattr(server.backend, "refresh_fills", None)
        if refresh is not None:
            try:
                refresh()
            except Exception as exc:
                log.warning("refresh fills failed, serving what is recorded: %s", exc)
                stale = True
        state = server.backend.account_state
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
        o = server.backend.list_trades() or []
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
        if not _has_order_fields(payload):
            return jsonify({"ok": False, "error": "Missing required order fields"}), 400
        try:
            order = _order_from_payload(payload)
            result = server.backend.place_order(order)
            log.info("order %s %s %s.%s x%d px=%s %s/%s/%s opt={%s} -> %s",
                     order.id,
                     order.action.value, order.product.symbol, order.product.exchange,
                     order.quantity, order.price, order.price_type.value,
                     order.order_type.value, order.order_lot.value,
                     kv(order.opt_field),
                     (f"{result.status.value} ({result.message})"
                      # linked_order is usually the order's own id; only a
                      # different one says something.
                      + (f" linked={result.linked_order}"
                         if result.linked_order and result.linked_order != order.id else "")
                      if result else None), extra=at(order.created_at))
            return jsonify({"ok":True, "result": result.to_dict() if result else None}), 200
        except Exception as e:
            log.exception("place_order failed: %s", e)
            return jsonify({"ok": False, "error": "Internal server error"}), 500

    @app.delete("/api/v1/orders/<string:order_id>")
    @app.doc(tags=["Orders"])
    def cancel_order(order_id: str):
        """Cancel a resting order."""
        try:
            result = server.backend.cancel_order(order_id)
            log.info("cancel order %s -> %s", order_id, result.__dict__ if result else None)
            return jsonify({"ok": True, "result": result.to_dict() if result else None}), 200
        except Exception as e:
            log.exception("cancel_order failed for order_id=%s: %s", order_id, e)
            return jsonify({"ok": False, "error": "Internal server error"}), 500

    @app.get("/api/v1/orders/<string:order_id>")
    @app.doc(tags=["Orders"])
    def get_order(order_id: str):
        """Current status of one order, refreshed against the market.

        A read, which is why it is a GET: the backend re-runs the fill check
        and reports, it performs no transition of its own. It used to be
        POST /trade/sync-state, which read like a mutation.
        """
        try:
            result = server.backend.sync_state(order_id)
            return jsonify({"ok": True, "result": result.to_dict() if result else None}), 200
        except Exception:
            log.exception("failed to sync order state for order_id=%s", order_id)
            return jsonify({"ok": False, "error": "Internal server error"}), 500

    @app.get("/api/v1/market/<string:symbol>/snapshot")
    @app.doc(tags=["Market"])
    def market_snapshot(symbol: str):
        """Latest OHLCV snapshot for one symbol."""
        try:
            price = server.backend.snapshot(symbol)
        except Exception:
            # A broker whose session dropped is an upstream failure, not a
            # bug in this route. Unwrapped, it came out as a 500 carrying a
            # Flask traceback for every snapshot for the rest of the
            # session -- which buries the one line that says what broke.
            log.exception("snapshot for %s failed", symbol)
            return jsonify({"ok": False, "symbol": symbol,
                            "error": "market snapshot unavailable"}), 503
        resp = {"ok": True, "symbol": symbol, "price": price.to_dict() if price else None}
        if server.data_warning():
            resp["warning"] = server.data_warning()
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
        source = getattr(server.backend, "market_data", None)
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
            "has_real_broker": server.backend.real_account is not None,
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
            kbars = server.backend.kbars(symbol, start, end, interval)
            log.debug("kbars %s n=%d first=%s", symbol, len(kbars),
                      kbars[0].__dict__ if kbars else None)
            resp = {"ok": True, "result": [kb.__dict__ for kb in kbars]}
            if server.data_warning():
                resp["warning"] = server.data_warning()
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
