"""Shutdown ordering, bounded cleanup, and safe process selection without hardware."""

from concurrent.futures import ThreadPoolExecutor
import importlib.util
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
from threading import Event, get_ident
import time
import unittest
from unittest.mock import Mock, patch

from instrument_control.resources import ResourceRegistry
from instrument_control.shutdown import Shutdown, queue_cleanup

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("td_stop_tool", ROOT / "彻底退出机柜控制.py")
stop_tool = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = stop_tool
spec.loader.exec_module(stop_tool)


class ResourceTests(unittest.TestCase):
    def test_standalone_exit_watchdog_ends_an_actual_stuck_executor_process(self):
        code = ("from concurrent.futures import ThreadPoolExecutor; from threading import Event; "
                "from instrument_control.shutdown import arm_exit_fallback; "
                "worker=ThreadPoolExecutor(1); worker.submit(lambda: Event().wait(60)); "
                "arm_exit_fallback(.15)")
        start = time.monotonic()
        result = subprocess.run([sys.executable, "-c", code], cwd=str(ROOT), timeout=3, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertLess(time.monotonic() - start, 2)

    def test_close_pending_connection_even_without_gui_driver_callback(self):
        registry = ResourceRegistry()
        resource = Mock(spec=["close"])
        registry.add(resource)
        with patch("instrument_control.visa_usb.close_resource_manager"):
            threads = registry.close_remaining()
            for thread in threads: thread.join(timeout=1)
        resource.close.assert_called_once()

    def test_shutdown_rejects_new_handles_and_closes_the_racing_open(self):
        registry = ResourceRegistry()
        resource = Mock(spec=["close"])
        registry.seal()
        with self.assertRaisesRegex(RuntimeError, "正在退出"): registry.add(resource)
        resource.close.assert_called_once()
        self.assertFalse(registry.resources)

    def test_cleanup_runs_after_inflight_operation_off_main_thread(self):
        worker = ThreadPoolExecutor(max_workers=1)
        gate, entered, cleaned = Event(), Event(), []
        owner = Mock(worker=worker, job=None, screen_job=None, record_job=None)
        def operation():
            entered.set()
            gate.wait(2)
            cleaned.append("operation")
        owner.job = worker.submit(operation), "query", None
        entered.wait(1)
        cancelled = worker.submit(lambda: cleaned.append("must cancel"))
        owner.screen_job = cancelled
        def cleanup(): cleaned.extend(("cleanup", get_ident()))
        registry = ResourceRegistry()
        with patch("instrument_control.shutdown.registry", registry), patch("instrument_control.visa_usb.close_resource_manager"):
            shutdown = Shutdown([queue_cleanup(owner, cleanup)], lambda _: None)
            self.assertTrue(cancelled.cancelled())
            self.assertFalse(shutdown.poll())
            gate.set()
            deadline = time.monotonic() + 2
            while not shutdown.poll() and time.monotonic() < deadline: time.sleep(.01)
            self.assertEqual(cleaned[:2], ["operation", "cleanup"])
            self.assertNotEqual(cleaned[2], get_ident())
        worker.shutdown()

    def test_native_cleanup_hang_cannot_extend_exit_deadline(self):
        worker = ThreadPoolExecutor(max_workers=1)
        gate = Event()
        registry = ResourceRegistry()
        with patch("instrument_control.shutdown.registry", registry), patch("instrument_control.visa_usb.close_resource_manager"):
            shutdown = Shutdown([(worker, lambda: gate.wait(2))], lambda _: None, grace=.02, abort_grace=.02)
            deadline = time.monotonic() + .5
            while not shutdown.poll() and time.monotonic() < deadline: time.sleep(.01)
            self.assertLess(time.monotonic(), deadline)
        gate.set()
        worker.shutdown()


class StopToolTests(unittest.TestCase):
    def item(self, pid, parent=1, script="/app/main.py", started="100", state="S", args=None):
        return stop_tool.Process(pid, parent, started, state, tuple(args or ("python3", "-I", "-X", "utf8", script)), Path("/"))

    def test_selects_all_instances_and_children_without_other_python_apps(self):
        items = {item.pid: item for item in (
            self.item(10), self.item(11, 10, "/app/示波器通信进程.py"),
            self.item(12, 11, "/unrelated/helper.py"), self.item(20),
            self.item(21, script="/unrelated/main.py"), self.item(30, script="/app/彻底退出机柜控制.py"),
            self.item(40, script="/app/main.py", state="Z"),
        )}
        self.assertEqual(set(stop_tool.select_processes(items, {Path("/app").resolve()}, {20, 30})), {10, 11, 12})

    def test_python_code_or_module_arguments_are_not_treated_as_a_script(self):
        for args in (("python3", "-c", "/app/main.py"), ("python3", "-m", "/app/main.py"), ("otherapp", "/app/main.py")):
            self.assertFalse(stop_tool.matches(self.item(1, args=args), {Path("/app").resolve()}))

    def test_custom_source_copy_requires_product_signature(self):
        with tempfile.TemporaryDirectory() as folder:
            prefix = Path(folder)
            branding = prefix / "instrument_control/branding.py"
            branding.parent.mkdir()
            item = self.item(1, script=str(prefix / "main.py"))
            branding.write_text('APP_NAME = "Other"', encoding="utf-8")
            self.assertFalse(stop_tool.matches(item, set()))
            branding.write_text('APP_ID = "td.cabinet.control"\nAPP_NAME = "机柜控制"', encoding="utf-8")
            self.assertTrue(stop_tool.matches(item, set()))

    def test_reused_pid_is_never_signalled(self):
        old = self.item(22, started="100")
        with patch.object(stop_tool, "read_process", return_value=self.item(22, started="200")), patch.object(stop_tool.os, "kill") as kill:
            stop_tool.signal_process(old, signal.SIGTERM)
            kill.assert_not_called()

    def test_list_mode_does_not_signal_and_force_targets_only_selected(self):
        # SIGKILL is not exposed on Windows; the Linux-only CLI receives it there.
        processes = {22: self.item(22), 23: self.item(23, script="/else/main.py")}
        with patch.object(stop_tool, "snapshot", return_value=processes), \
             patch.object(stop_tool.os, "getpid", return_value=99), patch.object(stop_tool.os, "getppid", return_value=98), \
             patch.object(stop_tool, "signal_process") as send, patch.object(stop_tool, "alive", return_value=False), \
             patch.object(stop_tool.signal, "SIGKILL", 9, create=True):
            stop_tool.stop({Path("/app").resolve()}, list_only=True)
            send.assert_not_called()
            stop_tool.stop({Path("/app").resolve()}, grace=0)
            self.assertEqual([call.args[0].pid for call in send.call_args_list], [22, 22])


if __name__ == "__main__": unittest.main()
