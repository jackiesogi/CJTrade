# 日線（1d）支援：engine 與 FinHub 的實作計畫

狀態：**未實作**。這份文件記錄 2026-12 的分析結果和預定做法，實作時以這裡為起點，做完再更新。

## 為什麼要做

`feature/trading_engine` checkout 的 `exp/` 實驗（oneshot backtest，2317 IS 2021-01-01 起 1461 天，risk 0.5）顯示 1d 明顯優於 1m：

| 策略 | 1m Sharpe | 1d Sharpe |
|---|---|---|
| Bollinger | −0.36 | +0.21 |
| Donchian | −6.42 | +0.51 |
| ADX | −3.95 | −0.03 |

- 1m 輸的原因：一趟來回成本約 0.585%，1m bar 波動中位數只有約 0.27%。
- 最後的候選 C3、C5、C7 都是 2357 的日線策略，OOS Sharpe 1.2–1.3。
- 結論和細節：`exp/RESULT.md`、`exp/PROTOCOL.md` §6.9、`exp/logs/JOURNAL.md`。

但這些結果全部來自 oneshot backtest。engine 和 FinHub 目前只能跑 1m。

## 原則：先做在 CLI，FinHub 只是轉傳

日線的每個能力都必須先在 `cjtrade`（engine）和 `arenaxd` 的 flag 上可用，FinHub 只把表單欄位轉成同樣的 flag。FinHub 不能自己做 resample、排程或歷史預載。驗收標準是：任何 FinHub 能跑的日線 run，都能用一行 `arenaxd ...` 加一行 `cjtrade ...` 重現。

## 現況

| 路徑 | 1d | 卡在哪裡 |
|---|---|---|
| `backtest`（oneshot） | 可以，`--interval` 預設就是 1d | 收盤價決策、收盤價成交，和 live 不同 |
| `cjtrade --backend=backtest/demo` | 不行 | `CJTrade/clocks.py`：`BAR_INTERVAL_SEC = 60`、`build_clock` 傳 `interval="1m"` 給 `ReplayClock.for_server`；`CJTrade/feed.py`：`_new_bars` 寫死 `"1m"` |
| `cjtrade --backend=paper/real` | 不行 | `RealtimeClock` 每 60 秒推一根 1m bar |
| FinHub | 不行 | `clients/supervisor.py`：`BAR_INTERVALS = ("1m",)` |
| ArenaX / marketdata | **可以** | `kbars()` 收 1m/5m/1h/1d；`pkgs/marketdata/aggregate.py` 的 `aggregate(minute_bars, "1d")` 從 1m 聚合，日線時間戳標在 09:00 |

目前唯一的變通是 `exp/live/c3_authoring.py`：策略在 1m feed 上自己用 `bar.day_high`、`bar.day_low`、`bar.close` 拼日線，在 13:25 之後第一根 bar 決策一次。缺點：
- 沒有歷史預載，C3 要空跑 42 個交易日才有第一個訊號。
- 決策和成交在 13:25，不是收盤。C1 改成 13:25 決策後 Sharpe 從 0.99 掉到 0.48（E069）。C3、C5、C7 還沒測過。
- 只通過 `strategy-tool check`，沒在 engine 跑過。

## 可以沿用的東西

`feature/trading_engine` 的 `poc/trading_engine/main2.py` 已經做過一版，沒有搬進 `src/`，也沒有證據跑過 1d：
- `_BAR_SECONDS`：1d = 270 × 60 秒（一個交易時段，不是 1440 分鐘）。
- `bar_seconds(interval)`，以及 `EngineConfig.interval`。
- `CJ_BAR_INTERVAL`：master 啟動 bot 時用環境變數告訴 bot 一根 bar 是什麼。
- `bot_runner.py` 讀 `CJ_BAR_INTERVAL`，用 `get_interval_presets(interval)`（`pkgs/strategy/parameters/presets.py`，`src/` 裡已有）當預設參數，並設定 `adx__interval`、`sr__interval`、`bar__interval`。
- `_bar_timestamps` 一律用 1m bar 建時間軸，再用 `_period_key` 縮成每個週期的最後一分鐘。原因是日線時間戳是 09:00，在交易時段開始之前。
- `protocol.Bar` 帶 `interval` 欄位。

## 步驟

每一步都是一個獨立 PR，前一步驗證過才做下一步。

### 1. engine 加 `--interval`（只做 replay）

