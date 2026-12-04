# Changelog

All notable changes are listed here, newest first. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/). Before 1.0.0 a minor version may
change behaviour; each such change is listed under **Changed** or **Removed**.

Release notes for each tag, generated from the merged pull requests, are on
the [GitHub Releases page](https://github.com/jackiesogi/CJTrade/releases).

## [Unreleased]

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

[Unreleased]: https://github.com/jackiesogi/CJTrade/compare/v0.6.0...HEAD
[0.6.0]: https://github.com/jackiesogi/CJTrade/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/jackiesogi/CJTrade/releases/tag/v0.5.0
