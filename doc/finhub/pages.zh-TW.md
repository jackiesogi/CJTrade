# 逐頁說明

FinHub 每一頁顯示什麼，以及每個數字的意思。截圖來自一次華碩（2357）的回測：從
2024-04-29 起 10 天，由引擎內建的 ADX bot（`Bot_B`）交易。

顏色依台灣慣例：**紅色是獲利，綠色是虧損**。錯誤用較深的紅色，而且一定附上文字或原因。

## New run

上方列的 **New run** 會開啟執行表單。

![New run 表單](../assets/img/finhub/new-run.png)

| 欄位 | 意思 |
|---|---|
| Watch list | 引擎要發送 K 棒的股票，以逗號分隔。策略的股票必須在這裡，才會加入這個 run。 |
| Mode | `backtest`、`demo`、`paper` 或 `real`；見[環境與時間](environments.md)。 |
| Bar interval | 一根 K 棒是多長。目前只有 `1m`。 |
| Days | 重播從 Start date 起涵蓋幾個日曆天。paper 和 real 不使用。 |
| Fund | 模擬帳戶的起始現金；real 模式下是這個 run 最多能用的錢。FinHub 沿用既有 server 時，帳戶維持它原本的現金，bot 也以那個數字計算（不一致時 run 的 log 會警告）。 |
| Speed | 交易時段內每秒真實時間對應的市場秒數；`0` 代表盡可能快。paper 和 real 不使用。 |
| Start date | 重播的第一天。留空由 server 決定（backtest 會隨機挑一天它有 K 棒的日子）。 |

哪些 bot 會參加：你每一個 **Enabled**、已通過 **Check**、而且交易的股票在 watch list
裡的策略。一個都沒有時，demo、backtest、paper run 會改用引擎內建的 bot，它只交易 2357：
watch list 裡沒有 2357 的話，沒有任何 bot 會啟動，run 就會失敗。一個都沒有的 real run 會
被拒絕。被排除的策略會列在 FinHub 的 log，並在 audit 紀錄中算成 `skipped`。

## Dashboard

進行中的 run。這裡所有資訊都來自引擎，所以 run 之間是空的。

![接近 run 結束時的 Dashboard](../assets/img/finhub/dashboard.png)

- **副標題**：這個 run 的券商、backend、股票代號與天數。
- **Progress**：重播總 K 棒數中已送出多少根。下方依序是：
  - 最新一根 K 棒的市場時間。
  - 引擎的時鐘（`replay` 或 `realtime`）。
  - 標記這個 run 成交紀錄的 session id。
  - 引擎已經執行多久。

  即時 run 沒有總數，所以進度條會填滿，改為顯示已送出的 K 棒數。
- **Equity**：最新一根 K 棒時的現金加持股市值，旁邊是 run 的起始資金。real run 只算這個
  run 自己的錢，絕不是整個帳戶。
- **P&L**：Equity 減起始資金，以及百分比。
- **Round trips**：已平倉的買進再賣出組數、其中賺錢的比例，以及扣掉手續費和稅之後的
  已實現損益。
- **Risk gate**：`OK`，或在 kill switch 觸發時顯示 `HALTED` 和原因（權益下跌 25%，
  或連續 5 根 K 棒讀不到帳戶）。*Exposure* 是 bot 已投入的資金：掛著的買單加上持股成本。
  HALTED 之後，run 結束前都會拒絕新委託。
- **Equity curve**：每根 K 棒一個點。平的區段是晚上、週末，以及 bot 沒有持股的時候。
- **Bots**：每個 bot 一張卡片，和 Bots 頁相同的卡片。

**Auto refresh** 每幾秒更新一次；取消勾選可以把頁面定住慢慢看。

## Runs

你啟動過的每一個 run，最新的在最上面，附上結果。

![有已完成 run 與其 log 的 Runs 頁](../assets/img/finhub/runs.png)

| 欄位 | 意思 |
|---|---|
| Status | `starting`、`running`、`finished`（引擎正常結束）、`stopped`（你按了 Stop）、`failed`（引擎因錯誤結束；最後幾行輸出會顯示在該列下方），或 `interrupted`（run 進行中 FinHub 重新啟動了） |
| Bars | 引擎送出的 K 棒數 |
| P&L | 最終權益減 Fund，以引擎最後一次回報為準 |

點選一列可以看它的 **log**：ArenaX server 和引擎的輸出，依它們印出的原樣交錯排列。
勾選 **Follow** 可以在 run 進行時一直停在最底部。run 一啟動就失敗時，原因會在這裡，
例如沒有任何 bot 交易 watch list 裡的股票時的 `no bots started, aborting`。

log 上方是每個 bot 的結果，以及這個 run 的 **signals**：bot 每次想買或賣的紀錄、理由與結果。
這項紀錄出現之前的 run 不會顯示。

## Bots

你所有的 bot，不論是否正在執行。

![run 期間的 Bots 頁](../assets/img/finhub/bots.png)

- **策略卡片**（虛線框）是沒有在執行的已存策略。方塊表示 **Check** 的結果：綠色通過、
  紅色失敗、灰色還沒檢查過；股票代號下方那行說明它會不會加入下一個 run，不會的話是
  什麼原因。
