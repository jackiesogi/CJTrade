# 環境與時間

每個 FinHub run 都對著一個 ArenaX server 交易。這個 server 跑的是哪一種 **backend**，
決定了報價從哪裡來、動的是誰的錢、時鐘由誰推進。本頁說明四種 backend、各自要先啟動
什麼、時鐘在 run 期間與結束後的行為，以及怎麼從主控台判斷你現在處在哪一種情況。

## 四種模式一覽

| 模式 | 報價 | 帳戶 | 時鐘 | 誰啟動 ArenaX |
|---|---|---|---|---|
| `demo` | 重播最近的某一天（yfinance） | 模擬帳戶，全新 | 由引擎重播 | FinHub |
| `backtest` | 重播任何期間 | 模擬帳戶，全新 | 由引擎重播 | FinHub |
| `paper` | 即時，來自永豐 | 模擬帳戶，全新 | 真實時間 | FinHub |
| `real` | 即時，來自永豐 | **你的永豐真實帳戶** | 真實時間 | **你** |

不論哪種模式，FinHub 都用同一個 port 連 ArenaX：`FINHUB_ARENAX_PORT`（預設 `8802`）。
如果這個 port 上已經有 server 在監聽，FinHub 會沿用它，不另外啟動；但前提是它跑的
backend 和你要的 run 相同，否則 run 會被拒絕並說明原因。

## 各模式的事前準備

每種模式的起點都一樣：`uv run finhub`、登入、按 **New run**。差別在於事前要準備什麼。

### demo

不需要準備。FinHub 會啟動 `arenaxd --backend=demo`，它先從報價快取讀 1 分 K，
再從 yfinance 讀，所以需要網路。yfinance 大約只保留最近 30 天的 1 分 K：**Start date**
留空（由 server 挑最近的一天），或選最近一個月內的日子。

### backtest

FinHub 會啟動 `arenaxd --backend=backtest`。它的預設資料來源依序是快取、**永豐**、
yfinance。永豐的報價來源會登入你的永豐真實帳戶：它不會在那裡下單，但需要你的憑證，
也會用掉你的 API 流量。

不想透過永豐回測的話，先把報價填進一個檔案，再讓 ArenaX 只讀這個檔案。FinHub 會把
自己的環境變數傳給它啟動的 server，所以在啟動 FinHub 的地方設定 `AX_DATA` 即可：

```sh
# 一次就好：把需要的 K 棒複製進檔案。yfinance 只保留最近約 30 天的 1 分 K，
# 請把 YYYY-MM-DD 換成這段期間內的日期；更早的區間需要永豐來源，
# 或一個已經有這些 K 棒的快取
uv run preload-prices --data=cache:~/cjtrade-exp.db,yfinance --symbols 2357 --start YYYY-MM-DD

# 每次：啟動 FinHub，讓它的 ArenaX 只讀這個檔案
AX_DATA=cache:~/cjtrade-exp.db CJTRADE_OFFLINE=1 uv run finhub
```

接著選一個檔案涵蓋得到的 **Start date**。FinHub 會要求 server 從這天起載入
`Days + 1` 天的資料。

### paper

需要永豐憑證（`bash scripts/gen_config.sh sinopac`，再填入金鑰）。FinHub 會啟動
`arenaxd --backend=paper`：報價即時來自永豐，委託在一個模擬帳戶上撮合，起始現金是
run 的 **Fund**。不會送任何東西給永豐。

### real

會在**你的永豐帳戶下真實委託**。以下三點都成立時，FinHub 才允許啟動：

1. 你的 FinHub 使用者名稱在 `FINHUB_REAL_TRADING_USERS` 裡（寫在
   `<config dir>/finhub.env`）。在那之前，Environment 頁會顯示
   *Real runs for you: not allowed*。
2. 你已經自己在 FinHub 的 ArenaX port 上啟動 real ArenaX server。FinHub 絕不會替你啟動：
   ```sh
   I_UNDERSTAND_REAL_TRADING_RISKS=y uv run arenaxd --backend=real --port=8802
   ```
3. 至少有一個策略是 **Enabled**、已通過 **Check**，而且交易的股票在 run 的 watch list
   裡。real run 絕不會改用引擎內建的 bot。

在執行表單裡還要勾選確認框。**Fund** 是這個 run 最多能用的錢：run 會取 Fund 和啟動當下
帳戶現金兩者中較小的那個，之後每個 bot 的現金、風控閘門和報告都以這個數字計算。
real run 只能賣它自己買進的股票；run 開始前你就持有的股票，它的 bot 看不到。

## 時鐘由誰推進 {#who-moves-the-clock}

有兩個時鐘，主控台兩個都會顯示：

- **ArenaX 的市場時間**：券商端認為現在是什麼時刻。上方列的時鐘就是它；Market 頁的
  *Simulated clock* 面板有更詳細的資訊（市場時間、時間軸起點、播放速度、是否暫停）。
- **引擎的時鐘**：run 怎麼一根一根推進 K 棒。Dashboard 上的 *Clock* 會顯示 `replay`
  或 `realtime`。

### 重播 run 進行中（demo、backtest）

1. FinHub 用 run 的 **Speed** 和 **Start date** 啟動 server，server 的時鐘立刻開始走。
2. 引擎把 server 的時間軸移到 run 的 Start date，然後**暫停** server 的時鐘。從這時起
   只有引擎能推進它：先把一根 K 棒發給 bot，等每個 bot 都回應，再把 server 時鐘推到
   下一根 K 棒。同一段 K 棒跑兩次會得到相同的委託，就是靠這個機制。
