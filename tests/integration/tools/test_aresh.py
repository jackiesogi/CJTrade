"""aresh: the ArenaX admin shell, run one command at a time against a live server."""
from tests.integration.conftest import ARENAX_PORT


def aresh(run_tool, arenax_server, *command):
    return run_tool("aresh", f"--port={ARENAX_PORT}", *command)


def test_health_reports_the_running_backtest_backend(run_tool, arenax_server):
    done = aresh(run_tool, arenax_server, "health")
    assert done.returncode == 0, done.stderr
    assert "'backend': 'backtest'" in done.stdout and "'running': True" in done.stdout


def test_config_shows_each_setting_and_where_it_came_from(run_tool, arenax_server):
    done = aresh(run_tool, arenax_server, "config")
    assert done.returncode == 0, done.stderr
    assert f"port: {ARENAX_PORT}  (from --port)" in done.stdout
    assert "start_date: 2025-04-14  (from --start-date)" in done.stdout


def test_an_unknown_command_fails(run_tool, arenax_server):
    done = aresh(run_tool, arenax_server, "nonsense")
    assert done.returncode == 1
    assert "Unknown command: 'nonsense'" in done.stdout
