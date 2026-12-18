"""Playback speed: any positive finite number, checked by the setting and the market."""
import math

import pytest
from cjtrade.apps.ArenaX import settings
from cjtrade.apps.ArenaX.market_data import ArenaX_Market


class TestPlaybackSpeed:
    def _market(self):
        m = ArenaX_Market.__new__(ArenaX_Market)
        m.real_init_time = 0
        m.playback_speed = 1.0
        return m

    @pytest.mark.parametrize("speed", [100.0, 7.5, 30000.0])
    def test_any_positive_speed_is_accepted(self, speed):
        m = self._market()
        m.set_playback_speed(speed)
        assert m.playback_speed == speed

    @pytest.mark.parametrize("speed", [0.0, -1.0, math.nan, math.inf])
    def test_a_speed_that_is_not_positive_and_finite_is_refused(self, speed):
        with pytest.raises(ValueError):
            self._market().set_playback_speed(speed)

    @pytest.mark.parametrize("text", ["nan", "inf"])
    def test_the_speed_setting_refuses_a_number_that_is_not_finite(self, text):
        parse = next(s for s in settings.SETTINGS if s.name == "speed").parse
        with pytest.raises(ValueError):
            parse(text)
