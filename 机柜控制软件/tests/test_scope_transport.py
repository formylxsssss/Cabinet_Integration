from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import struct
import sys
import time
import unittest
from unittest.mock import patch

from instrument_control.scope_process import ScopeProcess
from instrument_control.scope_usb import clear_tmc, definite_block, read_tmc_message, ScopeUsbVisa
from instrument_control.visa_usb import CommunicationError


class TmcInterface:
    def __init__(self, data, maximum=None, missing_eom=False):
        self.data, self.offset, self._btag = data, 0, 0
        self.maximum, self.missing_eom = maximum, missing_eom
        self.requests = []
        self.usb_send_ep = self
        self.usb_recv_ep = self
        self.wMaxPacketSize = 512

    def write(self, request, timeout):
        self.requests.append(request)
        self.requested = struct.unpack_from("<L", request, 4)[0]
        return len(request)

    def read(self, size, timeout):
        count = min(self.requested, len(self.data) - self.offset, self.maximum or self.requested)
        chunk = self.data[self.offset:self.offset + count]
        self.offset += count
        end = self.offset == len(self.data) and not self.missing_eom
        return struct.pack("<BBBxL", 2, self._btag, self._btag ^ 255, count) + bytes([int(end), 0, 0, 0]) + chunk


class UsbFrameTests(unittest.TestCase):
    def test_large_frame_uses_large_requests_and_preserves_binary_bytes(self):
        payload = bytes(range(256)) * 1600
        interface = TmcInterface(payload)
        self.assertEqual(read_tmc_message(interface), payload)
        self.assertEqual(len(interface.requests), 7)
        self.assertEqual(struct.unpack_from("<L", interface.requests[0], 4)[0], 64 * 1024)

    def fragmented(self, payload, cuts, declared=None, extra=b"", end=True):
        interface = TmcInterface(payload)
        def write(request, timeout):
            interface.requests.append(request)
            raw = struct.pack("<BBBxL", 2, request[1], request[1] ^ 255, len(payload) if declared is None else declared)
            raw += bytes([int(end), 0, 0, 0]) + payload + extra
            boundaries = [0] + cuts + [len(raw)]
            interface.parts = [raw[a:b] for a, b in zip(boundaries, boundaries[1:]) if a < b]
            return len(request)
        interface.write = write
        interface.read = lambda size, timeout: interface.parts.pop(0) if interface.parts else b""
        return interface

    def test_one_message_split_in_header_and_payload_never_resends_request(self):
        payload = b"#6100000" + bytes(range(250)) * 400
        interface = self.fragmented(payload, [2, 9, 12, 43, 512, 4096, 65000])
        self.assertEqual(read_tmc_message(interface, binary=True), payload)
        self.assertEqual(len(interface.requests), 1)

    def test_padding_is_excluded_but_unexplained_data_is_rejected(self):
        self.assertEqual(read_tmc_message(self.fragmented(b"abc", [12], extra=b"\0")), b"abc")
        for extra in (b"junk", b"x"):
            with self.subTest(extra=extra), self.assertRaisesRegex(CommunicationError, "尾部异常"):
                read_tmc_message(self.fragmented(b"abc", [], extra=extra))

    def test_oversized_reply_requires_independent_binary_length_header(self):
        payload = b"#3100" + b"a" * 100 + b"\n"
        self.assertEqual(read_tmc_message(self.fragmented(payload, [24, 76]), chunk_size=64, binary=True), payload)
        for binary, data in ((False, payload), (True, b"*IDN?" * 30), (True, b"#3100" + b"a" * 200)):
            with self.subTest(binary=binary, data=data[:10]), self.assertRaisesRegex(CommunicationError, "声明长度与请求不符"):
                read_tmc_message(self.fragmented(data, []), chunk_size=64, binary=binary)

    def test_truncated_continuation_reports_declared_and_received_lengths(self):
        interface = self.fragmented(b"abc", [12, 13], declared=100)
        with self.assertRaisesRegex(CommunicationError, "声明 100，已收 3"):
            read_tmc_message(interface)

    def test_oversized_header_rejected_without_allocating_declared_size(self):
        with self.assertRaisesRegex(CommunicationError, "声明长度超限"):
            read_tmc_message(self.fragmented(b"x", [], declared=0xffffffff))

    def test_short_payload_without_eom_continues_with_next_tag(self):
        interface = TmcInterface(b"abcdef", maximum=3)
        self.assertEqual(read_tmc_message(interface), b"abcdef")
        self.assertEqual([request[1] for request in interface.requests], [1, 2])

    def test_missing_eom_zero_progress_and_wrong_tag_fail(self):
        with self.assertRaises(CommunicationError): read_tmc_message(TmcInterface(b"abc", missing_eom=True))
        interface = TmcInterface(b"abc")
        read = interface.read
        interface.read = lambda size, timeout: b"\x02\x00\xff" + read(size, timeout)[3:]
        with self.assertRaises(CommunicationError): read_tmc_message(interface)

    def test_total_deadline_is_not_restarted_for_every_usb_chunk(self):
        interface = TmcInterface(b"abcdef", maximum=1)
        clock = iter((0, .1, .2, .3, .4, .5, .6, .7, .8, .9, 1.0, 1.1))
        with patch("instrument_control.scope_usb.monotonic", side_effect=lambda: next(clock)):
            with self.assertRaisesRegex(CommunicationError, "整次读取"):
                read_tmc_message(interface, timeout=.5)

    def test_definite_block_has_exact_size_and_no_binary_stripping(self):
        self.assertEqual(definite_block(b"\n#14\x00\n\r\xff\r\n"), b"\x00\n\r\xff")
        for invalid in (b"#0abc", b"#25abc", b"#11ab", b"bad"):
            with self.subTest(invalid=invalid), self.assertRaises(CommunicationError): definite_block(invalid)


