import unittest

from instrument_control.burst_timing import calculate_burst
from instrument_control.dg4202 import DG4202, InstrumentError
from instrument_control.simulator import Simulator


class BurstTimingTests(unittest.TestCase):
    def test_duration_and_repetition(self):
        result = calculate_burst(1000, 1, "INT", duration_ms=100)
        self.assertEqual(result.cycles, 100)
        self.assertEqual(result.duration, .1)
        self.assertEqual(result.duty, .1)
        self.assertEqual(calculate_burst(13000, 1, "INT", duration_ms=100).cycles, 1300)

    def test_integer_cycle_rounding_is_reflected_in_actual_duration(self):
        result = calculate_burst(1000, 1, "INT", duration_ms=1.5)
        self.assertEqual(result.cycles, 2)
        self.assertEqual(result.duration, .002)
        self.assertEqual(calculate_burst(1000, 1, "INT", duration_ms=1.4).duration, .001)
        self.assertEqual(calculate_burst(1000, 1, "INT", cycles=25).duration, .025)

    def test_internal_period_includes_hardware_rearming_gap(self):
        for period in (.09, .1, .1000005, 0, "nan", "inf"):
            with self.subTest(period=period), self.assertRaises(ValueError):
                calculate_burst(1000, period, "INT", duration_ms=100)
        self.assertEqual(calculate_burst(1000, .100001, "INT", duration_ms=100).cycles, 100)

    def test_external_or_manual_does_not_claim_repetition_or_duty(self):
        for source in ("EXT", "MAN"):
            result = calculate_burst(1000, "not used", source, duration_ms=100)
            self.assertEqual(result.cycles, 100)
            self.assertIsNone(result.period)
            self.assertIsNone(result.duty)

    def test_invalid_or_out_of_range_values(self):
        for arguments in ((0, 100), ("nan", 100), (1000, 0), (1000, .5), (1000, "nan"), (1000, "inf")):
            with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                calculate_burst(arguments[0], 1, "INT", duration_ms=arguments[1])
        for source, count in (("INT", 500001), ("EXT", 1000001), ("MAN", 1.5)):
            with self.assertRaises(ValueError):
                calculate_burst(1e6, 10, source, cycles=count)
        self.assertEqual(calculate_burst(1e6, 10, "INT", cycles=500000).cycles, 500000)
        self.assertEqual(calculate_burst(1e6, None, "EXT", cycles=1000000).cycles, 1000000)


class BurstProgrammingTests(unittest.TestCase):
    def setUp(self):
        self.connection = Simulator()
        self.writes = []
        original = self.connection.write
        self.connection.write = lambda command: (self.writes.append(command), original(command))[-1]
        self.driver = DG4202(self.connection, lambda _: None)
        self.values = {"BURS:TRIG:SOUR": "INT", "BURS:NCYC": "100", "BURS:INT:PER": "1"}

    def test_round_trip_on_both_channels_without_enabling_output(self):
        for channel in (1, 2):
            _, states = self.driver.apply_mode(channel, "BURS", self.values, expected_frequency=1000)
            state = states[channel]
            self.assertEqual(float(state.burst_cycles) / float(state.frequency), .1)
            self.assertEqual(float(state.burst_period), 1)
            self.assertFalse(state.enabled)

    def test_changed_frequency_and_bad_period_fail_before_any_write(self):
        self.connection.channels[1]["FREQ"] = "2000"
        with self.assertRaisesRegex(InstrumentError, "频率已变化"):
            self.driver.apply_mode(1, "BURS", self.values, expected_frequency=1000)
        self.assertFalse(self.writes)
        with self.assertRaises(ValueError):
            self.driver.apply_mode(1, "BURS", dict(self.values, **{"BURS:INT:PER": ".04"}))
        self.assertFalse(self.writes)

    def test_readback_clamping_is_not_reported_as_success(self):
        query = self.connection.query
        self.connection.query = lambda command: "2" if command == ":SOUR1:BURS:INT:PER?" else query(command)
        with self.assertRaisesRegex(InstrumentError, "时序与仪器回读不一致"):
            self.driver.apply_mode(1, "BURS", self.values)
        self.assertFalse(self.driver.output(1))

    def test_manual_trigger_does_not_write_internal_period(self):
        self.driver.apply_mode(1, "BURS", dict(self.values, **{"BURS:TRIG:SOUR": "MAN", "BURS:INT:PER": "unused"}))
        self.assertFalse(any(command.startswith(":SOUR1:BURS:INT:PER ") for command in self.writes))


if __name__ == "__main__":
    unittest.main()
