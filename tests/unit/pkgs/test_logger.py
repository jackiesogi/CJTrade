"""The log prefix: a fixed-width level, then the time as one ISO field, then the name."""
import logging

import pytest
from datetime import datetime

from cjtrade.pkgs.logger import at
from cjtrade.pkgs.logger import Formatter
from cjtrade.pkgs.logger import level_tag
from cjtrade.pkgs.logger import set_market_clock


def _line(level, name="cjtrade.brokers.sinopac", msg="hello"):
    record = logging.LogRecord(name, level, __file__, 1, msg, None, None)
    return Formatter().format(record), record


@pytest.mark.parametrize("level, tag", [
    (logging.DEBUG, "DBG"), (logging.INFO, "INF"), (logging.WARNING, "WRN"),
    (logging.ERROR, "ERR"), (logging.CRITICAL, "CRT"),
])
def test_each_level_prints_as_three_letters(level, tag):
    line, _ = _line(level)
    assert line.startswith(f"[{tag}] ")


def test_every_level_puts_the_timestamp_in_the_same_column():
    columns = {_line(level)[0].index(" ", 1) for level in
               (logging.DEBUG, logging.INFO, logging.WARNING, logging.ERROR, logging.CRITICAL)}
    assert columns == {5}


def test_the_cjtrade_prefix_is_dropped_from_the_name():
    line, _ = _line(logging.INFO)
    assert line.endswith(" brokers.sinopac: hello")


def test_the_record_other_handlers_see_is_left_alone():
    _, record = _line(logging.WARNING)
    assert record.levelname == "WARNING" and record.name == "cjtrade.brokers.sinopac"
    assert not hasattr(record, "level")


def test_an_unregistered_level_is_cut_to_three_letters():
    assert level_tag("NOTICE") == "NOT"
    assert level_tag("X") == "X  "


def test_the_time_is_one_field_so_awk_splits_level_time_and_name():
    level, when, name = _line(logging.INFO)[0].split()[:3]
    assert (level, name) == ("[INF]", "brokers.sinopac:")
    assert datetime.strptime(when, "%Y-%m-%dT%H:%M:%S")


def test_a_market_clock_replaces_the_wall_clock_until_it_is_cleared():
    set_market_clock(datetime(2022, 1, 3, 9, 1))
    assert _line(logging.INFO)[0].split()[1] == "2022-01-03T09:01:00"
    set_market_clock(lambda: datetime(2022, 1, 3, 9, 2))
    assert _line(logging.INFO)[0].split()[1] == "2022-01-03T09:02:00"
    set_market_clock(None)
    assert not _line(logging.INFO)[0].split()[1].startswith("2022")


def test_a_line_about_another_moment_carries_that_moment():
    set_market_clock(datetime(2022, 1, 3, 9, 1))
    record = logging.LogRecord("cjtrade.x", logging.INFO, __file__, 1, "m", None, None)
    record.__dict__.update(at("2025-09-01 09:05"))
    assert Formatter().format(record).split()[1] == "2025-09-01T09:05:00"


def test_a_clock_that_raises_falls_back_to_the_wall_clock():
    set_market_clock(lambda: 1 / 0)
    assert not _line(logging.INFO)[0].split()[1].startswith("2022")
