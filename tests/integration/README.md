# Integration tests

- `arenax/`: real HTTP against an ArenaX server on `127.0.0.1:8801`. The
  `arenax_server` fixture in `conftest.py` reuses one that is running, or
  starts one (demo backend, prices from yfinance) and stops it afterwards.
- `cjshell/`: runs every CJShell command as its own process and expects
  exit code 0, against the same `arenax_server`.
  `--cjshell-broker=sinopac` runs the same commands on Sinopac with
  `cjshell_legacy.py` and places **real** odd-lot orders unless
  `SINOPAC_SIMULATION=y`. Pick a group with `-k`, e.g. `-k trading`.
- `cjtrade/`: the trading engine end to end. Starts its own `arenaxd` on
  8802 with `--data=offline`, loads `cjtrade/fixtures/2357_1m.csv.gz` (Sinopac
  1m bars, 2024-04-29 .. 2024-05-24), replays 10 days and compares every
  fill with a recorded run. No network; about 45 seconds. If a change is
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
