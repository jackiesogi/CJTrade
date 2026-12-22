# 指令

CJTrade 安裝的所有指令及其用途和選項。在原始碼目錄中，每個指令前加上
`uv run`（`uv run arenaxd`）；以 `pip install cjtrade` 安裝後，不需加前綴即可執行。

| 指令 | 用途 | 需要券商帳戶嗎？ | 埠（port） |
|---|---|---|---|
| [`arenaxd`](#arenaxd) | ArenaX 模擬券商伺服器 | 只有 `sinopac` 價格來源、`paper` 和 `real` 需要 | 8801 / 8802 / 8803 / 8888 |
| [`cjtrade`](#cjtrade) | 交易引擎（bot、風控閘門、重播時鐘） | 不需要，在 ArenaX 上執行 | 使用 ArenaX 的埠；狀態頁 8898；內部 5555、5556 |
| [`preload-prices`](#preload-prices) | 把 K 棒下載到價格檔 | 不需要（FinMind、Yahoo） | |
| [`insight`](#insight) | 針對已完成的執行產生診斷報告 | 不需要 | |
| [`strategy-tool`](#strategy-tool) | 策略檔的範本、檢查和可用詞彙 | 不需要 | |
| [`backtest`](#backtest) | 從命令列對內建策略做一次性回測（oneshot） | 不需要，在 ArenaX 上執行 | 使用 ArenaX 的埠 |
| [`cjshell`](#cjshell) | 操作帳戶的互動式命令列 | 只有 Sinopac、Fubon 和 Yuanta 需要 | 使用 ArenaX 的埠 |
| [`finhub`](#finhub) | 交易引擎的網頁介面 | 不需要 | 8000 |
| `aresh` | 管理執行中 ArenaX 伺服器的 shell | 不需要 | 使用 ArenaX 的埠 |

所有伺服器都只綁定 `127.0.0.1`，其他機器無法連線。

## `arenaxd` {#arenaxd}

啟動 ArenaX 伺服器：維護一個模擬帳戶，透過 HTTP 接收委託，並在模擬時鐘上以設定的
資料來源價格撮合。

```sh
arenaxd [--backend=demo|backtest|paper|real] [--data=SPEC] [--start-date=YYYY-MM-DD]
        [--account-start=fresh|live|PATH] [--initial-balance=TWD] [--speed=X] ...
```

| Backend | 埠 | 預設 `--data` | 時鐘 | 委託 |
|---|---|---|---|---|
| `demo` | 8801 | `cache,yfinance` | 最近的一天（yfinance 只保留 30 天的 1m），或 `--start-date`；120 倍速 | ArenaX |
| `backtest` | 8802 | `cache,sinopac,yfinance` | `--start-date`，或隨機挑有資料的一天 | ArenaX |
| `paper` | 8803 | `cache,sinopac` | 實際時間 | ArenaX |
| `real` | 8888 | `cache,sinopac` | 實際時間 | **Sinopac 正式帳戶**；沒有設定 `I_UNDERSTAND_REAL_TRADING_RISKS=y` 就拒絕啟動 |

| 選項 | 適用 | 說明 |
|---|---|---|
| `--data` | 全部 | 價格依序從哪裡來：`sinopac`、`finmind`、`yfinance`、`cache`（預設價格快取檔）、`cache:PATH`（另一個檔案）、`offline`（沒有資料，只能放最後） |
| `--start-date` | demo、backtest | 回放的第一天；必須在快取裡，或在資料來源可回溯的範圍內 |
| `--account-start` | demo、backtest、paper | `fresh`（預設）、`live`（帶入永豐持倉，僅 paper）或快照路徑 |
| `--initial-balance` | demo、backtest、paper | `fresh` 帳戶的起始現金（預設 100000） |
| `--speed`、`--preload-days` | demo、backtest | 時鐘速度、要載入幾天的 K 線 |
| `--port`、`--host` | 全部 | 監聽位置；只接受 loopback 位址 |

每個選項同時也是一個 `AX_` 變數（`--start-date` 就是 `AX_START_DATE`），`arenaxd --help` 會列出全部。
設定不適用於該 backend，或組合沒有意義時，arenaxd 會在啟動前停下並說明原因。

執行期間，`http://127.0.0.1:<port>/docs` 提供每個 API 端點的說明，並可直接呼叫：

![ArenaX 的 API 頁面](https://raw.githubusercontent.com/jackiesogi/CJTrade/master/doc/assets/img/arenax_api_docs.png)

每個設定、各 backend 的預設值和常用組合見[設定與路徑](config.md#arenax-server-settings)。

## `cjtrade` {#cjtrade}

在 ArenaX 上逐根 K 棒執行 `BOT_ROSTER`（或名單（roster）檔）裡的 bot。未指定的選項
會以互動方式詢問。`cjtrade --help` 列出所有選項；不認得的選項（例如舊的 `--mode`）會直接報錯，不會被忽略。見[執行交易引擎](../get-started/trading-engine.md)。

| 選項 | 預設值 | 說明 |
|---|---|---|
| `--broker` | `arenax` | 交易引擎在 ArenaX 上執行 |
| `--backend` | `backtest` | 伺服器執行的 ArenaX backend，同 `arenaxd --backend`：`backtest`、`demo` 或 `paper`；分別對應埠 8802、8801 或 8803 |
| `--watch-list` | | 要餵入的股票代號，以逗號分隔；必須包含每個 bot 的股票代號 |
| `--fund` | 500000 | bot 計算委託數量時依據的資金 |
| `--days` | 365 | 要重播的日曆天數 |
| `--start-date` | 隨機 | 第一天，`YYYY-MM-DD` |
| `--speed` | 1200 | 每實際一秒前進的市場秒數；`0` 代表越快越好；`paper` 模式會忽略 |
| `--roster=FILE` | `BOT_ROSTER` | `{"bot_id", "script", "symbol", "extra"}` 組成的 JSON list |
| `--warmup-bars=N` | 300 | 開跑前先給每個 bot 的歷史 1m K線數量；`0` 代表不預熱 |

會在報告資料夾寫出 `engine_<session>.pkl`（結果）、`.html`（報告）、
`.equity.jsonl` 和 `.bots.json`（每個 bot 結束時的 SubAccount：損益、成交、訊號數）。執行期間的狀態頁：
<http://127.0.0.1:8898/status>。

## `preload-prices` {#preload-prices}

把 K 棒下載到價格檔，供 ArenaX 離線執行。只下載檔案中缺少的區間。

| 選項 | 預設值 | 說明 |
|---|---|---|
| `--symbols` | 必填 | 以逗號分隔 |
| `--start` | 必填 | 第一天，`YYYY-MM-DD` |
| `--end` | 明天 | 結束日（不含當天） |
| `--interval` | `1m,5m,1h,1d` | K 棒週期 |
| `--data` | `cache,finmind,yfinance` | 完全照 arenaxd 的方式讀這段區間；裡面的快取（`cache`、`cache:PATH`）會留下讀到的資料，檔案不存在時自動建立。沒有快取時照樣執行，但會警告讀到的資料不會留下。`sinopac` 需要帳戶 |

## `insight` {#insight}

把已完成的執行和同一區間的價格結合，在該次執行旁邊寫出 Markdown 和 JSON 報告。

| 選項 | 說明 |
|---|---|
| `RUN` | session id、能唯一辨識的 id 前綴，或 `engine_*.pkl` 的路徑；預設為最近一次 |
| `--list` | 列出這台電腦上的所有執行 |
| `--out DIR` | 把報告寫到這個資料夾 |
| `--stdout` | 同時印出 Markdown 報告 |

## `strategy-tool` {#strategy-tool}

每個子指令都輸出 JSON。

| 子指令 | 作用 |
|---|---|
| `templates` | 列出範本種類 |
| `template --kind bb|dca|adx|blank [--name NAME] [--symbol SYMBOL]` | 完整的入門策略，放在 `source` 欄位 |
| `check [--file FILE]` | 策略檔的診斷結果和宣告的參數（預設讀 stdin） |
| `api` | 策略檔可以使用的所有名稱 |

## `backtest` {#backtest}

內建策略的一次性回測（oneshot）工具，從執行中的 ArenaX 伺服器取得 K 棒。

| 選項 | 預設值 | 說明 |
|---|---|---|
| `--symbol` | 必填 | 一個或多個，以逗號分隔 |
| `--start` | 隨機 | 第一天 |
| `--duration` | 365 | 天數 |
| `--interval` | `1d` | `1m`、`5m`、`1h` 或 `1d` |
| `--balance` | 1000000 | 起始現金 |
| `--strategy` | `BollingerStrategy` | `BollingerStrategy`、`SupportResistanceStrategy`、`DCA_Monthly`、`DonchianBreakoutStrategy`、`ADXAdaptiveStrategy`、`BaselineStrategy` |
| `--params` | | 覆寫參數，`key1:val1,key2:val2`，例如 `bb__window_size:30` |
| `--show-params` | | 印出策略的參數後結束 |
| `--compare` | | 比較多個策略 |
| `--no-browser` | | 不開啟 HTML 報告 |

## `cjshell` {#cjshell}

```sh
cjshell --broker=arenax|sinopac|fubon|yuanta [COMMAND [ARGS...]]
```

指定指令時執行一次後結束；未指定則開啟提示字元。讀取
`*.cjconf` 設定檔（用
`bash scripts/gen_config.sh arenax|sinopac|fubon|yuanta` 建立）。`help` 會列出所有指令；
常用指令見 [CJShell 與 FinHub](../get-started/shell-and-finhub.md#cjshell)。

## `finhub` {#finhub}

| 選項 | 預設值 | 說明 |
|---|---|---|
| `--port` | 8000 | 127.0.0.1 上的埠 |
| `--reload` | | 程式碼變更時自動重新啟動（開發用） |

設定以 `FINHUB_*` 環境變數指定；見
[FinHub README](https://github.com/jackiesogi/CJTrade/blob/master/src/cjtrade/apps/FinHub/README.md)。

## 原始碼中的腳本

| 腳本 | 作用 |
|---|---|
| `bash scripts/gen_config.sh arenax|sinopac|fubon|yuanta` | 為 CJShell 寫出設定檔 |
| `uv run backtest` | 一次性回測（oneshot）工具；需要先啟動 `arenaxd` |
| `uv run pytest tests/integration/arenax` | ArenaX 整合測試 |
| `uv run pytest tests/unit` | 單元測試 |

開發者筆記
[`ref/TOOLS.md`](https://github.com/jackiesogi/CJTrade/blob/master/ref/TOOLS.md)
（中文）對每個進入點有更詳細的說明。
