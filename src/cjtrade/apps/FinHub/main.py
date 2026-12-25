"""FinHub — the front end for the CJTrade trading engine.

Three things the UI needs and three sources for them, each the only one that
can answer its own questions:

    engine  (:8898, read-only)  what the bots are doing right now
    broker  (:8802)             the account, the orders, the market
    FinHub's own DB             that a run happened, and who placed what by hand

Every one of those calls is made here, server-side. The browser talks only to
FinHub — see clients/__init__.py for why that is the whole design and not a
detail.
"""
import asyncio
import json
import uuid
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Optional

from cjtrade.apps.FinHub import auth
from cjtrade.apps.FinHub import models
from cjtrade.apps.FinHub import schemas
from cjtrade.apps.FinHub.auth import get_current_user
from cjtrade.apps.FinHub.clients import ArenaXClient
from cjtrade.apps.FinHub.clients import BadSegment
from cjtrade.apps.FinHub.clients import BrokerError
from cjtrade.apps.FinHub.clients import EngineClient
from cjtrade.apps.FinHub.clients import EngineUnavailable
from cjtrade.apps.FinHub.clients import RunConfig
from cjtrade.apps.FinHub.clients import RunSupervisor
from cjtrade.apps.FinHub.clients import StrategyTool
from cjtrade.apps.FinHub.clients import StrategyToolError
from cjtrade.apps.FinHub.clients import SupervisorError
from cjtrade.apps.FinHub.clients.supervisor import REAL_MODE
from cjtrade.apps.FinHub.config import settings
from cjtrade.apps.FinHub.database import engine as db_engine
from cjtrade.apps.FinHub.database import get_db
from cjtrade.pkgs import paths
from cjtrade.pkgs.logger import get_logger
from cjtrade.pkgs.models.order import OrderLot
from cjtrade.pkgs.models.order import OrderStatus
from cjtrade.pkgs.models.product import Product
from cjtrade.pkgs.venue import aggregate_status
from cjtrade.pkgs.venue import rules_for
from fastapi import Depends
from fastapi import FastAPI
from fastapi import HTTPException
from fastapi import Request
from fastapi import Response
from fastapi.responses import HTMLResponse
from fastapi.responses import PlainTextResponse
from fastapi.security import OAuth2PasswordRequestForm
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import or_
from sqlalchemy.orm import Session

log = get_logger("FinHub")

BASE_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))


def _static_url(path: str) -> str:
    """``/static/<path>?v=<mtime>``, so a browser fetches a changed file again.

    The static routes send no Cache-Control, so a browser guesses how long to
    reuse its copy, and for a file untouched for days it guesses hours. After
    an update that served new HTML with the previous app.js. The modification
    time rather than the package version, because two builds of one version
    can differ, as they do in a checkout.
    """
    try:
        stamp = int((BASE_DIR / "static" / path).stat().st_mtime)
    except OSError:
        stamp = 0
    return f"/static/{path}?v={stamp}"


templates.env.globals["static_url"] = _static_url

engine_client = EngineClient(settings.engine_base_url)
broker_client = ArenaXClient(settings.arenax_base_url, settings.ARENAX_API_KEY)
supervisor = RunSupervisor(python=settings.PYTHON,
                           log_dir=settings.RUN_LOG_DIR)
strategy_tool = StrategyTool(python=settings.PYTHON)
# How the engine client finds the current run's control token. Asked for each
# call rather than copied, so it is never stale: the token belongs to a run,
# and the supervisor forgets it the moment that run's children are gone.
engine_client.token_provider = lambda: supervisor.control_token


# ══════════════════════════════════════════════════════════════════════════════
#  Lifespan
# ══════════════════════════════════════════════════════════════════════════════

def _close_out_orphaned_runs() -> None:
    """Mark runs that were in flight when FinHub last stopped.

    The supervisor keeps its children in memory, so a FinHub that is killed --
    a reboot, a crash, a Ctrl-C in the wrong window -- comes back with no idea
    that run 10 ever existed. `_watch_run` then skips it forever, because it
    bails on `run_id is None`, and the row sits at "running" describing
    processes that died with the machine.

    Said as "interrupted" rather than "finished" or "failed": nothing is known
    about how it ended, and claiming either would be inventing a result.
    """
    from cjtrade.apps.FinHub.database import SessionLocal

    with SessionLocal() as db:
        stale = (db.query(models.Run)
                 .filter(models.Run.status.in_(("starting", "running")))
                 .all())
        for run in stale:
            run.status = "interrupted"
            run.ended_at = run.ended_at or datetime.utcnow()
            run.error = (run.error or
                         "FinHub stopped while this run was in flight, so how "
                         "it ended was never recorded. Its processes did not "
                         "survive.")
        if stale:
            db.commit()
            log.warning("marked %d run(s) as interrupted: %s", len(stale),
                        ", ".join(str(r.id) for r in stale))


