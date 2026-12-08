"""arenaxd's settings: one name per setting, one parser, refused when it cannot apply."""
import pytest
from cjtrade.apps.ArenaX.settings import BACKENDS
from cjtrade.apps.ArenaX.settings import build_parser
from cjtrade.apps.ArenaX.settings import BY_ENV
from cjtrade.apps.ArenaX.settings import cjsys_path
from cjtrade.apps.ArenaX.settings import from_argv
from cjtrade.apps.ArenaX.settings import RENAMED
from cjtrade.apps.ArenaX.settings import resolve
from cjtrade.apps.ArenaX.settings import SETTINGS
from cjtrade.apps.ArenaX.settings import SettingsError
from dotenv import dotenv_values


def problems(backend, cli=None, env=None, cjsys=None):
    with pytest.raises(SettingsError) as err:
        resolve(backend, cli=cli or {}, env=env or {}, cjsys=cjsys)
    return err.value.problems


class TestNames:
    @pytest.mark.parametrize("s", SETTINGS, ids=lambda s: s.name)
    def test_the_option_and_the_variable_spell_the_same_name(self, s):
        assert s.option == "--" + s.name.replace("_", "-")
        assert s.env == "AX_" + s.name.upper()

    def test_every_option_is_on_the_command_line_with_its_variable_in_the_help(self):
        help_text = build_parser().format_help()
        for s in SETTINGS:
            assert s.option in help_text and s.env in help_text

    @pytest.mark.parametrize("backend", BACKENDS)
    def test_every_key_in_a_preset_is_a_setting_for_that_backend(self, backend):
        for key in dotenv_values(cjsys_path(backend)):
            assert key in BY_ENV, key
            assert backend in BY_ENV[key].backends, key


class TestPresets:
    @pytest.mark.parametrize("backend", BACKENDS)
    def test_each_preset_resolves_on_its_own(self, backend):
        s = resolve(backend, env={})
        assert s.port and s.data

    def test_the_presets_match_what_each_backend_needs(self):
        demo, backtest = resolve("demo", env={}), resolve("backtest", env={})
        paper, real = resolve("paper", env={}), resolve("real", env={})
        assert (demo.port, backtest.port, paper.port, real.port) == (8801, 8802, 8803, 8888)
        assert demo.data.endswith(",yfinance") and demo.data.startswith("cache:")
        assert "sinopac" in paper.data and "sinopac" in real.data
        assert demo.account_start == "fresh" and real.account_start is None
        assert paper.speed is None and real.preload_days is None


class TestPrecedence:
    CJSYS = {"AX_PORT": "1111", "AX_DATA": "offline", "AX_SPEED": "10"}

    def test_the_command_line_beats_the_environment_beats_the_preset(self):
        s = resolve("demo", cli={"port": "3333"}, env={"AX_PORT": "2222", "AX_SPEED": "20"},
                    cjsys=self.CJSYS)
        assert (s.port, s.speed, s.data) == (3333, 20.0, "offline")
        assert s.source["port"] == "--port"
        assert s.source["speed"] == "AX_SPEED (environment)"
        assert s.source["data"] == "AX_DATA (configs/demo.cjsys)"
        assert s.source["account_start"] == "the built-in default"

    @pytest.mark.parametrize("s", SETTINGS, ids=lambda s: s.name)
    def test_an_option_and_its_variable_parse_the_same_text_the_same_way(self, s, tmp_path):
        backend = s.backends[0] if "backtest" not in s.backends else "backtest"
        snapshot = tmp_path / "snap.json"
        snapshot.write_text("{}")
        text = {"host": "127.0.0.1", "port": "9", "data": "cache:x.db,offline",
                "start_date": "2025-04-14", "speed": "120", "preload_days": "5",
                "skip_non_trading_hours": "Y", "skip_data_preload": "no",
                "account_start": str(snapshot), "initial_balance": "1000",
                "commission_discount": "0.6", "slippage_model": "fixed_pct",
                "slippage_pct": "0.001"}[s.name]
        extra = {"slippage_model": "fixed_pct"} if s.name == "slippage_pct" else {}
        if s.name == "initial_balance":
            extra = {"account_start": "fresh"}
        by_cli = resolve(backend, cli={s.name: text, **extra}, env={}, cjsys=self.CJSYS)
        by_env = resolve(backend, cli=extra, env={s.env: text}, cjsys=self.CJSYS)
        assert getattr(by_cli, s.name) == getattr(by_env, s.name)

    def test_an_empty_variable_counts_as_unset(self):
        assert resolve("demo", env={"AX_SPEED": ""}, cjsys=self.CJSYS).speed == 10.0


