"""Exercise real ATA-L2B response patterns without enabling physical output."""

import unittest
from unittest.mock import patch

from instrument_control.ata_l2b import (ATAL2B, AmplifierSettings, AmplifierSimulator,
                                      RejectedCommand, SerialTransport)
from instrument_control.visa_usb import CommunicationError


class AmplifierResponseTests(unittest.TestCase):
    def transport(self, chunks, stale=()):
        class Port:
            def __init__(self):
                self.incoming = list(stale)
                self.sent = []

            @property
            def in_waiting(self):
                return len(self.incoming[0] or b"") if self.incoming else 0

            def read(self, count):
                return (self.incoming.pop(0) or b"") if self.incoming else b""

            def write(self, data):
                self.sent.append(data)
                self.incoming.extend(chunks)
                return len(data)

        transport = SerialTransport.__new__(SerialTransport)
        transport.port = Port()
        transport.failed = False
        transport.last_reply = ""
        transport.log = lambda _: None
        return transport

    def clock(self):
        # Deterministic idle periods between serial reads, avoiding real sleeps.
        tick = [0]

        def now():
            tick[0] += .025
            return tick[0]
        return patch("instrument_control.ata_l2b.monotonic", side_effect=now)

    def test_duplicate_real_errors_report_rejection_not_port_occupancy(self):
        raw = (b"\r\n//****************************//\r\n0015   \r\nATA,OUTPUT,OFF;\r\n"
               b"//****************************//\r\n\r\nSET ERROR!\r\n"
               b"This status is not supported!\r\nSET ERROR!\r\n")
        transport = self.transport([raw])
        driver = ATAL2B(transport, lambda _: None)
        driver.remote = True
        driver.takeover_verified = True
        driver.power_off_confirmed = True
        with self.clock(), self.assertRaisesRegex(RejectedCommand, "当前仪器状态不支持"):
            driver.set_output(False)
        self.assertFalse(transport.failed)
        self.assertEqual(transport.port.sent, [b"ATA,OUTPUT,OFF;\r\n"])

    def test_fragmented_echo_and_debug_tail_are_consumed(self):
        transport = self.transport([b"\r\nUSARTON\r\nSET DO", b"NE!\r\n", b"\r\nSET EMU AND PDU TH...\r\n"])
        with self.clock():
            self.assertEqual(transport.transact("USARTON"), "SET DONE!")
        self.assertIn("SET EMU AND PDU TH...", transport.last_reply)
        self.assertEqual(transport.port.incoming, [])

    def test_echo_cannot_be_mistaken_for_acknowledgement(self):
        transport = self.transport([b"echo SET DONE! in a diagnostic line\r\n"])
        with self.clock(), self.assertRaisesRegex(CommunicationError, "超时"):
            transport.transact("USARTON")
        self.assertTrue(transport.failed)

    def test_success_then_error_does_not_report_success(self):
        transport = self.transport([b"SET DONE!\r\n", b"SET ERROR!\r\n"])
        with self.clock(), self.assertRaisesRegex(CommunicationError, "相互矛盾"):
            transport.transact("USARTON")
        self.assertTrue(transport.failed)

    def test_repeated_success_is_one_result(self):
        transport = self.transport([b"SET DONE!\r\nSET DONE!\r\n"])
        with self.clock():
            self.assertEqual(transport.transact("USARTON"), "SET DONE!")

    def test_late_reply_before_transmit_is_not_used_as_current_ack(self):
        transport = self.transport([b"SET ERROR!\r\n"], stale=[b"SET DONE!\r\n"])
        with self.clock():
            self.assertEqual(transport.transact("USARTON"), "SET ERROR!")

    def test_failed_session_cannot_reuse_a_late_reply(self):
        transport = self.transport([])
        with self.clock(), self.assertRaises(CommunicationError):
            transport.transact("USARTON")
        transport.port.incoming.append(b"SET DONE!\r\n")
        with self.assertRaisesRegex(CommunicationError, "未同步"):
            transport.transact("USARTON")
        self.assertEqual(len(transport.port.sent), 1)

    def test_slow_module_setup_waits_for_completion_without_resending(self):
        transport = self.transport([b"EMU SETTING\r\nPlease Wait....\r\n"] + [None] * 50 +
                                   [b"PRCU SETTING\r\n", b"SET DONE!\r\n"])
        with self.clock():
            self.assertEqual(transport.transact("ATA,IMP,17,GAIN,0000;"), "SET DONE!")
        self.assertEqual(transport.port.sent, [b"ATA,IMP,17,GAIN,0000;\r\n"])


