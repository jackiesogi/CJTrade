"""What a run is: the form and command line, the bot roster, the broker port.

Usage::

    cfg = load_config(build_parser().parse_args(argv))
    roster = load_roster(path) or BOT_ROSTER
"""
import argparse
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from cjtrade.pkgs.ui.engine import FormEngine


# Which bots this run spawns, and what each one trades.
#
# A bot is a strategy plus a symbol. The script decides the strategy (see
# bot_a.py, bot_b.py, bot_c.py, each of which is a few lines over
# bot_runner.run_bot); the symbol is passed on the command line, so pointing a
# strategy at a different stock does not mean editing a bot file.
#
# The symbol is spelled out here rather than left to the bot file because
# master is the only process that knows the watch list, and so the only one
# that can catch a bot assigned a symbol nobody publishes. A bot file keeps its
# own SYMBOL as the standalone default, for running it by hand without master.
#
# Only Bot_B ships enabled. The other two are one uncommented line away, and
# the line is here rather than behind a flag because turning a bot on changes
# the run in a way a flag would hide: each bot gets its own SubAccount and the
# fund is split between them, so adding a bot halves what every existing bot
# may spend. The numbers from a one-bot run and a three-bot run are not
# comparable, and that should be a deliberate edit.
# `extra` is appended to the bot's argv. Only bot_custom.py uses it, to say
# which strategy file to run; the three built-in bots carry their strategy in
# the script itself and take nothing.
class BotSpec(NamedTuple):
    """One roster entry. `budget` None shares what is left of the fund evenly;
    `holdings` assigns shares already in the account, ``{symbol: quantity}``."""
    bot_id: str
    script: str
    symbol: str
    extra: tuple[str, ...] = ()
    budget: float | None = None
    holdings: dict[str, int] | None = None


BOT_ROSTER: list[tuple[str, str, str, tuple[str, ...]]] = [
    # (bot_id, script, symbol, extra argv)
    # ("Bot_C", "bot_c.py", "2317", ()),     # Bollinger mean reversion
    # ("Bot_A", "bot_a.py", "0050", ()),   # monthly DCA, never sells
    ("Bot_B", "bot_b.py", "2357", ()),   # ADX regime switch
    # A strategy somebody wrote, loaded from a file. See bot_custom.py and
    # cjtrade.pkgs.strategy.authoring.
    # ("Bot_U", "bot_custom.py", "2317", ("/path/to/strategy.py",)),
]
BOT_DIR = Path(__file__).resolve().parent

# What a person calls each built-in bot; bot_custom.py is named by its file.
BOT_NAMES = {"bot_a.py": "Monthly DCA", "bot_b.py": "ADX regime switch",
             "bot_c.py": "Bollinger mean reversion"}


def bot_name(spec: "BotSpec") -> str:
    """The strategy's human name, for the status API and FinHub."""
    if spec.script == "bot_custom.py" and spec.extra:
        return Path(spec.extra[0]).stem
    return BOT_NAMES.get(spec.script, spec.bot_id)

# Where a caller can hand in a roster instead of using the one above.
#
#     --roster=/path/to/roster.json
#
#     [{"bot_id": "Bot_U1", "script": "bot_custom.py", "symbol": "2317",
#       "extra": ["/path/to/strategy.py"],
#       "budget": 200000, "holdings": {"2317": 1000}}]     # both optional
#
# A file rather than a flag per bot, because N bots in one flag is a quoting
# problem and a roster is structured anyway. Read straight from argv rather
# than through the form: the form asks a person questions, and this is one
# process telling another what to run.
def load_roster(path: str | None) -> list[BotSpec] | None:
    """The roster in the file `--roster` named, or None to use BOT_ROSTER.

    Raises on a file that exists but cannot be used. A caller that asked for a
    specific set of bots and silently got the default instead would be the
    worst outcome here -- it would look like a successful run of the wrong
    thing.
    """
    if not path:
        return None

    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, list) or not raw:
        raise ValueError(f"{path} must hold a non-empty list of bots")

    out: list[BotSpec] = []
    seen: set[str] = set()
    for i, entry in enumerate(raw):
        if not isinstance(entry, dict):
            raise ValueError(f"{path}[{i}] is not an object")
        try:
            bot_id = str(entry["bot_id"])
            script = str(entry["script"])
            symbol = str(entry["symbol"])
        except KeyError as missing:
            raise ValueError(f"{path}[{i}] has no {missing}") from None
        if bot_id in seen:
            # Two bots on one id would share a PUB topic, so each would act on
            # the other's order reports.
            raise ValueError(f"{path} lists {bot_id!r} twice")
        seen.add(bot_id)
        # The script must be one of ours. A roster is written by another
        # process, and "run this file" with an arbitrary path would make the
        # roster a way to execute anything -- the strategy file is the thing
        # that is allowed to be arbitrary, and it is data to bot_custom rather
        # than the program being run.
        if script not in {p.name for p in BOT_DIR.glob("bot_*.py")}:
            raise ValueError(f"{path}[{i}] names {script!r}, which is not a "
                             f"bot script in {BOT_DIR}")
        extra = tuple(str(x) for x in (entry.get("extra") or ()))
        out.append(BotSpec(bot_id, script, symbol, extra,
                           _budget(entry.get("budget"), f"{path}[{i}]"),
                           _holdings(entry.get("holdings"), f"{path}[{i}]")))
    return out


