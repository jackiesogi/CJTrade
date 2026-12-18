"""The engine reads its roster, its form answers and its clock choice correctly.

No form is shown and no broker is reached: FormEngine, the account client and
ArenaX's control plane are fakes.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

import pytest
from cjtrade.apps.CJTrade import clocks
from cjtrade.apps.CJTrade import config

T0 = datetime(2026, 3, 2, 9, 1)


def write_roster(tmp_path, payload) -> str:
    path = tmp_path / "roster.json"
    path.write_text(payload if isinstance(payload, str) else json.dumps(payload),
                    encoding="utf-8")
    return str(path)


class TestLoadRoster:
    def test_no_roster_option_means_the_built_in_roster(self):
        assert config.load_roster(None) is None

    def test_an_empty_roster_path_means_the_built_in_roster(self):
        assert config.load_roster("") is None

    def test_each_entry_becomes_a_tuple_with_its_extra_argv(self, tmp_path):
        path = write_roster(tmp_path, [
            {"bot_id": "U1", "script": "bot_custom.py", "symbol": 2317,
             "extra": ["/s/strategy.py", 7]},
            {"bot_id": "B1", "script": "bot_b.py", "symbol": "2357", "extra": None},
        ])
        assert config.load_roster(path) == [
            ("U1", "bot_custom.py", "2317", ("/s/strategy.py", "7")),
            ("B1", "bot_b.py", "2357", ()),
        ]

    @pytest.mark.parametrize("payload", [{"bot_id": "B1"}, [], "\"bots\""])
    def test_a_roster_that_is_not_a_non_empty_list_is_refused(self, tmp_path, payload):
        path = write_roster(tmp_path, payload)
        with pytest.raises(ValueError, match="non-empty list"):
            config.load_roster(path)

    def test_an_entry_that_is_not_an_object_is_refused(self, tmp_path):
        path = write_roster(tmp_path, [["B1", "bot_b.py", "2357"]])
        with pytest.raises(ValueError, match=r"\[0\] is not an object"):
            config.load_roster(path)

    def test_an_entry_missing_a_field_names_the_field(self, tmp_path):
        path = write_roster(tmp_path, [{"bot_id": "B1", "script": "bot_b.py"}])
        with pytest.raises(ValueError, match="has no 'symbol'"):
            config.load_roster(path)

    def test_two_bots_on_one_id_are_refused(self, tmp_path):
        bot = {"bot_id": "B1", "script": "bot_b.py", "symbol": "2357"}
        path = write_roster(tmp_path, [bot, dict(bot, symbol="2317")])
        with pytest.raises(ValueError, match="'B1' twice"):
            config.load_roster(path)

    @pytest.mark.parametrize("script", ["/bin/sh", "../bot_b.py", "evil.py",
                                        "bot_b"])
    def test_a_script_that_is_not_one_of_the_engines_bots_is_refused(self, tmp_path, script):
        path = write_roster(tmp_path, [{"bot_id": "B1", "script": script,
                                        "symbol": "2357"}])
        with pytest.raises(ValueError, match="not a bot script"):
            config.load_roster(path)

    def test_a_missing_roster_file_raises_rather_than_falling_back(self, tmp_path):
        with pytest.raises(OSError):
            config.load_roster(str(tmp_path / 'nope.json'))

    def test_a_roster_that_is_not_json_raises(self, tmp_path):
        path = write_roster(tmp_path, "[{not json")
        with pytest.raises(json.JSONDecodeError):
            config.load_roster(path)


class TestArenaxPort:
    def test_each_mode_has_its_own_default_port(self, monkeypatch):
        monkeypatch.delenv("ARENAX_PORT", raising=False)
        assert [config.arenax_port(m) for m in ("demo", "backtest", "paper", "real")] == \
            [8801, 8802, 8803, 8888]

    def test_an_unknown_mode_falls_back_to_the_backtest_port(self, monkeypatch):
        monkeypatch.delenv("ARENAX_PORT", raising=False)
        assert config.arenax_port("nosuchmode") == 8802

    def test_arenax_port_in_the_environment_wins(self, monkeypatch):
        monkeypatch.setenv("ARENAX_PORT", "19001")
        assert config.arenax_port("demo") == 19001


class TestAt:
    def test_a_known_moment_opens_a_log_line(self):
        assert clocks._at(T0) == "@2026-03-02 09:01 "

    def test_an_unknown_moment_adds_nothing(self):
        assert clocks._at(None) == ""


class FakeForm:
    answers: dict = {}

    def __init__(self, schema, renderer):
        self.schema, self.renderer = schema, renderer

    given = None

    def run(self, given=None):
        type(self).given = given
        return dict(self.answers)


@pytest.fixture
def form(monkeypatch):
    monkeypatch.setattr(config, "FormEngine", FakeForm)
    return FakeForm


class TestLoadConfig:
    def test_answers_are_coerced_into_the_config(self, form):
        form.answers = {"broker": "arenax", "backend": "paper",
                        "watch_list": " 0050, 2317 ,,", "fund": "500000",
                        "days": "30", "playback_speed": "60",
                        "start_date": "2025-09-01"}
        cfg = config.load_config()
        assert cfg == config.EngineConfig(
            broker="arenax", backend_mode="paper", symbols=["0050", "2317"],
            initial_balance=500000.0, duration_days=30, playback_speed=60.0,
            start_date="2025-09-01")
        assert isinstance(cfg.duration_days, int)

    def test_no_answers_give_the_defaults(self, form):
        form.answers = {}
        cfg = config.load_config()
        assert (cfg.broker, cfg.backend_mode, cfg.symbols, cfg.initial_balance,
                cfg.duration_days, cfg.playback_speed, cfg.start_date) == \
            ("arenax", "backtest", [], 1_000_000, 365, 1.0, None)

    def test_a_speed_of_zero_is_kept_rather_than_replaced_by_the_default(self, form):
        form.answers = {"playback_speed": "0", "fund": 0}
        cfg = config.load_config()
        assert (cfg.playback_speed, cfg.initial_balance) == (0.0, 0.0)

    def test_blank_answers_count_as_unanswered(self, form):
        form.answers = {"playback_speed": "  ", "days": "", "start_date": "  "}
        cfg = config.load_config()
        assert (cfg.playback_speed, cfg.duration_days, cfg.start_date) == \
            (1.0, 365, None)

    def test_the_form_is_asked_on_the_cli_renderer_with_the_given_schema(self, form, monkeypatch):
        seen = []
        monkeypatch.setattr(FakeForm, "run", lambda self, given=None: seen.append(
            (self.schema, self.renderer)) or {})
        config.load_config(schema=Path("/x/form.toml"))
        assert seen == [("/x/form.toml", "cli")]


def make_config(**kw) -> config.EngineConfig:
    base = dict(broker="arenax", backend_mode="backtest", symbols=["2330"],
                initial_balance=1e6, duration_days=30, playback_speed=60.0,
                start_date="2025-09-01")
    return config.EngineConfig(**{**base, **kw})


class TestEngineConfig:
    @pytest.mark.parametrize("mode,live", [("paper", True), ("real", True),
                                           ("backtest", False), ("demo", False)])
    def test_only_paper_and_real_track_the_wall_clock(self, mode, live):
        assert make_config(backend_mode=mode).is_live is live


class FakeMiddleware:
    """ArenaX's control plane, as far as the clocks use it."""

    def __init__(self, timeline=None, days=400, speed=10.0):
        self.timeline = [T0, T0.replace(minute=2)] if timeline is None else timeline
        self.days, self.speed = days, speed
        self.calls = []

    def get_market_time(self):
        return {"playback_speed": self.speed}

    def get_timeline(self, symbols, start, end, interval):
        self.calls.append(("timeline", symbols, start, end, interval))
        return list(self.timeline)

    def set_timeline_origin(self, **kw):
        self.calls.append(("origin", kw))

    def set_market_time(self, ts):
        self.calls.append(("set", ts))

    def get_config(self):
        return {"settings": {"preload_days": {"value": self.days, "from": "--preload-days"}}}


