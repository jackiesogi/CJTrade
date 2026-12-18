# FinHub

FinHub is CJTrade's web console. From one browser tab you start a trading run,
watch every bot decide bar by bar, trade by hand, write strategies, and read
back every run you have made.

![FinHub's dashboard near the end of a backtest](../assets/img/finhub/dashboard.png)

This chapter covers:

- [Environments and time](environments.md): the four modes (demo, backtest,
  paper, real), what to start before each, how the simulated clock moves
  during and after a run, and what a bot can see compared with you.
- [Page by page](pages.md): what every page shows and what each number means.
- [Writing strategies](strategies.md): the Strategies page and the full
  authoring API (`on_bar`, `account`, `buy()`, `ta`, ...).

## What FinHub is, and what it is not

FinHub does not trade by itself. It is a front end for three processes:

| Process | Does | Started by |
|---|---|---|
| **ArenaX** (`arenaxd`) | the broker: account, orders, prices and the market clock | FinHub, for demo, backtest and paper; **you**, for real |
| **The trading engine** (`cjtrade`) | runs your bots, sends their orders through the risk gate | FinHub, once per run |
| **FinHub** (`finhub`) | this web console and its database of users, strategies and runs | you |

When you press **New run**, FinHub starts an ArenaX server (or reuses one that
is already listening), then starts the engine against it. When the run ends,
FinHub stops what it started. The account you see on the Positions and Orders
pages is ArenaX's account; FinHub only shows it.

## Start FinHub

```sh
uv sync
uv run finhub                    # http://127.0.0.1:8000
uv run finhub --port 8100        # another port
```

Open the address, register a user and sign in. Users, strategies and runs are
stored in a local SQLite database under the CJTrade data directory; nothing is
sent anywhere.

![FinHub's sign-in page](../assets/img/finhub/login.png)

FinHub listens on `127.0.0.1` only. To use it from another machine, forward
the port over SSH: `ssh -L 8000:127.0.0.1:8000 <host>`.

A new user starts with three example strategies (Regime switch, Bollinger
mean reversion, Monthly DCA). **Restore examples** on the Strategies page
brings back any you delete.

## The layout

- **Top bar.** The sidebar toggle, two lamps and the market clock. The
  **Engine** lamp is green while a run is in flight. The **Broker** lamp is
  green when ArenaX answers with its price preload finished, amber when it
  answers but does not report the preload as finished (usual during a
  backtest run, where the engine loads bars itself; prices still work), and
  grey when nothing answers.
  The clock is ArenaX's **market time**, not your computer's: during a
  backtest it shows the replayed moment. **New run** opens the run form.
- **Sidebar.** Every page, grouped as Monitor, Account, Act and System. At the
  bottom, **Run in flight** shows the running run's symbols, backend, bars
  served and progress, with **Stop run**; below that, who is signed in.
- **Collapsing the sidebar.** The toggle in the top bar, or the `[` key,
  shrinks the sidebar to an icon rail; hover an icon for its name. The choice
  is remembered in this browser. Below 1024 px wide the sidebar becomes a
  drawer instead.

![The dashboard with the sidebar collapsed to icons](../assets/img/finhub/dashboard-collapsed.png)

## Settings

FinHub reads `FINHUB_*` environment variables, or the same names in
`<config dir>/finhub.env` (`uv run python -c "from cjtrade.pkgs import paths; print(paths.config_dir())"`
prints the directory).

| Setting | Default | Use |
|---|---|---|
| `FINHUB_ARENAX_PORT` | `8802` | the one ArenaX port FinHub uses for every mode |
| `FINHUB_ENGINE_STATUS_PORT` | `8898` | where the engine's status API listens |
| `FINHUB_REAL_TRADING_USERS` | empty | comma-separated user names allowed to start real runs |
| `FINHUB_SECRET_KEY` | generated | signs login tokens; set it to keep users signed in across restarts |

The [FinHub README](https://github.com/jackiesogi/CJTrade/blob/master/src/cjtrade/apps/FinHub/README.md)
lists the rest.

!!! note "Warnings while no run is going"
    With no run in flight, FinHub logs `broker unreachable` and `engine status
    API ... All connection attempts failed` every few seconds. That is
    expected: there is nothing to poll until a run starts.
