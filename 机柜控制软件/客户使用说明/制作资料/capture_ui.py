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
        shot('01_设备连接',app.connections)
        app.connect(simulation=True)
        for p in (app.scope,app.amplifier,app.power,app.safety):p.connect(simulate=True)
        done()
        shot('02_连接完成',app.connections)
        shot('03_信号发生器',app.generator_page)
        # Capture actual built-in mode dialogs using the connected simulator.
        d=SyncDialog(app,app.driver.read_sync());wait();shot('04_双通道同步',window=d);d.destroy()
        d=ModeDialog(app,1,'CW','BURS',app.driver.read_mode_values(1,'BURS'),app.driver.read(1));wait();shot('05_N周期脉冲串',window=d);d.destroy()
        d=ModeDialog(app,1,'CW','SWE',app.driver.read_mode_values(1,'SWE'),app.driver.read(1));wait();shot('06_扫频',window=d);d.destroy()
        import wave,struct,math
        sample=Path(__file__).parent/'脉冲信号示例.wav'
        with wave.open(str(sample),'wb') as w:
            w.setparams((1,2,48000,0,'NONE','not compressed'))
            w.writeframes(b''.join(struct.pack('<h',int(24000*math.sin(2*math.pi*1600*i/48000)*math.exp(-i/210))) for i in range(960)))
        d=SignalImportDialog(app,1,str(sample),lambda *a:None,playback_period=1)
        wait(lambda:d.future is None,5);wait();shot('07_导入信号文件',window=d);d.close()
        app.notebook.select(app.scope);wait(seconds=2)
        shot('08_示波器',app.scope)
        # Select timebase/trigger subtab in the real view.
        def notebooks(widget):
            out=[]
            for c in widget.winfo_children():
                if isinstance(c,ttk.Notebook):out.append(c)
                out+=notebooks(c)
            return out
        notebooks(app.scope)[0].select(1)
        shot('09_示波器触发',app.scope)
        app.amplifier.gain.set('10');app.amplifier.apply();done()
        shot('10_功放控制',app.amplifier)
        app.amplifier.tabs.select(1);app.amplifier.input_panel.channel.set('CH1');app.amplifier.input_panel.start();wait(lambda:not app.amplifier.input_panel.pending,8)
        app.amplifier.canvas.yview_moveto(.4);wait()
        shot('11_功放理想输出',app.amplifier)
        shot('12_电源输出',app.power)
        app.power.extras.refresh_memory();done()
        tabs=app.power.extras.memory_page.master;tabs.select(app.power.extras.memory_page)
        shot('13_电源Memory',app.power)
        app.power.extras.refresh_system();done();tabs.select(app.power.extras.system_page)
        shot('14_电源系统',app.power)
        s=app.safety
        shot('15_安规普通方案',s)
        s.test_form.variables['TRGMODE'].set('电脑 / 总线');s.apply_group('test');done()
        s.tabs.select(s.system_tab);shot('16_安规测试设置',s)
        s.tabs.select(s.files_tab);shot('17_安规文件备份',s)
        s.mode_choice.set('电压击穿');s.switch_mode();done();shot('18_电压击穿',s)
        s.mode_choice.set('普通方案');s.switch_mode();done()
        s.start();wait(lambda:len(s.history)>=3,6)
        s.stop();wait(lambda:s.stop_future is None and s.job is None,5)
        s.tabs.select(s.result_tab);shot('19_安规结果',s)
    finally:
        app.exit(force=True)
        wait(seconds=8)
