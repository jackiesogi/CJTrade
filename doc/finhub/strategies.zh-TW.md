# 撰寫策略

策略是一個小小的 Python 檔，只有一個必要的函式：`on_bar`。你在 FinHub 的 **Strategies**
頁撰寫它；每個已啟用、已通過檢查的策略，會在每一個 watch list 含有它股票的 run 裡，
以自己的 bot 執行。

![開著 Bollinger 範例的 Strategies 頁](../assets/img/finhub/strategies.png)

## Strategies 頁

- **Your strategies**（左側）列出每個策略、它的股票代號與最後儲存時間。方塊是檢查結果：
  綠色通過、紅色有錯誤、灰色還沒檢查過。
- **New strategy** 會詢問名稱、一檔股票，以及要從哪個範本開始：布林通道均值回歸、每月
  定期定額、ADX 盤勢切換，或幾乎空白的檔案。股票代號屬於策略本身，因為在一檔股票上調好
  的門檻，很少能直接套用到另一檔。
- **Restore examples** 找回新使用者一開始就有的三個範例策略。
- **編輯器**有 Python 語法上色，並能補全策略撰寫 API 裡的每一個名稱。文字和已儲存的內容
  不同時會顯示 *Unsaved*。
- **Enabled** 決定這個策略能不能加入 run。在它執行中關掉，會立刻停止它的 bot 並取消它
  掛著的委託；已經持有的股票不會賣掉。
- **Check** 會做靜態檢查，並列出檔案宣告的參數。檢查的項目是：
  - 語法錯誤。
  - 沒有 `on_bar`，或 `on_bar` 的形式不對。
  - 其他 hook 的參數個數錯誤。
  - 從未定義過的名稱。

  問題會連同行號列在編輯器下方，點一下就能跳過去。**Save** 會一次完成儲存與檢查。策略
  要通過檢查之後，才會加入 run。
- **Delete** 刪除策略。過去的 run 仍保留它當時執行的名稱。

檢查不會呼叫 `on_bar`，但為了收集 `param` 宣告，會執行檔案的最外層程式碼；而且你打字
停頓一下，編輯器就會自動檢查。所以檔案最外層（任何函式之外）的程式碼，在你編輯時就會
執行；最外層請只放 import 和 `param` 宣告。

一個檔案可能通過檢查，卻在第 1 根 K 棒就出錯；這時 bot 的最後決策
會顯示 `on_bar raised — ...` 和出錯的行號。連續 5 根 K 棒都出錯的話，這個策略會在本次
run 剩下的時間裡自行停用。

## 一個完整的策略

```python
from cjtrade.pkgs.strategy.authoring import *

WINDOW = param.int(20, "Bollinger window", min=5, max=500)
MIN_WIDTH = param.float(0.01, "Minimum band width", min=0.0, max=0.5)

def on_bar(bar, account):
    upper, middle, lower = ta.bb(bar.closes, WINDOW)
    if upper is None:
        return hold(f"warming up: {bar.bars_seen} of {WINDOW} bars")

    width = (upper - lower) / middle
    watch(width=width)
    plot(upper=upper, middle=middle, lower=lower)

    if width < MIN_WIDTH:
        return hold(f"squeeze: {width:.3%}")
    if bar.close <= lower and not account.holding:
        return buy(reason="lower band touch")
    if bar.close >= upper and account.holding:
        return sell(reason="upper band touch")
    return hold("inside the bands")
```

每根 K 棒收完，引擎會用這根 K 棒和這個 bot 的帳戶呼叫 `on_bar`。`on_bar` 回傳**一個決策**：
`buy(...)`、`sell(...)` 或 `hold("理由")`。也可以回傳一個決策的 list，或回傳 `None`（沿用
上一個理由）。決策只是請求：引擎的風控閘門會檢查它，券商決定成交與否。策略從不直接和
券商溝通。

import 那一行可以省略（不寫這些名稱也都在），寫了可以避免編輯器和 linter 把每個名稱都
標成錯誤。

