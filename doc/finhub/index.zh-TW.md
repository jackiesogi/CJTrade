# FinHub

FinHub 是 CJTrade 的網頁主控台。在同一個瀏覽器分頁裡，你可以啟動交易執行（run）、
逐根 K 棒看每個 bot 怎麼決策、手動下單、撰寫策略，也能回頭查看每一次執行的結果。

![回測接近結束時的 FinHub Dashboard](../assets/img/finhub/dashboard.png)

本章內容：

- [環境與時間](environments.md)：四種模式（demo、backtest、paper、real）、各自要先啟動
  什麼、模擬時鐘在執行期間與結束後怎麼走，以及 bot 和你各自看得到什麼。
- [逐頁說明](pages.md)：每一頁顯示什麼、每個數字代表什麼。
- [撰寫策略](strategies.md)：Strategies 頁面與完整的策略撰寫 API（`on_bar`、`account`、
  `buy()`、`ta` 等）。

## FinHub 是什麼，不是什麼

FinHub 本身不交易，它是三個程序的前端：

| 程序 | 負責 | 由誰啟動 |
|---|---|---|
| **ArenaX**（`arenaxd`） | 券商端：帳戶、委託、報價與市場時鐘 | demo、backtest、paper 由 FinHub 啟動；real 由**你**自己啟動 |
| **交易引擎**（`cjtrade`） | 執行你的 bot，把它們的委託送過風控閘門 | FinHub，每個 run 一次 |
| **FinHub**（`finhub`） | 這個網頁主控台，以及使用者、策略與執行紀錄的資料庫 | 你 |

按下 **New run** 時，FinHub 會先啟動一個 ArenaX server（或沿用已經在監聽的那個），
再讓交易引擎連上它。run 結束後，FinHub 會停止它自己啟動的程序。Positions 與 Orders
頁面看到的帳戶是 ArenaX 的帳戶，FinHub 只負責顯示。

## 啟動 FinHub

```sh
uv sync
uv run finhub                    # http://127.0.0.1:8000
uv run finhub --port 8100        # 改用其他 port
```

打開網址，註冊使用者並登入。使用者、策略和執行紀錄存在 CJTrade 資料目錄下的本機
SQLite 資料庫，不會送到任何地方。

![FinHub 的登入頁](../assets/img/finhub/login.png)

FinHub 只監聽 `127.0.0.1`。要從其他電腦使用，請用 SSH 轉發 port：
`ssh -L 8000:127.0.0.1:8000 <host>`。

新使用者一開始有三個範例策略（Regime switch、Bollinger mean reversion、Monthly DCA）。
刪掉之後可以在 Strategies 頁按 **Restore examples** 找回來。

## 版面

- **上方列**：側邊欄切換按鈕、兩個指示燈與市場時鐘。
  - **Engine** 燈在有 run 進行時是綠色。
  - **Broker** 燈在 ArenaX 有回應且報價預載完成時是綠色；有回應但沒有回報預載完成時是
    琥珀色（backtest run 期間很常見，因為 K 棒由引擎自己載入，報價仍然正常）；沒有回應
    時是灰色。
  - 時鐘顯示的是 ArenaX 的**市場時間**，不是你電腦的時間：backtest 期間它顯示的是重播中的
    那個時刻。
  - **New run** 開啟執行表單。
- **側邊欄**：所有頁面，分為 Monitor、Account、Act、System 四組。底部的
  **Run in flight** 顯示進行中 run 的股票代號、backend、已送出的 K 棒數與進度，並有
  **Stop run** 按鈕；再下面是目前登入的使用者。
- **收合側邊欄**：按上方列的切換按鈕或 `[` 鍵，側邊欄會縮成只有圖示的窄欄，滑過圖示會
  顯示名稱。設定會記在這個瀏覽器裡。視窗寬度小於 1024 px 時，側邊欄改成抽屜。

![側邊欄收合成圖示的 Dashboard](../assets/img/finhub/dashboard-collapsed.png)

## 設定

FinHub 讀取 `FINHUB_*` 環境變數，或 `<config dir>/finhub.env` 裡同名的設定
（`uv run python -c "from cjtrade.pkgs import paths; print(paths.config_dir())"`
會印出這個目錄）。

| 設定 | 預設值 | 用途 |
|---|---|---|
| `FINHUB_ARENAX_PORT` | `8802` | FinHub 在所有模式下使用的那一個 ArenaX port |
| `FINHUB_ENGINE_STATUS_PORT` | `8898` | 交易引擎狀態 API 監聽的 port |
| `FINHUB_REAL_TRADING_USERS` | 空 | 允許啟動 real run 的使用者名稱，以逗號分隔 |
| `FINHUB_SECRET_KEY` | 自動產生 | 用來簽署登入 token；設定後重啟 FinHub 也不會被登出 |

其餘設定請見
[FinHub README](https://github.com/jackiesogi/CJTrade/blob/master/src/cjtrade/apps/FinHub/README.md)。

!!! note "沒有 run 進行時的警告"
    沒有 run 在進行時，FinHub 每隔幾秒就會記錄 `broker unreachable` 和
    `engine status API ... All connection attempts failed`。這是正常的：run 開始之前，
    沒有東西可以輪詢。