- **即時卡片**是引擎正在執行的 bot。卡片上有：
  - 策略名稱與 bot id、最新一根 K 棒、bot 的現金。
  - 策略的重點數值（來自 `watch()`），以及還在處理中的委託。
  - bot 最後的決策：它給 `hold()` 的理由，或它送出的委託。

  *Built in* 表示引擎內建的 bot；你的策略顯示 *Live*。按 **Stop** 會立刻停止那個 bot，
  並請券商取消它掛著的委託，但不會賣掉它的持股。券商拒絕或沒有回應的取消，委託會繼續
  掛著，卡片上也不會顯示：按 Stop 之後請到 Orders 頁確認。

點選即時卡片可以看它的歷程：

![bot 的詳細面板](../assets/img/finhub/bot-detail.png)

**Signals** 列出策略在這個 run 每次想買或賣的紀錄，最新的在最上面，附上理由與結果：
*Resting*（掛單中）、*Part filled*（部分成交）、*Filled*（成交與均價）、*Cancelled*（已取消），
或 *Rejected*（被拒與原因）。*Not sent* 是沒有變成委託的 signal，例如算出來是 0 股，
或前一張單還沒結束；連續幾根 K 棒重複時併成一列並計次。這份清單不受 run log 影響，
run 結束後可以在 Runs 頁看到同一份。

面板也顯示策略 `watch()` 的每個數值、價格與策略 `plot()` 的每條線，以及每根 K 棒一列的
市場時間、bot 的現金與決策理由。想知道 bot 在某根 K 棒*為什麼*交易或不交易，就看這裡。

## Positions

ArenaX 的帳戶，和 CJShell 的 `balance`、`lspos` 是同一組數字。

![Positions 頁](../assets/img/finhub/positions.png)

**Cash** 是帳戶可用現金；**Market value** 和 **Total cost** 分別是持股的最新市值與成本；
**Unrealised** 是兩者的差。每一列是一檔股票，附上平均成本與報酬率。

這是整個帳戶，包含每個 bot 和你手動交易的持股。real run 期間也包含 run 開始前就有的持股。

## Orders

![Orders 頁](../assets/img/finhub/orders.png)

- **上方的表**是 ArenaX server 在這個 session 知道的每一筆委託，包含 bot 的和你的，內容
  與 `lsodr` 相同：下單的市場時間、買賣方向、數量、限價與狀態。掛著的委託旁有取消
  按鈕；**Cancel all** 會取消所有掛著的委託。
- **Orders placed by hand** 只列你的手動委託，附上下單當下券商的回覆與目前的狀態。狀態後面
  有 `?` 的是最後已知的狀態：server 已經不再列出這筆委託，通常是因為它重新啟動過。

## Market

![Market 頁](../assets/img/finhub/market.png)

- **Snapshot**：每檔股票在 ArenaX 市場時間的最新價格。收盤價和時間是這一刻的；開、高、
  低是當天到目前為止的。
- **Historical bars**：一檔股票從起始日到結束日（兩天都包含）已收完的 K 棒，可選 1m、
  5m、1h 或 1d。只會回傳在市場時鐘上已經收完的 K 棒，所以重播時看不到未來。
- **Simulated clock**：ArenaX 的市場時間、時間軸起點、真實時間、播放速度、時鐘是否暫停，
  以及是否開盤。怎麼解讀請見
  [環境與時間](environments.md#who-moves-the-clock)。

## Manual trade

你自己的委託，直接送到 ArenaX。

![Manual trade 頁](../assets/img/finhub/trade.png)

委託一律是上市股票的限價 ROD 單，數量以股計。選 **Auto** 時整張走整股、其餘走零股，
所以 2,500 股會分成兩筆委託（2,000 和 500）送出，Orders 頁把它們顯示在同一列底下；
選「只走零股」或「只走整股」時只送一筆，該盤收不下的數量會被拒絕。不會做跳動點捨入。**Fetch price** 顯示最新價格以及是否開盤。收盤時下單不會被拒絕。開盤前下的
單會等到開盤；13:30 收盤之後下的 ROD 單已經超過期限，當天就會被取消，不會在下一次開盤
成交。

黃色框是這一頁的重點：手動委託**會繞過引擎的風控閘門**，正在執行的 bot 也不會被告知。
勾選確認之後 **Place order** 才能按。每一筆手動委託都會寫進 audit 紀錄。

## Strategies

策略編輯器，有自己的一頁：[撰寫策略](strategies.md)。

## Audit

![Audit 頁](../assets/img/finhub/audit.png)

每一個會改變狀態的動作：
- `START_RUN`：附上設定，以及有幾個策略加入、幾個被排除。
- `STOP_RUN`。
- `MANUAL_ORDER`：附上券商的回覆。
- `CANCEL_ORDER` 與 `CANCEL_ALL`。

讀取不會記錄。

## Environment

這個 FinHub 交易的是哪一個 ArenaX server、backend 和券商帳戶，以及每個部分的版本。
說明在[環境與時間](environments.md#reading-the-environment-from-the-console)。
對應的 shell 指令是 `uv run cjshell -B arenax info`。