def _ensure_schema() -> None:
    """Add columns that `create_all` cannot, because the table already exists.

    There is no migration tool here, and for a handful of nullable columns on
    a single-file SQLite database one is hard to justify. What is not
    justifiable is a new column silently not existing: `create_all` creates
    missing *tables* and ignores missing columns, so an older finhub.db would
    answer every query with "no such column" until somebody deleted it.

    Narrow on purpose -- only ever adds a nullable column. Anything that needs
    a backfill, a rename or a type change needs a real migration and should
    not be smuggled in here.
    """
    from sqlalchemy import inspect
    from sqlalchemy import text

    additions = {
        # (table, column): DDL
        ("bot_slots", "strategy_id"): "INTEGER REFERENCES strategies(id)",
        # NOT NULL with a default, so existing rows become enabled rather than
        # null -- a strategy that predates the column was trading, and the
        # migration should not quietly switch it off.
        ("strategies", "enabled"): "INTEGER NOT NULL DEFAULT 1",
        ("strategies", "seeded_from"): "VARCHAR",
        ("users", "examples_seeded"): "INTEGER NOT NULL DEFAULT 0",
        # Defaulted to 1m because that is what every run before this column
        # existed actually used -- the engine had the interval hardcoded.
        ("runs", "interval"): "VARCHAR NOT NULL DEFAULT '1m'",
        # Null on older rows: their market time was never recorded.
        ("manual_orders", "market_time"): "VARCHAR",
        ("runs", "bot_results"): "TEXT",
    }

    inspector = inspect(db_engine)
    tables = set(inspector.get_table_names())
    with db_engine.begin() as connection:
        for (table, column), ddl in additions.items():
            if table not in tables:
                continue            # create_all will make it with the column
            existing = {c["name"] for c in inspector.get_columns(table)}
            if column in existing:
                continue
            connection.execute(
                text(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}"))
            log.warning("added %s.%s to an existing database", table, column)


@asynccontextmanager
async def lifespan(app: FastAPI):
    models.Base.metadata.create_all(bind=db_engine)
    _ensure_schema()
    # Before the watcher starts, so it never sees a row it cannot explain.
    _close_out_orphaned_runs()
    log.info("engine status API : %s", settings.engine_base_url)
    log.info("arenax broker     : %s", settings.arenax_base_url)
    log.info("run logs          : %s", settings.RUN_LOG_DIR)
    watcher = asyncio.create_task(_watch_run(), name="run_watcher")
    try:
        yield
    finally:
        watcher.cancel()
        # This is the lifetime tie the supervisor exists for: closing FinHub
        # closes the run it started, rather than leaving an engine trading into
        # a broker with nobody watching either.
        await supervisor.shutdown()


async def _watch_run() -> None:
    """Notice when the engine process ends and close out its Run row.

    Polling rather than waiting on the process: the row has to be updated from
    the engine's *last reported* state, and that has to be read before the
    status API goes away with the process. So this samples while it is alive
    and writes what it last saw once it is not.
    """
    from cjtrade.apps.FinHub.database import SessionLocal

    # The engine's own numbers, kept from the last successful poll. They have
    # to be remembered rather than fetched at the end, because the thing that
    # reports them is the process that just exited.
    last_status: dict = {}
    last_trips: dict = {}

    while True:
        try:
            await asyncio.sleep(2.0)
            run_id = supervisor.run_id
            # Nothing to watch, or the engine has not been spawned yet. The
            # second case is the whole reason this is not just `not busy`:
            # starting a run sets the run id and then waits for the broker, so
            # for up to a minute and a half there is a run with no engine, and
            # treating that as "the engine has exited" finalised runs before
            # they began.
            if run_id is None or not supervisor.engine_started:
                continue

            if supervisor.engine_alive:
                try:
                    status = await engine_client.status()
                except EngineUnavailable:
                    status = None       # status site already torn down
                if status:
                    last_status = status
                    with SessionLocal() as db:
                        run = db.get(models.Run, run_id)
                        if run is not None and run.status == "starting":
                            run.status = "running"
                            run.session_id = status.get("session_id")
                            db.commit()
                    try:
                        trips = await engine_client.roundtrips()
                        if trips and trips.get("available"):
                            last_trips = trips
                    except EngineUnavailable:
                        pass
                continue

            # The engine is gone. Write what it last said, then release the
            # broker it was driving.
            exit_code = supervisor.engine_exit()
            with SessionLocal() as db:
                run = db.get(models.Run, run_id)
                if run is not None and run.ended_at is None:
                    _finalise_run(run, last_status, last_trips, exit_code,
                                  supervisor.tail(400))
                    db.commit()
                    log.info("run %s %s (exit %s)", run_id, run.status, exit_code)
            last_status, last_trips = {}, {}
            # Stops the leftover broker. Deliberate: a server reused across two
            # runs hands the second one the first one's balance, because the
            # account starts fresh once per server process (--account-start
            # defaults to fresh). Ending it here is what makes the next run
            # start from a clean account.
            # For this run only: a successor may have started since the
            # engine exited, and its processes are not this watcher's to stop.
            try:
                await supervisor.stop(run_id=run_id)
            except SupervisorError:
                pass
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("run watcher hiccup — continuing")


def _finalise_run(run: models.Run, status: dict, trips: dict,
                  exit_code: Optional[int], tail: str) -> None:
    """Copy the engine's last word onto the Run row.

    Done from remembered samples rather than a fresh read, because by now there
    is no engine to ask. A run whose engine never reported anything keeps
    nulls, which is the honest answer and is why the UI offers the log for
    those instead of a summary.
    """
    run.ended_at = datetime.utcnow()
    run.exit_code = exit_code

    # A run someone stopped on purpose keeps that status: "stopped" and
    # "failed" are different facts and the UI shows them differently.
    if run.status == "stopped":
        pass
    elif exit_code not in (0, None):
        run.status = "failed"
        # The last few lines are where the traceback is; the whole tail would
        # not fit in a column worth reading.
        run.error = "\n".join(tail.strip().splitlines()[-12:]) or None
    else:
        run.status = "finished"

    progress = status.get("progress") or {}
    equity = status.get("equity") or {}
    risk = status.get("risk") or {}
    run.bars_served = progress.get("bars_served")
    run.final_equity = equity.get("current")
    run.pnl = equity.get("pnl")
    run.halt_reason = risk.get("halt_reason")
    if run.session_id is None:
        run.session_id = status.get("session_id")

    run.fills = trips.get("fills")
    run.round_trips = trips.get("closed")
    run.win_rate = trips.get("win_rate_pct")
    if run.session_id and run.bot_results is None:
        run.bot_results = _read_bot_results(run.session_id)


def _read_bot_results(session_id: str) -> Optional[str]:
    """The engine's per-bot results file for a session, as JSON text, or None."""
    path = paths.reports_dir() / f"engine_{session_id[:8]}.bots.json"
    try:
        body = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if body.get("session_id") != session_id or not isinstance(body.get("bots"), list):
        return None
    return json.dumps(body["bots"])


# Newest signals a page asks for at first; it can ask for more.
SIGNALS_LIMIT = 200


def _read_signals(session_id: str) -> Optional[list[dict]]:
    """A session's signals from the engine's file, oldest first, or None.

    The file has a line per change, so the last line of an id is its outcome.
    """
    path = paths.reports_dir() / f"engine_{session_id[:8]}.signals.jsonl"
    rows: dict[str, dict] = {}
    try:
        with open(path, encoding="utf-8") as handle:
            if json.loads(handle.readline()).get("session_id") != session_id:
                return None
            for line in handle:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue            # cut short by a crash
                rows[row["id"]] = row
    except (OSError, ValueError):
        return None
    return list(rows.values())


def _audit(db: Session, user: models.User, action: str, target: str = "",
           details: str = "") -> None:
    db.add(models.AuditLog(user_id=user.id, action=action, target=str(target),
                           details=details))


app = FastAPI(
    title="FinHub",
    description="Front end for the CJTrade trading engine: run control, "
                "bot monitoring, manual trading.",
    version="0.2.0",
    lifespan=lifespan,
)
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")),
          name="static")


# ══════════════════════════════════════════════════════════════════════════════
#  Pages
# ══════════════════════════════════════════════════════════════════════════════

PAGES = ("dashboard", "runs", "bots", "positions", "orders", "market",
         "trade", "editor", "audit", "environment")


@app.get("/", response_class=HTMLResponse, tags=["Frontend"])
async def home(request: Request):
    return templates.TemplateResponse(request, "index.html")


@app.get("/login", response_class=HTMLResponse, tags=["Frontend"])
async def login_page(request: Request):
    return templates.TemplateResponse(request, "login.html")


@app.get("/register", response_class=HTMLResponse, tags=["Frontend"])
async def register_page(request: Request):
    return templates.TemplateResponse(request, "register.html")


# ══════════════════════════════════════════════════════════════════════════════
#  Identity
# ══════════════════════════════════════════════════════════════════════════════

@app.post("/api/v1/auth/register", response_model=schemas.UserSchema,
          tags=["Auth"])
def register(user_in: schemas.UserCreate, db: Session = Depends(get_db)):
    existing = db.query(models.User).filter(
        or_(models.User.username == user_in.username,
            models.User.email == user_in.email)).first()
    if existing:
        raise HTTPException(status_code=400, detail="Identity already exists.")
    user = models.User(username=user_in.username, email=user_in.email,
                       hashed_password=auth.hash_password(user_in.password))
    db.add(user)
    db.flush()
    # The three strategies the engine's built-in bots run, as editable copies.
    # Seeded here rather than on first page load so a new account has something
    # to read on day one -- a blank editor is the worst place to learn an API
    # from. Best effort: a checkout that cannot produce templates must not stop
    # somebody registering.
    _seed_examples_for(db, user)
    db.commit()
    db.refresh(user)
    return user


@app.post("/api/v1/auth/login", tags=["Auth"])
def login(form_data: OAuth2PasswordRequestForm = Depends(),
          db: Session = Depends(get_db)):
    user = db.query(models.User).filter(
        models.User.username == form_data.username).first()
    if not user or not auth.verify_password(form_data.password,
                                            user.hashed_password):
        raise HTTPException(status_code=401, detail="Invalid credentials.")
    return {"access_token": auth.create_access_token(data={"sub": user.username}),
            "token_type": "bearer"}


@app.get("/api/v1/auth/me", response_model=schemas.UserSchema, tags=["Auth"])
def whoami(current_user: models.User = Depends(get_current_user)):
    return current_user


# ══════════════════════════════════════════════════════════════════════════════
#  Engine  — the live view of a run
#
#  Every route answers 200 with {"available": false} when there is no engine,
#  because "no run in flight" is the normal state of this system and a 502
#  would have the UI render an error for it.
# ══════════════════════════════════════════════════════════════════════════════

def _absent(reason: str = "no run in flight") -> dict:
    return {"available": False, "reason": reason}


# What a page is told when an upstream fails. Fixed text: the exception's own
# message names URLs, ports and upstream errors, which belong in FinHub's log,
# not in a response.
ENGINE_DOWN = "the engine is not reachable; see FinHub's log for why"
BROKER_DOWN = "the broker is not reachable; see FinHub's log for why"
TOOL_DOWN = "strategy-tool is not available; see FinHub's log for why"


