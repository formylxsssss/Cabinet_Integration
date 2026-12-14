"""DP711 settings, readback and serial framing without an attached power supply."""

from dataclasses import replace
import unittest
from unittest.mock import patch

from instrument_control.dp711 import DP711, PowerSettings, PowerSystemSettings
from instrument_control.power_simulator import PowerSimulator
from instrument_control.serial_scpi import SerialSCPI
from instrument_control.visa_usb import CommunicationError


class DP711Tests(unittest.TestCase):
    def setUp(self):
        self.connection = PowerSimulator()
        self.driver = DP711(self.connection, lambda _: None)
        self.driver.identify()
        self.settings = PowerSettings(5, .1, 6, .2, True, True)

    def test_identify_read_never_modify_settings_or_output(self):
        self.connection.output = True
        before = self.connection.settings
        state = self.driver.read()
        self.assertTrue(state.output)
        self.assertEqual(state.settings, before)
        self.assertTrue(all("?" in command for command in self.connection.commands))

    def test_enable_requires_a_confirmed_off_state(self):
        self.connection.commands.clear()
        with self.assertRaisesRegex(ValueError, "确认输出关闭"):
            self.driver.enable(None)
        self.assertEqual(self.connection.commands, [])
        on_state = replace(self.driver.read(), output=True)
        self.connection.commands.clear()
        with self.assertRaises(ValueError):
            self.driver.enable(on_state)
        self.assertEqual(self.connection.commands, [])

    def test_wrong_model_rejected_without_write(self):
        self.connection.query = lambda command: "RIGOL TECHNOLOGIES,DP712,SERIAL,1.0"
        with self.assertRaisesRegex(CommunicationError, "不是 RIGOL DP711"):
            self.driver.identify()

    def test_apply_verify_enable_measure_disable(self):
        self.connection.output = True
        state = self.driver.apply(self.settings)
        self.assertFalse(state.output)
        self.assertEqual(state.settings, self.settings)
        state = self.driver.enable(state)
        self.assertTrue(state.output)
        self.assertEqual((state.voltage, state.current, state.power, state.mode), (5, .05, .25, "CV"))
        self.assertFalse(self.driver.disable().output)
        self.assertNotIn("*OPC?", self.connection.commands)

    def test_invalid_value_resolution_or_ovp_is_rejected_before_writes(self):
        for settings in (replace(self.settings, voltage=32.01), replace(self.settings, current=5.31),
                         replace(self.settings, voltage=float("nan")), replace(self.settings, ocp=float("inf")),
                         replace(self.settings, voltage=5.001), replace(self.settings, ovp=4),
                         replace(self.settings, ocp=.001)):
            self.connection.commands.clear()
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                self.driver.apply(settings)
            self.assertEqual(self.connection.commands, [])

    def test_hires_is_detected_and_uses_millivolt_steps(self):
        connection = PowerSimulator(hires=True)
        driver = DP711(connection, lambda _: None)
        driver.identify()
        self.assertTrue(driver.hires)
        requested = replace(self.settings, voltage=5.001, current=.101, ovp=6.001, ocp=.201)
        self.assertEqual(driver.apply(requested).settings, requested)

    def test_panel_changed_settings_block_enable_but_measurement_noise_does_not(self):
        confirmed = self.driver.apply(self.settings)
        self.connection.settings = replace(self.settings, voltage=6)
        with self.assertRaisesRegex(CommunicationError, "设置已变化"):
            self.driver.enable(confirmed)
        self.assertFalse(self.connection.output)

    def test_latched_protection_blocks_enable_and_clear_keeps_output_off(self):
        confirmed = self.driver.apply(self.settings)
        self.connection.ocp_tripped = True
        with self.assertRaises(CommunicationError):
            self.driver.enable(confirmed)
        state = self.driver.clear_protection()
        self.assertFalse(state.output)
        self.assertFalse(state.ocp_tripped)

    def test_clamped_setting_never_reports_apply_success(self):
        original_write = self.connection.write

        def clamp(command):
            original_write(command)
            if command.startswith(":APPL "):
                self.connection.settings = replace(self.connection.settings, voltage=4)

        self.connection.write = clamp
        with self.assertRaisesRegex(CommunicationError, "回读不一致"):
            self.driver.apply(self.settings)
        self.assertFalse(self.connection.output)

    def test_timer_requires_explicit_stop_and_disabled_output(self):
        self.connection = PowerSimulator(timer=True)
        self.driver = DP711(self.connection, lambda _: None)
        self.driver.identify()
        self.connection.timer_on = True
        self.connection.output = True
        with self.assertRaisesRegex(ValueError, "定时输出正在运行"):
            self.driver.apply(self.settings)
        self.assertTrue(self.connection.output)
        state = self.driver.disable()
        self.assertFalse(state.timer_on)
        self.assertFalse(state.output)

    def test_memory_roundtrip_and_recall_finishes_with_output_off(self):
        self.driver.apply(self.settings)
        self.connection.output = True
        empty = self.driver.read_memory_slot("RSF", 3)
        saved = self.driver.store_memory(empty)
        self.assertTrue(saved.valid)
        self.assertTrue(self.connection.output)  # Saving must not interrupt a load.
        self.driver.apply(replace(self.settings, voltage=4))
        restored = self.driver.load_memory(saved)
        self.assertEqual(restored.settings, self.settings)
        self.assertFalse(restored.output)
        self.assertFalse(self.connection.output)
        commands = self.connection.commands
        recall = commands.index(":MEM:LOAD RSF,3")
        self.assertIn(":OUTP CH1,OFF", commands[:recall])
        self.assertIn(":OUTP CH1,OFF", commands[recall + 1:])

    def test_memory_recall_waits_for_each_write_before_next_command(self):
        connection = PowerSimulator(timer=True)
        driver = DP711(connection, lambda _: None)
        driver.identify()
        saved = driver.store_memory(driver.read_memory_slot("RSF", 1))
        connection.commands.clear()
        driver.load_memory(saved)
        commands = connection.commands
        recall = commands.index(":MEM:LOAD RSF,1")
        self.assertEqual(commands[recall + 1], ":SYST:ERR?")
        timer = commands.index(":TIME OFF", recall + 1)
        self.assertEqual(commands[timer + 1], ":SYST:ERR?")
        self.assertEqual(commands[timer + 2], ":OUTP CH1,OFF")
        self.assertEqual(commands[timer + 3], ":SYST:ERR?")

    def test_rejected_recall_stops_sequence_and_identifies_the_failed_command(self):
        saved = self.driver.store_memory(self.driver.read_memory_slot("RSF", 1))
        original = self.connection.write
        def reject(command):
            original(command)
            if command.startswith(":MEM:LOAD "):
                self.connection.errors.append('-222,"Data out of range"')
        self.connection.write = reject
        self.connection.commands.clear()
        with self.assertRaisesRegex(CommunicationError, ":MEM:LOAD RSF,1"):
            self.driver.load_memory(saved)
        commands = self.connection.commands
        recall = commands.index(":MEM:LOAD RSF,1")
        self.assertTrue(all("?" in command for command in commands[recall + 1:]))

    def test_locked_memory_can_recall_but_cannot_overwrite_or_delete(self):
        saved = self.driver.store_memory(self.driver.read_memory_slot("RSF", 1))
        locked = self.driver.lock_memory(saved, True)
        for operation in (self.driver.store_memory, self.driver.delete_memory):
            self.connection.commands.clear()
            with self.assertRaisesRegex(ValueError, "已锁定"):
                operation(locked)
            self.assertTrue(all("?" in c for c in self.connection.commands))
        self.assertFalse(self.driver.load_memory(locked).output)
        unlocked = self.driver.lock_memory(locked, False)
        self.assertFalse(self.driver.delete_memory(unlocked).valid)

    def test_changed_memory_state_is_rejected_before_mutation(self):
        empty = self.driver.read_memory_slot("RSF", 1)
        self.driver.store_memory(empty)
        self.connection.commands.clear()
        with self.assertRaisesRegex(CommunicationError, "状态已变化"):
            self.driver.store_memory(empty)
        self.assertTrue(all("?" in c for c in self.connection.commands))

    def test_empty_memory_never_queries_lock_or_recalls(self):
        empty = self.driver.read_memory_slot("RSF", 2)
        self.assertNotIn(":MEM:LOCK? RSF,2", self.connection.commands)
        self.connection.commands.clear()
        with self.assertRaisesRegex(ValueError, "没有文件"):
            self.driver.load_memory(empty)
        self.assertTrue(all("?" in c for c in self.connection.commands))

    def test_memory_boundaries_and_timer_option_checked_before_io(self):
        for kind, position in (("RSF", 0), ("RSF", 11), ("RTF", 3), ("RTF", 1),
                               ("OTHER", 1), ("RSF", True), ("RSF", 1.0)):
            self.connection.commands.clear()
            with self.subTest(kind=kind, position=position), self.assertRaises(ValueError):
                self.driver.read_memory_slot(kind, position)
            self.assertEqual(self.connection.commands, [])
        self.assertEqual(len(self.driver.read_memory()), 10)
        connection = PowerSimulator(timer=True)
        driver = DP711(connection, lambda _: None)
        driver.identify()
        self.assertEqual(len(driver.read_memory()), 12)
        saved = driver.store_memory(driver.read_memory_slot("RTF", 2))
        connection.output = True
        connection.timer_on = True
        state = driver.load_memory(saved)
        self.assertFalse(state.output)
        self.assertFalse(state.timer_on)

    def test_memory_save_does_not_claim_success_when_instrument_rejects_it(self):
        empty = self.driver.read_memory_slot("RSF", 1)
        original = self.connection.write

        def reject(command):
            if command.startswith(":MEM:STOR"):
                self.connection.errors.append('-200,"Execution error"')
            else:
                original(command)
        self.connection.write = reject
        with self.assertRaisesRegex(CommunicationError, "Execution error"):
            self.driver.store_memory(empty)

    def test_recall_reports_failure_if_output_does_not_turn_off(self):
        self.connection.output = True
        saved = self.driver.store_memory(self.driver.read_memory_slot("RSF", 1))
        self.connection.output = False
        original = self.connection.write

        def stuck_output(command):
            if command != ":OUTP CH1,OFF":
                original(command)
        self.connection.write = stuck_output
        with self.assertRaisesRegex(CommunicationError, "输出未确认关闭"):
            self.driver.load_memory(saved)

    def test_system_read_apply_does_not_touch_output_or_channel_settings(self):
        self.connection.output = True
        original = self.driver.read()
        self.connection.commands.clear()
        self.driver.read_system()
        self.assertTrue(all("?" in c for c in self.connection.commands))
        requested = PowerSystemSettings("LAST", False, True, 72)
        self.assertEqual(self.driver.apply_system(requested), requested)
        self.assertEqual(self.driver.read(), original)
        self.assertFalse(any(c.startswith(":OUTP ") for c in self.connection.commands))

    def test_bad_system_values_never_write(self):
        for requested in (PowerSystemSettings("INVALID", True, False, 50),
                          PowerSystemSettings("DEFAULT", True, False, 0),
                          PowerSystemSettings("DEFAULT", True, False, 101),
                          PowerSystemSettings("DEFAULT", True, False, 1.5)):
            self.connection.commands.clear()
            with self.assertRaises(ValueError):
                self.driver.apply_system(requested)
            self.assertEqual(self.connection.commands, [])


