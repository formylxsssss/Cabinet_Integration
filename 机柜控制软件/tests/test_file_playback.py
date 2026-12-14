"""File timing must be enforced and confirmed before output can be enabled."""

from dataclasses import replace
import unittest

from instrument_control.dg4202 import DG4202, InstrumentError, Settings
from instrument_control.file_playback import validate_playback
from instrument_control.simulator import Simulator


class FilePlaybackTests(unittest.TestCase):
    def setUp(self):
        self.connection = Simulator()
        self.driver = DG4202(self.connection, lambda _: None)
        self.settings = Settings("CUSTOM", 50, .1, 0, 0, "INF")
        self.points = (0, .5, 0, -.5, 0)

    def test_one_complete_file_per_interval_on_either_channel(self):
        for channel in (1, 2):
            with self.subTest(channel=channel):
                self.connection.active_channel = channel
                state = self.driver.apply(channel, self.settings, self.points, 1)
                self.assertEqual(state.mode, "BURS")
                self.assertEqual(state.burst_source, "INT")
                self.assertEqual(float(state.burst_cycles), 1)
                self.assertEqual(float(state.burst_period), 1)
                self.assertEqual(float(state.frequency), 50)
                self.assertFalse(state.enabled)
                self.driver.enable(channel, state)
                self.driver.set_output(channel, False)

    def test_reimport_continuous_clears_previous_burst(self):
        self.driver.apply(1, self.settings, self.points, 1)
        state = self.driver.apply(1, self.settings, self.points)
        self.assertEqual(state.mode, "CW")
        self.assertIsNone(state.burst_period)
        self.assertFalse(state.enabled)

    def test_invalid_period_does_not_modify_instrument(self):
        previous = self.driver.read(1)
        for period in (0, -.1, .02, .0200005, float("nan"), float("inf")):
            with self.subTest(period=period):
                with self.assertRaises(ValueError):
                    self.driver.apply(1, self.settings, self.points, period)
                self.assertEqual(self.driver.read(1), previous)
        self.assertEqual(validate_playback(50, .020001), .02)

    def test_changed_carrier_requires_longer_interval(self):
        with self.assertRaises(ValueError):
            self.driver.apply(1, replace(self.settings, frequency=.5), self.points, 1)

    def test_rounded_or_clamped_period_is_not_reported_as_success(self):
        original_query = self.connection.query
        self.connection.query = lambda command: ("2" if command == ":SOUR1:BURS:INT:PER?"
                                                 else original_query(command))
        with self.assertRaisesRegex(InstrumentError, "间隔播放设置与仪器回读不一致"):
            self.driver.apply(1, self.settings, self.points, 1)
        self.assertFalse(self.driver.output(1))

    def test_panel_period_change_requires_new_confirmation_before_enable(self):
        confirmed = self.driver.apply(1, self.settings, self.points, 1)
        self.connection.channels[1]["BURS:INT:PER"] = "2"
        with self.assertRaisesRegex(InstrumentError, "状态已有变化"):
            self.driver.enable(1, confirmed)
        self.assertFalse(self.driver.output(1))


if __name__ == "__main__":
    unittest.main()