class _Reachability:
    """Log an upstream going away and coming back, not every failed poll.

    The pages poll every 2 s, and between runs the engine, and often the
    broker, is simply not there. Logging each failure printed warnings every
    2 s with nothing wrong. Now the first failure of an outage is logged, at
    WARNING if the upstream should be up (FinHub's own run has it alive) and
    INFO if not; repeats go to DEBUG, and the recovery is logged once.

    The WARNING is owed once per run, not once per outage: a run that never
    reached its engine must not silence the next run's warning. So which run
    has been warned about is kept apart from whether the upstream is down.
    """

    def __init__(self, name: str):
        self.name = name
        self._down = False
        self._warned_run: Optional[int] = None

    def down(self, exc: Exception, run: Optional[int]) -> None:
        """`run` is the run that should have this upstream up, or None."""
        first = not self._down
        self._down = True
        if run is not None and run != self._warned_run:
            self._warned_run = run
            log.warning("%s not reachable during run %s: %s", self.name, run, exc)
        elif first:
            log.info("%s not reachable: %s", self.name, exc)
        else:
            log.debug("%s not reachable: %s", self.name, exc)

    def up(self) -> None:
        if self._down:
            # A new outage after this is news again, in this run or the next.
            self._down, self._warned_run = False, None
            log.info("%s reachable again", self.name)


_engine_reach = _Reachability("engine status API")
_broker_reach = _Reachability("broker")


def _engine_down(exc: Exception) -> None:
    _engine_reach.down(exc, supervisor.run_id if supervisor.engine_alive else None)


def _broker_down(exc: Exception) -> None:
    _broker_reach.down(exc, supervisor.run_id if supervisor.broker_alive else None)


def _engine_absent(exc: Exception) -> dict:
    _engine_down(exc)
    return _absent(ENGINE_DOWN)


@app.exception_handler(BadSegment)
async def _bad_segment(request: Request, exc: BadSegment):
    """A symbol, order id or bot id that cannot be used in an upstream URL."""
    from fastapi.responses import JSONResponse
    log.warning("rejected %s: %s", request.url.path, exc)
    return JSONResponse(status_code=422,
                        content={"detail": "invalid symbol, order id or bot id"})


@app.get("/api/v1/engine/status", tags=["Engine"])
async def engine_status(current_user: models.User = Depends(get_current_user)):
    try:
        status = await engine_client.status()
    except EngineUnavailable as exc:
        return _engine_absent(exc)
    _engine_reach.up()
    return {"available": True, "status": status,
            "supervisor": supervisor.describe()}


@app.get("/api/v1/engine/bots", tags=["Engine"])
async def engine_bots(current_user: models.User = Depends(get_current_user)):
    try:
        bots = await engine_client.bots()
    except EngineUnavailable as exc:
        return _engine_absent(exc)
    _engine_reach.up()
    return {"available": True, "bots": bots}


def _bot_row(bot_id: Optional[str], status: Optional[dict], *,
             strategy: Optional[models.Strategy] = None,
             slot: Optional[models.BotSlot] = None) -> dict:
    """One entry of /api/v1/bots: a strategy of yours, running or not, or an
    engine bot that matches none of them."""
    row = {
        "kind": "engine",
        "strategy_id": None,
        "bot_id": bot_id,
        # The name recorded when the run started, which survives the
        # strategy being renamed or deleted.
        "name": (slot.strategy if slot and slot.strategy
                 else (status or {}).get("name") or bot_id),
        "symbol": (slot.symbol if slot else (status or {}).get("symbol", "")),
        "live": True,
        # Not a strategy of ours: no flag to report, nothing here switches it off.
        "enabled": None,
        "seeded_from": None,
        "check_ok": None,
        "check_error": None,
        "updated_at": None,
        "status": status,
    }
    if strategy is not None:
        row.update(kind="strategy", strategy_id=strategy.id, name=strategy.name,
                   symbol=strategy.symbol, live=status is not None,
                   enabled=bool(strategy.enabled), seeded_from=strategy.seeded_from,
                   check_ok=strategy.last_check_ok, check_error=strategy.last_check_error,
                   updated_at=strategy.updated_at)
    return row


@app.get("/api/v1/bots", tags=["Engine"])
async def bots_overview(db: Session = Depends(get_db),
                        current_user: models.User = Depends(get_current_user)):
    """Every bot you have, running or not.

    `/api/v1/engine/bots` is the engine's live view and nothing else: between
    runs it is empty, so a strategy somebody wrote was invisible until a run
    happened to be in flight. This answers the question the page is actually
    asking -- what bots exist, and which of them are alive right now -- by
    putting the saved strategies and the engine's live report side by side.

    A live bot that matches none of your strategies is still listed. The engine
    ships built-in bots, and a bot that is trading must never be missing from
    the page that shows bots.
    """
    live: dict = {}
    engine_available = True
    engine_reason = ""
    try:
        live = await engine_client.bots() or {}
        _engine_reach.up()
    except EngineUnavailable as exc:
        engine_available = False
        _engine_down(exc)
        engine_reason = ENGINE_DOWN

    # bot_id -> the most recent slot that used it, across this user's runs.
    # Most recent, because a bot id is reused from run to run and the live
    # report is about the newest one.
    slots: dict[str, models.BotSlot] = {}
    for slot in (db.query(models.BotSlot)
                 .join(models.Run, models.BotSlot.run_id == models.Run.id)
                 .filter(models.Run.owner_id == current_user.id)
                 .order_by(models.Run.id.desc()).all()):
        slots.setdefault(slot.bot_id, slot)

    bot_for_strategy = {s.strategy_id: bot_id for bot_id, s in slots.items()
                        if s.strategy_id is not None}

    out: list[dict] = []
    claimed: set[str] = set()

    for strategy in (db.query(models.Strategy)
                     .filter(models.Strategy.owner_id == current_user.id)
                     .order_by(models.Strategy.updated_at.desc(),
                               models.Strategy.id.desc()).all()):
        bot_id = bot_for_strategy.get(strategy.id)
        status = live.get(bot_id) if bot_id else None
        if bot_id is not None and bot_id in live:
            claimed.add(bot_id)
        out.append(_bot_row(bot_id, status, strategy=strategy))

    for bot_id, status in live.items():
        if bot_id in claimed:
            continue
        out.append(_bot_row(bot_id, status, slot=slots.get(bot_id)))

    return {"engine_available": engine_available, "reason": engine_reason,
            "bots": out}


@app.get("/api/v1/engine/bots/{bot_id}/history", tags=["Engine"])
async def engine_bot_history(bot_id: str, limit: int = 120,
                             current_user: models.User = Depends(get_current_user)):
    try:
        history = await engine_client.bot_history(bot_id, limit=limit)
    except EngineUnavailable as exc:
        return _engine_absent(exc)
    _engine_reach.up()
    if history is None:
        raise HTTPException(status_code=404, detail=f"no such bot: {bot_id}")
    return {"available": True, **history}


@app.get("/api/v1/engine/bots/{bot_id}/signals", tags=["Engine"])
async def engine_bot_signals(bot_id: str, limit: int = SIGNALS_LIMIT,
                             current_user: models.User = Depends(get_current_user)):
    """A live bot's signals and what became of them, oldest first."""
    try:
        signals = await engine_client.bot_signals(bot_id, limit=max(1, limit))
    except EngineUnavailable as exc:
        return _engine_absent(exc)
    _engine_reach.up()
    if signals is None:
        raise HTTPException(status_code=404, detail=f"no such bot: {bot_id}")
    return {"available": True, **signals}


@app.get("/api/v1/engine/equity", tags=["Engine"])
async def engine_equity(limit: int = 1000,
                        current_user: models.User = Depends(get_current_user)):
    try:
        equity = await engine_client.equity(limit=limit)
    except EngineUnavailable as exc:
        return _engine_absent(exc)
    _engine_reach.up()
    return {"available": True, **equity}


@app.get("/api/v1/engine/roundtrips", tags=["Engine"])
async def engine_roundtrips(current_user: models.User = Depends(get_current_user)):
    try:
        trips = await engine_client.roundtrips()
    except EngineUnavailable as exc:
        return _engine_absent(exc)
    _engine_reach.up()
    return {"available": True, **trips}


# ══════════════════════════════════════════════════════════════════════════════
#  Broker  — one route per shell command, see README for the mapping
# ══════════════════════════════════════════════════════════════════════════════

