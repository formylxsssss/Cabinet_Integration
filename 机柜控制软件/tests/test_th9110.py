"""TH9110 tests deliberately use only documented commands and simulated outputs."""

from copy import deepcopy
from collections import deque
import unittest
from unittest.mock import Mock, patch

from instrument_control.th9110 import ActionCancelled, FIELDS, StepSettings, TH9110, parse_results
from instrument_control.th9110_transport import THLineTransport, THSerial, THVisa
from instrument_control.safety_simulator import SafetySimulator
from instrument_control.visa_usb import CommunicationError


def settings(kind="AC", step=1, **changes):
    values = {field.key: float(field.default) for field in FIELDS[kind]}
    values.update(changes)
    return StepSettings(step, kind, values)


class ParameterTests(unittest.TestCase):
    def test_voltage_dependent_current_limits(self):
        for spec in (settings(VOLT=4000, UPPC=120), settings(VOLT=5000, UPPC=100),
                     settings("DC", VOLT=1499, UPPC=20), settings("DC", VOLT=1500, UPPC=25)):
            spec.validate()
        for spec in (settings(VOLT=4001, UPPC=100.001), settings("DC", VOLT=1499, UPPC=20.0001)):
            with self.assertRaisesRegex(ValueError, "电流上限"):
                spec.validate()

    def test_resolution_and_time_rules(self):
        for spec in (settings(TTIM=0), settings(TTIM=.3), settings("DC", UPPC=.0001),
                     settings("IR", UPPR=0, LOWR=50000)):
            spec.validate()
        for spec in (settings(TTIM=.1), settings(VOLT=float("nan")), settings(LOWC=2, UPPC=1),
                     settings("DC", UPPC=.00001), settings("IR", UPPR=10, LOWR=20),
                     settings(FREQ=55), settings("IR", LOWR=.01)):
            with self.assertRaises(ValueError):
                spec.validate()