## Hook

| Hook | 何時呼叫 | 必要 |
|---|---|---|
| `on_bar(bar, account)` | 策略那檔股票每收完一根 K 棒一次 | 是 |
| `init()` | 第一根 K 棒之前一次；在這裡設定 `state` | 否 |
| `on_fill(fill, account)` | 這個 bot 的委託成交之後；`account` 已經包含這筆成交 | 否 |
| `on_end(account)` | run 結束時一次 | 否 |

四個都是一般函式，不能是 `async`。參數個數不對，檢查就不會通過。

## `bar`：剛收完的這根 K 棒

| 名稱 | 型別 | 意思 |
|---|---|---|
| `bar.symbol` | str | 策略的股票代號 |
| `bar.time` | datetime | 這根 K 棒收完的時間（市場時間，台北時區） |
| `bar.open`、`bar.high`、`bar.low`、`bar.close` | float | 這根 K 棒的價格 |
| `bar.volume` | int | 這根 K 棒的成交量，單位是張 |
| `bar.closes` | float 的 list | run 開始以來每一根的收盤價，**由舊到新**，包含這一根：`bar.closes[-1] == bar.close` |
| `bar.opens`、`bar.highs`、`bar.lows` | float 的 list | 開盤價、最高價與最低價的同樣歷史；長度永遠和 `closes` 一樣 |
| `bar.times` | datetime 的 list | 每根 K 棒收盤的時間；長度和 `closes` 一樣 |
| `bar.day_high`、`bar.day_low` | float | 當天到目前為止的最高與最低，只依據這個 bot 收到的 K 棒；不是這根 K 棒的 |
| `bar.bars_seen` | int | `len(bar.closes)` |
| `bar.ago(n)` | float 或 None | `n` 根之前的收盤價；`ago(0)` 是這一根，歷史還不夠長時是 `None` |
| `bar.volumes` | int 的 list | 成交量的歷史，單位是張，長度和 `closes` 相同 |
| `bar.day_open`、`bar.day_volume` | float、int | 當天第一根的開盤價，以及當天到目前為止的成交量 |
| `bar.vwap` | float | 當天到目前為止的成交量加權平均價，每根用 `(high + low + close) / 3` |
| `bar.prev_close` | float 或 None | 前一個交易日的最後收盤價；第一天是 `None` |
| `bar.daily_closes` | float 的 list | 之前每個交易日的最後收盤價，舊的在前；今天收完後才會加進去 |
| `bar.daily_opens`、`bar.daily_highs`、`bar.daily_lows` | float 的 list | 那些交易日的開盤、最高與最低；長度和 `daily_closes` 一樣 |

一根 K 棒是一分鐘：引擎重播的是 1 分 K。窗口 20 就是 20 分鐘。在第一根 K 棒之前，引擎會先
把最多 300 根更早的 K 棒放進歷史（券商有資料的話）；這些 K 棒不會呼叫 `on_bar`。

重播一律從 09:00 開始，所以 `day_high` 和 `day_low` 涵蓋整天。在盤中途啟動的 paper 或
real run 則不然：第一天的高低點從它收到的第一根 K 棒開始算，所以拿 `day_high` 判斷突破時，
比較的門檻會比當天真正的高點低。

## `account`：這個 bot 有什麼

| 名稱 | 型別 | 意思 |
|---|---|---|
| `account.cash` | float | 這個 bot 的現金 |
| `account.equity` | float | 上述現金，加上這個 bot 的持股以最新收盤價計算的市值 |
| `account.shares` | int | **這個 bot** 持有的股數：開始時分配給它的，加上它買進的，減掉它賣出的 |
| `account.avg_cost` | float | 這些股票的平均成本 |
| `account.holding` | bool | `shares > 0` |
| `account.market_value` | float | `shares * avg_cost`，用成本而不是目前價格計算 |
| `account.budget` | float | run 開始時分配給這個 bot 的現金 |
| `account.start_value` | float | `budget` 加上分配持股的成本 |
| `account.initial_shares` | int | 開始時分配給這個 bot 的股數 |
| `account.pnl`、`account.pnl_pct` | float | `equity - start_value`，以及它佔 `start_value` 的比例 |
| `account.unrealised_pnl` | float | `(最新收盤價 - avg_cost) * shares`，未扣成本 |
| `account.pending` | str 或 None | 這個 bot 有委託還沒有結果時是 `"BUY"` 或 `"SELL"` |
| `account.entry_time` | datetime 或 None | 目前這筆部位由成交建立的時間；空手或分配來的持股是 `None` |