def _budget(raw, where: str) -> float | None:
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not raw > 0:
        raise ValueError(f"{where} budget must be a positive number, got {raw!r}")
    return float(raw)


def _holdings(raw, where: str) -> dict[str, int]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(f"{where} holdings must be an object of symbol: shares")
    out = {}
    for symbol, qty in raw.items():
        if isinstance(qty, bool) or not isinstance(qty, int) or qty <= 0:
            raise ValueError(f"{where} holdings[{symbol!r}] must be a positive "
                             f"whole number of shares, got {qty!r}")
        out[str(symbol)] = qty
    return out


def assign_budgets(specs: list[BotSpec], fund: float) -> dict[str, float]:
    """Each bot's budget: its own, or an even share of what the others left.

    Raises when the budgets asked for exceed `fund`.
    """
    asked = sum(s.budget for s in specs if s.budget is not None)
    if asked > fund + 1e-6:
        raise ValueError(f"the roster's budgets add up to {asked:,.0f}, more than "
                         f"the {fund:,.0f} this run may use")
    rest = [s for s in specs if s.budget is None]
    share = (fund - asked) / len(rest) if rest else 0.0
    return {s.bot_id: s.budget if s.budget is not None else share for s in specs}


def assign_holdings(specs: list[BotSpec], held: dict[str, tuple[int, float]]
                    ) -> dict[str, dict[str, tuple[int, float]]]:
    """Each bot's assigned shares with the account's cost, ``{bot: {symbol: (qty, cost)}}``.

    `held` is the account's ``{symbol: (quantity, avg_cost)}``. Raises when
    the bots are assigned more of a symbol than the account holds.
    """
    wanted: dict[str, int] = {}
    for s in specs:
        for symbol, qty in (s.holdings or {}).items():
            wanted[symbol] = wanted.get(symbol, 0) + qty
    short = [f"{sym} ({qty} assigned, {held.get(sym, (0, 0.0))[0]} held)"
             for sym, qty in sorted(wanted.items()) if qty > held.get(sym, (0, 0.0))[0]]
    if short:
        raise ValueError("the roster assigns more shares than the account holds: "
                         + ", ".join(short))
    return {s.bot_id: {sym: (qty, held[sym][1]) for sym, qty in (s.holdings or {}).items()}
            for s in specs}

# The port each ArenaX backend listens on by default (its configs/*.cjsys).
# ARENAX_PORT overrides it, which is how FinHub points a run at its broker.
ARENAX_PORTS = {"demo": 8801, "backtest": 8802, "paper": 8803, "real": 8888}


def arenax_port(mode: str) -> int:
    """The ArenaX port for `mode`: $ARENAX_PORT, else the mode's default."""
    return int(os.environ.get("ARENAX_PORT") or ARENAX_PORTS.get(mode, 8802))


# The questions `cjtrade` asks before a run, beside this module so an installed
# package finds it from any directory.
FORM_SCHEMA = Path(__file__).resolve().parent / "form.toml"


@dataclass(frozen=True)
class EngineConfig:
    """Answers from the shared form, coerced into the types the engine wants."""

    broker: str
    backend_mode: str            # ArenaX backend: backtest | paper | demo
    symbols: list[str]
    initial_balance: float
    duration_days: int
    playback_speed: float
    start_date: str | None       # None = let the server's own start date stand

    @property
    def is_live(self) -> bool:
        """paper and real track the wall clock, so no replay is possible."""
        return self.backend_mode in ("paper", "real")


