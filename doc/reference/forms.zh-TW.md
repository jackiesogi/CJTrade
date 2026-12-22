# 表單

`FormEngine` 依 TOML 檔的定義，透過終端機、zenity 或本機網頁詢問問題，並記住答案。

在終端機裡，`renderer="cli"` 用方向鍵選擇，游標從上次的答案開始，所以每題都按 Enter 就會重複上次的設定。`renderer="legacy-cli"` 是同一份表單的純 ASCII 版本，選項用數字輸入，給方向鍵不能用的終端機；設定 `CJTRADE_FORM_RENDERER=legacy-cli` 可以讓 `cjtrade` 也用它。

!!! warning
    web renderer 會在 `127.0.0.1` 啟動 HTTP 伺服器並開啟瀏覽器；答案存在 `paths.form_state_dir()` 底下。

::: cjtrade.pkgs.ui.engine

::: cjtrade.pkgs.ui.schema
