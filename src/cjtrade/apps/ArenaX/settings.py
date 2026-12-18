"""arenaxd's settings: one table, one parser, four places to set each.

Every setting has a name (``start_date``), a CLI option (``--start-date``)
and a variable (``AX_START_DATE``), and the two take the same text and go
through the same parser. A value is looked up, first hit wins, in:

1. the command line,
2. the environment,
3. the backend's ``configs/<backend>.cjsys`` (its preset),
4. the built-in default.

A setting that does not apply to the chosen backend is an error wherever it
comes from, and so is a combination that cannot mean anything (see
``_cross_check``). Every problem is reported at once, before anything
starts.

``AX_`` names configure the server. Clients find it through ``ARENAX_HOST``
and ``ARENAX_PORT``, which are not read here.
"""
from __future__ import annotations

import math
import os
from dataclasses import dataclass
from dataclasses import field
from datetime import datetime
from pathlib import Path
from typing import Any
from typing import Callable
from typing import Dict
from typing import Mapping
from typing import Optional
from typing import Sequence

from dotenv import dotenv_values

BACKENDS = ("demo", "backtest", "paper", "real")
REPLAY = ("demo", "backtest")              # the backends with a simulated clock
SIMULATED = ("demo", "backtest", "paper")  # the backends with a simulated account
CONFIG_DIR = Path(__file__).parent / "configs"
ENV_PREFIX = "AX_"
SLIPPAGE_MODELS = ("none", "fixed_pct", "fixed_tick")

# Names this file used to read, and what replaced them. Setting one is an
# error that names the replacement, so an old shell profile or script fails
# loudly instead of being ignored.
RENAMED = {
    "AX_HOST_ADDRESS": "AX_HOST",
    "AX_HOST_PORT": "AX_PORT",
    "AX_BACKTEST_PLAYBACK_SPEED": "AX_SPEED",
    "AX_BACKTEST_DURATION_DAYS": "AX_PRELOAD_DAYS",
    "AX_DATA_SOURCES": "AX_DATA",
    "AX_PRICE_DB_PATH": "AX_DATA=cache:PATH,...",
    "AX_STATE_FILE": "AX_ACCOUNT_START=PATH",
}


class SettingsError(ValueError):
    """One or more settings that cannot be used; the message lists each."""

    def __init__(self, problems: Sequence[str]):
        self.problems = list(problems)
        super().__init__("arenaxd cannot start:\n" + "\n".join(f"  - {p}" for p in self.problems))


# ── parsers: text in, value out, ValueError with a reason otherwise ──────────

def _float(lo: float, *, inclusive: bool = False) -> Callable[[str], float]:
    def parse(text: str) -> float:
        value = float(text)
        if not math.isfinite(value):
            raise ValueError("must be a finite number")
        if value < lo or (value == lo and not inclusive):
            raise ValueError(f"must be {'>=' if inclusive else '>'} {lo:g}")
        return value
    return parse


def _int_at_least(lo: int) -> Callable[[str], int]:
    def parse(text: str) -> int:
        value = int(text)
        if value < lo:
            raise ValueError(f"must be >= {lo}")
        return value
    return parse


def _bool(text: str) -> bool:
    low = text.strip().lower()
    if low in ("y", "yes", "true", "1"):
        return True
    if low in ("n", "no", "false", "0"):
        return False
    raise ValueError("must be y or n")


def _choice(*options: str) -> Callable[[str], str]:
    def parse(text: str) -> str:
        low = text.strip().lower()
        if low not in options:
            raise ValueError(f"must be one of {', '.join(options)}")
        return low
    return parse


def _date(text: str) -> datetime:
    try:
        return datetime.strptime(text.strip(), "%Y-%m-%d")
    except ValueError:
        raise ValueError("must be YYYY-MM-DD") from None


def _data(text: str) -> str:
    from cjtrade.pkgs.marketdata.factory import parse
    return ",".join(str(e) for e in parse(text))