def _order_time(iso: Optional[str]) -> Optional[str]:
    """An ISO market time in the shape the broker lists `order_datetime` in.

    The same "YYYY-MM-DD HH:MM:SS", so a row written at placement compares
    and sorts with one later read back from the broker.
    """
    if not iso:
        return None
    return str(iso).replace("T", " ")[:19]


def _broker_call(coro):
    """Turn a BrokerError into a 502 with the broker's own words.

    502 and not 500: the fault is upstream, and saying so is the difference
    between "FinHub is broken" and "start the ArenaX server".
    """
    async def run():
        try:
            return await coro
        except BrokerError as exc:
            raise HTTPException(status_code=502, detail=str(exc))
    return run()


@app.get("/api/v1/broker/health", tags=["Broker"])
async def broker_health(current_user: models.User = Depends(get_current_user)):
    try:
        health = await broker_client.health()
    except BrokerError as exc:
        _broker_down(exc)
        return _absent(BROKER_DOWN)
    _broker_reach.up()
    return {"available": True, **health}


@app.get("/api/v1/broker/account", tags=["Broker"])
async def broker_account(current_user: models.User = Depends(get_current_user)):
    """balance + lspos + lsodr in one read."""
    return await _broker_call(broker_client.account())


def _as_order_status(raw) -> OrderStatus:
    try:
        return OrderStatus(raw)
    except ValueError:
        return OrderStatus.UNKNOWN


def _parents_of(orders: list) -> dict:
    """Parent id -> what the orders sent as its parts add up to."""
    groups: dict[str, list] = {}
    for o in orders:
        if isinstance(o, dict) and o.get("parent_id"):
            groups.setdefault(o["parent_id"], []).append(o)
    parents = {}
    for parent_id, parts in groups.items():
        quantity = sum(int(p.get("quantity") or 0) for p in parts)
        filled = sum(int(p.get("filled_quantity") or 0) for p in parts)
        parents[parent_id] = {
            "symbol": parts[0].get("symbol"), "action": parts[0].get("action"),
            "price": parts[0].get("price"), "quantity": quantity, "filled_quantity": filled,
            "order_datetime": min(str(p.get("order_datetime") or "") for p in parts),
            "status": aggregate_status([_as_order_status(p.get("status")) for p in parts],
                                       filled, quantity).value,
        }
    return parents


@app.get("/api/v1/broker/orders", tags=["Broker"])
async def broker_orders(current_user: models.User = Depends(get_current_user)):
    """lsodr, plus the parent of each order sent as part of a larger request."""
    orders = await _broker_call(broker_client.orders())
    return {"orders": orders, "parents": _parents_of(orders)}


@app.get("/api/v1/broker/fills", tags=["Broker"])
async def broker_fills(session_id: Optional[str] = None,
                       current_user: models.User = Depends(get_current_user)):
    """Fill history with the commission and tax the broker charged."""
    return await _broker_call(broker_client.fills(session_id=session_id))


@app.get("/api/v1/broker/snapshot", tags=["Broker"])
async def broker_snapshot(symbols: str,
                          current_user: models.User = Depends(get_current_user)):
    """ohlcv. `symbols` is comma separated, as the shell takes them."""
    wanted = [s.strip().upper() for s in symbols.split(",") if s.strip()]
    if not wanted:
        raise HTTPException(status_code=422, detail="no symbols given")
    if len(wanted) > 20:
        raise HTTPException(status_code=422, detail="at most 20 symbols")
    return {"snapshots": await _broker_call(broker_client.snapshots(wanted))}


@app.get("/api/v1/broker/kbars", tags=["Broker"])
async def broker_kbars(symbol: str, start: str, end: str, interval: str = "1m",
                       current_user: models.User = Depends(get_current_user)):
    """kbars / replay. Whole dates include `end`; ISO datetimes are [start, end)."""
    return {"symbol": symbol,
            "kbars": await _broker_call(
                broker_client.kbars(symbol.strip().upper(), start, end, interval))}


@app.get("/api/v1/broker/clock", tags=["Broker"])
async def broker_clock(current_user: models.User = Depends(get_current_user)):
    """date / info. Naive Asia/Taipei — do not convert it in the UI."""
    clock = await _broker_call(broker_client.clock())
    return {"clock": clock,
            "market_open": await _broker_call(broker_client.is_market_open())}


@app.post("/api/v1/broker/orders", response_model=schemas.ManualOrderPlacement,
          tags=["Broker"])
async def place_manual_order(order_in: schemas.OrderCreate,
                             db: Session = Depends(get_db),
                             current_user: models.User = Depends(get_current_user)):
    """buy / sell, by hand.

    Read this before using it: a manual order goes straight to the broker, so
    the engine's RiskGate never sees it. The per-bot allocation, the orders-
    per-bar limit, the duplicate check and the kill switch do not apply. The
    broker still checks what a broker checks — price, quantity, trading limit,
    balance, inventory — and refuses with a reason, which comes back as a
    REJECTED status rather than an error.

    It is also invisible to the bots: their ledger mirrors are built from the
    engine's order reports, so a manual fill moves the real balance underneath
    a bot that does not know it happened. Hence the audit row and the `confirm`
    flag.
    """
    if not order_in.confirm:
        raise HTTPException(
            status_code=422,
            detail="A manual order bypasses the engine's risk gate. "
                   "Set confirm=true to acknowledge.")

    symbol = order_in.symbol.strip().upper()
    product = Product(symbol=symbol)
    lot = order_in.lot or ("odd" if order_in.odd_lot else "board")
    try:
        slices = rules_for(product).split(order_in.quantity, product, lot)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    parent_id = uuid.uuid4().hex if len(slices) > 1 else None

    records, unsent = [], ""
    for s in slices:
        try:
            result = await broker_client.place_order(
                symbol=symbol,
                action=order_in.action,
                quantity=s.quantity,
                price=order_in.price,
                odd_lot=s.order_lot == OrderLot.IntraDayOdd,
                # Tagged, so this order is identifiable in the broker's fill history
                # as not having come from a bot. The engine filters its own report by
                # session_id, so an untagged manual fill would be silently excluded
                # from the run report while still having moved the balance.
                opt_field={"source": "finhub-manual", "user": current_user.username},
                parent_id=parent_id,
            )
        except BrokerError as exc:
            if not records:
                safe_action = str(order_in.action).replace("\r", "").replace("\n", "")
                safe_symbol = str(symbol).replace("\r", "").replace("\n", "")
                safe_quantity = str(order_in.quantity).replace("\r", "").replace("\n", "")
                log.exception("Manual order submission failed for %s %s x%s", safe_action, safe_symbol, safe_quantity)
                raise HTTPException(status_code=502, detail="Broker order submission failed.")
            # Earlier parts are live at the broker: say so instead of a bare 502,
            # which invites resending them.
            left = order_in.quantity - sum(r.quantity for r in records)
            log.exception("Manual order partially submitted for parent_id=%s; remaining=%s", parent_id, left)
            unsent = f"; INCOMPLETE, {left} not sent due to broker error"
            _audit(db, current_user, "MANUAL_ORDER", parent_id,
                   f"{order_in.action} {symbol} x{left} of {parent_id} not sent due to broker error")
            db.commit()
            break
        record = models.ManualOrder(
            owner_id=current_user.id,
            run_id=supervisor.run_id,
            order_id=result["order_id"],
            symbol=symbol,
            action=order_in.action,
            quantity=s.quantity,
            price=order_in.price,
            order_lot=s.order_lot.value,
            status=result["status"],
            message=result["message"],
            market_time=_order_time(result.get("placed_at")),
        )
        db.add(record)
        _audit(db, current_user, "MANUAL_ORDER", result["order_id"],
               f"{order_in.action} {symbol} x{s.quantity} @ {order_in.price} -> "
               f"{result['status']}" + (f" (part of {parent_id})" if parent_id else ""))
        db.commit()                 # each child as it goes: a later one may fail
        db.refresh(record)
        records.append(record)

    if parent_id is None:
        return {"order_id": records[0].order_id, "status": records[0].status,
                "message": records[0].message, "orders": records}
    status = aggregate_status([_as_order_status(r.status) for r in records],
                              sum(r.quantity for r in records if r.status == "FILLED"),
                              order_in.quantity)
    return {"order_id": parent_id, "status": status.value,
            "message": "; ".join(f"{r.quantity}: {r.status}" + (f" ({r.message})" if r.message else "")
                                 for r in records) + unsent,
            "orders": records}