`account` 裡的一切都是這個 bot 的 SubAccount，絕不是整個券商帳戶的：bot 賣不掉別的 bot
買的股票，也賣不掉你持有、但沒有分配給它的股票。它的預算是這次 run 資金分給它的部分，所以
請用 `account.budget` 或 `account.cash` 來決定下單量，不要在策略裡寫死金額，這樣同一個檔案
不論分到多少都能用。

`cash` 在這個 bot 收到自己委託的回報時更新；掛著的買單在成交前不會扣款。`pending` 有值時，
同一檔股票新的 `buy()` 或 `sell()` 會被略過，所以策略可以用 `pending` 分辨「在等自己的
委託」和「沒事可做」。

`account` 是一份快照。對它賦值不會改變任何東西；要記住某個值，請用 `state`。

## 決策

| 呼叫 | 請求 |
|---|---|
| `buy()` | 在風險預算允許的範圍內盡量買：以這根 K 棒的收盤價，用 `account.equity` 的 20% |
| `buy(100)` | 剛好 100 股 |
| `buy(2000)` | 剛好 2,000 股，以 2 張整股送出 |
| `buy(amount=10_000)` | 大約新台幣 10,000 元，整股，無條件捨去 |
| `buy(price=250.0)` | 限價 250，而不是這根 K 棒的收盤價（可以和上面任一種一起用） |
| `sell()` | 賣出這個 bot 持有的全部 |
| `sell(50)` | 剛好 50 股 |
| `hold("理由")` | 這根 K 棒什麼都不做，並說明原因 |

每一筆委託都是限價 ROD 單；沒有傳 `price=` 時，價格是這根 K 棒的收盤價。數量一律以股計：整張（1,000 的倍數）走整股，其餘走盤中零股，所以一筆委託裝不下的數量會分成幾筆送出：`buy(2500)` 送出 2,000 股整股和 500 股零股，bot 收到的是整個請求的一個結果。`lot="board"` 或 `lot="odd"` 會全部送到同一種盤；該盤收不下的數量（例如 `buy(1500, lot="board")`）會被拒絕，last decision 會寫出原因。
`buy` 或 `sell` 上的 `reason="..."` 會顯示在 bot 的歷程和 run 的 log。股數算出來是 0 的
決策會被丟棄，例如現金不夠買一股，或是什麼都沒持有就 `sell()`；最後的決策會說明這件事。

`hold` 一定要給理由。每一根沒有動作的 K 棒，bot 的卡片和歷程顯示的都是它；事後看 run 時，
只有它能告訴你那根 K 棒是在「暖身」、「通道太窄」還是「已經持有」。

風控閘門仍然可能拒絕決策：
- 每根 K 棒最多 3 筆委託。
- 3 根 K 棒內不能重複完全相同的委託。
- 買進不能超過這個 bot 分到的資金。
- kill switch 觸發之後一律拒絕。

被拒絕時，bot 收到的是一筆被拒絕的委託，run 的 log 裡 `engine.risk` 那一行會說明原因。

## 技術指標：`ta`

每個指標只回傳**最新**的值。K 棒數量還不夠時，單一數值的指標回傳 `None`；`ta.bb`、
`ta.macd` 和 `ta.stoch` 則回傳全是 `None` 的 tuple，例如 `(None, None, None)`。這個 tuple
本身不是 `None`，所以要先拆開再檢查其中一個值：

