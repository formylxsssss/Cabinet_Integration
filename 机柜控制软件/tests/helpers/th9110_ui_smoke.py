"""Run manually with a Tk-enabled Python; every instrument is simulated."""

from contextlib import ExitStack
from pathlib import Path
import sys
import tempfile
import time
import tkinter as tk
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from instrument_control.ui import Application
from instrument_control.th9110_program import KIND_NAMES, Program


with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
    folder = Path(directory)
    stack.enter_context(patch("instrument_control.th9110_program.backup_folder", return_value=folder / "backups"))
    stack.enter_context(patch("tkinter.messagebox.askokcancel", return_value=True))
    errors = []
    stack.enter_context(patch("tkinter.messagebox.showerror", side_effect=lambda *args, **_: errors.append(args)))
    for target in ("ui.UsbVisa", "scope_ui.ScopeProcess", "amplifier_ui.SerialTransport", "power_ui.SerialSCPI",
                   "safety_workbench.THSerial", "safety_workbench.THVisa"):
        stack.enter_context(patch("instrument_control." + target, side_effect=AssertionError("No hardware allowed")))
    root = tk.Tk()
    root.withdraw()
    root.report_callback_exception = lambda *args: errors.append(args)
    app = Application(root, auto_scan=False)
    pane = app.safety
    def until(condition, seconds=5):
        deadline = time.monotonic() + seconds
        while not condition() and time.monotonic() < deadline:
            root.update()
            time.sleep(.005)
        root.update()
        assert condition(), (pane.status.get(), errors)
        assert not errors, errors
    try:
        pane.connect(simulate=True)
        until(lambda: pane.driver is not None and pane.job is None and pane.confirmed_program is not None)
        original = pane.confirmed_program
        assert len(original.steps) == 3
        # Native NEW returns a real 0 V placeholder. It must not prevent settings
        # from loading or disable the controls required to initialize the step.
        pane.driver.connection.write("FUNC:SOUR:STEP 1:NEW")
        pane.read_all()
        until(lambda: pane.job is None)
        assert pane.confirmed_program.steps[0].values["VOLT"] == 0
        assert pane.draft.steps[0].values["VOLT"] == 50
        assert str(pane.write_all_button.cget("state")) == "normal"
        assert str(pane.test_apply.cget("state")) == "normal"
        assert str(pane.env_apply.cget("state")) == "normal"
        assert str(pane.start_button.cget("state")) == "disabled"
        assert "0 V" in pane.program_hint.get()
        pane.env_form.variables["BRI"].set("6")
        pane.apply_group("env")
        until(lambda: pane.job is None)
        assert pane.env_snapshot["BRI"] == 6
        assert str(pane.write_all_button.cget("state")) == "normal"
        pane.write_program()
        until(lambda: pane.job is None)
        assert pane.confirmed_program.steps[0].values["VOLT"] == 50
        pane.driver.connection.steps = {(i + 1, step.kind): dict(step.values) for i, step in enumerate(original.steps)}
        pane.read_all()
        until(lambda: pane.job is None)
        assert pane.confirmed_program == original
        with patch.object(pane.driver.program, "read_program", side_effect=RuntimeError("damaged program reply")):
            pane.read_all()
            until(lambda: pane.job is None)
        assert "program" in pane.last_read_errors
        assert pane.confirmed_program is None
        assert str(pane.write_all_button.cget("state")) == "disabled"
        assert str(pane.test_apply.cget("state")) == "normal"
        assert str(pane.env_apply.cget("state")) == "normal"
        pane.read_all()
        until(lambda: pane.job is None)
        assert pane.confirmed_program == original
        pane.new_program()
        for kind in ("PA", "OS", "DC", "IR"):
            pane.insert_step(at_end=True)
            pane.kind.set(KIND_NAMES[kind])
            pane.change_kind()
            assert pane.commit_editor()
        assert [step.kind for step in pane.draft.steps] == ["AC", "PA", "OS", "DC", "IR"]
        pane.duplicate_step()
        assert len(pane.draft.steps) == 6
        pane.move_step(-1)
        pane.delete_local()
        pane.undo()
        pane.undo()
        pane.undo()
        assert len(pane.draft.steps) == 5
        desired = pane.draft
        program_file = folder / "program.json"
        with patch("tkinter.filedialog.asksaveasfilename", return_value=str(program_file)):
            pane.export_program()
        assert Program.load(program_file) == desired
        pane.write_program()
        until(lambda: pane.job is None)
        assert pane.confirmed_program == desired
        assert Program.load(pane.driver.program.last_backup) == original
        assert "FUNC:START" not in pane.driver.connection.commands
        pane.filename.set("UI_TEST")
        pane.file_action("SAVE")
        until(lambda: pane.job is None)
        pane.file_action("COPY")
        until(lambda: pane.job is None)
        assert "UI_TEST" in pane.driver.connection.external_files
        pane.file_action("LOAD")
        until(lambda: pane.job is None)
        assert pane.confirmed_program == desired
        pane.selected = 0
        pane.refresh_program()
        pane.step_form.variables["VOLT"].set("100")
        pane.write_step()
        until(lambda: pane.job is None)
        assert pane.confirmed_program.steps[0].values["VOLT"] == 100
        assert pane.confirmed_program.steps[1:] == desired.steps[1:]
        pane.listen()
        until(lambda: pane.job is None and pane.driver.active)
        assert "FUNC:START" not in pane.driver.connection.commands
        pane.driver.connection.write("FUNC:START")  # Simulated panel trigger.
        until(lambda: len(pane.history) >= 5)
        pane.stop()
        until(lambda: not pane.driver.active and pane.stop_future is None and pane.job is None)
        assert pane.driver.connection.values["FETC:AUTO"] == "OFF"
        pane.clear_results()
        # Both bus-trigger entry points share the applied settings and readiness
        # checks. Editing or applying TRGMODE alone must never start a test.
        starts = pane.driver.connection.commands.count("FUNC:START")
        pane.test_form.variables["TRGMODE"].set("电脑 / 总线")
        assert "尚未应用" in pane.trigger_hint.get()
        for button in (pane.start_button, pane.bus_trigger_button):
            assert button.cget("text") == "电脑总线触发…"
            assert str(button.cget("state")) == "disabled"
            button.invoke()
        assert pane.driver.connection.commands.count("FUNC:START") == starts
        pane.apply_group("test")
        until(lambda: pane.job is None)
        assert pane.test_snapshot["TRGMODE"] == 2
        assert pane.driver.connection.commands.count("FUNC:START") == starts
        for button in (pane.start_button, pane.bus_trigger_button):
            assert str(button.cget("state")) == "normal"
        assert str(pane.listen_button.cget("state")) == "disabled"
        assert "仪器触发方式：电脑 / 总线" in pane.trigger_hint.get()
        with patch("tkinter.messagebox.askokcancel", return_value=False):
            pane.bus_trigger_button.invoke()
        assert pane.job is None and not pane.driver.active
        assert pane.driver.connection.commands.count("FUNC:START") == starts
        pane.mode_choice.set("电压击穿")
        pane.mode_edited()
        assert "切换工作模式" in pane.trigger_hint.get()
        pane.start()  # Direct calls also enforce the mode-selection guard.
        assert pane.driver.connection.commands.count("FUNC:START") == starts
        pane.mode_choice.set("普通方案")
        pane.mode_edited()
        pane.test_form.variables["MEAMODE"].set("连续循环")
        pane.test_form.variables["RPTINT"].set("1.5")
        pane.apply_group("test")
        until(lambda: pane.job is None)
        pane.bus_trigger_button.invoke()
        until(lambda: len(pane.history) >= 5)
        assert pane.driver.connection.commands.count("FUNC:START") == starts + 1
        assert str(pane.start_button.cget("state")) == "disabled"
        assert str(pane.bus_trigger_button.cget("state")) == "disabled"
        assert "再次触发前" in pane.trigger_hint.get()
        assert pane.driver.active
        assert pane.driver.connection.values["SYST:MEA:MEAMODE"] == "2"
        pane.stop()
        until(lambda: not pane.driver.active and pane.stop_future is None and pane.job is None)
        pane.clear_results()
        pane.test_form.variables["MEAMODE"].set("普通（一次）")
        pane.apply_group("test")
        until(lambda: pane.job is None)
        pane.mode_choice.set("电压击穿")
        pane.switch_mode()
        until(lambda: pane.job is None and pane.normal_mode == 1 and pane.break_snapshot is not None)
        pane.break_form.variables["STEP"].set("3")
        pane.break_form.variables["VOLTE"].set("200")
        pane.apply_breakdown()
        until(lambda: pane.job is None)
        pane.start()
        until(lambda: len(pane.history) == 3)
        pane.stop()
        until(lambda: not pane.driver.active and pane.stop_future is None and pane.job is None)
        results_file = folder / "results.csv"
        with patch("tkinter.filedialog.asksaveasfilename", return_value=str(results_file)):
            pane.export_results()
        assert len(results_file.read_text(encoding="utf-8-sig").splitlines()) == 4
        pane.show_help()
        root.update()
        def labels(widget):
            output = []
            try: output.append(str(widget.cget("text")))
            except tk.TclError: pass
            for child in widget.winfo_children(): output.extend(labels(child))
            return output
        assert not any("待实机" in label or "待验证" in label or "单位待核对" in label for label in labels(root))
        for child in pane.winfo_children():
            if isinstance(child, tk.Toplevel): child.destroy()
        if len(sys.argv) > 1:
            pane.mode_choice.set("普通方案")
            pane.switch_mode()
            until(lambda: pane.job is None and pane.normal_mode == 0)
            app.notebook.select(pane)
            pane.tabs.select(pane.system_tab if len(sys.argv) > 2 and sys.argv[2] == "system" else pane.program_tab)
            root.geometry("1020x790+30+30")
            root.deiconify()
            root.update()
            # Capture only this test window, even if another app overlaps it.
            import ctypes
            from ctypes import wintypes
            from PIL import Image
            user, gdi = ctypes.windll.user32, ctypes.windll.gdi32
            user.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
            user.GetAncestor.restype = wintypes.HWND
            hwnd = user.GetAncestor(root.winfo_id(), 2)
            rect = wintypes.RECT()
            user.GetWindowRect(hwnd, ctypes.byref(rect))
            width, height = rect.right - rect.left, rect.bottom - rect.top
            user.GetWindowDC.argtypes = (wintypes.HWND,)
            user.GetWindowDC.restype = wintypes.HDC
            gdi.CreateCompatibleDC.argtypes = (wintypes.HDC,)
            gdi.CreateCompatibleDC.restype = wintypes.HDC
            gdi.CreateCompatibleBitmap.argtypes = (wintypes.HDC, ctypes.c_int, ctypes.c_int)
            gdi.CreateCompatibleBitmap.restype = wintypes.HBITMAP
            gdi.SelectObject.argtypes = (wintypes.HDC, wintypes.HGDIOBJ)
            gdi.SelectObject.restype = wintypes.HGDIOBJ
            user.PrintWindow.argtypes = (wintypes.HWND, wintypes.HDC, wintypes.UINT)
            screen = user.GetWindowDC(hwnd)
            memory = gdi.CreateCompatibleDC(screen)
            bitmap = gdi.CreateCompatibleBitmap(screen, width, height)
            previous = gdi.SelectObject(memory, bitmap)
            class Info(ctypes.Structure):
                _fields_ = [("size", wintypes.DWORD), ("width", wintypes.LONG), ("height", wintypes.LONG),
                            ("planes", wintypes.WORD), ("bits", wintypes.WORD), ("compression", wintypes.DWORD),
                            ("image_size", wintypes.DWORD), ("x", wintypes.LONG), ("y", wintypes.LONG),
                            ("colors", wintypes.DWORD), ("important", wintypes.DWORD)]
            info = Info(ctypes.sizeof(Info), width, -height, 1, 32, 0, 0, 0, 0, 0, 0)
            buffer = ctypes.create_string_buffer(width * height * 4)
            gdi.GetDIBits.argtypes = (wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT, ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT)
            gdi.DeleteObject.argtypes = (wintypes.HGDIOBJ,)
            gdi.DeleteDC.argtypes = (wintypes.HDC,)
            user.ReleaseDC.argtypes = (wintypes.HWND, wintypes.HDC)
            try:
                assert user.PrintWindow(hwnd, memory, 2)
                assert gdi.GetDIBits(memory, bitmap, 0, height, buffer, ctypes.byref(info), 0)
                Image.frombytes("RGB", (width, height), buffer.raw, "raw", "BGRX").save(sys.argv[1])
            finally:
                gdi.SelectObject(memory, previous)
                gdi.DeleteObject(bitmap)
                gdi.DeleteDC(memory)
                user.ReleaseDC(hwnd, screen)
            root.withdraw()
        pane.disconnect()
        until(lambda: pane.driver is None and pane.job is None)
        assert not errors, errors
        print("PASS full simulated TH9110 UI: five types, structure/undo, write+backup, storage, current-step edit, cyclic start/stop, breakdown, CSV, help, clean labels. No hardware used.", flush=True)
    finally:
        app.exit(force=True)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                if not root.winfo_exists(): break
                root.update()
            except tk.TclError: break
            time.sleep(.005)
