# 設定與路徑

設定的來源與優先順序、可用的設定，以及 CJTrade 寫入檔案的目錄。

## 設定從哪裡來

設定為 `KEY = value` 形式。每個鍵依下列順序查找，採用**第一個**找到的值：

1. 環境變數（`export API_KEY=...`，或 `API_KEY=... command`），
2. 工作目錄中的 `.env` 檔，
3. 工作目錄或其子目錄中的任何 `*.cjconf` 檔（層級較淺的目錄優先，同層依字母
   順序），
4. 使用者設定目錄中的 `*.cjconf` 檔（見[路徑](#paths)），
5. CJTrade 內附的預設值（`*.cjsys` 檔）。

arenaxd 的命令列參數比以上全部都優先，見 [ArenaX 伺服器設定](#arenax-server-settings)。

因此 `export` 的變數優先於任何檔案，專案中的檔案優先於使用者設定目錄中的檔案。

`*.cjconf` 檔存放個人設定和機密資料，不應納入 git（repository 的 `.gitignore`
已排除）。以 `bash scripts/gen_config.sh arenax` 或 `... sinopac` 產生初始設定檔。

!!! tip "某個值是從哪個檔案來的？"
    `cjtrade.pkgs.config.config_loader.describe_sources()` 會印出每項設定及其
    來源檔案或變數。

## 券商設定（`*.cjconf`）

| 鍵 | 適用對象 | 說明 |
|---|---|---|
| `API_KEY` | ArenaX | `testkey123`，每個 ArenaX 伺服器都接受的金鑰 |
| `SINOPAC_API_KEY` | Sinopac | 你的 API key |
| `SINOPAC_SECRET_KEY` | Sinopac | 你的 API secret |
| `SINOPAC_CA_CERT_PATH` | Sinopac | `Sinopac.pfx` 憑證的路徑 |
| `SINOPAC_CA_PASSWORD` | Sinopac | 憑證的密碼 |
| `SINOPAC_SIMULATION` | Sinopac | `y` 為永豐的沙盒（模擬環境），`n` 為你的**正式帳戶**（產生出來的檔案是 `n`） |
| `FUBON_PERSONAL_ID` | Fubon | 帳戶持有人的身分證字號 |
| `FUBON_API_KEY` 或 `FUBON_PASSWORD` | Fubon | API 金鑰登入，或密碼登入 |
| `FUBON_CERT_PATH`、`FUBON_CERT_PASSWORD` | Fubon | `.pfx` 憑證及其密碼 |
| `FUBON_ACCOUNT` | Fubon | 選填：登入回傳多個帳號時要交易的帳號 |
| `YUANTA_ACCOUNT` | Yuanta | `S` + 分公司代號（4）+ 帳號（7），例如 `S98875005091` |
| `YUANTA_PASSWORD` | Yuanta | 帳戶的電子密碼 |
| `YUANTA_CERT_PATH`、`YUANTA_CERT_PASSWORD` | Yuanta | `.pfx` 憑證及其密碼；Linux 與 macOS 必填 |
| `YUANTA_DLL_DIR` | Yuanta | 元大 Spark API 檔案（`YuantaSparkAPI.dll` 等）所在的資料夾 |
| `YUANTA_ENVIRONMENT` | Yuanta | `UAT`（元大的測試環境，預設）或 `PROD`（你的**正式帳戶**） |
| `LLM_MODEL`、`LLM_API_KEY`、`GEMINI_API_KEY` | LLM 用戶端、CJShell `llm` | 使用的模型及其金鑰 |
| `FINMIND_TOKEN` | FinMind 價格來源 | 選填；可提高請求次數上限 |

`bash scripts/gen_config.sh sinopac`、`... fubon` 和 `... yuanta` 會寫出包含這些鍵的設定檔。`cjtrade.pkgs.config.broker_settings` 會把它們轉成 `AccountClient` 的參數，例如 `AccountClient(BrokerType.FUBON, **fubon_config())`。

!!! note "Sinopac 的舊名稱"
    Sinopac 的鍵以前沒有前綴（`API_KEY`、`SECRET_KEY`、`CA_CERT_PATH`、`CA_PASSWORD`、`SIMULATION`）。在 `SINOPAC_` 名稱未設定時仍會讀取舊名稱，並記錄一則警告。`SINOPAC_SIMULATION` 或 `SIMULATION` 任一個為 `y` 時，就會使用沙盒。

## CJTrade 全域變數

| 變數 | 說明 |
|---|---|
| `CJTRADE_HOME` | 下方「路徑」表中所有目錄的根目錄 |
| `CJTRADE_OFFLINE=1` | 網路價格來源直接失敗，不嘗試連線 |
| `CJTRADE_LOG_LEVEL` | `DEBUG`、`INFO`（預設）、`WARNING`、... |
| `ARENAX_PORT` | `AccountClient` 連到 ArenaX 的埠（預設 8801） |
| `I_UNDERSTAND_REAL_TRADING_RISKS=y` | 啟動 `arenaxd --backend=real` 時必須設定 |

## ArenaX 伺服器設定（`AX_*`） {#arenax-server-settings}

arenaxd 的每個設定都同時是一個參數和一個 `AX_` 變數，名稱相同、接受的文字也相同：
`--start-date=2025-04-14` 就是 `AX_START_DATE=2025-04-14`。依下列順序取值，先找到的為準：
命令列參數、環境變數（包含 `.env` 和 `*.cjconf` 裡的 `AX_` key）、該 backend 的預設檔
`src/cjtrade/apps/ArenaX/configs/<backend>.cjsys`、內建預設值。

| 參數 | 變數 | 適用 backend | demo / backtest / paper / real 預設 | 說明 |
|---|---|---|---|---|
| `--host` | `AX_HOST` | 全部 | `127.0.0.1` | 監聽的 loopback 位址 |
| `--port` | `AX_PORT` | 全部 | 8801 / 8802 / 8803 / 8888 | 監聽的埠 |
| `--data` | `AX_DATA` | 全部 | `cache,yfinance` / `cache,sinopac,yfinance` / `cache,sinopac` / `cache,sinopac` | 價格依序從哪裡來 |
| `--start-date` | `AX_START_DATE` | demo、backtest | 在資料來源可回溯範圍內隨機挑一天 | 回放的第一天 |
| `--speed` | `AX_SPEED` | demo、backtest | 120 / 30000 | 每實際一秒前進的模擬秒數 |
| `--preload-days` | `AX_PRELOAD_DAYS` | demo、backtest | 11 / 300 | 從起點起載入幾天的 K 線 |
| `--skip-non-trading-hours` | `AX_SKIP_NON_TRADING_HOURS` | demo、backtest | `y` | 跳過夜間和週末 |
| `--skip-data-preload` | `AX_SKIP_DATA_PRELOAD` | demo、backtest | `n` | 第一次被要求時才載入 K 線 |
| `--account-start` | `AX_ACCOUNT_START` | demo、backtest、paper | `fresh` | `fresh`、`live`（僅 paper）或快照路徑 |
| `--initial-balance` | `AX_INITIAL_BALANCE` | demo、backtest、paper | 100000 | `fresh` 帳戶的起始現金 |
| `--commission-discount` | `AX_COMMISSION_DISCOUNT` | demo、backtest、paper | 1.0 | 手續費乘數；0.6 代表打六折 |
| `--slippage-model` | `AX_SLIPPAGE_MODEL` | demo、backtest、paper | `none` | `none`、`fixed_pct`、`fixed_tick`（尚未套用到 ArenaX 的成交） |
| `--slippage-pct` | `AX_SLIPPAGE_PCT` | demo、backtest、paper | | 單邊滑價，僅 `fixed_pct` 使用 |

`--data` 的項目：`sinopac`、`finmind`、`yfinance` 會下載資料；`cache` 是預設的價格快取檔，
`cache:PATH` 是另一個檔案；`offline` 代表沒有資料，只能放在最後。每一項都包住它右邊剩下的部分，
所以 `cache:exp.db` 只讀那個檔案；`cache:a.db,cache:b.db,yfinance` 依序讀 a.db、b.db、yfinance，
下載到的資料會寫進兩個檔案。

常用組合：

| 指令 | 用途 |
|---|---|
| `arenaxd` | 不需要帳號就能試用：回放 yfinance 最近的一天（加 `--start-date` 可重現） |
| `arenaxd --backend=backtest --start-date=2025-04-14` | 回測指定期間，下載到的資料存進快取 |
| `arenaxd --backend=backtest --data=cache:exp.db --start-date=2025-04-14` | 用 `preload-prices` 建好的檔案離線重跑實驗 |
| `arenaxd --backend=backtest --account-start=<快照> --start-date=...` | 分段回測，或接續中斷的那一段 |
| `arenaxd --backend=paper` | 用模擬資金、跟著即時報價練習 |
| `arenaxd --backend=paper --account-start=live` | 用自己帳戶的真實持倉測策略，不會真的下單 |
| `arenaxd --backend=paper --account-start=<快照>` | 接續之前的 paper session |
| `arenaxd --backend=real` | 真實交易（需要 `I_UNDERSTAND_REAL_TRADING_RISKS=y`） |

設定不適用於該 backend、組合沒有意義（回放搭配 `--account-start=live`、快照搭配 `--initial-balance`、
paper 的 `--data` 沒有 `sinopac`）、不認得的 `AX_` 變數、回放找不到任何 K 線，這些情況 arenaxd
都會在啟動前停下，一次列出所有問題，並註明每個值來自哪裡。完整清單見
[ArenaX README](https://github.com/jackiesogi/CJTrade/blob/master/src/cjtrade/apps/ArenaX/README.md#modes)。

## FinHub 設定（`FINHUB_*`）

見 [FinHub README](https://github.com/jackiesogi/CJTrade/blob/master/src/cjtrade/apps/FinHub/README.md#settings)。

## 路徑 {#paths}

| 資料夾 | 存放內容 | macOS | Linux |
|---|---|---|---|
| config | `*.cjconf`、`finhub.env` | `~/Library/Application Support/cjtrade` | `~/.config/cjtrade` |
| data | 報告、帳戶快照、FinHub 的資料庫 | `~/Library/Application Support/cjtrade` | `~/.local/share/cjtrade` |
| cache | 價格快取 `arenax_price.db` | `~/Library/Caches/cjtrade` | `~/.cache/cjtrade` |
| state、logs | 執行期狀態、日誌檔 | `~/Library/Application Support/cjtrade`、`~/Library/Logs/cjtrade` | `~/.local/state/cjtrade`、`~/.local/state/cjtrade/log` |

設定 `CJTRADE_HOME=/some/path` 後，這些資料夾會變成 `/some/path/config`、
`/some/path/data`、`/some/path/cache`、`/some/path/state` 和
`/some/path/logs`。`arenaxd` 啟動時會印出使用的目錄。

## API

!!! warning
    `load_supported_config_files()` 會寫入整個 process 的 `os.environ`（先找到的
    來源優先），`paths` 的輔助函式第一次被呼叫時會建立目錄。

::: cjtrade.pkgs.config.config_loader

::: cjtrade.pkgs.paths