class AmplifierSequenceTests(unittest.TestCase):
    def setUp(self):
        self.transport = AmplifierSimulator()
        self.driver = ATAL2B(self.transport, lambda _: None)
        self.settings = AmplifierSettings("脉冲", "低频 40 Hz～20 kHz", 106, "12.3")

    def test_takeover_requires_panel_confirmation_before_any_write(self):
        with self.assertRaisesRegex(ValueError, "POWER OFF"):
            self.driver.take_control()
        self.assertEqual(self.transport.commands, [])
        self.driver.take_control(output_off_confirmed=True)
        self.assertFalse(self.driver.output)
        self.assertEqual(self.driver.output_basis, "接管前面板确认")

    def test_apply_initializes_zero_before_target_gain_and_never_enables(self):
        self.driver.take_control(output_off_confirmed=True)
        self.driver.apply(self.settings)
        self.assertEqual(self.transport.commands, ["USARTON", "ATA,IMP,17,GAIN,0000;", "ATA,GAIN,0123;"])
        self.assertEqual(self.driver.settings.gain, "12.3")
        self.assertFalse(self.driver.output)
        self.assertFalse(self.transport.output)

    def test_output_operations_are_idempotent_and_active_output_is_closed_before_range_change(self):
        self.driver.take_control(output_off_confirmed=True)
        self.driver.set_output(False)
        self.assertEqual(self.transport.commands, ["USARTON"])
        self.driver.apply(self.settings)
        self.driver.set_output(True)
        self.driver.set_output(True)
        self.assertEqual(self.transport.commands.count("ATA,OUTPUT,ON;"), 1)
        self.transport.commands.clear()
        self.driver.apply(self.settings)
        self.assertEqual(self.transport.commands, ["ATA,OUTPUT,OFF;", "ATA,IMP,17,GAIN,0000;", "ATA,GAIN,0123;"])
        self.assertFalse(self.transport.output)

    def test_unknown_output_blocks_range_changes_and_enable(self):
        self.driver.take_control(output_off_confirmed=True)
        self.driver.apply(self.settings)
        self.driver.output = None
        self.transport.commands.clear()
        for action in (lambda: self.driver.apply(self.settings), lambda: self.driver.set_output(True)):
            with self.assertRaisesRegex(CommunicationError, "输出状态未知"):
                action()
        self.assertEqual(self.transport.commands, [])

    def test_rejected_initialization_does_not_leave_previous_settings_ready_to_enable(self):
        self.driver.take_control(output_off_confirmed=True)
        self.driver.apply(self.settings)
        original = self.transport.transact
        self.transport.transact = lambda command: "SET ERROR!" if command.startswith("ATA,IMP,") else original(command)
        with self.assertRaises(RejectedCommand):
            self.driver.apply(self.settings)
        self.assertIsNone(self.driver.settings)
        with self.assertRaisesRegex(CommunicationError, "接管控制"):
            self.driver.set_output(True)

    def test_rejected_takeover_blocks_every_parameter_operation(self):
        self.transport.transact = lambda _: "SET ERROR!"
        with self.assertRaises(RejectedCommand):
            self.driver.take_control(output_off_confirmed=True)
        self.assertFalse(self.driver.takeover_verified)
        self.assertFalse(self.driver.power_off_confirmed)
        for action in (lambda: self.driver.apply(self.settings), lambda: self.driver.set_gain("0"),
                       lambda: self.driver.enable(self.settings)):
            with self.assertRaisesRegex(CommunicationError, "接管控制"):
                action()

    def test_dirty_or_changed_range_is_blocked_before_gain_and_enable_writes(self):
        from dataclasses import replace
        self.driver.take_control(output_off_confirmed=True)
        self.driver.apply(self.settings)
        before = list(self.transport.commands)
        with self.assertRaisesRegex(CommunicationError, "输入参数"):
            self.driver.enable(replace(self.settings, gain="20"))
        with self.assertRaisesRegex(CommunicationError, "档位已有修改"):
            self.driver.set_gain("0", expected=replace(self.settings, voltage=150))
        self.assertEqual(self.transport.commands, before)

    def test_condition_display_does_not_claim_a_power_off_query(self):
        checks = dict(self.driver.sequence_checks())
        self.assertIn("无查询指令", checks["POWER OFF 自动读取"])
        self.driver.take_control(output_off_confirmed=True)
        checks = dict(self.driver.sequence_checks())
        self.assertIn("人工", checks["接管前面板确认"])
        self.assertIn("SET DONE!", checks["仪器接管应答"])

    def test_closed_connection_revokes_all_sequence_confirmations(self):
        self.driver.take_control(output_off_confirmed=True)
        self.driver.apply(self.settings)
        self.driver.close()
        before = list(self.transport.commands)
        self.assertFalse(self.driver.takeover_verified)
        for action in (lambda: self.driver.apply(self.settings), lambda: self.driver.take_control(True)):
            with self.assertRaisesRegex(CommunicationError, "已关闭"):
                action()
        self.assertEqual(self.transport.commands, before)

    def test_fault_must_be_cleared_through_local_control_before_takeover(self):
        self.driver.take_control(output_off_confirmed=True)
        self.driver.invalidate("synthetic interrupted operation")
        before = list(self.transport.commands)
        with self.assertRaisesRegex(CommunicationError, "先切回面板"):
            self.driver.take_control(output_off_confirmed=True)
        self.assertEqual(self.transport.commands, before)
        self.driver.local_control()
        self.driver.take_control(output_off_confirmed=True)
        self.assertTrue(self.driver.takeover_verified)
        self.assertIsNone(self.driver.settings)

    def test_failed_session_recovery_only_returns_to_local_without_starting_output(self):
        self.driver.take_control(output_off_confirmed=True)
        self.driver.invalidate("session timeout")
        self.transport.failed = True
        reopened = []
        def reopen():
            self.transport.failed = False
            reopened.append(True)
        self.transport.reopen = reopen
        self.transport.commands.clear()
        self.driver.local_control()
        self.assertEqual(reopened, [True])
        self.assertEqual(self.transport.commands, ["USARTOFF"])
        self.assertFalse(self.driver.takeover_verified)
        self.assertFalse(self.driver.power_off_confirmed)
        self.assertIsNone(self.driver.output)

    def test_failed_output_command_invalidates_cached_output(self):
        self.driver.take_control(output_off_confirmed=True)
        self.driver.apply(self.settings)
        self.transport.transact = lambda _: "SET ERROR!"
        with self.assertRaises(RejectedCommand):
            self.driver.set_output(True)
        self.assertIsNone(self.driver.output)
        self.assertEqual(self.driver.output_basis, "")

    def test_local_control_clears_confirmation_and_duplicate_local_does_not_send(self):
        self.driver.take_control(output_off_confirmed=True)
        self.driver.apply(self.settings)
        self.driver.local_control()
        self.driver.local_control()
        self.assertEqual(self.transport.commands.count("USARTOFF"), 1)
        self.assertIsNone(self.driver.output)
        self.assertIsNone(self.driver.settings)

if __name__ == "__main__":
    unittest.main()
