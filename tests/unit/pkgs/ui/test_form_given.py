"""FormEngine takes values from a caller that parsed its own command line.

A form used to scan sys.argv itself, so a program with its own parser had two
readers of one command line. `run(given=...)` makes the program's parser the
only one: the form is told what was given and asks for the rest.
"""
import pytest
from cjtrade.pkgs.ui.base_renderer import FormRenderer
from cjtrade.pkgs.ui.engine import FormEngine
from cjtrade.pkgs.ui.schema import FormField
from cjtrade.pkgs.ui.schema import FormSchema

TOML = """
title = "t"

[[field]]
name = "mode"
label = "Mode"
type = "select"
default = "a"
cli_arg = "--mode"
[field.config]
options = ["a", "b"]

[[field]]
name = "speed"
label = "Speed"
type = "select"
default = 1.0
cli_arg = "--speed"
[field.config]
options = [0, 0.5, 1.0, 60.0]

[[field]]
name = "days"
label = "Days"
type = "number"
default = 365
cli_arg = "--days"
[field.config]
min = 1
max = 400

[[field]]
name = "start"
label = "Start"
type = "date"
optional = true
cli_arg = "--start"

[[field]]
name = "name"
label = "Name"
type = "text"
cli_arg = "--name"
"""


class Recorder(FormRenderer):
    """Answers every field it is shown with its default, and remembers which."""

    def __init__(self):
        self.shown = None

    def render(self, schema):
        self.shown = [f.name for f in schema.fields]
        return {f.name: f.resolved_default() for f in schema.fields}


@pytest.fixture
def engine_and_renderer(tmp_path, monkeypatch):
    monkeypatch.setenv("CJTRADE_HOME", str(tmp_path))
    renderer = Recorder()
    return FormEngine(toml_str=TOML, renderer=renderer), renderer


class TestGiven:
    def test_a_given_field_is_not_shown_and_comes_back_as_given(self, engine_and_renderer):
        engine, renderer = engine_and_renderer
        result = engine.run(given={"days": 30, "mode": "b"})
        assert renderer.shown == ["speed", "start", "name"]
        assert (result["days"], result["mode"]) == (30, "b")

    def test_nothing_given_shows_every_field(self, engine_and_renderer):
        engine, renderer = engine_and_renderer
        engine.run(given={})
        assert renderer.shown == ["mode", "speed", "days", "start", "name"]

    def test_everything_given_never_opens_the_renderer(self, engine_and_renderer):
        engine, renderer = engine_and_renderer
        engine.run(given={"mode": "a", "speed": 0, "days": 1, "start": "", "name": "x"})
        assert renderer.shown is None

    def test_sys_argv_is_not_read_when_given_is(self, engine_and_renderer, monkeypatch):
        engine, renderer = engine_and_renderer
        monkeypatch.setattr("sys.argv", ["prog", "--days=99", "--mode=b"])
        result = engine.run(given={})
        assert renderer.shown == ["mode", "speed", "days", "start", "name"]
        assert (result["days"], result["mode"]) == (365, "a")

    def test_sys_argv_is_still_scanned_when_given_is_omitted(self, engine_and_renderer, monkeypatch):
        """The other programs that use the form (CJEdit, CJNews) rely on it."""
        engine, renderer = engine_and_renderer
        monkeypatch.setattr("sys.argv", ["prog", "--days=99"])
        result = engine.run()
        assert "days" not in renderer.shown and result["days"] == 99

    def test_a_name_the_form_does_not_have_is_an_error_not_ignored(self, engine_and_renderer):
        engine, _ = engine_and_renderer
        with pytest.raises(ValueError, match="no such field.*dayz"):
            engine.run(given={"dayz": 3})


class TestFromText:
    @pytest.fixture
    def field(self):
        fields = {f.name: f for f in FormSchema.loads(TOML).fields}
        return fields.__getitem__

    def test_a_number_is_typed_and_held_to_its_range(self, field):
        assert field("days").from_text("30") == 30
        assert field("days").from_text("2.5") == 2.5
        for bad, says in (("0", "at least 1"), ("401", "at most 400"), ("abc", "not a valid number"),
                          ("", "not a valid number")):
            with pytest.raises(ValueError, match=says):
                field("days").from_text(bad)

    def test_a_number_still_becomes_an_int_when_written_in_scientific_notation(self, field):
        """f"{1_000_000:g}" is "1e+06": Python's own %g formatting, used to
        build another program's command line (FinHub building cjtrade's), can
        hand a whole number back in this spelling. "1e+06" has no ".", so
        checking the text for one read it as meant for int() -- which raises
        on it -- instead of float(), which parses it correctly. The value
        decides the type now, not how the caller chose to spell it.
        """
        assert field("days").from_text("3e+02") == 300
        assert isinstance(field("days").from_text("3e+02"), int)
        assert field("days").from_text("3.5e+02") == 350
        assert isinstance(field("days").from_text("3.5e+02"), int)

    def test_a_number_with_a_fractional_part_in_scientific_notation_stays_a_float(self, field):
        assert field("days").from_text("3.005e+02") == pytest.approx(300.5)
        assert isinstance(field("days").from_text("3.005e+02"), float)

    def test_a_plain_integer_keeps_its_exact_value_above_floats_53_bits(self):
        """float() alone rounds "9007199254740993" to ...992: int() first,
        falling back to float() only when the text is not a plain integer, is
        what keeps an exact value exact while still accepting "1e+06".
        """
        number = FormField(name="n", label="N", type="number")
        assert number.coerce("9007199254740993") == 9_007_199_254_740_993
        assert number.coerce("1000000") == 1_000_000
        assert isinstance(number.coerce("1000000"), int)

    @pytest.mark.parametrize("text", ["nan", "NaN", "inf", "-inf", "Infinity"])
    def test_nan_and_infinity_are_refused_not_accepted(self, text):
        """float() alone accepts these, and both defeat the range checks in
        from_text(): NaN compares False against every bound, and a field with
        only a minimum (like "days") never rejects +inf on its own.
        """
        number = FormField(name="n", label="N", type="number", config={"min": 1})
        with pytest.raises(ValueError, match="not a valid number"):
            number.coerce(text)
        with pytest.raises(ValueError, match="not a valid number"):
            number.from_text(text)

    def test_a_select_returns_the_option_as_the_form_lists_it(self, field):
        assert field("mode").from_text("b") == "b"
        assert field("speed").from_text("60") == 60.0
        assert field("speed").from_text("0") == 0
        assert field("speed").from_text("0.50") == 0.5
        with pytest.raises(ValueError, match="must be one of a, b"):
            field("mode").from_text("c")
        with pytest.raises(ValueError, match="must be one of 0, 0.5, 1.0, 60.0"):
            field("speed").from_text("7")

    @pytest.mark.parametrize("text", ["2025-9-1", "20250901", "2025-13-01", "2025-02-30", "tomorrow"])
    def test_a_date_must_be_a_real_zero_padded_date(self, field, text):
        with pytest.raises(ValueError, match="YYYY-MM-DD"):
            field("start").from_text(text)

    def test_an_optional_or_text_field_may_be_empty(self, field):
        assert field("start").from_text("") == ""
        assert field("name").from_text("  ") == ""
        assert field("start").from_text("2025-09-01") == "2025-09-01"
