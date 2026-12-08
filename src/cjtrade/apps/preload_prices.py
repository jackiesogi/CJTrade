"""
apps/preload_prices.py
~~~~~~~~~~~~~~~~~~~~~~
Read a window of bars through ``--data`` ahead of time, so the cache files
in it hold the window and ArenaX can later run on them offline.

    preload-prices --data=cache:exp.db,sinopac --symbols 2330,2317 \\
                   --start 2025-09-01 --end 2025-10-01
    arenaxd --backend=backtest --data=cache:exp.db --start-date=2025-09-01

``--data`` means exactly what it means for arenaxd: read in order, each
cache answering from its file, asking the rest only for windows it lacks and
keeping what comes back. preload-prices does those reads up front, so filling
the caches is what it is for, and ``--data`` must name at least one.
``cache:exp.db,cache`` copies a window out of the shared cache into exp.db
with no download; ``cache:exp.db,cache,yfinance`` downloads what neither file
holds and keeps it in both.

The window is half-open: ``--end 2025-10-01`` stops before 1 October.
Only windows a cache lacks are fetched, so running it again tops a file up
rather than downloading everything twice. Bars still forming are never
stored, so a file filled during a session holds complete bars only. A cache
file that does not exist yet is created, with its directory, as arenaxd
creates it.
"""
from __future__ import annotations

import argparse
import sys
from datetime import date
from datetime import timedelta
from typing import List
from typing import Optional

from cjtrade.pkgs.logger import get_console
from cjtrade.pkgs.logger import get_logger
from cjtrade.pkgs.logger import setup_logging
from cjtrade.pkgs.marketdata.base import INTERVALS
from cjtrade.pkgs.marketdata.base import MarketDataError
from cjtrade.pkgs.marketdata.base import to_window
from cjtrade.pkgs.marketdata.factory import build
from cjtrade.pkgs.marketdata.factory import DataSpecError
from cjtrade.pkgs.marketdata.factory import parse

log = get_logger("preload_prices")
out = get_console("preload_prices")


def _sinopac_broker():
    """A connected Sinopac client, configured the way arenaxd configures it."""
    from cjtrade.apps.ArenaX.brokerside_server import external_config
    from cjtrade.apps.ArenaX.brokerside_server import load_cjconf
    from cjtrade.pkgs.brokers.account_client import AccountClient
    from cjtrade.pkgs.brokers.account_client import BrokerType
    load_cjconf()
    client = AccountClient(broker_type=BrokerType.SINOPAC, **external_config)
    client.connect()
    return client


def preload(data: str, symbols: List[str], start: str, end: str,
            intervals: List[str]) -> int:
    """Read `symbols`' bars in ``[start, end)`` through `data`; the caches in it keep them.

    Returns how many bars the reads returned.

    A `data` with no cache is allowed and warned about: the bars are read
    and counted, and nothing keeps them. Caches only (``cache:a.db,cache``)
    copies between files.

    Raises
    ------
    DataSpecError
        `data` does not parse.
    """
    entries = parse(data)
    if not any(e.kind == "cache" for e in entries):
        # Allowed: it still shows what the sources serve for the window. Said
        # out loud because keeping the bars is what preload-prices is for.
        log.warning("--data=%s names no cache, so nothing keeps the bars read; to keep "
                    "them, put one in front, e.g. --data=cache:exp.db,%s", data, data)
    sinopac = _sinopac_broker() if any(e.name == "sinopac" for e in entries) else None
    stack = build(data, sinopac=sinopac)
    cached = stack.data
    start_dt, end_dt = to_window(start, end)
    total = 0
    try:
        for symbol in symbols:
            for interval in intervals:
                try:
                    bars = cached.get_kbars(symbol, start_dt, end_dt, interval)
                except MarketDataError as e:
                    out.info(f"{symbol} {interval}: skipped ({e})")
                    continue
                total += len(bars)
                days = len({b.timestamp.date() for b in bars})
                span = (f"{bars[0].timestamp:%Y-%m-%d %H:%M} .. {bars[-1].timestamp:%Y-%m-%d %H:%M}"
                        if bars else "none")
                out.info(f"{symbol} {interval}: {len(bars)} bars over {days} days ({span})")
    finally:
        for cache in stack.caches:
            cache.close()
        if sinopac is not None:
            sinopac.disconnect()
    return total


def main(argv: Optional[List[str]] = None) -> int:
    setup_logging()
    import cjtrade
    parser = argparse.ArgumentParser(
        prog="preload-prices",
        description="Download bars into a price cache file for offline ArenaX runs.")
    parser.add_argument("--version", action="version",
                        version=f"%(prog)s {cjtrade.__version__}")
    parser.add_argument("--data", default="cache,finmind,yfinance",
                        help="Read the window through this, as arenaxd would; its caches "
                             "(cache, cache:PATH) keep what is read, and a missing file is "
                             "created. Default: cache,finmind,yfinance.")
    parser.add_argument("--symbols", required=True, help="Comma-separated, e.g. 2330,2317.")
    parser.add_argument("--start", required=True, help="First day, YYYY-MM-DD.")
    parser.add_argument("--end", default=None,
                        help="Day to stop before, YYYY-MM-DD. Default: tomorrow, "
                             "so today's closed bars are included.")
    parser.add_argument("--interval", default="1m,5m,1h,1d",
                        help=f"Comma-separated, from {', '.join(INTERVALS)}. Default: "
                             "1m,5m,1h,1d, every interval the ArenaX kbars route serves. "
                             "An offline server only has what was preloaded.")
    args = parser.parse_args(argv)

    end = args.end or (date.today() + timedelta(days=1)).isoformat()
    symbols = [s.strip() for s in args.symbols.split(",") if s.strip()]
    intervals = [i.strip() for i in args.interval.split(",") if i.strip()]
    bad = [i for i in intervals if i not in INTERVALS]
    if bad or not symbols:
        parser.error(f"unknown interval(s) {bad}" if bad else "no symbols given")
    try:
        total = preload(args.data, symbols, args.start, end, intervals)
    except DataSpecError as e:
        parser.error(f"--data={args.data!r} {e}")
    entries = parse(args.data)
    if entries[0].kind == "cache":
        # The front cache keeps every bar read; the ones behind it only what
        # reached past them.
        out.info(f"{total} bars in {entries[0].path}")
    else:
        caches = ", ".join(e.path for e in entries if e.kind == "cache")
        out.info(f"{total} bars read; " + (f"caches in --data: {caches}" if caches
                                                    else "none kept, --data names no cache"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
