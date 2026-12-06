"""Every CJShell command runs to completion against the chosen broker.

Each case is one ``cjshell.py --broker=<b> <command>`` invocation and passes
when it exits 0. The id is ``<group>-<command>``, so one group can be picked
with ``-k``, e.g. ``pytest tests/integration/cjshell -k trading``.

The order matters and is the order pytest runs them in: ``cancel`` comes
after the orders it cancels.
"""
import pytest

COMMANDS = [
    ("system", "clear", "clear"),
    ("system", "info", "info"),
    ("system", "date", "date 2026"),
    ("system", "help", "help"),
    ("trading", "buy", "buy 0050 20.25 80"),
    ("trading", "sell", "sell 0050 30.65 120"),
    ("trading", "cancel", "cancel"),
    ("query", "lsodr", "lsodr"),
    ("query", "lspos", "lspos"),
    ("query", "balance", "balance"),
    ("market", "ohlcv", "ohlcv 2330"),
    ("market", "bidask", "bidask 2330"),
    ("market", "kbars", "kbars 2330"),
    ("market", "rank", "rank"),
    ("news", "news", "news"),
    ("news", "search", "search 台積電"),
]


@pytest.mark.parametrize("args", [c[2] for c in COMMANDS],
                         ids=[f"{group}-{name}" for group, name, _ in COMMANDS])
def test_the_command_exits_zero(cjshell, args):
    proc = cjshell(args)
    assert proc.returncode == 0, f"`{args}` exited {proc.returncode}"