def load_config(args: argparse.Namespace | None = None,
                schema: Path = FORM_SCHEMA) -> EngineConfig:
    """Ask the shared form for what `args` (build_parser's result) did not give.

    A field given as an option is never prompted: its value goes to the form
    already typed, and the form does not read sys.argv. With no `args`
    everything is asked. So this is interactive by default and scriptable on
    demand:

        uv run cjtrade \\
            --broker=arenax --backend=backtest --watch-list=0050,2317 \\
            --speed=60 --days=30 --fund=1000000 --start-date=2025-09-01
    """
    given = {} if args is None else {
        name: value for name, value in vars(args).items()
        if value is not None and name not in ("roster", "warmup_bars")}
    answers = FormEngine(str(schema), renderer="cli").run(given=given)

    raw_symbols = (answers.get("watch_list") or "").strip()
    symbols = [s.strip() for s in raw_symbols.split(",") if s.strip()]

    start = (answers.get("start_date") or "").strip() or None

    def answered(key: str, default: float) -> float:
        """The answer, or the default only when there is no answer.

        `float(answers.get(key) or default)` looks equivalent and is not: 0 is
        falsy, so --speed=0 came out as the default. That matters now that 0 is
        the way to ask for an unpaced replay.
        """
        raw = answers.get(key)
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            return default
        return float(raw)

    return EngineConfig(
        broker=answers.get("broker", "arenax"),
        backend_mode=answers.get("backend", "backtest"),
        symbols=symbols,
        initial_balance=answered("fund", 1_000_000),
        duration_days=int(answered("days", 365)),
        playback_speed=answered("playback_speed", 1.0),
        start_date=start,
    )


_METAVARS = {"select": "X", "number": "N", "text": "TEXT", "date": "YYYY-MM-DD"}


def _typed(field):
    """argparse `type` for a form field: typed, range- and choice-checked text."""
    def convert(text: str):
        try:
            return field.from_text(text)
        except ValueError as exc:
            raise argparse.ArgumentTypeError(str(exc)) from None
    convert.__name__ = field.name
    return convert


def build_parser(schema: Path = FORM_SCHEMA) -> argparse.ArgumentParser:
    """``cjtrade``'s options: one per form field, plus --roster.

    Built from form.toml, so an option and the prompt it skips cannot drift
    apart. A value is typed and checked here (a number within its range, a
    choice among its options, a date as YYYY-MM-DD) and handed to the form as
    given, so this is the only place the command line is read.
    """
    from cjtrade.pkgs.ui.schema import FormSchema
    import cjtrade
    parser = argparse.ArgumentParser(
        prog="cjtrade", allow_abbrev=False,
        description="Run the bots in BOT_ROSTER (or --roster) against an ArenaX server, "
                    "bar by bar. Every option left out is asked for interactively.")
    parser.add_argument("--version", action="version",
                        version=f"%(prog)s {cjtrade.__version__}")
    for f in FormSchema.load(schema).fields:
        if not f.cli_arg:
            continue
        options = f.eff_options or []
        text = all(isinstance(o, str) for o in options) and options
        detail = f" One of: {', '.join(map(str, options))}." if options else ""
        default = "" if f.default in (None, "") else f" Default: {f.default}."
        parser.add_argument(f.cli_arg, dest=f.name, default=None, type=_typed(f),
                            choices=options if text else None,
                            metavar=None if text else _METAVARS.get(f.type, "VALUE"),
                            help=f"{f.label}.{detail if not text else ''}{default}")
    parser.add_argument("--roster", metavar="FILE",
                        help="A JSON list of {bot_id, script, symbol, extra} to run "
                             "instead of BOT_ROSTER.")
    parser.add_argument("--warmup-bars", metavar="N", type=_non_negative_int,
                        help="Closed 1m bars of history each bot gets before the "
                             "first bar; 0 starts cold. Default: 300.")
    return parser


def _non_negative_int(text: str) -> int:
    try:
        n = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a whole number: {text!r}") from None
    if n < 0:
        raise argparse.ArgumentTypeError("must be 0 or more")
    return n