- `form.toml` 新增 `interval` 欄位（`--interval`，選項先只開 `1m`、`1d`），`EngineConfig.interval`。
- `build_clock` 把 interval 傳給 `ReplayClock.for_server`；時間軸照 `main2.py` 的做法：從 1m 建，用 `_period_key` 縮成每天最後一分鐘。
- `_new_bars` 和每根 bar 的 kbar 請求改用 `cfg.interval`，`BAR_INTERVAL_SEC` 改成 `bar_seconds(cfg.interval)`。
- **日線的請求起點要另外算。** 日線時間戳標在 09:00，但 `_new_bars` 的起點是「現在減一個 bar 長度再加一秒」。13:30 減 270 分鐘再加一秒是 09:00:01，半開區間會把 09:00 那根排除，`_last_bar` 一直沒設，之後每天都重複失敗。1d 的起點要改成當天 00:00（或上一根的時間戳），1m 的行為不變。
- `_assert_server_data_covers` 仍以天數檢查，`--preload-days` 意義不變。
- bot 端：`protocol.Bar` 加 `interval`，或沿用 `CJ_BAR_INTERVAL` 環境變數，讓 `authoring.Bar` 和內建策略的 interval preset 知道一根 bar 是一天。
- 驗收：
  - `cjtrade --backend=backtest --interval=1d --roster=...` 跑 C3，和 oneshot 同區間同參數的交易次數、報酬做比對，差異要能逐筆解釋（oneshot 是 BUY/SELL 交替、不疊單，見 `ref/ONESHOT_VS_FULLSIM_ANALYSIS.md`）。
  - 既有 1m 測試全部不變。

### 2. bot 啟動時預載日線歷史

- engine 在啟動 bot 前，用 `client.market.get_kbars(symbol, start - N, start, "1d")` 抓歷史，透過 handshake 或第一個訊息送給 bot。bot 本身沒有 broker 連線，不能自己抓。
- `authoring` 加一個宣告暖機長度的方式（例如 `history(days=42)`），engine 依此決定 N。沒有宣告就不預載，行為和現在一樣。
- 驗收：C3 在 backtest 第一天就能出訊號，結果和不預載、從更早開始跑的版本一致。

### 3. live（paper/real）的日線排程

- `RealtimeClock` 對 1d 不能「等 270 分鐘」，要改成依時刻排程：每個交易日在指定時間（預設 13:25，`--decide-at=HHMM` 可調）推一根「當天到目前為止」的日線 bar，非交易日不推。`main2.py` 的 `next_bar` docstring 已註明這點沒做。
- **當天的部分日線要自己做。** 13:25 時 ArenaX 和 Sinopac 都還不會回傳當天的日線，兩者都要等 13:30 收盤後才給，所以只改 clock 拿不到決策要用的 bar。做法：在決策時刻抓當天到目前為止已收盤的 1m bar，用 `pkgs/marketdata/aggregate.py` 的 `aggregate(..., "1d")` 聚合成部分日線，再當作當天的 bar 送出。13:25 的 replay（`--decide-at`）也要走同一條路，backtest 和 live 才一致。
- **交易日要用有假日的行事曆。** `account_client.is_market_open` 只看當下時間，平日的國定假日 13:25 也會回 true；ArenaX 的 `TradingCalendar.is_trading_day` 目前也只排除週末（`ArenaX/trading_calendar.py` 自己註明了）。排程要用有假日資料的行事曆。repo 裡目前沒有假日資料（`trading_calendar.py` 註解提到的 `pkgs/utils/ncal.py` 只是月曆顯示），所以要先加一份證交所休市日資料來源並接上 `is_trading_day`，這是這一步的前置工作。
- 先在 paper 跑，確認每天只決策一次、時間正確。
- 驗收：C3 在 paper 連續跑數個交易日，log 顯示每天一次決策；13:25 決策的回測結果（步驟 1 加 `--decide-at` 的 replay 版本）先確認可以接受，才進 real。

### 4. FinHub 開放 1d

- `BAR_INTERVALS` 加 `1d`，表單的 Bar interval 加選項，直接轉成 `--interval=1d`（和 live 時的 `--decide-at`）。
- FinHub 不加任何自己的邏輯。

## 待決定

- 1d replay 的成交價：收盤（和 oneshot 一致）還是 13:25 的價格（和 live 一致）。建議 replay 也用決策時刻的價格，讓 backtest 和 live 一致，用步驟 1 的比對量化差多少。
- 5m、1h 要不要一起開。`kbars()` 已支援，但 1h 在實驗裡回傳 0 bar（`exp/PROTOCOL.md` 第 123–225 行附近），先只做 1d。
- 0050 在 2025-06 的 1 拆 4 沒有還原（`exp/logs/OBSERVATIONS.md` O013），日線長回測會受影響。
