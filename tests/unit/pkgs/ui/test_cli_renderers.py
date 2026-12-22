"""The terminal renderers: arrow-key menus (cli) and numbered prompts (legacy-cli)."""
import builtins

import pytest
from cjtrade.pkgs.ui.engine import FormEngine
from cjtrade.pkgs.ui.renderers import cli
from cjtrade.pkgs.ui.renderers.cli import CLIRenderer
from cjtrade.pkgs.ui.renderers.legacy_cli import LegacyCLIRenderer
from cjtrade.pkgs.ui.schema import FormSchema

TOML = """
title = "Run"
[[field]]
name = "mode"
label = "Mode"
type = "select"
default = "paper"
[field.config]
options = ["backtest", "paper", "demo"]
[[field]]
name = "speed"
label = "Speed"
type = "select"
default = 60.0
[field.config]
options = [0, 1.0, 60.0]
[[field]]
name = "symbols"
label = "Symbols"
type = "multiselect"
default = ["2330"]
[field.config]
options = ["2330", "2317", "0050"]
[[field]]
name = "confirm"
label = "Confirm"
type = "checkbox"
default = true
[[field]]
name = "fund"
label = "Fund"
type = "number"
default = 1000
"""


def keys(*presses):
    it = iter(presses)
    return lambda: next(it)


def answers(monkeypatch, *lines):
    it = iter(lines)
    monkeypatch.setattr(builtins, "input", lambda prompt="": next(it))


@pytest.fixture
def schema():
    return FormSchema.loads(TOML)


class TestMenuStep:
    def test_the_cursor_wraps_at_both_ends(self):
        assert cli.menu_step(0, 3, cli.UP) == 2
        assert cli.menu_step(2, 3, cli.DOWN) == 0
        assert cli.menu_step(1, 3, cli.LEFT) == 0
        assert cli.menu_step(1, 3, cli.RIGHT) == 2

    def test_other_keys_leave_it(self):
        assert cli.menu_step(1, 3, "x") == 1


class TestArrowKeys:
    def test_enter_on_every_field_takes_every_default(self, schema, monkeypatch):
        answers(monkeypatch, "")                           # the number field
        r = CLIRenderer(keys=keys(*[cli.ENTER] * 4)).render(schema)
        assert r == {"mode": "paper", "speed": 60.0, "symbols": ["2330"],
                     "confirm": True, "fund": 1000}

    def test_the_cursor_starts_on_the_default_and_moves_from_there(self, schema, monkeypatch):
        answers(monkeypatch, "5000")
        r = CLIRenderer(keys=keys(
            cli.DOWN, cli.ENTER,                           # paper -> demo
            cli.UP, cli.UP, cli.ENTER,                     # 60.0 -> 0
            cli.DOWN, cli.SPACE, cli.ENTER,                # add 2317
            cli.RIGHT, cli.ENTER,                          # Yes -> No
        )).render(schema)
        assert (r["mode"], r["speed"], r["symbols"], r["confirm"], r["fund"]) == \
            ("demo", 0, ["2330", "2317"], False, 5000)

    def test_a_multiselect_with_nothing_picked_is_not_accepted(self, monkeypatch):
        s = FormSchema.loads('[[field]]\nname="s"\nlabel="S"\ntype="multiselect"\n'
                             '[field.config]\noptions=["a","b"]\n')
        r = CLIRenderer(keys=keys(cli.ENTER, cli.DOWN, cli.SPACE, cli.ENTER)).render(s)
        assert r == {"s": ["b"]}

    def test_y_and_n_answer_a_checkbox_at_once(self, monkeypatch):
        s = FormSchema.loads('[[field]]\nname="c"\nlabel="C"\ntype="checkbox"\n')
        assert CLIRenderer(keys=keys("y")).render(s) == {"c": True}

    def test_without_a_terminal_it_falls_back_to_numbered_prompts(self, schema, monkeypatch):
        monkeypatch.setattr(cli, "arrow_keys_available", lambda: False)
        answers(monkeypatch, "3", "", "", "n", "")
        r = CLIRenderer().render(schema)
        assert (r["mode"], r["confirm"]) == ("demo", False)


class TestLegacy:
    def test_choices_are_picked_by_number_and_enter_takes_the_default(self, schema, monkeypatch):
        answers(monkeypatch, "1", "", "2 3", "", "")
        r = LegacyCLIRenderer().render(schema)
        assert r == {"mode": "backtest", "speed": 60.0, "symbols": ["2317", "0050"],
                     "confirm": True, "fund": 1000}

    def test_it_writes_plain_ascii(self, schema, monkeypatch, capsys):
        answers(monkeypatch, "", "", "", "", "")
        LegacyCLIRenderer().render(schema)
        err = capsys.readouterr().err
        assert "\033[" not in err and err.isascii()


class TestEngineNames:
    @pytest.mark.parametrize("name,cls", [("cli", CLIRenderer), ("legacy-cli", LegacyCLIRenderer)])
    def test_each_name_picks_its_renderer(self, name, cls, monkeypatch):
        monkeypatch.delenv("CJTRADE_FORM_RENDERER", raising=False)
        assert type(FormEngine(toml_str=TOML, renderer=name)._renderer) is cls

    def test_the_environment_overrides_a_named_renderer(self, monkeypatch):
        monkeypatch.setenv("CJTRADE_FORM_RENDERER", "legacy-cli")
        assert type(FormEngine(toml_str=TOML, renderer="cli")._renderer) is LegacyCLIRenderer
