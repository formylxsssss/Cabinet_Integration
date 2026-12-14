"""Program editing, readback guards, backups, and settings without physical output."""

from dataclasses import replace
from datetime import date, time
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from instrument_control.safety_simulator import SafetySimulator
from instrument_control.th9110 import TH9110
from instrument_control.th9110_program import (BREAK_FIELDS, TEST_FIELDS, ENV_FIELDS, Program, ProgramStep,
                                               default_step, KIND_NAMES, Parameter)
from instrument_control.visa_usb import CommunicationError


class ProgramTests(unittest.TestCase):
    def setUp(self):
        self.connection = SafetySimulator()
        self.driver = TH9110(self.connection, lambda _: None)
        self.control = self.driver.program
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)

    def program(self):
        return Program(tuple(default_step(kind) for kind in KIND_NAMES))

    def test_program_discovery_reads_type_and_all_steps_without_writes(self):
        program = self.control.read_program()
        self.assertEqual([step.kind for step in program.steps], ["AC", "DC", "IR"])
        self.assertIn("FUNC:SOUR:STEP 2:AC:VOLT?", self.connection.commands)
        self.assertIn("FUNC:SOUR:STEP 2:DC:VOLT?", self.connection.commands)
        self.assertEqual(self.connection.commands[-1], "FUNC:SOUR:STEP 4:AC:VOLT?")
        self.assertTrue(all(command.endswith("?") for command in self.connection.commands))

    def test_only_explicit_nonexistent_step_reply_ends_discovery(self):
        original = self.connection.query
        for outcome in ("ERROR2", "ERROR3", "", "malformed"):
            with self.subTest(outcome=outcome):
                self.connection.query = lambda command, outcome=outcome: outcome if command == "FUNC:SOUR:STEP 2:AC:VOLT?" else original(command)
                with self.assertRaises((CommunicationError, ValueError)): self.control.read_program()
                self.assertIsNone(self.control.confirmed)
        self.connection.query = lambda command: (_ for _ in ()).throw(CommunicationError("timeout")) if command == "FUNC:SOUR:STEP 2:AC:VOLT?" else original(command)
        with self.assertRaisesRegex(CommunicationError, "timeout"): self.control.read_program()

    def test_all_fifty_steps_are_read_without_out_of_range_probe(self):
        self.connection.steps = {(i, "AC"): dict(default_step().values) for i in range(1, 51)}
        self.assertEqual(len(self.control.read_program().steps), 50)
        self.assertFalse(any("STEP 51" in command for command in self.connection.commands))

    def test_native_new_zero_voltage_can_be_read_back_and_initialized_while_stopped(self):
        self.connection.write("FUNC:SOUR:STEP 1:NEW")
        blank = self.control.read_program()
        self.assertEqual(blank.steps[0].values["VOLT"], 0)
        self.assertEqual(blank.steps[0].values["UPPC"], .5)
        with self.assertRaisesRegex(ValueError, "测试电压范围"): blank.validate()
        all_read = self.control.read_all()
        self.assertFalse(all_read["errors"])
        self.assertIsNotNone(all_read["test"])
        self.assertIsNotNone(all_read["env"])
        desired = Program((default_step(),))
        self.assertEqual(self.control.apply_program(desired, blank, self.folder.name), desired)
        self.assertIn("FUNC:SOUR:STEP 1:AC:VOLT 50", self.connection.commands)
        self.assertNotIn("FUNC:START", self.connection.commands)

    def test_blank_readback_does_not_relax_write_or_start_limits(self):
        from instrument_control.th9110_program import STEP_FIELDS
        voltage = STEP_FIELDS["AC"][0]
        self.assertEqual(voltage.decode("0"), 0)
        with self.assertRaises(ValueError): voltage.parse("0")
        for invalid in ("nan", "inf", "ERROR5"):
            with self.assertRaises(CommunicationError): voltage.decode(invalid)
        self.connection.write("FUNC:SOUR:STEP 1:NEW")
        blank = self.control.read_program()
        self.connection.values["SYST:MEA:TRGMODE"] = "2"
        test = self.control.read_group("SYST:MEA", TEST_FIELDS)
        with self.assertRaises(ValueError): self.control.start(blank, expected_test=test)
        self.assertNotIn("FUNC:START", self.connection.commands)

    def test_program_read_failure_does_not_prevent_independent_settings_read(self):
        original = self.connection.query
        self.connection.query = lambda command: "broken" if command == "FUNC:SOUR:STEP 1:AC:VOLT?" else original(command)
        result = self.control.read_all()
        self.assertIn("program", result["errors"])
        self.assertIsNone(result["program"])
        self.assertIsNotNone(result["test"])
        self.assertIsNotNone(result["env"])
        self.assertIn("STEP 1", result["errors"]["program"])

    def test_read_all_stops_further_queries_when_transport_is_out_of_sync(self):
        original = self.connection.query
        def failed(command):
            if command == "FUNC:SOUR:STEP 1:AC:VOLT?":
                self.connection.failed = True
                raise CommunicationError("USB protocol failure")
            return original(command)
        self.connection.query = failed
        result = self.control.read_all()
        self.assertEqual(set(result["errors"]), {"program", "test", "env"})
        self.assertFalse(any(command.startswith("SYST:") for command in self.connection.commands))

    def test_fixed_current_range_does_not_force_an_unaccepted_model_minimum(self):
        expected = self.control.read_program()
        original = self.connection.write
        def fixed_range(command):
            if ":UPPC " in command and float(command.split()[-1]) < .5:
                self.connection.commands.append(command)
                return  # Native fixed range keeps its last accepted limit.
            original(command)
        self.connection.write = fixed_range
        requested = Program((default_step(),))
        self.assertEqual(self.control.apply_program(requested, expected, self.folder.name), requested)
        current = self.control.read_breakdown()
        self.assertEqual(self.control.apply_breakdown(dict(current, UPPC=2), current)["UPPC"], 2)
        self.assertNotIn("FUNC:START", self.connection.commands)

    def test_system_page_accepts_native_long_name_but_not_a_different_page(self):
        self.control.prepare("SYST")
        self.assertEqual(self.connection.query("DISP:PAGE?"), "SYSTEM")
        original = self.connection.query
        self.connection.query = lambda command: "SYSTEM_ALERT" if command == "DISP:PAGE?" else original(command)
        with self.assertRaisesRegex(CommunicationError, "SYSTEM_ALERT"):
            self.control.prepare("SYST")

    def test_invalid_execution_setting_is_readable_but_never_started(self):
        program = self.control.read_program()
        self.connection.values.update({"SYST:MEA:TRGMODE": "2", "SYST:MEA:MEAMODE": "9"})
        settings = self.control.read_group("SYST:MEA", TEST_FIELDS)
        self.assertEqual(settings["MEAMODE"], 9)
        with self.assertRaises(ValueError): self.control.start(program, expected_test=settings)
        self.assertNotIn("FUNC:START", self.connection.commands)

    def test_pause_message_matching_an_error_code_is_not_misread_as_protocol_status(self):
        for message in ("ERROR4", "ERROR5"):
            self.connection.steps = {(1, "PA"): {"MESSAGE": message, "TIME": 1}}
            self.assertEqual(self.control.read_program().steps[0].values["MESSAGE"], message)

    def test_five_types_roundtrip_through_json_and_reject_injected_messages(self):
        program = self.program().validate()
        path = Path(self.folder.name) / "program.json"
        program.save(path)
        self.assertEqual(Program.load(path), program)
        for message in ("X\nFUNC:START", "X;FUNC:START", "中文", ""):
            step = default_step("PA")
            values = dict(step.values, MESSAGE=message)
            with self.assertRaises(ValueError): ProgramStep("PA", values).validate()
        content = program.to_dict()
        content["steps"][0]["values"]["VOLT"] = float("nan")
        with self.assertRaises((ValueError, CommunicationError)): Program.from_dict(content)

    def test_current_model_voltage_current_limits_and_pause_os_resolution(self):
        for step in (ProgramStep("AC", dict(default_step().values, VOLT=4500, UPPC=101)),
                     ProgramStep("DC", dict(default_step("DC").values, VOLT=500, UPPC=21)),
                     ProgramStep("PA", {"MESSAGE": "READY", "TIME": .1}),
                     ProgramStep("OS", {"OPEN": 55, "SHOT": 200, "STAND": 1})):
            with self.subTest(kind=step.kind), self.assertRaises(ValueError): step.validate()
        self.assertEqual(Parameter("X", "开关", choices=((0, "关"), (1, "开"))).parse("ON"), 1)

    def test_rebuild_program_backs_up_then_creates_inserts_and_verifies_without_start(self):
        expected = self.control.read_program()
        program = self.program()
        actual = self.control.apply_program(program, expected, self.folder.name)
        self.assertEqual(actual, program)
        self.assertEqual(Program.load(self.control.last_backup), expected)
        commands = self.connection.commands
        self.assertLess(commands.index("*STOP"), commands.index("FUNC:SOUR:STEP 1:NEW"))
        self.assertEqual(sum(command.endswith(":INS") for command in commands), 4)
        self.assertNotIn("FUNC:START", commands)
        self.assertNotIn("FETC?", commands)
        self.assertFalse(self.connection.running)

    def test_backup_failure_prevents_any_destructive_command(self):
        expected = self.control.read_program()
        self.connection.commands.clear()
        with patch.object(Program, "save", side_effect=OSError("disk full")):
            with self.assertRaises(OSError): self.control.apply_program(self.program(), expected, self.folder.name)
        self.assertTrue(all(command.endswith("?") for command in self.connection.commands))
        self.assertEqual(self.control.read_program(), expected)

    def test_inserted_step_inheriting_previous_type_is_detected_before_type_initialization(self):
        expected = self.control.read_program()
        original = self.connection.write
        def clone_insert(command):
            if command.endswith(":INS"):
                number = int(command.split()[1].split(":")[0])
                kind, values = next((kind, dict(values)) for (index, kind), values in self.connection.steps.items() if index == number)
                original(command)
                self.connection.steps = {pair: val for pair, val in self.connection.steps.items() if pair[0] != number + 1}
                self.connection.steps[(number + 1, kind)] = values
            else:
                original(command)
        self.connection.write = clone_insert
        program = Program((default_step("DC"), default_step("AC"), default_step("PA"), default_step("IR")))
        self.assertEqual(self.control.apply_program(program, expected, self.folder.name), program)

    def test_external_step_change_prevents_rebuild_and_backup(self):
        expected = self.control.read_program()
        self.connection.steps[(2, "DC")]["VOLT"] = 800
        self.connection.commands.clear()
        with self.assertRaisesRegex(CommunicationError, "整套方案已改变"):
            self.control.apply_program(self.program(), expected, self.folder.name)
        self.assertIsNone(self.control.last_backup)
        self.assertNotIn("*STOP", self.connection.commands)

    def test_single_step_write_preserves_all_other_steps_and_supports_type_change(self):
        expected = self.control.read_program()
        actual = self.control.apply_step(2, default_step("PA"), expected, self.folder.name)
        self.assertEqual(actual.steps, (expected.steps[0], default_step("PA"), expected.steps[2]))
        self.assertEqual(Program.load(self.control.last_backup), expected)
        self.assertFalse(any(command.endswith(":NEW") or command.endswith(":INS") for command in self.connection.commands))

    def test_native_type_rejection_is_not_treated_as_success_or_automatically_retried(self):
        expected = self.control.read_program()
        original = self.connection.write
        def reject(command):
            if command.startswith("FUNC:SOUR:STEP 2:CAL "):
                self.connection.commands.append(command)
                return
            original(command)
        self.connection.write = reject
        with self.assertRaises(CommunicationError): self.control.apply_step(2, default_step("PA"), expected, self.folder.name)
        self.assertIsNone(self.control.confirmed)
        self.assertEqual(sum(command.startswith("FUNC:SOUR:STEP 2:CAL ") for command in self.connection.commands), 1)
        self.assertNotIn("FUNC:START", self.connection.commands)

    def test_failed_readback_does_not_confirm_partial_program(self):
        expected = self.control.read_program()
        original = self.connection.write
        def clamp(command):
            original(command)
            if command == "FUNC:SOUR:STEP 1:AC:VOLT 100": self.connection.steps[(1, "AC")]["VOLT"] = 98
        self.connection.write = clamp
        values = dict(expected.steps[0].values, VOLT=100)
        with self.assertRaises(CommunicationError):
            self.control.apply_step(1, ProgramStep("AC", values), expected, self.folder.name)
        self.assertIsNone(self.control.confirmed)
        self.assertTrue(self.control.last_backup.exists())
        self.assertNotIn("FUNC:START", self.connection.commands)

    def test_delete_native_step_verifies_renumbering_and_keeps_backup(self):
        expected = self.control.read_program()
        actual = self.control.delete_step(2, expected, self.folder.name)
        self.assertEqual(actual.steps, (expected.steps[0], expected.steps[2]))
        self.assertIn("FUNC:SOUR:STEP 2:DEL", self.connection.commands)

    def test_group_apply_preserves_protection_when_unchanged_and_rejects_stale_snapshot(self):
        expected = self.control.read_group("SYST:MEA", TEST_FIELDS)
        requested = dict(expected, RPTCNT=3, MEAMODE=1)
        self.connection.commands.clear()
        actual = self.control.apply_group("SYST:MEA", TEST_FIELDS, requested, expected)
        self.assertEqual(actual, requested)
        self.assertFalse(any(command.startswith("SYST:MEA:GFI ") for command in self.connection.commands))
        self.assertNotIn("FUNC:START", self.connection.commands)
        with self.assertRaisesRegex(CommunicationError, "设置已改变"):
            self.control.apply_group("SYST:MEA", TEST_FIELDS, requested, expected)

    def test_explicit_unsupported_property_is_disabled_and_never_written(self):
        original = self.connection.query
        self.connection.query = lambda command: "ERROR2" if command == "SYST:MEA:BOXNUM?" else original(command)
        expected = self.control.read_group("SYST:MEA", TEST_FIELDS)
        self.assertIsNone(expected["BOXNUM"])
        self.control.apply_group("SYST:MEA", TEST_FIELDS, dict(expected, RPTCNT=2), expected)
        self.assertFalse(any(command.startswith("SYST:MEA:BOXNUM ") for command in self.connection.commands))

    def test_start_rechecks_whole_program_and_respects_repeat_and_failure_settings(self):
        program = self.control.read_program()
        self.connection.values.update({"SYST:MEA:TRGMODE": "2", "SYST:MEA:MEAMODE": "1", "SYST:MEA:AFTERFAIL": "0"})
        test = self.control.read_group("SYST:MEA", TEST_FIELDS)
        self.control.start(program, expected_test=test)
        self.assertTrue(self.driver.active)
        self.assertEqual(self.connection.commands.count("FUNC:START"), 1)
        self.assertFalse(any(command.startswith("SYST:MEA:MEAMODE ") or command.startswith("SYST:MEA:AFTERFAIL ") for command in self.connection.commands))
        self.driver.stop()
        self.connection.steps[(3, "IR")]["VOLT"] = 100
        with self.assertRaisesRegex(CommunicationError, "整套方案已改变"): self.control.start(program, expected_test=test)
        self.assertEqual(self.connection.commands.count("FUNC:START"), 1)

    def test_unconfirmed_manual_trigger_or_changed_test_settings_cannot_start(self):
        program = self.control.read_program()
        test = self.control.read_group("SYST:MEA", TEST_FIELDS)
        with self.assertRaisesRegex(ValueError, "总线"): self.control.start(program, expected_test=test)
        self.connection.values["SYST:MEA:TRGDLY"] = "2"
        with self.assertRaisesRegex(CommunicationError, "测试设置已改变"): self.control.start(program, expected_test=test)
        self.assertNotIn("FUNC:START", self.connection.commands)

    def test_manual_external_listening_never_sends_start_and_stop_disables_auto_stream(self):
        program = self.control.read_program()
        test = self.control.read_group("SYST:MEA", TEST_FIELDS)
        self.control.start(program, expected_test=test, software_start=False)
        self.assertTrue(self.driver.active)
        self.assertTrue(self.driver.monitor_auto)
        self.assertNotIn("FUNC:START", self.connection.commands)
        self.assertEqual(self.connection.values["SYST:MEA:TRGMODE"], "0")
        self.assertEqual(self.connection.values["FETC:AUTO"], "ON")
        # Simulate an actual panel/fixture trigger after the software is ready.
        self.connection.write("FUNC:START")
        self.assertTrue(self.driver.receive())
        self.driver.cancel_requested.set()
        self.driver.stop()
        self.assertFalse(self.driver.active)
        self.assertFalse(self.driver.monitor_auto)
        self.assertEqual(self.connection.values["FETC:AUTO"], "OFF")

    def test_storage_load_save_delete_and_copy_in_both_directions(self):
        program = self.control.read_program()
        self.control.file_action("MMEM", "SAVE", "TEST")
        self.control.file_action("MMEM", "COPY", "TEST")
        self.assertIn("TEST", self.connection.external_files)
        self.control.file_action("MMEM", "DEL", "TEST")
        self.control.file_action("USB", "COPY", "TEST")
        self.control.file_action("USB", "LOAD", "TEST")
        self.assertEqual(self.control.read_program(), program)
        for name in ("A\nFUNC:START", "A;FUNC:START", "../bad", ""):
            with self.assertRaises(ValueError): self.control.file_action("MMEM", "SAVE", name)
        self.assertNotIn("FUNC:START", self.connection.commands)

    def test_breakdown_apply_does_not_start_and_start_rechecks_parameters(self):
        expected = self.control.read_breakdown()
        requested = dict(expected, VOLTS=200, VOLTE=400)
        actual = self.control.apply_breakdown(requested, expected)
        self.assertEqual(actual, requested)
        self.assertIn("FUNC:BREAK:SAVE", self.connection.commands)
        self.assertNotIn("FUNC:START", self.connection.commands)
        self.control.switch_mode(1)
        self.connection.values["SYST:MEA:TRGMODE"] = "2"
        test = self.control.read_group("SYST:MEA", TEST_FIELDS)
        self.control.start(expected_breakdown=actual, expected_test=test)
        self.assertTrue(self.driver.active)
        self.driver.stop()
        self.connection.values["FUNC:BREAK:VOLTE"] = "500"
        with self.assertRaisesRegex(CommunicationError, "击穿参数已改变"):
            self.control.start(expected_breakdown=actual, expected_test=test)
        self.assertEqual(self.connection.commands.count("FUNC:START"), 1)

    def test_breakdown_invalid_range_current_precision_and_arc_rejected_before_write(self):
        current = self.control.read_breakdown()
        for requested in (dict(current, VOLTS=200, VOLTE=100), dict(current, UPPC=.0001),
                          dict(current, MODE=1, UPPC=21), dict(current, MODE=1, ARC=11)):
            self.connection.commands.clear()
            with self.assertRaises(ValueError): self.control.apply_breakdown(requested, current)
            self.assertFalse(self.connection.commands)

    def test_stop_required_for_all_editing_and_setup_operations(self):
        self.driver.active = True
        for action in (self.control.read_program, self.control.read_breakdown,
                       lambda: self.control.file_action("MMEM", "SAVE", "TEST"), lambda: self.control.switch_mode(1)):
            with self.assertRaises(ValueError): action()
        self.assertFalse(self.connection.commands)

    def test_os_sampling_is_explicit_and_checks_program_before_action(self):
        self.connection.steps = {(1, "OS"): dict(default_step("OS").values)}
        program = self.control.read_program()
        self.assertNotIn("FUNC:SOUR:STEP 1:OS:GET", self.connection.commands)
        actual = self.control.sample_os(1, program)
        self.assertEqual(actual.steps[0].values["STAND"], 1.234)
        self.assertNotIn("FUNC:START", self.connection.commands)

    def test_clock_read_write_and_validation(self):
        values = date(2026, 11, 30), time(12, 34, 56)
        self.assertEqual(self.control.clock(values), values)
        with self.assertRaises(ValueError): self.control.clock((date(2016, 1, 1), time(1, 2)))
        self.assertNotIn("FUNC:START", self.connection.commands)


if __name__ == "__main__": unittest.main()
