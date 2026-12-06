# Integration tests

- `arenax/`: real HTTP against an ArenaX server. The `arenax_server` fixture
  in `conftest.py` loads `arenax/fixtures/prices_1m.csv.gz` (Sinopac 1m bars
  for 0050, 2330, 2317, 2454 and 2412, 2025-04-07 .. 2025-04-18) into a temp
  price file and starts `arenaxd --backend=backtest --data=cache:<file>
  --start-date=2025-04-14` on 8810. No network, same prices every run;
  a server you run yourself on 8801 is left alone. The real yfinance path is
  checked by hand with `pytest tests/manual --manual`.
- `cjshell/`: runs every CJShell command as its own process and expects
  exit code 0, against the same `arenax_server`.
  `--cjshell-broker=sinopac` runs the same commands on Sinopac with
  `cjshell.py --broker=sinopac` and places **real** odd-lot orders unless
  `SINOPAC_SIMULATION=y`. Pick a group with `-k`, e.g. `-k trading`.
- `tools/`: the command-line tools, each run as the console script a user types:
  `strategy-tool` (template, check, api), `preload-prices` (copy a window into a
  new file, then replay it in `arenaxd`), `aresh` (one admin command against the
  server), and `backtest` followed by `insight` on the result it left. One or two
  checks each: the point is that every tool starts, does its job and fails cleanly.
  They use `run_tool` from `conftest.py`: offline, in a throwaway `CJTRADE_HOME`.
- `finhub/`: `finhub` started on a free port and used over HTTP: its pages,
  register and login, and the broker pages reading the shared offline `arenaxd`.
  No run is started (that spawns the engine, which `cjtrade/` covers).
- `cjtrade/`: the trading engine end to end. Loads
  `cjtrade/fixtures/2357_1m.csv.gz` (Sinopac 1m bars, 2024-04-29 ..
  2024-05-24) into a temp price file, starts its own `arenaxd` on 8802 with
  `--data=cache:<file> --start-date=2024-04-29`, replays 10 days and compares
  every fill with a recorded run. No network; about 30 seconds. If a change is
  meant to alter how the engine trades, re-record the expected fills in
  `test_engine_backtest.py` and say why in the commit.

```sh
uv run pytest tests/integration/arenax --cov=src/cjtrade --cov-report=html:htmlcov/integration_arenax
uv run pytest tests/integration/cjtrade
uv run pytest tests/integration/cjshell
```

Name a test after the behaviour it checks, as a sentence
(`test_cancelling_a_filled_order_is_rejected`), not after a running number.

Integration test priority:
- `broker`
- `db`
- `llm`
- `model`
- `config`
- `analytics`
- `strategy`
- `utils`

Aimed to reach 100% code coverage.