def _is_hex_id(text: str) -> bool:
    """True for a uuid4 hex string or a prefix of one, 7 chars or longer.

    7 is git's own default short-hash length, chosen for the same reason: short
    enough to read and type, long enough that a collision among a handful of
    sessions on one machine is not worth guarding against.
    """
    return 7 <= len(text) <= 32 and all(c in "0123456789abcdef" for c in text.lower())


def _resolve_session_id(prefix: str) -> Path:
    """The one snapshot file in account_states_dir() whose name starts with `prefix`."""
    from cjtrade.pkgs import paths
    low = prefix.strip().lower()
    matches = sorted(paths.account_states_dir().glob(f"{low}*.json"))
    if not matches:
        raise ValueError(f"no session starts with {prefix!r}; see --list-session")
    if len(matches) > 1:
        ids = ", ".join(m.stem[:12] for m in matches)
        raise ValueError(f"{prefix!r} matches {len(matches)} sessions ({ids}); use more digits")
    return matches[0]


def _account_start(text: str) -> str:
    low = text.strip().lower()
    if low in ("fresh", "live"):
        return low
    if _is_hex_id(low) and "/" not in text and "\\" not in text:
        return str(_resolve_session_id(low))
    path = Path(os.path.expanduser(text.strip())).resolve()
    if not path.is_file():
        raise ValueError(
            f"is neither fresh, live, a session id nor an existing snapshot file ({path})")
    return str(path)


def _str(text: str) -> str:
    return text.strip()


# ── the table ────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Setting:
    name: str
    parse: Callable[[str], Any]
    backends: Sequence[str]
    help: str
    metavar: str = "VALUE"
    default: Optional[str] = None      # as text, through `parse` like any other value

    @property
    def option(self) -> str:
        return "--" + self.name.replace("_", "-")

    @property
    def env(self) -> str:
        return ENV_PREFIX + self.name.upper()


SETTINGS: Sequence[Setting] = (
    Setting("host", _str, BACKENDS, "Loopback address to bind; anything else is refused.",
            "ADDR", default="127.0.0.1"),
    Setting("port", _int_at_least(0), BACKENDS, "Port to listen on.", "PORT"),
    Setting("data", _data, BACKENDS,
            "Where prices come from, in order: sinopac, finmind, yfinance, cache "
            "(the default price cache file), cache:PATH (another file) and offline "
            "(nothing; last only). E.g. cache,yfinance or cache:exp.db.", "SPEC"),
    Setting("start_date", _date, REPLAY,
            "First trading day of the replay; it must have 1m bars in --data. Unset: a "
            "random day within what --data reaches.", "YYYY-MM-DD"),
    Setting("speed", _float(0), REPLAY,
            "Simulated seconds per real second, e.g. 120 or 30000.", "X"),
    Setting("preload_days", _int_at_least(1), REPLAY,
            "Days of bars loaded from the start of the replay.", "N"),
    Setting("skip_non_trading_hours", _bool, REPLAY,
            "Jump the clock over nights and weekends.", "y|n", default="n"),
    Setting("skip_data_preload", _bool, REPLAY,
            "Load bars only when first asked for, not at login.", "y|n", default="n"),
    Setting("account_start", _account_start, SIMULATED,
            "Where the simulated account starts: fresh (empty, with --initial-balance), "
            "live (your Sinopac balance and positions; paper only) or PATH "
            "(a snapshot an earlier run wrote).", "fresh|live|PATH", default="fresh"),
    Setting("initial_balance", _float(0), SIMULATED,
            "Cash of a fresh account. Unset: 100000.", "TWD"),
    Setting("commission_discount", _float(0), SIMULATED,
            "Multiplier on the commission rate: 1.0 none, 0.6 a typical 六折.", "X"),
    Setting("slippage_model", _choice(*SLIPPAGE_MODELS), SIMULATED,
            "How fills are moved against you.", "|".join(SLIPPAGE_MODELS), default="none"),
    Setting("slippage_pct", _float(0, inclusive=True), SIMULATED,
            "Per-side slippage for --slippage-model=fixed_pct, e.g. 0.0005.", "FRACTION"),
)
BY_NAME: Dict[str, Setting] = {s.name: s for s in SETTINGS}
BY_ENV: Dict[str, Setting] = {s.env: s for s in SETTINGS}


