"""Acquisition must not proceed using changed or unverified scope settings."""

from dataclasses import replace
import unittest

from instrument_control.dho4204 import DHO4204, Trigger
from instrument_control.scope_simulator import ScopeSimulator
from instrument_control.visa_usb import CommunicationError


class ScopeSequenceTests(unittest.TestCase):
    def setUp(self):
        self.connection = ScopeSimulator()
        self.commands = []
        original = self.connection.write
        def write(command):
            self.commands.append(command)
            original(command)
        self.connection.write = write
        self.driver = DHO4204(self.connection, lambda _: None)

    def test_changed_panel_settings_prevent_run_or_single_before_writing(self):
        confirmed = self.driver.read_settings()
        self.connection.values[":TRIG:EDGE:LEV"] = "0.5"
        for action in ("运行", "单次"):
            with self.assertRaisesRegex(CommunicationError, "本体设置已变化"):
                self.driver.command(action, expected=confirmed)
        self.assertEqual(self.commands, [])

    def test_normal_status_changes_do_not_invalidate_settings(self):
        confirmed = self.driver.read_settings()
        self.connection.state = "STOP"
        self.driver.command("单次", expected=confirmed)
        self.assertIn(":SING", self.commands)
        self.assertEqual(self.driver.read_settings().trigger.sweep, "SING")

    def test_clamped_trigger_blocks_single_arm(self):
        original = self.connection.write
        def clamp(command):
            original(command)
            if command.startswith(":TRIG:EDGE:LEV "):
                self.connection.values[":TRIG:EDGE:LEV"] = "0.1"
        self.connection.write = clamp
        with self.assertRaisesRegex(CommunicationError, "回读不一致"):
            self.driver.set_time_trigger(.0001, Trigger("EDGE", "CHAN1", "POS", .2, "SING"))
        self.assertNotIn(":SING", self.commands)

    def test_clamped_channel_is_reported_as_unconfirmed(self):
        wanted = replace(self.driver.read_channel(1), scale=.5)
        original = self.connection.write
        def clamp(command):
            original(command)
            if command.startswith(":CHAN1:SCAL "):
                self.connection.values[":CHAN1:SCAL"] = ".4"
        self.connection.write = clamp
        with self.assertRaisesRegex(CommunicationError, "回读不一致"):
            self.driver.set_channel(1, wanted)

    def test_successful_single_configuration_returns_confirmed_settings(self):
        requested = Trigger("EDGE", "CHAN2", "NEG", .2, "SING")
        state = self.driver.set_time_trigger(.0001, requested)
        self.assertEqual(state.timebase, .0001)
        self.assertEqual(state.trigger, requested)


if __name__ == "__main__":
    unittest.main()
