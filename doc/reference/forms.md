# Forms

`FormEngine` asks the questions declared in a TOML file, through a terminal,
zenity or a local web page, and remembers the answers.

In a terminal, `renderer="cli"` picks choices with the arrow keys, the cursor
starting on the remembered answer, so pressing Enter on every question repeats
the last run. `renderer="legacy-cli"` is the same form in plain ASCII with
choices typed as numbers, for terminals the arrow keys do not work in; set
`CJTRADE_FORM_RENDERER=legacy-cli` to use it for `cjtrade`.

!!! warning
    The web renderer starts an HTTP server on `127.0.0.1` and opens a
    browser; answers are saved under `paths.form_state_dir()`.

::: cjtrade.pkgs.ui.engine

::: cjtrade.pkgs.ui.schema