@app.get("/api/v1/broker/manual-orders",
         response_model=list[schemas.ManualOrderSchema], tags=["Broker"])
async def list_manual_orders(limit: int = 50, db: Session = Depends(get_db),
                             current_user: models.User = Depends(get_current_user)):
    """Which orders a human placed. The broker cannot answer this.

    Which orders, yes; what became of them, no. Status and order time come
    from the broker's order list, the one `lsodr` prints, and are written
    back so the last answer survives the broker forgetting the order (an
    arenaxd restart, a real broker's list rolling over at the day's end).
    An order the broker does not list keeps that last answer and says so
    with `status_live: false`. The broker being down is the same case for
    every row: the table still lists what was placed.
    """
    rows = (db.query(models.ManualOrder)
            .filter(models.ManualOrder.owner_id == current_user.id)
            .order_by(models.ManualOrder.id.desc())
            .limit(max(1, min(limit, 500))).all())
    try:
        listed = {str(o.get("id")): o for o in await broker_client.orders()
                  if isinstance(o, dict) and o.get("id")}
    except BrokerError as exc:
        log.debug("manual orders: broker order list unavailable: %s", exc)
        listed = {}
    changed = False
    for row in rows:
        order = listed.get(row.order_id)
        row.status_live = order is not None
        if order is None:
            continue
        status = order.get("status")
        if status and status != row.status:
            row.status, changed = str(status), True
        when = order.get("order_datetime")
        if when and when != "N/A" and when != row.market_time:
            row.market_time, changed = str(when), True
    if changed:
        db.commit()
    return rows


@app.delete("/api/v1/broker/orders/{order_id}", tags=["Broker"])
async def cancel_order(order_id: str, db: Session = Depends(get_db),
                       current_user: models.User = Depends(get_current_user)):
    result = await _broker_call(broker_client.cancel_order(order_id))
    _audit(db, current_user, "CANCEL_ORDER", order_id, result["status"])
    db.commit()
    return result


@app.post("/api/v1/broker/orders/cancel-all", tags=["Broker"])
async def cancel_all_orders(db: Session = Depends(get_db),
                            current_user: models.User = Depends(get_current_user)):
    """The shell's `cancel`: every order the broker will still cancel.

    Including a bot's. A run in flight will find its resting order gone and
    report it as cancelled to the bot, which is handled — but it is the bot's
    plan you just changed, so the UI asks first.
    """
    results = await _broker_call(broker_client.cancel_all())
    cancelled = [r for r in results if not r.get("skipped")
                 and r.get("status") == "CANCELLED"]
    _audit(db, current_user, "CANCEL_ALL", "",
           f"{len(cancelled)} cancelled of {len(results)} order(s)")
    db.commit()
    return {"results": results, "cancelled": len(cancelled),
            "examined": len(results)}


# ══════════════════════════════════════════════════════════════════════════════
#  Runs
# ══════════════════════════════════════════════════════════════════════════════

@app.get("/api/v1/runs", response_model=list[schemas.RunSchema], tags=["Runs"])
def list_runs(limit: int = 50, db: Session = Depends(get_db),
              current_user: models.User = Depends(get_current_user)):
    return (db.query(models.Run)
            .filter(models.Run.owner_id == current_user.id)
            .order_by(models.Run.id.desc())
            .limit(max(1, min(limit, 200))).all())


@app.get("/api/v1/runs/{run_id}", response_model=schemas.RunSchema, tags=["Runs"])
def get_run(run_id: int, db: Session = Depends(get_db),
            current_user: models.User = Depends(get_current_user)):
    run = db.get(models.Run, run_id)
    if run is None or run.owner_id != current_user.id:
        raise HTTPException(status_code=404, detail="Run not found.")
    return run


@app.post("/api/v1/runs", response_model=schemas.RunSchema, status_code=201,
          tags=["Runs"])
async def start_run(run_in: schemas.RunCreate, db: Session = Depends(get_db),
                    current_user: models.User = Depends(get_current_user)):
    """Start a run: bring up the broker, then the engine.

    mode=real is the exception to "bring up the broker": it attaches to an
    arenaxd somebody started by hand, needs `confirm`, and is refused when no
    strategy qualifies rather than running the engine's built-in bots.

    Authenticated, because this spawns processes on the host. It runs a fixed
    program with validated arguments and no shell, so the request cannot choose
    what to execute — only how the engine is configured. `RunConfig.parse`
    bounds every number, because `days` becomes a replay length and an absurd
    one would have the engine fetching bars for minutes before anything could
    interrupt it.
    """
    try:
        cfg = RunConfig.parse(run_in.model_dump(),
                              default_arenax_port=settings.ARENAX_PORT,
                              default_status_port=settings.ENGINE_STATUS_PORT)
    except SupervisorError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    real = cfg.mode == REAL_MODE
    if real and not settings.may_trade_real(current_user.username):
        # Checked first, and fail closed: an account on this FinHub is not by
        # itself permission to automate trading on the real Sinopac account.
        raise HTTPException(
            status_code=403,
            detail="This account may not start real-money runs. The FinHub "
                   "operator allows it with FINHUB_REAL_TRADING_USERS.")
    if real and not run_in.confirm:
        raise HTTPException(
            status_code=422,
            detail="A real run places real orders on the Sinopac account. "
                   "Set confirm=true to acknowledge.")

    # Which strategies this run will trade: yours, switched on, known to
    # compile, and for a symbol this run is watching.
    #
    # The symbol filter is not a nicety. The engine refuses to start a bot
    # whose symbol nobody publishes -- it would sit on a topic that never
    # carries a bar and then exit on its silence timer, which in the log looks
    # like a crash. Better to leave it out here and say so.
    #
    # `last_check_ok == 1` rather than "not known to be broken": a strategy
    # that has never been checked would be found broken by the engine at
    # startup, and finding out then costs a whole run.
    watched = set(cfg.symbols)
    candidates = (db.query(models.Strategy)
                  .filter(models.Strategy.owner_id == current_user.id,
                          models.Strategy.enabled == 1)
                  .order_by(models.Strategy.id).all())
    chosen = [s for s in candidates
              if s.symbol in watched and s.last_check_ok == 1]
    skipped = [f"{s.name} ({s.symbol}: "
               + ("not in the watch list" if s.symbol not in watched
                  else "not checked yet" if s.last_check_ok is None
                  else "has errors") + ")"
               for s in candidates if s not in chosen]
    if real and not chosen:
        # A backtest with nothing chosen runs the engine's built-in roster. A
        # real run would then trade bots nobody picked for this account.
        raise HTTPException(
            status_code=422,
            detail="A real run needs at least one enabled strategy that passed "
                   "its check, for a symbol in the watch list. "
                   + (f"Left out: {'; '.join(skipped)}." if skipped
                      else "You have no enabled strategies."))

    run = models.Run(
        owner_id=current_user.id, broker=cfg.broker, mode=cfg.mode,
        symbols=",".join(cfg.symbols), days=cfg.days, fund=cfg.fund,
        speed=cfg.speed, start_date=cfg.start_date, interval=cfg.interval,
        arenax_port=cfg.arenax_port, status_port=cfg.status_port,
        status="starting",
    )
    db.add(run)
    db.commit()
    db.refresh(run)

    try:
        info = await supervisor.start(
            cfg, run.id,
            strategies=[(s.id, s.name, s.symbol, s.source) for s in chosen])
    except SupervisorError as exc:
        run.status = "failed"
        run.error = str(exc)
        run.ended_at = datetime.utcnow()
        db.commit()
        db.refresh(run)
        raise HTTPException(status_code=409, detail=str(exc))

    run.log_path = info["log"]
    # One slot per bot the engine was actually asked to spawn, carrying the
    # strategy id so the bots page can label a live bot with the strategy it is
    # running. When no strategy qualified, the engine falls back to its own
    # built-in roster and there is nothing of ours to record.
    for bot_id, meta in supervisor.bot_strategies.items():
        db.add(models.BotSlot(run_id=run.id, bot_id=bot_id,
                              strategy=meta["name"], symbol=meta["symbol"],
                              strategy_id=meta["strategy_id"]))
    if skipped:
        log.info("run %d left out %d strategy(ies): %s", run.id, len(skipped),
                 "; ".join(skipped))
    _audit(db, current_user, "START_RUN", str(run.id),
           f"{cfg.mode} {','.join(cfg.symbols)} interval={cfg.interval} "
           f"days={cfg.days} "
           f"fund={cfg.fund:g} start={cfg.start_date or 'server default'} "
           f"bots={len(supervisor.bot_strategies) or 'engine default'}"
           + (f" skipped={len(skipped)}" if skipped else ""))
    db.commit()
    db.refresh(run)
    return run