```python
upper, middle, lower = ta.bb(bar.closes, 20)
if upper is None:                     # 不要寫成 if ta.bb(...) is None
    return hold("warming up")
```

| 呼叫 | 回傳 |
|---|---|
| `ta.sma(bar.closes, 20)`、`ta.ema(...)`、`ta.wma(...)` | 移動平均 |
| `ta.rsi(bar.closes, 14)` | RSI，0-100 |
| `ta.bb(bar.closes, 20, nbdevup=2, nbdevdn=2)` | `(upper, middle, lower)` |
| `ta.macd(bar.closes, 12, 26, 9)` | `(macd, signal, histogram)` |
| `ta.highest(bar.closes, n)`、`ta.lowest(bar.closes, n)` | 最近 `n` 根 K 棒收盤價的最高或最低 |
| `ta.efficiency(bar.closes, 14)` | 趨勢強度 0-100：淨移動除以路徑長度 |
| `ta.adx(bar.highs, bar.lows, bar.closes, 14)` | ADX，0-100 |
| `ta.atr(bar.highs, bar.lows, bar.closes, 14)` | 平均真實區間，單位是價格 |
| `ta.stoch(bar.highs, bar.lows, bar.closes, 5, 3, 3)` | `(slow %K, slow %D)` |

`ta.highest` 和 `ta.lowest` 是例外：只要有一根 K 棒就不會回傳 `None`，K 棒少於 `n` 根時
就用現有的根數計算。規則需要完整窗口時，請先檢查 `bar.bars_seen >= n`。

`ta.adx`、`ta.atr` 和 `ta.stoch` 要傳入每根 K 棒的最高與最低（`bar.highs, bar.lows`），
不能傳 `bar.day_high` / `bar.day_low`。另外也可以使用 `math` 和 `datetime`。

## 記住東西：`state`

```python
def on_bar(bar, account):
    state.touches = (state.touches or 0) + 1
```

`state` 會在 K 棒之間保留數值。從未設定過的屬性讀出來是 `None`，所以第一根 K 棒可以先讀
再寫。每個 run 開始時都會清空。

## 顯示東西：`watch` 和 `plot`

- `watch(name=value, ...)` 會把數字或文字顯示在 bot 的詳細面板，每根 K 棒更新。bot 的卡片
  只會顯示以下這些名稱（有 watch 的話）：`regime`、`volatility`、`signals_emitted`、
  `upper_touches`、`lower_touches` 和 `mid_crossings`。和內建名稱衝突的名稱（`bars_seen`、
  `own_shares` 等）會加上 `w_` 前綴顯示。
- `plot(name=value, ...)` 會在 bot 詳細面板的價格圖上，替一條線加一個點。只接受數字。

兩者都不影響交易。

## 參數：`param`

```python
WINDOW = param.int(20, "Bollinger window", min=5, max=500)
STOP = param.float(0.03, "Stop loss", min=0.0, max=0.5)
TRAIL = param.bool(False, "Trailing stop")
MODE = param.choice("fast", "Mode", choices=["fast", "slow"])
```

每個呼叫都會宣告一個可調整的值，並回傳它的預設值，所以這個檔案就是一般的 Python。
**Check** 會在編輯器下方列出宣告的參數和它們的範圍。FinHub 以預設值執行策略；要改的話，
修改檔案裡的預設值再儲存。

## 編輯器的補全

輸入 `bar.`、`account.` 或 `ta.`，編輯器會列出可用的名稱和一行說明。這份清單就是完整的
支援 API：不在清單上的名稱，不屬於策略可以依賴的部分。

!!! warning "策略是在這台機器上執行的程式碼"
    精簡的 API 讓策略不會意外接觸到券商，而且每一筆委託都經過風控閘門。但這不是
    沙盒：檔案就是 Python，可以 import 任何東西。只執行你信任的策略，也不要把 FinHub
    帳號給你不願意給 shell 權限的人。
