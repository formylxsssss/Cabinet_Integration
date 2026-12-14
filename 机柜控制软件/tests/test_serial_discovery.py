import unittest
from unittest.mock import patch

from instrument_control.serial_discovery import discover_serial, identify_reply


class FakePort:
    def __init__(self, identity=b"RIGOL TECHNOLOGIES,DP711,TEST,1.0\n", echo=False):
        self.identity, self.echo = identity, echo
        self.buffer = bytearray()
        self.writes = bytearray()
        self.closed = False

    @property
    def in_waiting(self): return len(self.buffer)

    def write(self, chunk):
        self.writes.extend(chunk)
        if self.echo: self.buffer.extend(chunk)
        if chunk == b"\n": self.buffer.extend(self.identity)
        return len(chunk)

    def read(self, count):
        result = bytes(self.buffer[:count])
        del self.buffer[:count]
        return result

    def close(self): self.closed = True


class SerialDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.clock = 0
        def tick():
            self.clock += .02
            return self.clock
        self.time = patch("instrument_control.serial_discovery.monotonic", side_effect=tick)
        self.time.start()
        self.addCleanup(self.time.stop)

    def test_power_and_character_echo_safety_are_identified_by_read_only_query(self):
        ports = {"/dev/ttyUSB0": FakePort(), "/dev/ttyUSB1": FakePort(b"Tonghui,TH9110A,1.0\n", True)}
        results = discover_serial(list(ports), [(9600, "N")], serial_factory=lambda name, **_: ports[name], in_use=lambda _: False)
        self.assertEqual([item.kind for item in results], ["power", "safety"])
        self.assertFalse(results[0].character_echo)
        self.assertTrue(results[1].character_echo)
        for port in ports.values():
            self.assertEqual(port.writes, b"*IDN?\n")
            self.assertTrue(port.closed)

    def test_echo_alone_and_error_reply_never_identify_an_amplifier(self):
        for reply in (b"", b"SET ERROR!\n", b"SET DONE!\n", b"RIGOL,DP831,TEST,1.0\n"):
            port = FakePort(reply, True)
            result = discover_serial(["COM9"], [(9600, "N")], serial_factory=lambda *a, **k: port, in_use=lambda _: False)[0]
            self.assertEqual(result.kind, "")
            self.assertEqual(port.writes, b"*IDN?\n")
            self.assertTrue(port.closed)

    def test_connected_reserved_and_active_stream_ports_are_not_queried(self):
        active = FakePort()
        active.buffer.extend(b"STEP 1:AC,1,2,PASS\n")
        def factory(name, **_):
            self.assertEqual(name, "COM3")
            return active
        results = discover_serial(["COM1", "COM2", "COM3"], [(9600, "N")], excluded=["COM1"],
                                  in_use=lambda name: name == "COM2", serial_factory=factory)
        self.assertTrue(all(not item.kind for item in results))
        self.assertFalse(active.writes)
        self.assertTrue(active.closed)

    def test_access_denied_is_reported_without_retry_or_guess(self):
        def factory(*args, **kwargs): raise PermissionError("Port is busy")
        result = discover_serial(["COM7"], [(9600, "N"), (115200, "N")], serial_factory=factory, in_use=lambda _: False)[0]
        self.assertFalse(result.kind)
        self.assertIn("Port is busy", result.note)

    def test_identity_requires_maker_and_exact_supported_model(self):
        for raw in (b"*IDN?\n", b"DP711\n", b"OTHER,DP711,V1\n", b"Tonghui,TH9110X,V1\n"):
            self.assertIsNone(identify_reply(raw))


if __name__ == "__main__": unittest.main()