@dataclass
class Settings:
    """Resolved settings. ``source[name]`` says where each value came from."""
    backend: str
    values: Dict[str, Any] = field(default_factory=dict)
    source: Dict[str, str] = field(default_factory=dict)

    def get(self, name: str, default: Any = None) -> Any:
        value = self.values.get(name)
        return default if value is None else value

    def __getattr__(self, name: str) -> Any:
        if name in BY_NAME:
            return self.values.get(name)
        raise AttributeError(name)

    @property
    def account_start_kind(self) -> Optional[str]:
        start = self.values.get("account_start")
        return start if start in (None, "fresh", "live") else "snapshot"

    def public(self) -> Dict[str, Any]:
        """JSON-ready values and their sources, for logs and GET /api/v1/config."""
        out = {}
        for name, value in self.values.items():
            if isinstance(value, datetime):
                value = value.date().isoformat()
            out[name] = {"value": value, "from": self.source[name]}
        return {"backend": self.backend, "settings": out}


def cjsys_path(backend: str) -> Path:
    return CONFIG_DIR / f"{backend}.cjsys"


def _where(setting: Setting, origin: str) -> str:
    return {"cli": setting.option, "env": f"{setting.env} (environment)",
            "cjsys": f"{setting.env} (configs/{{backend}}.cjsys)",
            "default": "the built-in default"}[origin]


def _why_not(s: Setting, backend: str) -> str:
    if backend == "real" and s.backends == SIMULATED:
        return "real trades on your Sinopac account, which sets its own cash, positions and costs"
    if backend in ("paper", "real") and set(s.backends) <= set(REPLAY):
        return f"{backend} runs on the real clock; this is for {', '.join(s.backends)}"
    return f"it is for {', '.join(s.backends)}"


def resolve(backend: str, cli: Optional[Mapping[str, Optional[str]]] = None,
            env: Optional[Mapping[str, str]] = None,
            cjsys: Optional[Mapping[str, Optional[str]]] = None) -> Settings:
    """Resolve every setting for `backend`, or raise SettingsError listing every problem.

    Parameters
    ----------
    backend : str
        One of BACKENDS.
    cli : mapping, optional
        Setting name to the text given on the command line (None: not given).
    env : mapping, optional
        The environment. Defaults to ``os.environ``; pass ``{}`` in tests.
    cjsys : mapping, optional
        The preset's ``AX_`` keys. Defaults to ``configs/<backend>.cjsys``.
    """
    if backend not in BACKENDS:
        raise SettingsError([f"--backend={backend!r}: use one of {', '.join(BACKENDS)}"])
    cli = {k: v for k, v in (cli or {}).items() if v is not None}
    env = os.environ if env is None else env
    if cjsys is None:
        cjsys = dotenv_values(cjsys_path(backend))
    problems = []

    for key in env:
        if key.startswith(ENV_PREFIX) and key not in BY_ENV:
            hint = f"; it is now {RENAMED[key]}" if key in RENAMED else ""
            problems.append(f"{key} (environment) is not an arenaxd setting{hint}")
    for key in cjsys:
        if key not in BY_ENV:
            hint = f"; it is now {RENAMED[key]}" if key in RENAMED else ""
            problems.append(f"{key} in configs/{backend}.cjsys is not an arenaxd setting{hint}")
    for name in cli:
        if name not in BY_NAME:
            problems.append(f"--{name.replace('_', '-')} is not an arenaxd option")

    settings = Settings(backend=backend)
    for s in SETTINGS:
        for origin, text in (("cli", cli.get(s.name)), ("env", env.get(s.env)),
                             ("cjsys", cjsys.get(s.env)), ("default", s.default)):
            if text is None or (origin != "cli" and str(text).strip() == ""):
                continue
            where = _where(s, origin).format(backend=backend)
            if backend not in s.backends:
                if origin != "default":
                    problems.append(f"{where} does not apply to --backend={backend}: "
                                    f"{_why_not(s, backend)}")
                break
            try:
                settings.values[s.name] = s.parse(str(text))
            except ValueError as e:
                problems.append(f"{where}={text!r} {e}")
            settings.source[s.name] = where
            break

    problems += _cross_check(settings)
    if problems:
        raise SettingsError(problems)
    return settings


