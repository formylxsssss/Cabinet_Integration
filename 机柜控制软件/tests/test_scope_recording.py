"""Complete acquisitions must survive chunk boundaries, cancellation and USB faults."""

import csv
import math
from tempfile import TemporaryDirectory
import unittest

from instrument_control.dho4204 import DHO4204
from instrument_control.scope_recording import ScopeRecording
from instrument_control.scope_simulator import ScopeSimulator


class FullScopeRecordingTests(unittest.TestCase):
    def setUp(self):
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.connection = ScopeSimulator()
        self.driver = DHO4204(self.connection, lambda _: None)
        self.recording = ScopeRecording(self.folder.name, True)
        self.addCleanup(self.recording.close)

    def rows(self):
        with self.recording.path.open(encoding="utf-8-sig", newline="") as stream:
            return list(csv.DictReader(stream))

    def test_all_points_all_channels_and_chunk_boundary_times(self):
        self.connection.values[":ACQ:MDEP"] = "20001"
        self.connection.values[":CHAN3:DISP"] = "1"
        self.connection.values[":CHAN4:DISP"] = "1"
        self.recording.begin(self.driver)
        self.assertEqual(self.recording.sample(self.driver), (1, 80004, 80004))
        rows = self.rows()
        self.assertEqual(len(rows), 80004)
        for channel in (1, 2, 3, 4):
            selected = rows[(channel-1)*20001:channel*20001]
            self.assertEqual({r["Channel"] for r in selected}, {f"CH{channel}"})
            self.assertEqual([int(r["SampleIndex"]) for r in selected], list(range(20001)))
            step = .002 / 20001
            for index in (0, 8191, 8192, 16383, 16384, 20000):
                time = (index - 20001/2) * step
                self.assertAlmostEqual(float(selected[index]["Time_s"]), time, places=14)
                expected = (.6-channel*.1)*math.sin(2*math.pi*1000*time+(channel-1)*math.pi/4)
                self.assertAlmostEqual(float(selected[index]["Voltage_V"]), expected, places=6)

    def test_rearms_after_complete_record_and_restores_sweep_on_stop(self):
        self.connection.values[":TRIG:SWE"] = "NORM"
        self.recording.begin(self.driver)
        self.recording.sample(self.driver)
        self.assertEqual(self.recording.sample(self.driver), (2, 80000, 40000))
        self.recording.request_stop()
        self.recording.sample(self.driver)
        self.assertTrue(self.recording.closed)
        self.assertEqual(self.connection.state, "STOP")
        self.assertEqual(self.connection.values[":TRIG:SWE"], "NORM")
        self.assertEqual({r["Batch"] for r in self.rows()}, {"1", "2"})

    def test_no_trigger_saves_nothing_and_can_be_stopped(self):
        original_query = self.connection.query
        self.connection.query = lambda command: ("WAIT" if command == ":TRIG:STAT?" and self.connection.state == "WAIT"
                                                 else original_query(command))
        self.recording.begin(self.driver)
        for _ in range(3):
            self.assertEqual(self.recording.sample(self.driver), (0, 0, 0))
        self.assertEqual(self.rows(), [])
        self.recording.request_stop()
        self.recording.sample(self.driver)
        self.assertTrue(self.recording.closed)

    def test_short_later_channel_discards_entire_batch_and_keeps_previous(self):
        self.recording.begin(self.driver)
        self.recording.sample(self.driver)
        before = self.recording.path.read_bytes()
        original_query = self.connection.query

        def short_reply(command):
            reply = original_query(command)
            if command == ":WAV:DATA?" and self.connection.values[":WAV:SOUR"] == "CHAN2":
                return reply.rsplit(",", 1)[0]
            return reply

        self.connection.query = short_reply
        with self.assertRaisesRegex(Exception, "波形数据不完整"):
            self.recording.sample(self.driver)
        self.assertEqual(self.recording.path.read_bytes(), before)
        self.assertEqual(self.recording.batches, 1)
        self.assertTrue(self.recording.closed)

    def test_stop_mid_record_removes_partial_record(self):
        self.recording.begin(self.driver)
        append = self.recording.append_bytes

        def stop_after_chunk(content):
            append(content)
            self.recording.request_stop()

        self.recording.append_bytes = stop_after_chunk
        self.assertEqual(self.recording.sample(self.driver), (0, 0, 0))
        self.assertEqual(self.rows(), [])
        self.assertTrue(self.recording.closed)

    def test_write_failure_removes_partial_record(self):
        self.recording.begin(self.driver)
        append = self.recording.append_bytes
        calls = []

        def disk_full(content):
            calls.append(1)
            if len(calls) == 2:
                raise OSError("disk full")
            append(content)

        self.recording.append_bytes = disk_full
        with self.assertRaisesRegex(OSError, "disk full"):
            self.recording.sample(self.driver)
        self.assertEqual(self.rows(), [])
        self.assertEqual(self.recording.samples, 0)

    def test_external_run_during_transfer_is_rejected(self):
        self.recording.begin(self.driver)
        original_query = self.connection.query

        def resume(command):
            reply = original_query(command)
            if command == ":WAV:DATA?":
                self.connection.state = "RUN"
            return reply

        self.connection.query = resume
        with self.assertRaisesRegex(Exception, "恢复采集"):
            self.recording.sample(self.driver)
        self.assertEqual(self.rows(), [])

    def test_no_channels_does_not_arm_or_stop_instrument(self):
        for channel in (1, 2, 3, 4):
            self.connection.values[f":CHAN{channel}:DISP"] = "0"
        with self.assertRaisesRegex(ValueError, "开启至少一个"):
            self.recording.begin(self.driver)
        self.assertEqual(self.connection.state, "RUN")


if __name__ == "__main__":
    unittest.main()
