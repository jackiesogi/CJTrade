# Changelog

All notable changes are listed here, newest first. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/). Before 1.0.0 a minor version may
change behaviour; each such change is listed under **Changed** or **Removed**.

Release notes for each tag, generated from the merged pull requests, are on
the [GitHub Releases page](https://github.com/jackiesogi/CJTrade/releases).

## [Unreleased]

## [0.8.0] - 2026-12-24

### Added
- Real-money runs (experimental): `cjtrade --backend=real --roster=FILE
  --fund=N`, or the `real` mode of FinHub's New Run, against an
  `arenaxd --backend=real` you start yourself. A run spends at most its fund,
  sells only its own shares, and in FinHub is open only to the users in
  `FINHUB_REAL_TRADING_USERS`.
- Every bot trades its own SubAccount with its own budget, cash, holdings and
  fills. Roster entries take an optional `budget` and `holdings`.
- One set of order rules (`pkgs/venue`) for ArenaX, the engine, the one-shot
  backtest, FinHub and the broker adapters. A quantity one order cannot carry
  is split into board-lot and odd-lot child orders under one parent, and
  `buy()` / `sell()` take `lot=`.
- Strategy files: `bar.opens`, `bar.times`, `bar.volumes`, `bar.vwap`,
  `bar.prev_close`, the day's open and volume, daily OHLC histories, and
  `account.budget`, `pnl`, `pending`, `entry_time` and more.
- Bots receive up to 300 closed 1m bars before the first bar
  (`cjtrade --warmup-bars N`), through a new `BaseStrategy.on_history` hook.
- Each bot's result is kept after a run, and its decisions are logged.
- FinHub: a redesigned console with a light/dark theme and a collapsible
  sidebar, an Environment page, a banner while it talks to a real backend,
  each run's bots and log inline on the Runs page, coloured errors and
  warnings in the run log, and a button to delete a finished run.
- `arenaxd`: `GET /api/v1/info` reports the server's version, backend and
  settings; `cjshell info` prints them.
- `cli` forms pick choices with the arrow keys. The numbered prompts stay as
  `CJTRADE_FORM_RENDERER=legacy-cli`.
- A FinHub chapter in the documentation, in English and Traditional Chinese.

### Changed
- `Order.quantity` is in shares everywhere, so one board lot is `1000`, not
  `1`. The Sinopac and Yuanta adapters convert to lots when they send.
- Bots see only their own SubAccount. Shares already in the account are hidden
  from them unless the roster assigns them, and without a `budget` each of N
  bots gets `fund / N`.
- Log lines start with one ISO time, `[INF] 2024-05-06T09:04:00 engine: ...`,
  which is the market's time during a replay.
- `cjtrade` refuses an `arenaxd` whose backend differs from `--backend`, and
  `cjtrade --backend=real` defaults to port 8888.
- An odd-lot ROD order expires at 13:30 instead of 14:30.
- `cjshell` prints no log lines when it is given a command, and its positions
  command shows an error when the read fails instead of an empty list.
- `--speed` takes any number instead of a fixed list.

### Removed
- The random price ArenaX returned for a symbol without data. A snapshot with
  no bars is now an error.

### Fixed
- An order whose answer was lost, or whose cancel was refused, stays tracked
  instead of being dropped.
- Part fills reach the strategy's `on_fill`, at the execution price instead of
  the limit price.
- FinHub's Stop lets the engine cancel its resting orders before it exits.
- The Sinopac adapter logs in again when the shioaji session is lost. It never
  sends an order twice.
- FinHub can place orders through `arenaxd --backend=real`, and that server
  records executions in its fill history.
- CJShell can cancel an order placed by any CJTrade program: all of them share
  one mirror database per broker.
- A replay hands the server its clock back when it ends, so later orders fill
  and expire.
- Snapshots save whole orders, so a resumed order keeps its bot and session.
  Older snapshots still load.
- FinHub shows manual orders in market time with the broker's current status,
  and warns once per outage instead of on every poll.

## [0.7.1] - 2026-12-09

### Fixed
- Starting a FinHub run with a fund of 1,000,000 or more failed with
  `--fund: '1e+06' is not a valid number`. Number fields now accept
  scientific notation, keep large integers exact, and reject `nan` and `inf`.

### Changed
- The Sinopac adapter builds `sj.StockOrder` instead of the deprecated
  `sj.Order`, checked against a real order that was placed and cancelled.
  51 fewer warnings in the unit tests.

## [0.7.0] - 2026-12-08

### Added
- `bar.high`, `bar.low` and the per-bar histories `bar.highs` / `bar.lows` in
  strategy files, so `ta.adx`, `ta.atr` and `ta.stoch` can be used.
- `arenaxd --resume SESSION_ID` resumes a saved snapshot by its id or a 7+
  digit prefix, and `--list-session` lists saved snapshots. A clean shutdown
  prints the `--resume` command to continue the session.
- `--version` on every console script.
- `examples/`, `AGENTS.md` (replaces `CLAUDE.md`), `.editorconfig` and
  `.python-version`.
- `SECURITY.md`, `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, issue and pull
  request templates, and a CodeRabbit configuration for pull request reviews.

### Changed
- `sj.constant.*` is replaced by shioaji's top-level names (`sj.X`,
  `sj.OrderStatus`) in the Sinopac adapter and its tests.
- A `pytest_make_parametrize_id` hook keeps collection working on pytest 9.2
  with shioaji's native enum types.

### Removed
- `poc/backtest.sh` and `cjshell_legacy.py`; use `uv run backtest --symbol
  <ticker>` and `cjshell --broker=sinopac`.

### Fixed
- The `sinopac` extra now requires `shioaji>=1.5.7` (was `>=1.2.8`); older
  versions do not have the top-level enum names.
- `arenaxd`'s clock jumped forward after `resume` whenever a non-trading-hours
  skip had run before the pause.

## [0.6.0] - 2026-12-03

### Added
- Fubon and Yuanta brokers behind `AccountClient`. Both are marked testing in
  progress: neither has placed an order on a live account yet.
- One name for each `arenaxd` setting, shared by its option and its `AX_`
  variable, and `--data` and `--start-date` options for `arenaxd` and
  `preload-prices`.
- Integration tests for the tools, FinHub and the backtest and insight apps.

### Changed
- `cjtrade`'s command line is built from `form.toml`; `--mode` is now
  `--backend`, and `--roster FILE` selects the bots.
- Every test runs through pytest; the ArenaX integration tests run offline on
  recorded bars.
- Log levels print as three letters (`DBG`, `INF`, `WRN`, `ERR`, `CRT`).
- Broker credentials are read as `SINOPAC_*`, `FUBON_*` and `YUANTA_*`.
- The README and the documentation were rewritten.

### Removed
- `--price-db`, `--account` and `--clock` flags, in favour of `--data` and
  `--account-start`.

## [0.5.0] - 2026-11-27

First release on PyPI. The trading engine (`cjtrade`) with risk controls, the
ArenaX simulated broker, market data separate from the broker, FinHub,
`insight`, `strategy-tool` and the documentation site.

[Unreleased]: https://github.com/jackiesogi/CJTrade/compare/v0.8.0...HEAD
[0.8.0]: https://github.com/jackiesogi/CJTrade/compare/v0.7.1...v0.8.0
[0.7.1]: https://github.com/jackiesogi/CJTrade/compare/v0.7.0...v0.7.1
[0.7.0]: https://github.com/jackiesogi/CJTrade/compare/v0.6.0...v0.7.0
[0.6.0]: https://github.com/jackiesogi/CJTrade/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/jackiesogi/CJTrade/releases/tag/v0.5.0
