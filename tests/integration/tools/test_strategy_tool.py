"""strategy-tool: what FinHub's editor and the CLI use to write and check a strategy."""
import json

import pytest

KINDS = ["bb", "dca", "adx", "blank"]


def test_the_templates_are_listed(run_tool):
    out = json.loads(run_tool("strategy-tool", "templates").stdout)
    assert {t["kind"] for t in out["templates"]} == set(KINDS)


@pytest.mark.parametrize("kind", KINDS)
def test_every_template_passes_its_own_check(run_tool, tmp_path, kind):
    made = run_tool("strategy-tool", "template", "--kind", kind, "--name", "Demo",
                    "--symbol", "2330")
    assert made.returncode == 0, made.stderr
    source = json.loads(made.stdout)["source"]
    assert "2330" in source
    path = tmp_path / "strategy.py"
    path.write_text(source)
    checked = json.loads(run_tool("strategy-tool", "check", "--file", path).stdout)
    assert checked["ok"] is True and checked["diagnostics"] == []


def test_check_declares_the_strategys_parameters(run_tool):
    source = json.loads(run_tool("strategy-tool", "template", "--kind", "bb").stdout)["source"]
    params = json.loads(run_tool("strategy-tool", "check", stdin=source).stdout)["params"]
    assert params and {"kind", "default", "label"} <= set(params[0])


def test_check_points_at_the_line_of_a_syntax_error(run_tool):
    checked = json.loads(run_tool("strategy-tool", "check",
                                  stdin="def on_bar(ctx):\n    return nope(\n").stdout)
    assert checked["ok"] is False
    assert checked["diagnostics"][0]["line"] == 2
    assert checked["diagnostics"][0]["severity"] == "error"


def test_the_api_lists_what_a_strategy_may_call(run_tool):
    names = {e["name"] for e in json.loads(run_tool("strategy-tool", "api").stdout)["entries"]}
    assert {"buy", "sell"} <= names