class SerialFramingTests(unittest.TestCase):
    def test_adjacent_commands_are_paced_for_dp711_uart_parser(self):
        transport = self.transport([])
        with patch("instrument_control.serial_scpi.monotonic", side_effect=[1, 1.02, 1.12]), patch("instrument_control.serial_scpi.sleep") as pause:
            transport.write(":TIME OFF")
            transport.write(":SYST:ERR?")
        self.assertAlmostEqual(pause.call_args.args[0], .08)
        self.assertEqual(transport.port.sent, [b":TIME OFF\n", b":SYST:ERR?\n"])

    def transport(self, chunks):
        class Port:
            def __init__(self):
                self.chunks = list(chunks)
                self.sent = []

            def write(self, data):
                self.sent.append(data)
                return len(data)

            def read_until(self, *args, **kwargs):
                return self.chunks.pop(0) if self.chunks else b""

        transport = SerialSCPI.__new__(SerialSCPI)
        transport.port = Port()
        transport.failed = False
        return transport

    def test_fragmented_reply_and_lf_termination(self):
        transport = self.transport([b"5.0,", b"0.10\r\n"])
        self.assertEqual(transport.query(":APPL? CH1"), "5.0,0.10")
        self.assertEqual(transport.port.sent, [b":APPL? CH1\n"])

    def test_timeout_poisoned_session_cannot_reuse_late_reply(self):
        transport = self.transport([b"incomplete"])
        with patch("instrument_control.serial_scpi.monotonic", side_effect=[0, 0, 4]):
            with self.assertRaises(CommunicationError):
                transport.query("*IDN?")
        self.assertTrue(transport.failed)
        with self.assertRaisesRegex(CommunicationError, "失步"):
            transport.write(":OUTP CH1,ON")
        self.assertEqual(transport.port.sent, [b"*IDN?\n"])


if __name__ == "__main__":
    unittest.main()