class FakeClient:
    def __init__(self, mw):
        self.control_plane = mw

    def get_broker_name(self):
        return "sinopac"

    def get_market_time(self):
        return {"mock_init_time": datetime(2025, 7, 1, 9, 0)}


class TestBuildClock:
    def test_realtime_needs_no_broker_at_all(self):
        assert isinstance(clocks.build_clock(None, "realtime", make_config()),
                          clocks.RealtimeClock)

    def test_a_simulated_clock_on_a_broker_without_a_control_plane_is_refused(self):
        with pytest.raises(RuntimeError, match="'sinopac' has no control plane"):
            clocks.build_clock(FakeClient(None), "replay", make_config())

    def test_scaled_takes_its_speed_from_the_server(self):
        clock = clocks.build_clock(FakeClient(FakeMiddleware(speed=12)), "scaled",
                                   make_config(playback_speed=99))
        assert isinstance(clock, clocks.ScaledClock) and clock.speed == 12.0

    def test_replay_asks_for_a_half_open_window_of_duration_days(self):
        mw = FakeMiddleware()
        clock = clocks.build_clock(FakeClient(mw), "replay",
                                   make_config(start_date="2025-09-01", duration_days=30))
        assert mw.calls[0] == ("timeline", ["2330"], "2025-09-01", "2025-10-01", "1m")
        assert isinstance(clock, clocks.ReplayClock) and clock.speed == 60.0

    def test_replay_without_a_start_date_uses_the_servers_origin(self):
        mw = FakeMiddleware()
        clocks.build_clock(FakeClient(mw), "replay",
                           make_config(start_date=None, duration_days=2))
        assert mw.calls[0][2:4] == ("2025-07-01", "2025-07-03")

    def test_replay_at_speed_zero_runs_flat_out(self):
        clock = clocks.build_clock(FakeClient(FakeMiddleware()), "replay",
                                   make_config(playback_speed=0))
        assert clock.speed is None

    def test_an_unknown_clock_name_is_refused(self):
        with pytest.raises(ValueError, match="unknown clock: 'lunar'"):
            clocks.build_clock(FakeClient(FakeMiddleware()), "lunar", make_config())


