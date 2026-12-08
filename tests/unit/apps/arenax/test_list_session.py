"""arenaxd --list-session: reads saved snapshots off disk, starts nothing."""
import json

import pytest
from cjtrade.apps.ArenaX import brokerside_server as bss
from cjtrade.pkgs import paths


@pytest.fixture
def states_dir(tmp_path, monkeypatch):
    d = tmp_path / "account_states"
    monkeypatch.setattr(paths, "account_states_dir", lambda: d)
    return d


def _write(states_dir, session_id, *, fills=0, balance=100000.0, created_at="2026-12-08T09:00:00"):
    states_dir.mkdir(parents=True, exist_ok=True)
    data = {
        "balance": balance,
        "fill_history": [{}] * fills,
        "_meta": {"session_id": session_id, "created_at": created_at},
    }
    (states_dir / f"{session_id}.json").write_text(json.dumps(data))


def test_no_sessions_says_so(states_dir, capsys):
    bss._print_session_list()
    out = capsys.readouterr().out
    assert "no saved sessions" in out


def test_each_session_is_listed_with_its_short_id_and_balance(states_dir, capsys):
    _write(states_dir, "2320523ac76047a48d61978403c94e8c", fills=3, balance=97562.6)
    bss._print_session_list()
    out = capsys.readouterr().out
    assert "2320523" in out
    assert "3" in out
    assert "97,562.60" in out


def test_an_unreadable_snapshot_is_reported_not_raised(states_dir, capsys):
    states_dir.mkdir(parents=True, exist_ok=True)
    (states_dir / "deadbeefdeadbeefdeadbeefdeadbeef.json").write_text("{not json")
    bss._print_session_list()
    out = capsys.readouterr().out
    assert "deadbee" in out and "unreadable" in out
    assert "no saved sessions" not in out
