from pathlib import Path
import sys,time,textwrap,tkinter as tk
from tkinter import ttk
from contextlib import ExitStack
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT))
from instrument_control.ui import Application,ModeDialog,SyncDialog
from instrument_control.signal_import_ui import SignalImportDialog

OUT=Path(__file__).parent/'截图'
OUT.mkdir(exist_ok=True)
# Reuse the application's own-window capture helper, with no desktop capture.
source=(ROOT/'tests/helpers/th9110_ui_smoke.py').read_text(encoding='utf-8')
part=source[source.index('            # Capture only'):source.index('            root.withdraw()',source.index('            # Capture only'))]
part=textwrap.dedent(part).replace('root.winfo_id()','window.winfo_id()').replace('sys.argv[1]','str(path)')
exec('def capture(window,path):\n'+textwrap.indent(part,'    '))

with ExitStack() as stack:
    stack.enter_context(patch('tkinter.messagebox.askokcancel',return_value=True))
    for target in ('ui.UsbVisa','scope_ui.ScopeProcess','amplifier_ui.SerialTransport','power_ui.SerialSCPI','safety_workbench.THSerial','safety_workbench.THVisa'):
        stack.enter_context(patch('instrument_control.'+target,side_effect=AssertionError('Documentation capture uses no hardware')))
    root=tk.Tk(); root.geometry('1280x980+10+10')
    app=Application(root,auto_scan=False);root.geometry('1280x980+10+10')
    errors=[];root.report_callback_exception=lambda *a:errors.append(a)
    def wait(condition=lambda:False,seconds=.4):
        end=time.monotonic()+seconds
        while time.monotonic()<end:
            root.update();time.sleep(.015)
            if condition():break
        assert not errors,errors
    def done():
        wait(lambda:app.job is None and all(p.job is None for p in (app.scope,app.amplifier,app.power,app.safety)),8)
    def shot(name,page=None,window=None):
        if page is not None:app.notebook.select(page)
        wait();capture(window or root,OUT/(name+'.png'));print(name,flush=True)
    try:
        app.connect(simulation=True)
        for p in (app.scope,app.amplifier):p.connect(simulate=True)
        done()
        app.notebook.select(app.scope);wait()
        app.scope.show_frame(*app.scope.driver.screen())
        shot('08_示波器',app.scope)
        def findtabs(w):
            for c in w.winfo_children():
                if isinstance(c,ttk.Notebook):return c
                found=findtabs(c)
                if found:return found
        findtabs(app.scope).select(1)
        app.scope.show_frame(*app.scope.driver.screen())
        shot('09_示波器触发',app.scope)
        app.panels[1].load.set('自定义');app.panels[1].custom_load.set('10000')
        app.panels[1].apply();done()
        app.amplifier.gain.set('10');app.amplifier.apply();done()
        app.notebook.select(app.amplifier)
        app.amplifier.tabs.select(1);app.amplifier.input_panel.channel.set('CH1')
        app.amplifier.input_panel.start();wait(lambda:not app.amplifier.input_panel.pending,8)
        app.amplifier.canvas.yview_moveto(.4);wait()
        shot('11_功放理想输出',app.amplifier)
    finally:
        app.exit(force=True)
        wait(seconds=8)