@app.delete("/api/v1/runs/{run_id}", tags=["Runs"])
async def stop_run(run_id: int, db: Session = Depends(get_db),
                   current_user: models.User = Depends(get_current_user)):
    """Stop a run: engine first, then the broker.

    The engine's resting orders are cancelled by its own teardown, which is
    why the broker has to still be there when it goes.
    """
    run = db.get(models.Run, run_id)
    if run is None or run.owner_id != current_user.id:
        raise HTTPException(status_code=404, detail="Run not found.")
    if supervisor.run_id != run_id:
        raise HTTPException(status_code=409,
                            detail="That run is not the one in flight.")
    # Marked before the stop, which can take a minute: the watcher may close
    # the row meanwhile, and it keeps "stopped" rather than calling it failed.
    run.status = "stopped"
    db.commit()
    try:
        # Checked again under the supervisor's lock, so a run started since
        # cannot be the one stopped.
        result = await supervisor.stop(run_id=run_id)
    except SupervisorError:
        raise HTTPException(status_code=409,
                            detail="That run is not the one in flight.")
    db.refresh(run)
    if run.ended_at is None:
        run.ended_at = datetime.utcnow()
    _audit(db, current_user, "STOP_RUN", str(run_id), str(result))
    db.commit()
    return result


# Not DELETE /runs/{id}: that stops the run in flight.
@app.post("/api/v1/runs/{run_id}/remove", status_code=204, tags=["Runs"])
def remove_run(run_id: int, db: Session = Depends(get_db),
               current_user: models.User = Depends(get_current_user)):
    """Remove a run from the list. Its log, strategy files and reports stay on disk.

    A run still in flight is refused: stop it first.
    """
    run = db.get(models.Run, run_id)
    if run is None or run.owner_id != current_user.id:
        raise HTTPException(status_code=404, detail="Run not found.")
    if run.ended_at is None or (supervisor.engine_alive and supervisor.run_id == run_id):
        raise HTTPException(status_code=409, detail="This run is still in flight; stop it first.")
    target = f"run {run.id} ({run.mode} {run.symbols}, {run.status})"
    db.delete(run)
    _audit(db, current_user, "DELETE_RUN", str(run_id), target)
    db.commit()
    return Response(status_code=204)


@app.get("/api/v1/runs/{run_id}/bots", tags=["Runs"])
def run_bots(run_id: int, db: Session = Depends(get_db),
             current_user: models.User = Depends(get_current_user)):
    """Each bot's result for a finished run: its SubAccount at the end."""
    run = db.get(models.Run, run_id)
    if run is None or run.owner_id != current_user.id:
        raise HTTPException(status_code=404, detail="Run not found.")
    raw = run.bot_results
    if raw is None and run.ended_at is not None and run.session_id:
        # A run that ended before FinHub saw the file; it may be there now.
        raw = _read_bot_results(run.session_id)
        if raw is not None:
            run.bot_results = raw
            db.commit()
    bots = json.loads(raw) if raw else []
    # The engine only knows the script's file name (strategy-14).
    names = {slot.bot_id: slot.strategy for slot in run.bot_slots if slot.strategy}
    for bot in bots:
        bot["name"] = names.get(bot.get("bot_id")) or bot.get("name")
    return {"run_id": run.id, "available": raw is not None, "bots": bots}


@app.get("/api/v1/runs/{run_id}/signals", tags=["Runs"])
def run_signals(run_id: int, limit: int = SIGNALS_LIMIT, db: Session = Depends(get_db),
                current_user: models.User = Depends(get_current_user)):
    """Every signal of a run, running or over, and what became of it, oldest first."""
    run = db.get(models.Run, run_id)
    if run is None or run.owner_id != current_user.id:
        raise HTTPException(status_code=404, detail="Run not found.")
    rows = _read_signals(run.session_id) if run.session_id else None
    names = {slot.bot_id: slot.strategy for slot in run.bot_slots if slot.strategy}
    shown = [dict(r, name=names.get(r.get("bot_id")) or r.get("bot_id"))
             for r in (rows or [])[-max(1, limit):]]
    return {"run_id": run.id, "available": rows is not None,
            "total": len(rows or []), "signals": shown}


@app.get("/api/v1/runs/{run_id}/log", response_class=PlainTextResponse,
         tags=["Runs"])
def run_log(run_id: int, lines: int = 300, db: Session = Depends(get_db),
            current_user: models.User = Depends(get_current_user)):
    """The run's captured stdout and stderr.

    This is the only place a failure that happened before the engine's status
    API came up is visible at all, which is exactly when you most want it.
    """
    run = db.get(models.Run, run_id)
    if run is None or run.owner_id != current_user.id:
        raise HTTPException(status_code=404, detail="Run not found.")
    if not run.log_path:
        return "This run never got as far as writing a log."
    return (supervisor.tail(lines=max(1, min(lines, 5000)),
                            path=Path(run.log_path))
            or "(log is empty)")


# ══════════════════════════════════════════════════════════════════════════════
#  Environment — what this FinHub is connected to, before anyone trades on it
#
#  Every fact here comes from a tool that can be asked without FinHub: arenaxd's
#  GET /api/v1/info (also shown by `cjshell info`), the engine's /status, and
#  this process. FinHub only puts them side by side and points out where they
#  disagree.
# ══════════════════════════════════════════════════════════════════════════════

_FINHUB_STARTED_AT = datetime.now()


def _redact_url(url: str) -> str:
    """A database URL without its password."""
    import re
    return re.sub(r"(://[^:/@]+):[^@]*@", r"\1:<redacted>@", url or "")


def _environment_checks(finhub: dict, arenax: dict, engine: dict) -> list[dict]:
    """Plain statements about the trading environment, most serious first.

    `level` is danger (real money, or two parts that disagree about what they
    are connected to), warning, info or ok.
    """
    checks = []
    info = arenax.get("info") or {}
    backend = (info.get("backend") or {}).get("name") or arenax.get("backend")
    acct = info.get("broker_account") or {}
    if not arenax.get("available"):
        checks.append({"level": "info", "text":
                       f"No ArenaX server is answering at {arenax['url']}. Market, "
                       "orders and runs need one."})
    elif backend == "real":
        if acct.get("simulation") is False:
            checks.append({"level": "danger", "text":
                           "REAL MONEY: orders go to the Sinopac production account "
                           f"{acct.get('account') or '(account not read yet)'}."})
        elif acct.get("simulation") is True:
            checks.append({"level": "warning", "text":
                           "Real backend on Sinopac's simulation environment: real "
                           "broker behaviour, no real money."})
        else:
            checks.append({"level": "danger", "text":
                           "Real backend, and it does not say whether the Sinopac "
                           "session is production or simulation. Treat it as real money."})
    elif backend == "paper":
        checks.append({"level": "warning", "text":
                       "Paper: live Sinopac prices, orders on a simulated account. "
                       "Nothing is sent to Sinopac."})
    elif backend in ("backtest", "demo"):
        checks.append({"level": "ok", "text":
                       f"{backend.capitalize()}: replayed prices, simulated account. "
                       "No real money."})
    srv = info.get("server") or {}
    if srv and (srv.get("version"), srv.get("commit")) != (finhub["version"], finhub["commit"]):
        checks.append({"level": "warning", "text":
                       f"FinHub runs {finhub['version_string']} but ArenaX runs "
                       f"{srv.get('version')}{' (' + srv['commit'] + ')' if srv.get('commit') else ''}. "
                       "Restart one of them so both run the same code."})
    if engine.get("available"):
        bound = (engine.get("engine") or {}).get("arenax_instance")
        if bound and srv.get("instance") and bound != srv["instance"]:
            checks.append({"level": "danger", "text":
                           "The running engine is bound to a different ArenaX process "
                           "than the one on the port now. Its requests are refused; "
                           "stop the run."})
        mode = (engine.get("config") or {}).get("backend_mode")
        if backend and mode and mode != backend:
            checks.append({"level": "danger", "text":
                           f"The engine runs --backend={mode} but the server is {backend}."})
    if backend == "real" and not finhub["may_trade_real"]:
        checks.append({"level": "info", "text":
                       "Your account is not in FINHUB_REAL_TRADING_USERS, so you "
                       "cannot start real runs here."})
    order = {"danger": 0, "warning": 1, "info": 2, "ok": 3}
    return sorted(checks, key=lambda c: order[c["level"]])