class ScopeProcessTests(unittest.TestCase):
    def test_actual_worker_entrypoint_handshake_without_opening_usb(self):
        connection = ScopeProcess(timeout=5)
        self.addCleanup(connection.close)
        self.assertEqual(connection.call("ping"), "scope-worker-ready")
        self.assertIsNotNone(connection.worker_pid)
        connection.close()
        connection.process.wait(timeout=2)

    def create(self):
        worker = Path(__file__).resolve().parent / "helpers/scope_rpc_stub.py"
        connection = ScopeProcess([sys.executable, "-u", str(worker)], timeout=5)
        self.addCleanup(connection.close)
        connection.open("simulator")
        return connection

    def test_rpc_queries_and_screen_without_hardware(self):
        connection = self.create()
        self.assertIn("DHO4204", connection.query("*IDN?"))
        self.assertTrue(connection.query_block(":DISP:DATA? JPG").startswith(b"\xff\xd8"))

    def test_deadline_kills_blocked_worker_and_poisoned_session_is_not_reused(self):
        connection = self.create()
        connection.timeout = .25
        start = time.monotonic()
        with self.assertRaisesRegex(CommunicationError, "超过"):
            connection.query("BLOCK")
        self.assertLess(time.monotonic() - start, 1.5)
        self.assertTrue(connection.failed)
        connection.process.wait(timeout=2)
        with self.assertRaises(CommunicationError): connection.query("*IDN?")

    def test_explicit_disconnect_cancels_inflight_read_without_waiting_for_deadline(self):
        connection = self.create()
        with ThreadPoolExecutor(max_workers=1) as worker:
            future = worker.submit(connection.query, "BLOCK")
            time.sleep(.08)
            start = time.monotonic()
            connection.close()
            self.assertLess(time.monotonic() - start, .2)
            with self.assertRaises(CommunicationError): future.result(timeout=1)
        connection.process.wait(timeout=2)

    def test_child_error_or_exit_does_not_hang(self):
        for command in ("FAIL", "EXIT"):
            connection = self.create()
            with self.assertRaises(CommunicationError): connection.query(command)
            self.assertTrue(connection.failed)
            connection.process.wait(timeout=2)


class ClearTests(unittest.TestCase):
    def interface(self, replies):
        from types import SimpleNamespace
        self.controls, self.drains, self.halts = [], [], []
        def control(*args, **kwargs):
            self.controls.append((args, kwargs))
            return replies.pop(0)
        device = SimpleNamespace(ctrl_transfer=control, clear_halt=self.halts.append)
        return SimpleNamespace(usb_dev=device, usb_intf=SimpleNamespace(bInterfaceNumber=3),
                               usb_recv_ep=SimpleNamespace(read=lambda *a, **k: self.drains.append((a, k)) or b"old image"),
                               usb_send_ep=SimpleNamespace(bEndpointAddress=2))

    def test_clear_drains_pending_fifo_and_clears_out_halt(self):
        interface = self.interface([b"\1", b"\2\1", b"\1\0"])
        clear_tmc(interface)
        self.assertEqual([item[0] for item in self.controls], [(0xA1, 5, 0, 3, 1), (0xA1, 6, 0, 3, 2), (0xA1, 6, 0, 3, 2)])
        self.assertEqual(len(self.drains), 1)
        self.assertEqual(self.halts, [2])
        self.assertTrue(all(0 < item[1]["timeout"] <= 200 for item in self.controls))

    def test_clear_rejects_bad_status_and_has_total_deadline(self):
        for replies in ([b"\0"], [b"\1", b"\xff\0"]):
            with self.assertRaises(CommunicationError): clear_tmc(self.interface(replies))
        interface = self.interface([b"\1", b"\2\0"] * 40)
        clock = iter((0, .1, .2, .5))
        with patch("instrument_control.scope_usb.monotonic", side_effect=lambda: next(clock)):
            with self.assertRaisesRegex(CommunicationError, "清理超时"): clear_tmc(interface, timeout=.4)

    def test_failed_read_clears_residual_data_before_error_propagates(self):
        from unittest.mock import Mock
        connection = ScopeUsbVisa.__new__(ScopeUsbVisa)
        connection.device = Mock()
        interface = self.interface([b"\1", b"\1\0"])
        with patch.object(connection, "_python_usb_interface", return_value=interface), \
             patch("instrument_control.scope_usb.read_tmc_message", side_effect=CommunicationError("断包")):
            with self.assertRaisesRegex(CommunicationError, "断包"): connection.query_block(":DISP:DATA? JPG")
        self.assertEqual(len(self.controls), 2)
        connection.device.write.assert_called_once_with(":DISP:DATA? JPG")

    def test_new_connection_clears_before_first_query(self):
        events = []
        with patch("instrument_control.scope_usb.UsbVisa.__init__", return_value=None), \
             patch.object(ScopeUsbVisa, "_python_usb_interface", return_value=object()), \
             patch("instrument_control.scope_usb.clear_tmc", side_effect=lambda _: events.append("clear")):
            ScopeUsbVisa("test")
        self.assertEqual(events, ["clear"])


if __name__ == "__main__": unittest.main()