class SafetyDriverTests(unittest.TestCase):
    def setUp(self):
        self.connection = SafetySimulator()
        self.log = []
        self.driver = TH9110(self.connection, self.log.append)
        self.driver.identify()
        self.driver.initialize()

    def test_connect_never_starts_or_modifies_step_parameters(self):
        self.assertFalse(self.driver.active)
        self.assertNotIn("FUNC:START", self.connection.commands)
        self.assertEqual(self.connection.values["FETC:AUTO"], "OFF")
        self.assertFalse(any(command.startswith("FUNC:SOUR:") for command in self.connection.commands))

    def test_wrong_instrument_rejected(self):
        self.connection.query = lambda _: "Tonghui,TH9111,Ver1.05"
        with self.assertRaises(CommunicationError):
            self.driver.identify()

    def test_apply_all_supported_families_preserves_other_steps(self):
        for step, kind in enumerate(("AC", "DC", "IR"), 1):
            with self.subTest(kind=kind):
                before = deepcopy(self.connection.steps)
                spec = settings(kind, step, VOLT=1000)
                self.assertEqual(self.driver.apply(spec), spec)
                for key in before:
                    if key != (step, kind):
                        self.assertEqual(self.connection.steps[key], before[key])
        forbidden = ("CAL ", "*OPC?", "SYST:ERR?", "GFI", ":NEW", ":DEL")
        self.assertFalse(any(token in command for token in forbidden for command in self.connection.commands))
        self.assertNotIn("FUNC:START", self.connection.commands)

    def test_current_limits_adjust_before_lowering_voltage(self):
        self.connection.steps[(2, "DC")].update(VOLT=2000, UPPC=25, LOWC=24)
        self.driver.apply(settings("DC", 2, VOLT=500, UPPC=10, LOWC=1))
        commands = self.connection.commands
        self.assertLess(commands.index("FUNC:SOUR:STEP 2:DC:UPPC 10"), commands.index("FUNC:SOUR:STEP 2:DC:VOLT 500"))

    def test_clamped_readback_aborts_without_start(self):
        original = self.connection.write

        def clamp(command):
            original(command)
            if command == "FUNC:SOUR:STEP 1:AC:VOLT 1000":
                self.connection.steps[(1, "AC")]["VOLT"] = 998

        self.connection.write = clamp
        with self.assertRaisesRegex(CommunicationError, "回读不一致"):
            self.driver.apply(settings(VOLT=1000))
        self.assertIsNone(self.driver.confirmed)
        self.assertNotIn("FUNC:START", self.connection.commands)

    def test_start_rechecks_settings_and_never_infers_overall_completion(self):
        confirmed = self.driver.read_step(1, "AC")
        self.connection.steps[(1, "AC")]["VOLT"] = 1000
        with self.assertRaisesRegex(ValueError, "参数已变化"):
            self.driver.start(confirmed)
        self.assertNotIn("FUNC:START", self.connection.commands)
        confirmed = self.driver.read_step(1, "AC")
        self.driver.start(confirmed)
        commands = list(self.connection.commands)
        rows = self.driver.receive() + self.driver.receive() + self.driver.receive()
        self.assertEqual(len(rows), 3)
        self.assertTrue(self.driver.active)
        self.assertFalse(self.connection.running)
        self.assertEqual(commands, self.connection.commands)
        self.assertEqual(self.connection.values["SYST:MEA:TRGMODE"], "2")
        self.assertEqual(self.connection.values["SYST:MEA:MEAMODE"], "0")
        self.driver.stop()
        self.assertFalse(self.driver.active)

    def test_error_after_start_preserves_possible_active_state(self):
        confirmed = self.driver.read_step(1, "AC")
        original = self.connection.write

        def failed_fetch(command):
            if command == "FETC?":
                raise CommunicationError("link interrupted")
            original(command)

        self.connection.write = failed_fetch
        with self.assertRaises(CommunicationError):
            self.driver.start(confirmed)
        self.assertTrue(self.driver.active)
        self.assertEqual(self.connection.commands.count("FUNC:START"), 1)
        self.driver.stop()
        self.assertFalse(self.driver.active)

    def test_cancelled_action_never_starts_test(self):
        self.driver.cancel_requested.set()
        with self.assertRaises(ActionCancelled):
            self.driver.start(settings())
        self.assertNotIn("FUNC:START", self.connection.commands)

    def test_missing_or_revoked_confirmation_never_starts_test(self):
        for confirmed in (None, settings()):
            with self.assertRaisesRegex(ValueError, "有效确认"):
                self.driver.start(confirmed)
        previous = self.driver.read_step(1, "AC")
        self.driver.file_action("LOAD", "DEMO_IR")
        with self.assertRaisesRegex(ValueError, "有效确认"):
            self.driver.start(previous)
        self.assertNotIn("FUNC:START", self.connection.commands)

    def test_program_files_are_internal_and_no_ambiguous_bulk_commands(self):
        self.driver.file_action("LOAD", "DEMO_IR")
        self.assertEqual(set(self.connection.steps), {(1, "IR")})
        self.driver.file_action("SAVE", "COPY_IR")
        self.assertIn("COPY_IR", self.connection.files)
        for filename in ("", "a\nFUNC:START", "a;FUNC:START", "C:/test/file"):
            with self.assertRaises(ValueError):
                self.driver.file_action("SAVE", filename)

    def test_unknown_data_kept_without_pass_and_ir_unit_not_invented(self):
        self.connection.read_results = lambda: ["STEP 1:AC,1.000,1.000e-3,PASS;BAD FRAME;STEP 2:IR,0.500,100,PASS;"]
        rows = self.driver.receive()
        self.assertEqual(rows[0].display_measurement, "1 mA")
        self.assertEqual(rows[1].conclusion, "未解析")
        self.assertIsNone(rows[1].voltage_kv)
        self.assertEqual(rows[2].display_measurement, "100（原始读数）")

    def test_close_always_releases_transport_even_if_stop_fails(self):
        self.connection.write = lambda _: (_ for _ in ()).throw(CommunicationError("link lost"))
        with self.assertRaises(CommunicationError):
            self.driver.close()
        self.assertTrue(self.connection.closed)