@app.get("/api/v1/environment", tags=["Environment"])
async def environment(request: Request,
                      current_user: models.User = Depends(get_current_user)):
    """FinHub, the ArenaX server and the engine: versions, processes, the
    backend and its settings, the broker session behind it, and where they
    disagree. Read-only; secrets are withheld at the source."""
    from cjtrade.pkgs import version
    import os
    import sys
    v = version.describe()
    finhub = {
        **v,
        "version_string": version.version_string(),
        "pid": os.getpid(),
        "python": sys.version.split()[0],
        "started_at": _FINHUB_STARTED_AT.isoformat(timespec="seconds"),
        "url": str(request.base_url).rstrip("/"),
        "arenax_url": settings.arenax_base_url,
        "engine_url": settings.engine_base_url,
        "database": _redact_url(settings.DATABASE_URL) or "(default, under the data directory)",
        "run_log_dir": str(settings.RUN_LOG_DIR),
        "may_trade_real": settings.may_trade_real(current_user.username),
    }
    arenax = {"url": settings.arenax_base_url, "available": False}
    try:
        arenax["info"] = await broker_client.info()
        arenax["available"] = True
    except BrokerError as exc:
        # An arenaxd older than /api/v1/info still answers /health.
        try:
            health = await broker_client.health()
            arenax.update(available=True, backend=health.get("backend"),
                          reason="this arenaxd predates GET /api/v1/info; restart "
                                 "it for the full picture")
        except BrokerError:
            log.debug("environment: broker: %s", exc)
            arenax["reason"] = BROKER_DOWN
    engine = {"available": False}
    try:
        status = await engine_client.status()
        engine = {"available": True, "engine": status.get("engine"),
                  "config": status.get("config"), "session_id": status.get("session_id"),
                  "started_at": status.get("started_at")}
    except EngineUnavailable:
        engine["reason"] = "no run in flight"
    return {"finhub": finhub, "arenax": arenax, "engine": engine,
            "supervisor": supervisor.describe(),
            "checks": _environment_checks(finhub, arenax, engine)}


@app.get("/api/v1/supervisor", tags=["Runs"])
def supervisor_state(current_user: models.User = Depends(get_current_user)):
    """What FinHub currently has running, and where CJTrade is."""
    return supervisor.describe()


# ══════════════════════════════════════════════════════════════════════════════
#  Strategies — what somebody wrote in the editor
#
#  Writing a strategy is writing Python that this host will execute. FinHub is
#  a single trust domain: an account on it is permission to run code here, and
#  nothing below pretends otherwise. What these routes do enforce is ownership
#  -- one user cannot read or edit another's source -- and that the checker
#  only ever runs over a bounded amount of text.
# ══════════════════════════════════════════════════════════════════════════════

def _owned_strategy(strategy_id: int, db: Session,
                    user: models.User) -> models.Strategy:
    """Someone else's strategy is reported as missing rather than forbidden.

    A 403 would confirm that strategy 41 exists and belongs to another user,
    which is a thing this endpoint has no reason to tell anyone.
    """
    strategy = db.get(models.Strategy, strategy_id)
    if strategy is None or strategy.owner_id != user.id:
        raise HTTPException(status_code=404, detail="Strategy not found.")
    return strategy


@app.get("/api/v1/strategies", response_model=list[schemas.StrategySummary],
         tags=["Strategies"])
def list_strategies(db: Session = Depends(get_db),
                    current_user: models.User = Depends(get_current_user)):
    return (db.query(models.Strategy)
            .filter(models.Strategy.owner_id == current_user.id)
            .order_by(models.Strategy.updated_at.desc(),
                      models.Strategy.id.desc())
            .all())


@app.get("/api/v1/strategies/api-reference", tags=["Strategies"])
def strategy_api_reference(
        current_user: models.User = Depends(get_current_user)):
    """Every name a strategy may use, for the editor's completion.

    Generated in the CJTrade checkout by introspecting the authoring module, so
    there is no second list to maintain: a function added or removed there
    changes what the editor offers on the next page load. Declared before the
    `/{strategy_id}` route so "api-reference" is not read as an id.
    """
    try:
        return {"entries": strategy_tool.api_reference()}
    except StrategyToolError as exc:
        # The editor is still usable without this -- it falls back to
        # CodeMirror's own Python completion -- so this is not a 500.
        log.warning("could not load the strategy API reference: %s", exc)
        return {"entries": [], "error": TOOL_DOWN}


@app.get("/api/v1/strategies/templates", tags=["Strategies"])
def strategy_templates(current_user: models.User = Depends(get_current_user)):
    """Which starter strategies the editor can offer.

    From the CJTrade checkout, for the same reason the templates themselves
    are: adding one there should change the dropdown here without an edit.
    Declared before `/{strategy_id}` so "templates" is not read as an id.
    """
    try:
        return {"templates": strategy_tool.templates()}
    except StrategyToolError as exc:
        log.warning("could not list the strategy templates: %s", exc)
        return {"templates": [], "error": TOOL_DOWN}


@app.get("/api/v1/strategies/{strategy_id}",
         response_model=schemas.StrategySchema, tags=["Strategies"])
def get_strategy(strategy_id: int, db: Session = Depends(get_db),
                 current_user: models.User = Depends(get_current_user)):
    return _owned_strategy(strategy_id, db, current_user)


@app.post("/api/v1/strategies", response_model=schemas.StrategySchema,
          status_code=201, tags=["Strategies"])
def create_strategy(strategy_in: schemas.StrategyCreateFrom,
                    db: Session = Depends(get_db),
                    current_user: models.User = Depends(get_current_user)):
    """Create a strategy, pre-filled unless the caller supplied source.

    The template comes from CJTrade rather than from here, because it is a
    demonstration of CJTrade's authoring API -- if `buy()` grows an argument,
    the file that teaches it should change with it, not a string in FinHub.
    """
    source = strategy_in.source
    if source is None:
        try:
            source = strategy_tool.template(strategy_in.name,
                                            strategy_in.symbol,
                                            kind=strategy_in.kind or "bb")
        except StrategyToolError as exc:
            raise HTTPException(status_code=502, detail=str(exc))

    strategy = models.Strategy(
        owner_id=current_user.id, name=strategy_in.name.strip(),
        symbol=strategy_in.symbol.strip().upper(), source=source)
    db.add(strategy)
    db.commit()
    db.refresh(strategy)
    _audit(db, current_user, "strategy.create", f"strategy:{strategy.id}",
           f"{strategy.name} ({strategy.symbol})")
    return strategy


@app.put("/api/v1/strategies/{strategy_id}",
         response_model=schemas.StrategySchema, tags=["Strategies"])