class TestRefused:
    @pytest.mark.parametrize("backend, cli, says", [
        ("paper", {"speed": "120"}, "--speed does not apply to --backend=paper: paper runs on the real clock"),
        ("real", {"preload_days": "3"}, "--preload-days does not apply to --backend=real"),
        ("real", {"initial_balance": "1000"}, "real trades on your Sinopac account"),
        ("real", {"account_start": "fresh"}, "--account-start does not apply to --backend=real"),
        ("backtest", {"account_start": "live"},
         "--account-start=live only applies to --backend=paper"),
        ("paper", {"account_start": "live", "initial_balance": "5000"},
         "takes its cash from Sinopac; drop one"),
        ("paper", {"data": "cache,yfinance"}, "only sinopac serves them"),
        ("real", {"data": "cache"}, "only sinopac serves them"),
        ("backtest", {"slippage_pct": "0.001"}, "only used by --slippage-model=fixed_pct"),
        ("backtest", {"data": "offline,yfinance"}, "has offline before the end"),
        ("backtest", {"data": "cache,bloomberg"}, "unknown entry 'bloomberg'"),
        ("backtest", {"start_date": "14/04/2025"}, "--start-date='14/04/2025' must be YYYY-MM-DD"),
        ("demo", {"skip_data_preload": "maybe"}, "must be y or n"),
        ("demo", {"speed": "0"}, "--speed='0' must be > 0"),
        ("demo", {"account_start": "/no/such/snapshot.json"}, "neither fresh, live, a session id"),
    ])
    def test_a_setting_that_cannot_apply_is_refused_with_why(self, backend, cli, says):
        assert any(says in p for p in problems(backend, cli)), problems(backend, cli)

    def test_a_snapshot_with_an_initial_balance_is_refused(self, tmp_path):
        snap = tmp_path / "s.json"
        snap.write_text("{}")
        got = problems("backtest", {"account_start": str(snap), "initial_balance": "1"})
        assert any("takes its cash from the snapshot" in p for p in got)

    def test_every_problem_is_reported_at_once(self):
        got = problems("paper", {"start_date": "2025-04-14", "slippage_pct": "0.1",
                                 "initial_balance": "much"})
        assert len(got) == 3

    def test_both_replays_take_a_start_date(self):
        for backend in ("demo", "backtest"):
            s = resolve(backend, cli={"start_date": "2025-04-14"}, env={})
            assert s.start_date.date().isoformat() == "2025-04-14"

    def test_a_setting_in_the_environment_names_where_it_came_from(self):
        got = problems("paper", env={"AX_SPEED": "120"})
        assert got == ["AX_SPEED (environment) does not apply to --backend=paper: "
                       "paper runs on the real clock; this is for demo, backtest"]

    @pytest.mark.parametrize("old", sorted(RENAMED))
    def test_an_old_variable_names_its_replacement(self, old):
        got = problems("demo", env={old: "1"})
        assert got == [f"{old} (environment) is not an arenaxd setting; it is now {RENAMED[old]}"]

    def test_an_unknown_key_in_a_preset_is_refused(self):
        got = problems("demo", cjsys={"AX_PORT": "1", "AX_DATA": "offline", "AX_TYPO": "x"})
        assert got == ["AX_TYPO in configs/demo.cjsys is not an arenaxd setting"]

    def test_a_preset_key_for_another_backend_is_refused(self):
        got = problems("paper", cjsys={"AX_PORT": "1", "AX_DATA": "cache,sinopac",
                                       "AX_SPEED": "120"})
        assert got == ["AX_SPEED (configs/paper.cjsys) does not apply to --backend=paper: "
                       "paper runs on the real clock; this is for demo, backtest"]

    def test_an_unknown_backend_is_refused(self):
        assert problems("nope") == ["--backend='nope': use one of demo, backtest, paper, real"]


