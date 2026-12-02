"""
apps/preload_prices.py
~~~~~~~~~~~~~~~~~~~~~~
Download bars into a price cache file, so ArenaX can run on it offline.

    preload-prices --data cache:exp.db,sinopac --symbols 2330,2317 \\
                   --start 2025-09-01 --end 2025-10-01
    arenaxd --backend=backtest --data=cache:exp.db --start-date=2025-09-01

``--data`` is spelled as for arenaxd: it must start with the cache file to
fill (``cache`` for the default one, ``cache:PATH`` for another) and name at
least one source that downloads after it.

The window is half-open: ``--end 2025-10-01`` stops before 1 October.
Only windows the file lacks are fetched, so running it again tops a file up
rather than downloading everything twice. Bars still forming are never
stored, so a file filled during a session holds complete bars only.

The file is the same SQLite format as the default cache
(``paths.price_db_path()``); name a new path in ``cache:PATH`` to get a
clean one that holds exactly what was asked for.
"""
from __future__ import annotations

import argparse
import sys
from datetime import date
from datetime import timedelta
from typing import List
from typing import Optional

from cjtrade.pkgs.logger import get_console
from cjtrade.pkgs.logger import setup_logging
from cjtrade.pkgs.marketdata.base import INTERVALS
from cjtrade.pkgs.marketdata.base import MarketDataError
from cjtrade.pkgs.marketdata.base import to_window
from cjtrade.pkgs.marketdata.factory import build
from cjtrade.pkgs.marketdata.factory import DataSpecError
from cjtrade.pkgs.marketdata.factory import parse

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
    """Fill the first cache in `data` with `symbols`' bars in ``[start, end)``.

    Returns how many bars are there. Every cache in `data` keeps what it
    fetches, as when arenaxd reads through the same spec.

    Raises
    ------
    DataSpecError
        `data` does not start with a cache, or names nothing that downloads.
    """
    entries = parse(data)
    if entries[0].kind != "cache":
        raise DataSpecError("must start with the cache file to fill, e.g. cache:exp.db,yfinance")
    if not any(e.kind == "source" for e in entries):
        raise DataSpecError("names nothing that downloads; add sinopac, finmind or yfinance")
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
    parser = argparse.ArgumentParser(
        prog="preload-prices",
        description="Download bars into a price cache file for offline ArenaX runs.")
    parser.add_argument("--data", default="cache,finmind,yfinance",
                        help="The cache file to fill, then where to download from, as "
                             "for arenaxd: cache (the default file) or cache:PATH, then "
                             "sinopac, finmind or yfinance. Default: cache,finmind,yfinance.")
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
    out.info(f"{total} bars in {parse(args.data)[0].path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