class LineTransportTests(unittest.TestCase):
    def test_query_routes_prior_step_reports_and_preserves_partial_line(self):
        class Fake(THLineTransport):
            def __init__(self):
                super().__init__()
                self.incoming = deque(b"STEP 1:AC,1,0.001,PASS;\nTonghui,TH9110,Ver1.05\n")
                self.sent = []

            def read_byte(self, wait):
                return bytes([self.incoming.popleft()]) if self.incoming else b""

            def send(self, data, echo=True):
                self.sent.append(data)

        transport = Fake()
        self.assertEqual(transport.query("*IDN?"), "Tonghui,TH9110,Ver1.05")
        self.assertEqual(transport.sent, [b"*IDN?\n"])
        self.assertEqual(len(transport.results), 1)
        transport.incoming.extend(b"STEP 2:DC,1.5")
        self.assertIsNone(transport.read_line(.001))
        transport.incoming.extend(b",.0001,FAIL;\n")
        self.assertEqual(transport.read_line(.01), "STEP 2:DC,1.5,.0001,FAIL;")

    def test_rs232_sends_next_character_only_after_matching_echo(self):
        class EchoPort:
            timeout = .03

            def __init__(self):
                self.incoming = deque()
                self.sent = []

            def write(self, data):
                if self.incoming:
                    raise AssertionError("sent before echo consumed")
                self.sent.append(data)
                self.incoming.extend(data)
                return len(data)

            def read(self, count):
                return bytes([self.incoming.popleft()]) if self.incoming else b""

        transport = THSerial.__new__(THSerial)
        THLineTransport.__init__(transport)
        transport.character_echo = True
        transport.port = EchoPort()
        transport.write("*STOP")
        self.assertEqual(transport.port.sent, [bytes([b]) for b in b"*STOP\n"])
        transport.failed = True
        with self.assertRaises(CommunicationError):
            transport.write("FUNC:START")
        transport.write("*STOP")
        self.assertEqual(transport.port.sent[-1], b"*STOP\n")


class UsbTransportTests(unittest.TestCase):
    def connection(self, frames):
        device = Mock()
        device.read_raw.side_effect = frames
        device.write_raw.side_effect = len
        with patch("instrument_control.th9110_transport.resource_manager") as manager:
            manager.return_value.open_resource.return_value = device
            transport = THVisa("USB0::0x0471::0x2827::TEST::INSTR")
        self.addCleanup(transport.close)
        return transport, device

    def test_identification_uses_one_whole_usb_read_and_no_one_byte_requests(self):
        transport, device = self.connection([b"Tonghui,TH9110,Ver 1.43\n"])
        driver = TH9110(transport, lambda _: None)
        self.assertEqual(driver.identify(), ("TH9110", "Ver 1.43"))
        device.read_raw.assert_called_once_with(size=64 * 1024)
        device.read_bytes.assert_not_called()
        device.write_raw.assert_called_once_with(b"*IDN?\n")
        self.assertIsNone(transport.query_deadline)

    def test_result_line_and_query_reply_in_one_usb_message_are_both_preserved(self):
        transport, device = self.connection([b"STEP 1:AC,1,.001,PASS;\nTonghui,TH9110,Ver 1.43\n"])
        self.assertEqual(transport.query("*IDN?"), "Tonghui,TH9110,Ver 1.43")
        self.assertEqual(list(transport.results), ["STEP 1:AC,1,.001,PASS;"])
        device.read_raw.assert_called_once()

    def test_line_split_across_usb_messages_is_reassembled(self):
        transport, device = self.connection([b"Tonghui,TH91", b"10,Ver 1.43\n"])
        self.assertEqual(transport.query("*IDN?"), "Tonghui,TH9110,Ver 1.43")
        self.assertEqual(device.read_raw.call_count, 2)

    def test_two_usb_result_lines_do_not_trigger_one_transfer_per_character(self):
        transport, device = self.connection([b"STEP 1:AC,1,.001,PASS;\nSTEP 2:DC,2,.002,FAIL;\n"])
        self.assertIn("STEP 1:", transport.read_line(.05))
        self.assertIn("STEP 2:", transport.read_line(.05))
        device.read_raw.assert_called_once()
        self.assertLessEqual(device.timeout, 30)

    def test_query_waits_for_full_reply_instead_of_using_30ms_polls(self):
        transport, device = self.connection([b"Tonghui,TH9110,Ver 1.43\n"])
        transport.query("*IDN?")
        self.assertGreaterEqual(device.timeout, 1000)
        self.assertLessEqual(device.timeout, 2000)

    def test_protocol_error_invalidates_session_without_automatic_command_replay(self):
        from pyvisa.errors import VisaIOError
        transport, device = self.connection([VisaIOError(-1073807305)])
        with self.assertRaisesRegex(CommunicationError, "USB 读取失败"):
            transport.query("*IDN?")
        self.assertTrue(transport.failed)
        self.assertIsNone(transport.query_deadline)
        with self.assertRaisesRegex(CommunicationError, "通信已失步"):
            transport.query("*IDN?")
        device.write_raw.assert_called_once_with(b"*IDN?\n")

    def test_serial_open_error_explains_usb_mode_instead_of_suggesting_rs232_echo(self):
        import serial
        with patch("serial.Serial", side_effect=serial.SerialException("Cannot configure port: WinError 31")):
            with self.assertRaisesRegex(CommunicationError, "USBCDC"):
                THSerial("COM9", character_echo=False)


if __name__ == "__main__":
    unittest.main()