def _cross_check(s: Settings) -> list:
    """Combinations that cannot mean anything, each with what to do instead."""
    from cjtrade.pkgs.marketdata.factory import parse
    problems = []
    backend = s.backend
    src = s.source
    names = [e.name for e in parse(s.data)] if s.data else []
    # Missing only if nothing set it; a value that failed to parse is reported already.
    if s.data is None and "data" not in src:
        problems.append(f"no --data for --backend={backend}; give --data or AX_DATA")
    if s.port is None and "port" not in src:
        problems.append(f"no --port for --backend={backend}; give --port or AX_PORT")

    if backend in ("paper", "real") and s.data is not None and "sinopac" not in names:
        problems.append(
            f"--backend={backend} needs live quotes, and only sinopac serves them; "
            f"{src['data']}={s.data!r} has no sinopac")
    if s.account_start == "live" and backend != "paper":
        problems.append(
            f"{src['account_start']}=live only applies to --backend=paper: a replay "
            "would start today's holdings in the past")
    if s.initial_balance is not None and s.account_start is not None \
            and s.account_start_kind != "fresh":
        problems.append(
            f"{src['initial_balance']} sets the cash of a fresh account, but "
            f"{src['account_start']}={s.account_start} takes its cash from "
            f"{'Sinopac' if s.account_start == 'live' else 'the snapshot'}; drop one")
    if s.slippage_pct is not None and s.slippage_model is not None \
            and s.slippage_model != "fixed_pct":
        problems.append(
            f"{src['slippage_pct']} is only used by --slippage-model=fixed_pct, "
            f"and the model is {s.slippage_model!r}")
    return problems


# ── the command line, generated from the table ───────────────────────────────

def build_parser():
    """arenaxd's argparse parser: --backend plus one option per setting, all text."""
    import argparse
    parser = argparse.ArgumentParser(
        prog="arenaxd",
        description="Run the ArenaX broker-side server. Every option is also an "
                    "AX_ variable taking the same text; first hit wins: option, "
                    "environment, configs/<backend>.cjsys, built-in default.",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    from cjtrade import __version__
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--backend", choices=BACKENDS, default="demo",
                        help="demo: a recent day from yfinance, no account. backtest: any "
                             "period. paper: live Sinopac quotes, simulated orders. real: "
                             "orders to Sinopac. Default: demo.")
    for s in SETTINGS:
        if s.name == "account_start":
            group = parser.add_mutually_exclusive_group()
            group.add_argument(s.option, dest="account_start", metavar=s.metavar,
                               default=None, help=f"{s.help} ({s.env})")
            group.add_argument("--resume", dest="account_start", metavar="SESSION_ID",
                               help="Same as --account-start, given a saved session's id "
                                   "or its first 7+ hex digits (see --list-session).")
            continue
        only = "" if tuple(s.backends) == BACKENDS else f" [{', '.join(s.backends)}]"
        parser.add_argument(s.option, dest=s.name, metavar=s.metavar, default=None,
                            help=f"{s.help} ({s.env}){only}")
    parser.add_argument("--list-session", action="store_true",
                        help="List saved account snapshots (short id, saved time, "
                             "fills, balance) and exit. Starts no server.")
    return parser


def from_args(args, env: Optional[Mapping[str, str]] = None) -> Settings:
    """Resolve what build_parser().parse_args() returned. Raises SettingsError."""
    cli = {s.name: getattr(args, s.name) for s in SETTINGS}
    return resolve(args.backend, cli=cli, env=env)


def from_argv(argv: Optional[Sequence[str]] = None, env: Optional[Mapping[str, str]] = None) -> Settings:
    """Parse arenaxd's command line and resolve it. Raises SettingsError."""
    return from_args(build_parser().parse_args(argv), env=env)