def update_strategy(strategy_id: int, patch: schemas.StrategyUpdate,
                    db: Session = Depends(get_db),
                    current_user: models.User = Depends(get_current_user)):
    strategy = _owned_strategy(strategy_id, db, current_user)

    if patch.name is not None:
        strategy.name = patch.name.strip()
    if patch.symbol is not None:
        strategy.symbol = patch.symbol.strip().upper()
    if patch.source is not None and patch.source != strategy.source:
        strategy.source = patch.source
        # The stored verdict described the old source. Clearing it is the
        # honest answer until someone checks again -- leaving a green tick on
        # text nobody has checked is worse than showing nothing.
        strategy.last_check_ok = None
        strategy.last_check_error = None

    db.commit()
    db.refresh(strategy)
    return strategy


@app.post("/api/v1/strategies/{strategy_id}/enabled", tags=["Strategies"])
async def set_strategy_enabled(strategy_id: int, payload: schemas.EnabledPatch,
                               db: Session = Depends(get_db),
                               current_user: models.User = Depends(get_current_user)):
    """Switch a strategy on or off, taking effect now.

    Off means two things and both of them matter:

    * it will not be in the next run, and
    * if it is trading *right now*, its bot stops right now.

    The second is the point. Whoever presses this during a paper or real run
    has just found a problem, and "it will not be in the next run" is not an
    answer to that. The engine grew a control plane for it.

    Stopping is not flattening. The bot places no more orders and its resting
    orders are pulled back, and the position it already holds is left exactly
    where it is -- selling it would be a second decision, made at whatever
    price happens to be there, and nobody asked for that by switching a
    strategy off.

    Switching it back on does NOT restart a bot mid-run. The engine builds its
    roster when a run starts, so a re-enabled strategy joins the next one.
    """
    strategy = _owned_strategy(strategy_id, db, current_user)
    was = bool(strategy.enabled)
    strategy.enabled = 1 if payload.enabled else 0
    db.commit()
    db.refresh(strategy)

    result = {"id": strategy.id, "enabled": bool(strategy.enabled),
              "stopped_now": False, "engine": None}

    if was and not payload.enabled:
        bot_id = next((b for b, info in supervisor.bot_strategies.items()
                       if info["strategy_id"] == strategy.id), None)
        if bot_id is not None:
            try:
                result["engine"] = await engine_client.stop_bot(
                    bot_id, f"{strategy.name} was disabled by "
                            f"{current_user.username}")
                result["stopped_now"] = True
                result["bot_id"] = bot_id
            except EngineUnavailable as exc:
                # The flag is already off, so the next run is safe either way.
                # What failed is the urgent half, and saying so is the whole
                # point: somebody who pressed this believes it has stopped.
                log.error("could not stop %s for strategy %d: %s", bot_id,
                          strategy.id, exc)
                result["error"] = (
                    f"{strategy.name} is switched off for the next run, but "
                    f"its bot {bot_id} could NOT be stopped in the run that "
                    f"is going; see FinHub's log for why")

    _audit(db, current_user,
           "strategy.enable" if payload.enabled else "strategy.disable",
           f"strategy:{strategy.id}",
           f"{strategy.name}"
           + (f" — bot {result.get('bot_id')} stopped"
              if result["stopped_now"] else ""))
    db.commit()
    return result


@app.post("/api/v1/strategies/seed-examples", tags=["Strategies"])
def seed_examples(db: Session = Depends(get_db),
                  current_user: models.User = Depends(get_current_user)):
    """Copy the starter strategies into this account.

    Runs once per account automatically (at registration) and can be asked for
    again from the UI. Idempotent per template: a template already present --
    or deleted on purpose -- is not copied again, which is what the
    `examples_seeded` flag on the user is for. Without it, deleting all your
    strategies would have them reappear on the next page load.
    """
    created = _seed_examples_for(db, current_user)
    db.commit()
    return {"created": [{"id": s.id, "name": s.name, "symbol": s.symbol,
                         "kind": s.seeded_from} for s in created]}


# The three the engine's built-in bots run, as editable strategies. Symbols
# match bot_c/bot_a/bot_b so a seeded account mirrors the engine's own roster.
EXAMPLE_STRATEGIES = (
    ("bb", "Bollinger mean reversion", "2317"),
    ("dca", "Monthly DCA", "0050"),
    ("adx", "Regime switch", "2357"),
)


def _seed_examples_for(db: Session, user: models.User) -> list:
    """Write the examples this user does not already have. Does not commit."""
    have = {s.seeded_from for s in
            db.query(models.Strategy)
            .filter(models.Strategy.owner_id == user.id).all()
            if s.seeded_from}
    created = []
    for kind, name, symbol in EXAMPLE_STRATEGIES:
        if kind in have:
            continue
        try:
            source = strategy_tool.template(name, symbol, kind=kind)
        except StrategyToolError as exc:
            # Seeding is a convenience, not a prerequisite. A checkout that
            # cannot produce templates must not stop somebody registering or
            # using the editor.
            log.warning("could not seed the %s example: %s", kind, exc)
            continue
        strategy = models.Strategy(owner_id=user.id, name=name, symbol=symbol,
                                   source=source, seeded_from=kind, enabled=1)
        db.add(strategy)
        created.append(strategy)
    if created:
        db.flush()
    user.examples_seeded = 1
    return created





@app.delete("/api/v1/strategies/{strategy_id}", status_code=204,
            tags=["Strategies"])
def delete_strategy(strategy_id: int, db: Session = Depends(get_db),
                    current_user: models.User = Depends(get_current_user)):
    strategy = _owned_strategy(strategy_id, db, current_user)
    name = strategy.name
    db.delete(strategy)
    db.commit()
    _audit(db, current_user, "strategy.delete", f"strategy:{strategy_id}", name)
    return Response(status_code=204)


@app.post("/api/v1/strategies/check", tags=["Strategies"])
def check_strategy(payload: schemas.StrategyCheckRequest,
                   current_user: models.User = Depends(get_current_user)):
    """Diagnostics and declared parameters for source that may not be saved.

    Answers 200 for a file full of errors: "this does not compile" is a
    successful answer to the question asked, and the editor needs the
    diagnostics in the body either way. A 502 means the checker itself could
    not run.
    """
    try:
        return strategy_tool.check(payload.source)
    except StrategyToolError as exc:
        raise HTTPException(status_code=502, detail=str(exc))


@app.post("/api/v1/strategies/{strategy_id}/check", tags=["Strategies"])
def check_saved_strategy(strategy_id: int, db: Session = Depends(get_db),
                         current_user: models.User = Depends(get_current_user)):
    """Check what is stored, and remember the verdict.

    Remembered so the list can show which strategies are runnable without
    spawning one subprocess per row.
    """
    strategy = _owned_strategy(strategy_id, db, current_user)
    try:
        result = strategy_tool.check(strategy.source)
    except StrategyToolError as exc:
        raise HTTPException(status_code=502, detail=str(exc))

    errors = [d for d in result.get("diagnostics", [])
              if d.get("severity") != "warning"]
    strategy.last_check_ok = 1 if result.get("ok") else 0
    strategy.last_check_error = (errors[0]["message"][:400] if errors else None)
    db.commit()
    return result


# ══════════════════════════════════════════════════════════════════════════════
#  Audit
# ══════════════════════════════════════════════════════════════════════════════

@app.get("/api/v1/audit", response_model=list[schemas.AuditLogSchema],
         tags=["Audit"])
def audit_logs(limit: int = 100, db: Session = Depends(get_db),
               current_user: models.User = Depends(get_current_user)):
    return (db.query(models.AuditLog)
            .filter(models.AuditLog.user_id == current_user.id)
            .order_by(models.AuditLog.id.desc())
            .limit(max(1, min(limit, 500))).all())


# ══════════════════════════════════════════════════════════════════════════════
#  SPA fallback. Last, so it cannot shadow a real route.
# ══════════════════════════════════════════════════════════════════════════════

@app.get("/{path_name:path}", response_class=HTMLResponse, tags=["Frontend"])
async def catch_all(path_name: str, request: Request):
    """Serve the shell for a known page so a refresh keeps you where you were.

    An allowlist rather than "anything that is not an API path": a typo should
    be a 404, not a blank dashboard that looks like a bug in the page.
    """
    page = (path_name.strip("/").split("/") or [""])[0]
    if not page or page in PAGES:
        return templates.TemplateResponse(request, "index.html")
    raise HTTPException(status_code=404,
                        detail=f"No page {page!r}. Try: {', '.join(PAGES)}")