class TestCommandLine:
    """cjtrade's options come from form.toml; argparse reads them, once."""

    def parse(self, *argv):
        return config.build_parser().parse_args(list(argv))

    def test_every_form_field_with_a_flag_is_an_option(self):
        from cjtrade.pkgs.ui.schema import FormSchema
        help_text = config.build_parser().format_help()
        for f in FormSchema.load(config.FORM_SCHEMA).fields:
            if f.cli_arg:
                assert f.cli_arg in help_text
        assert "--roster" in help_text

    def test_values_arrive_typed_as_the_form_would_have_them(self):
        args = self.parse("--backend=paper", "--days=30", "--fund", "2500000.5",
                          "--speed=60", "--watch-list=2330,2317", "--start-date=2025-09-01")
        assert (args.backend, args.days, args.fund, args.playback_speed) == \
            ("paper", 30, 2500000.5, 60.0)
        assert (args.watch_list, args.start_date) == ("2330,2317", "2025-09-01")

    def test_an_option_left_out_stays_unset_so_the_form_asks(self):
        args = self.parse("--days=30")
        assert (args.fund, args.backend, args.start_date, args.roster) == (None,) * 4

    def test_a_blank_start_date_is_allowed_as_finhub_passes_it(self):
        assert self.parse("--start-date=").start_date == ""

    def test_a_fund_in_scientific_notation_is_allowed_as_finhub_passes_it(self):
        """FinHub builds --fund with Python's :g format, which switches a
        whole number to scientific notation once it reaches 1e+06. A fund
        this large must still parse, not be refused as a bad number.
        """
        args = self.parse("--fund=1e+06")
        assert args.fund == 1_000_000
        assert isinstance(args.fund, int)

    @pytest.mark.parametrize("argv, says", [
        (["--mode=backtest"], "unrecognized arguments: --mode=backtest"),
        (["--backend=live"], "must be one of backtest, paper, demo, real"),
        (["--watchlist=2330"], "unrecognized arguments"),
        (["--back=demo"], "unrecognized arguments"),          # no prefix matching
        (["--days=abc"], "is not a valid number"),
        (["--days=0"], "must be at least 1"),
        (["--fund=500"], "must be at least 1000"),
        (["--speed=-1"], "must be at least 0"),
        (["--speed=nan"], "is not a valid number"),
        (["--start-date=2025-9-1"], "must be a date written YYYY-MM-DD"),
        (["--start-date=2025-13-40"], "must be a date written YYYY-MM-DD"),
        (["--days="], "is not a valid number"),
    ])
    def test_a_value_the_form_would_have_refused_is_refused_here(self, argv, says, capsys):
        with pytest.raises(SystemExit):
            config.build_parser().parse_args(argv)
        assert says in capsys.readouterr().err

    @pytest.mark.parametrize("text, speed", [("60", 60), ("0", 0), ("1200", 1200),
                                              ("300", 300), ("7.5", 7.5)])
    def test_any_speed_from_zero_up_is_taken(self, text, speed):
        assert self.parse("--speed", text).playback_speed == speed

    def test_the_form_has_no_environment_variables(self):
        from cjtrade.pkgs.ui.schema import FormSchema
        fields = FormSchema.load(config.FORM_SCHEMA).fields
        assert [f.name for f in fields if f.env_in or f.env_out] == []

    def test_roster_takes_a_space_separated_path_too(self):
        assert self.parse("--roster", "r.json").roster == "r.json"
        assert self.parse("--roster=r.json").roster == "r.json"


class TestGivenOptionsReachTheForm:
    def test_only_the_options_that_were_given_are_passed_and_typed(self, form):
        form.answers = {}
        config.load_config(config.build_parser().parse_args(
            ["--days=30", "--backend=demo", "--start-date="]))
        assert form.given == {"days": 30, "backend": "demo", "start_date": ""}

    def test_roster_is_not_a_form_field(self, form):
        form.answers = {}
        config.load_config(config.build_parser().parse_args(["--roster=r.json"]))
        assert form.given == {}

    def test_with_no_args_the_form_is_asked_everything_and_reads_no_argv(self, form, monkeypatch):
        monkeypatch.setattr(sys, "argv", ["cjtrade", "--days=7"])
        form.answers = {}
        config.load_config()
        assert form.given == {}

    def test_a_given_value_wins_in_the_config(self, form):
        form.answers = {"days": 30, "fund": 2_000_000}
        cfg = config.load_config(config.build_parser().parse_args(["--days=30"]))
        assert (cfg.duration_days, cfg.initial_balance) == (30, 2_000_000)