3. **Speed** 是*交易時段內*每一秒真實時間對應的市場秒數：600 時，一根 1 分 K 花 0.1 秒。
   一個晚上或週末只算一根 K 棒，所以整個 run 實際跑完的速度比這個數字更快。`0` 代表
   盡可能快。目前引擎只接受 0、0.5、1、2、5、10、30、60、120、600、1200、3000、6000、
   12000 和 30000；其他數值在啟動時就會失敗，run 的 log 會出現
   `argument --speed: must be one of ...`。

執行期間，Market 頁會顯示 *Paused: yes*，市場時間一次前進一根 K 棒。

### 重播 run 結束時

引擎會取消這個 run 所有還在掛著的委託、寫出報告，然後**把時鐘交還**給 server：server
時鐘從 run 的最後一根 K 棒繼續走，速度是 server 自己的播放速度。接下來的情況取決於
server 是誰啟動的：

- **由 FinHub 啟動**（一般情況）：引擎結束後 FinHub 立刻停掉它。之後 Positions、Orders
  和 Market 頁會顯示沒有 ArenaX server 回應，下一個 run 從全新的帳戶開始。
- **由你啟動、被 FinHub 沿用**：server 會繼續跑。它的時鐘從 run 的最後一根 K 棒往後走
  （`skip_non_trading_hours` 開著的話會跳過晚上和週末），帳戶保留 run 結束時的現金與
  持股。你可以在這個重播中的市場繼續手動交易，掛著的委託會在時鐘經過時成交或過期。
  之後在同一個 server 上的 run 會把時間軸移到*它自己*的 Start date，但帳戶不變。

bot 和 Manual trade 頁送出的每一筆委託都是限價 ROD 單（bot 下的是盤中零股）。沒有成交的
ROD 單會在當天 13:30 收盤時過期。

### paper 與 real

時鐘就是真實時間。Dashboard 顯示 *Clock: realtime*，沒有任何東西會暫停它，**Days** 和
**Speed** 也不適用：run 會一直跑到你按 **Stop run** 為止。非交易時段，引擎會暫停發送
K 棒（run 的 log 會寫 `market closed, holding feed`），bot 會等待。

## 從主控台判斷環境 {#reading-the-environment-from-the-console}

**Environment** 頁回答「我現在在什麼環境上交易」。

![backtest run 期間的 Environment 頁](../assets/img/finhub/environment.png)

- **最上方的橫幅**是結論，最嚴重的排最前面：*Backtest: replayed prices, simulated
  account. No real money.*；*Paper: live Sinopac prices, orders on a simulated account*；
  或是 real backend 時，一行寫出永豐帳號的紅字。兩個部分不一致時也會出現紅字，例如引擎
  綁定的是另一個 ArenaX 程序。
- **ArenaX server**：URL、backend、是否在執行，以及它的 *Instance* id。
- **Engine (run in flight)**：run 的 backend、股票代號與 session。*Bound to ArenaX* 必須
  等於 server 的 *Instance*：引擎會拒絕在其他 server 程序上下單，所以不一致代表 server
  在 run 中途被換掉了。
- **FinHub**：資料庫和 run log 的位置，以及你能不能啟動 real run。

設定表顯示 server 是怎麼啟動的，以及每個值的來源（FinHub 傳入的參數、`AX_` 環境變數、
該 backend 的預設檔，或內建預設值）：

![ArenaX 的設定與各值的來源](../assets/img/finhub/environment-settings.png)

跟時鐘有關的是這幾列：
- `speed`：server 自己的播放速度，也就是 run 交還時鐘之後的速度。
- `start_date`。
- `skip_non_trading_hours`。
- `preload_days`。
- `data`：K 棒從哪裡來。

`account_start` 表示帳戶是從全新（`fresh`）、從永豐（`live`），還是從存檔的 snapshot
開始。

要看時鐘本身，打開 **Market**：*Paused: yes* 代表有引擎在推進它；*Paused: no* 而且
市場時間在走，代表 server 正在自己跑。

## bot 看得到什麼，你看得到什麼

| | bot（你的策略） | 你，在主控台上 |
|---|---|---|
| 報價 | 它那檔股票每一根收完的 1 分 K，以及 run 開始以來的歷史 | 任何股票：Market 頁的快照與 K 棒 |
| 現金（`account.cash`） | 重播與 paper：模擬帳戶的現金，所有 bot 和你的手動交易共用；real：run 自己的預算 | Positions：整個帳戶 |
| 持股（`account.shares`） | 只有**這個 bot** 在這次 run 買進的股數 | Positions：帳戶裡的所有持股 |
| 委託 | 只能透過 `buy()` / `sell()`，並經過風控閘門 | Manual trade：直接送到 ArenaX，不經風控閘門 |
| 你的手動交易 | 不會被告知；它會在下一份委託回報裡看到新的現金 | 列在 *Orders placed by hand* |

有兩件事要記住：

- 手動交易會**繞過**引擎的風控閘門：沒有每個 bot 的資金上限、沒有每根 K 棒的下單次數
  限制、也沒有 kill switch。ArenaX 仍然會檢查價格、數量、現金和庫存。
- 在重播和 paper 模式下，bot 的現金就是帳戶的現金。run 期間你手動買進，就會用掉 bot
  計算下單股數時所依據的那筆錢。