class TestFromArgv:
    def test_options_become_settings(self):
        s = from_argv(["--backend=backtest", "--data=cache:x.db", "--start-date=2025-04-14",
                       "--speed=120"], env={})
        assert (s.backend, s.speed, s.start_date.date().isoformat()) == ("backtest", 120.0,
                                                                        "2025-04-14")
        assert s.data.startswith("cache:") and s.data.endswith("x.db")

    def test_a_conflict_on_the_command_line_raises(self):
        with pytest.raises(SettingsError, match="--start-date does not apply to --backend=paper"):
            from_argv(["--backend=paper", "--start-date=2025-04-14"], env={})


class TestResumeBySessionId:
    """--resume / --account-start accepting a saved session's id or a prefix."""

    def _snapshot(self, states_dir, session_id, text="{}"):
        states_dir.mkdir(parents=True, exist_ok=True)
        (states_dir / f"{session_id}.json").write_text(text)

    def test_a_short_prefix_resolves_to_its_snapshot_file(self, tmp_path, monkeypatch):
        import cjtrade.pkgs.paths as paths
        states_dir = tmp_path / "account_states"
        self._snapshot(states_dir, "2320523ac76047a48d61978403c94e8c")
        monkeypatch.setattr(paths, "account_states_dir", lambda: states_dir)
        s = resolve("demo", cli={"account_start": "2320523"}, env={})
        assert s.account_start == str(states_dir / "2320523ac76047a48d61978403c94e8c.json")

    def test_resume_is_the_same_setting_as_account_start(self, tmp_path, monkeypatch):
        import cjtrade.pkgs.paths as paths
        states_dir = tmp_path / "account_states"
        self._snapshot(states_dir, "aaaaaaaabbbbccccddddeeeeffff0000")
        monkeypatch.setattr(paths, "account_states_dir", lambda: states_dir)
        s = from_argv(["--backend=demo", "--resume=aaaaaaa"], env={})
        assert s.account_start == str(states_dir / "aaaaaaaabbbbccccddddeeeeffff0000.json")
        # --resume feeds the same "account_start" setting as --account-start,
        # so the source is reported under that name either way.
        assert s.source["account_start"] == "--account-start"

    def test_resume_and_account_start_together_are_refused(self):
        with pytest.raises(SystemExit):
            build_parser().parse_args(
                ["--backend=demo", "--resume=1234567", "--account-start=fresh"])

    def test_an_unknown_prefix_names_list_session(self, tmp_path, monkeypatch):
        import cjtrade.pkgs.paths as paths
        monkeypatch.setattr(paths, "account_states_dir", lambda: tmp_path / "account_states")
        got = problems("demo", {"account_start": "1234567"})
        assert any("no session starts with" in p and "--list-session" in p for p in got)

    def test_an_ambiguous_prefix_lists_every_match(self, tmp_path, monkeypatch):
        import cjtrade.pkgs.paths as paths
        states_dir = tmp_path / "account_states"
        self._snapshot(states_dir, "1234567aaaaa0000000000000000000a")
        self._snapshot(states_dir, "1234567bbbbb0000000000000000000b")
        monkeypatch.setattr(paths, "account_states_dir", lambda: states_dir)
        got = problems("demo", {"account_start": "1234567"})
        assert any("matches 2 sessions" in p for p in got)

    def test_a_short_prefix_is_not_confused_with_a_path(self, tmp_path):
        # Under 7 hex digits: too short to be treated as a session id, and
        # not an existing file either, so it is reported as neither.
        got = problems("demo", {"account_start": "abc123"})
        assert any("neither fresh, live, a session id" in p for p in got)

    def test_fresh_and_live_still_work_unambiguously(self):
        assert resolve("demo", cli={"account_start": "fresh"}, env={}).account_start == "fresh"
        assert resolve("paper", cli={"account_start": "live"}, env={}).account_start == "live"
