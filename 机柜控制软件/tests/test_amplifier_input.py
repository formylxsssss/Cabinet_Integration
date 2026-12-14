from dataclasses import replace
import math
import unittest
from unittest.mock import patch

from instrument_control.amplifier_input import estimate_input
from instrument_control.ata_l2b import ATAL2B, AmplifierSettings, AmplifierSimulator
from instrument_control.dg4202 import ChannelState
from instrument_control.visa_usb import CommunicationError


class InputCalculationTests(unittest.TestCase):
    def setUp(self):
        self.source = ChannelState("SIN", "1000", "1", "0", "0", "10000", "VPP", True)
        self.amp = AmplifierSettings("连续", "低频 40 Hz～20 kHz", 150, "100")

    def test_sine_voltage_and_monitor_calculation(self):
        result = estimate_input(self.source, self.amp)
        self.assertFalse(result.blockers)
        self.assertEqual(result.voltage_gain, 150)
        self.assertEqual(result.output_vpp, 150)
        self.assertAlmostEqual(result.output_rms, 150 / math.sqrt(8))
        self.assertEqual(result.monitor_vpp, 1.5)
        self.assertAlmostEqual(result.monitor_rms, 1.5 / math.sqrt(8))

    def test_full_scale_boundary_and_overdrive(self):
        good = estimate_input(replace(self.source, amplitude=str(math.sqrt(8))), self.amp)
        self.assertFalse(good.blockers)
        self.assertAlmostEqual(good.output_rms, 150)
        bad = estimate_input(replace(self.source, amplitude="5"), self.amp)
        self.assertTrue(any("超过 1 Vrms" in x for x in bad.blockers))
        self.assertTrue(any("超过所选电压档位" in x for x in bad.blockers))
        self.assertGreater(bad.output_rms, 150)

    def test_low_amplifier_gain_does_not_waive_input_limit(self):
        self.assertTrue(estimate_input(replace(self.source, amplitude="5"), replace(self.amp, gain="0")).blockers)

    def test_rms_units_and_half_gain(self):
        result = estimate_input(replace(self.source, amplitude="1", unit="VRMS"), replace(self.amp, gain="50"))
        self.assertFalse(result.blockers)
        self.assertAlmostEqual(result.input_vpp, math.sqrt(8))
        self.assertEqual(result.output_rms, 75)
        self.assertEqual(result.monitor_rms, .75)

    def test_dbm_uses_matching_load(self):
        result = estimate_input(replace(self.source, amplitude="-10", unit="DBM"), self.amp)
        self.assertAlmostEqual(result.input_rms, 1)
        self.assertFalse(result.blockers)

    def test_square_and_ramp_rms(self):
        square = estimate_input(replace(self.source, wave="SQU", shape_percent="50"), self.amp)
        self.assertEqual(square.input_rms, .5)
        ramp = estimate_input(replace(self.source, wave="RAMP"), self.amp)
        self.assertAlmostEqual(ramp.input_rms, 1 / math.sqrt(12))

    def test_unknown_or_invalid_settings_never_pass(self):
        for source in (replace(self.source, wave="USER"), replace(self.source, wave="NOIS"),
                       replace(self.source, offset=".1"), replace(self.source, load="50"),
                       replace(self.source, mode="MOD"), replace(self.source, mode="SWE"),
                       replace(self.source, frequency="30000"), replace(self.source, amplitude="nan"),
                       replace(self.source, wave="SQU", shape_percent="20")):
            with self.subTest(source=source):
                self.assertTrue(estimate_input(source, self.amp).blockers)

    def test_burst_window_and_long_pulse_limit(self):
        source = replace(self.source, mode="BURS", burst_cycles="100", burst_period="1", burst_source="INT", burst_phase="0")
        amp = replace(self.amp, mode="脉冲")
        result = estimate_input(source, amp)
        self.assertFalse(result.blockers)
        self.assertAlmostEqual(result.burst_seconds, .1)
        self.assertAlmostEqual(result.duty, .1)
        for bad in (self.source, replace(source, burst_source="EXT"), replace(source, burst_phase="90"), replace(source, burst_phase=None),
                    replace(source, burst_cycles="1000", burst_period="10"),
                    replace(source, burst_cycles="100", burst_period=".5")):
            self.assertTrue(estimate_input(bad, amp).blockers)

    def test_source_off_is_labelled_as_potential_output(self):
        result = estimate_input(replace(self.source, enabled=False), self.amp)
        self.assertFalse(result.blockers)
        self.assertTrue(any("当前输出关闭" in x for x in result.notes))

    def test_enable_requires_matching_fresh_input_assessment(self):
        transport = AmplifierSimulator()
        driver = ATAL2B(transport, lambda _: None)
        driver.take_control(True)
        driver.apply(self.amp)
        before = list(transport.commands)
        with self.assertRaisesRegex(CommunicationError, "缺少"):
            driver.enable(self.amp)
        bad = estimate_input(replace(self.source, amplitude="5"), self.amp)
        with self.assertRaises(CommunicationError):
            driver.enable(self.amp, bad)
        good = estimate_input(self.source, self.amp)
        with patch("instrument_control.ata_l2b.monotonic", return_value=good.checked_at + 6):
            with self.assertRaises(CommunicationError): driver.enable(self.amp, good)
        self.assertEqual(transport.commands, before)
        driver.enable(self.amp, good)
        self.assertEqual(transport.commands[-1], "ATA,OUTPUT,ON;")

    def test_external_input_is_explicit_and_does_not_claim_a_pass(self):
        transport = AmplifierSimulator()
        logs = []
        driver = ATAL2B(transport, logs.append)
        driver.take_control(True)
        driver.apply(self.amp)
        before = list(transport.commands)
        with self.assertRaises(CommunicationError):
            driver.enable(self.amp, external_input=False)
        with self.assertRaises(CommunicationError):
            driver.enable(self.amp, estimate_input(self.source, self.amp), external_input=True)
        self.assertEqual(transport.commands, before)
        driver.enable(self.amp, external_input=True)
        self.assertEqual(transport.commands[-1], "ATA,OUTPUT,ON;")
        self.assertTrue(any("外部输入未校验" in line for line in logs))

    def test_external_input_preserves_amplifier_sequence_guards(self):
        transport = AmplifierSimulator()
        driver = ATAL2B(transport, lambda _: None)
        before = list(transport.commands)
        with self.assertRaises(CommunicationError):
            driver.enable(self.amp, external_input=True)
        self.assertEqual(transport.commands, before)
        driver.take_control(True)
        driver.apply(self.amp)
        before = list(transport.commands)
        with self.assertRaises(CommunicationError):
            driver.enable(replace(self.amp, gain="50"), external_input=True)
        self.assertEqual(transport.commands, before)
        driver.output = None
        with self.assertRaises(CommunicationError):
            driver.enable(self.amp, external_input=True)
        self.assertEqual(transport.commands, before)


if __name__ == "__main__": unittest.main()
