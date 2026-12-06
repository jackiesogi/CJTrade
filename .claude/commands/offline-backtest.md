---
description: Replay the trading engine offline on a preloaded price file
argument-hint: <symbols e.g. 2357,2330> <start YYYY-MM-DD> <days>
---
Run a trading-engine backtest with no network, on bars already on disk.
Arguments: $ARGUMENTS (symbols, start date, number of days).

1. Use the shared price cache (`uv run python -c "from cjtrade.pkgs import paths; print(paths.price_db_path())"`),
   or a file given by the user. If the window may be missing, preload it
   first with `uv run preload-prices --data=cache:<file>,yfinance --symbols <symbols> --start <start>`
   (this one step does use the network).
2. Start the server in the background, offline, and wait until
   `curl -s localhost:8802/health` reports `"running":true`:
   `CJTRADE_OFFLINE=1 uv run arenaxd --backend=backtest --port=8802 --data=cache:<file> --start-date=<start> --preload-days=<days + 15> > /tmp/arenax.log 2>&1 &`
   If it exits at once, the reason is the last line of /tmp/arenax.log (for
   example no bars on `<start>`).
3. Run the engine and keep its log:
   `uv run cjtrade --broker=arenax --backend=backtest --watch-list=<symbols> --fund=1000000 --days=<days> --start-date=<start> --speed=0 > /tmp/engine.log 2>&1`
4. Stop the server you started (only that process).
5. Report from /tmp/engine.log: bars replayed, signals per bot, fills, PnL,
   and the round-trip table; and any ERROR/WARNING lines from either log.

The bots trade the symbols in `BOT_ROSTER` in src/cjtrade/apps/CJTrade/main.py,
which must be in the watch list.
