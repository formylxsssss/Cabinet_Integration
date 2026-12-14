"""Preview and configure a signal file before loading it into a channel editor."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tkinter as tk
from tkinter import ttk

from .dg4202 import val
from .signal_files import RAW_TYPES, load_signal
from .file_playback import playback_text, validate_playback
from .waveform_view import WaveformView


class SignalImportDialog(tk.Toplevel):
    def __init__(self, app, channel, path, on_import, frequency=1000, playback_period=None,
                 use_rate=True, signal=None):
        super().__init__(app.root)
        self.app = app
        self.path = path
        self.on_import = on_import
        self.channel_frequency = frequency
        self.signal = signal
        self.future = None
        self.poll_id = None
        self.worker = ThreadPoolExecutor(max_workers=1)
        self.title(f"CH{channel} · 导入信号文件")
        self.geometry("760x820")
        self.minsize(740, 580)
        self.transient(app.root)
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.encoding = tk.StringVar(value="PCM 16位有符号")
        self.byte_order = tk.StringVar(value="小端")
        self.sample_rate = tk.StringVar(value="48000")
        self.channels = tk.StringVar(value="1")
        self.channel = tk.StringVar(value="1")
        self.resample = tk.BooleanVar(value=True)
        self.use_rate = tk.BooleanVar(value=use_rate)
        self.playback_mode = tk.StringVar(value="连续循环" if playback_period is None else "间隔播放")
        self.playback_period = tk.StringVar(value=f"{playback_period:.12g}" if playback_period is not None else "1")
        self.period_unit = tk.StringVar(value="s")
        self.playback_info = tk.StringVar(value="解析文件后显示单次播放和等待时间。")
        self.feedback = tk.StringVar(value="正在读取文件…")
        outer = ttk.Frame(self, padding=12)
        outer.pack(fill="both", expand=True)
        actions = ttk.Frame(outer)
        actions.pack(side="bottom", fill="x", pady=(10, 0))
        scroll = ttk.Scrollbar(outer, orient="vertical")
        scroll.pack(side="right", fill="y")
        canvas = self.scroll_canvas = tk.Canvas(outer, highlightthickness=0, yscrollcommand=scroll.set,
                                                background="#f0f4f8")
        canvas.pack(fill="both", expand=True)
        scroll.configure(command=canvas.yview)
        pane = ttk.Frame(canvas, padding=(4, 4, 12, 8))
        window = canvas.create_window(0, 0, window=pane, anchor="nw")
        pane.bind("<Configure>", lambda _: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda event: canvas.itemconfigure(window, width=event.width))
        self.bind("<MouseWheel>", lambda event: canvas.yview_scroll(-int(event.delta / 120), "units"))
        self.bind("<Button-4>", lambda _: canvas.yview_scroll(-1, "units"))
        self.bind("<Button-5>", lambda _: canvas.yview_scroll(1, "units"))
        ttk.Label(pane, text=Path(path).name, style="Section.TLabel", wraplength=610).pack(anchor="w")
        ttk.Label(pane, text=str(Path(path).parent), style="Muted.TLabel", wraplength=610).pack(
            anchor="w", pady=(2, 10))
        options = ttk.Frame(pane)
        options.pack(fill="x")
        extension = Path(path).suffix.lower()
        row = 0

        def field(label, variable, values=None):
            nonlocal row
            ttk.Label(options, text=label).grid(row=row, column=0, sticky="w", pady=3, padx=(0, 12))
            widget = (ttk.Combobox(options, textvariable=variable, values=values, state="readonly", width=25)
                      if values else ttk.Entry(options, textvariable=variable, width=28))
            widget.grid(row=row, column=1, sticky="w", pady=3)
            row += 1

        if extension == ".raw" and signal is None:
            field("采样编码", self.encoding, list(RAW_TYPES))
        if extension in {".raw", ".raf"} and signal is None:
            field("字节序", self.byte_order, ("小端", "大端"))
        if extension == ".raw" and signal is None:
            field("采样率 (Sa/s)", self.sample_rate)
            field("交错排列的通道数", self.channels)
        if extension in {".raw", ".wav"}:
            if signal is None:
                field("导入第几个通道", self.channel)
            ttk.Checkbutton(pane, text="按文件原时长播放（整段频率 = 1 ÷ 文件时长）",
                            variable=self.use_rate).pack(anchor="w", pady=(6, 0))
        if signal is None:
            ttk.Checkbutton(pane, text="超出 16,384 点时重采样整个文件", variable=self.resample).pack(anchor="w", pady=(6, 0))
        ttk.Label(pane, text="重采样会减少采样点，可能丢失高频细节。",
                  style="Muted.TLabel", wraplength=610).pack(anchor="w", pady=(2, 8))
        self.chart = WaveformView(pane, channel, self.preview_settings)
        self.chart.pack(fill="x")
        ttk.Label(pane, text="上图预览文件波形形状，未绘制间隔等待段。", style="Muted.TLabel").pack(anchor="w", pady=(4, 0))
        ttk.Label(pane, textvariable=self.feedback, wraplength=610).pack(anchor="w", pady=8)
        playback = ttk.LabelFrame(pane, text="这段文件如何播放", padding=12)
        playback.pack(fill="x", pady=(2, 10))
        modes = ttk.Frame(playback)
        modes.pack(fill="x")
        for name in ("连续循环", "间隔播放"):
            ttk.Radiobutton(modes, text=name, variable=self.playback_mode, value=name).pack(side="left", padx=(0, 20))
        timing = ttk.Frame(playback)
        timing.pack(fill="x", pady=8)
        ttk.Label(timing, text="每隔").pack(side="left")
        self.period_entry = ttk.Entry(timing, textvariable=self.playback_period, width=14)
        self.period_entry.pack(side="left", padx=6)
        self.unit_choice = ttk.Combobox(timing, textvariable=self.period_unit, values=("s", "ms"),
                                        state="readonly", width=5)
        self.unit_choice.pack(side="left")
        ttk.Label(timing, text="开始播放一次整段文件").pack(side="left", padx=6)
        ttk.Label(playback, textvariable=self.playback_info, style="State.TLabel", wraplength=630).pack(anchor="w")
        ttk.Label(playback, text="间隔按两次开始之间计时，至少为“单次时长 + 1 µs”。\n"
                  "仪器内部定时，每次从文件首点播放一遍。等待期间输出接口保持启用。",
                  style="Muted.TLabel", wraplength=630).pack(anchor="w", pady=(6, 0))
        explanation = ttk.LabelFrame(pane, text="时长、衔接与幅度说明", padding=12)
        explanation.pack(fill="x")
        explanations = (
            "整段频率：整个文件每秒播放几遍，不是内部信号的振荡频率。\n例如，20 ms 的文件对应 50 Hz。",
            "连续循环：结尾立即从头播放。首尾电平和变化趋势接得上才平滑，\n软件不会自动消除跳变。",
            "文件时长：WAV 自动读取，RAW 依赖填写的采样率。\n未按文件时长播放或文件无时长时，使用主界面频率，会改变播放速度。",
            "实际幅度：文件提供相对幅值，输出电压由幅度、偏置和负载决定。\n载入后点击主界面的「应用参数」，再启用输出。",
        )
        for index, explanation_text in enumerate(explanations):
            ttk.Label(explanation, text=explanation_text, style="Muted.TLabel", wraplength=630,
                      justify="left").pack(anchor="w", pady=(0 if index == 0 else 7, 0))
        self.preview_button = ttk.Button(actions, text="重新预览", command=self.preview)
        if signal is None:
            self.preview_button.pack(side="left")
        else:
            ttk.Label(actions, text="使用已载入的波形数据", style="Muted.TLabel").pack(side="left")
        self.import_button = ttk.Button(actions, text="载入通道", command=self.accept, style="Primary.TButton", state="disabled")
        self.import_button.pack(side="right")
        ttk.Button(actions, text="取消", command=self.close).pack(side="right", padx=6)
        for variable in (self.encoding, self.byte_order, self.sample_rate, self.channels, self.channel, self.resample):
            variable.trace_add("write", self.changed)
        for variable in (self.use_rate, self.playback_mode, self.playback_period, self.period_unit):
            variable.trace_add("write", self.update_playback)
        self.update_playback()
        self.grab_set()
        if signal is None:
            self.preview()
        else:
            self.show_signal(signal)

    def changed(self, *_):
        self.signal = None
        self.import_button.configure(state="disabled")
        self.feedback.set("参数已修改，请重新预览。")
        self.chart.schedule()
        self.update_playback()

    def timing(self):
        frequency = (self.signal.frequency if self.use_rate.get() and self.signal.frequency is not None
                     else self.channel_frequency)
        period = (val(self.playback_period.get(), "播放间隔") * (1e-3 if self.period_unit.get() == "ms" else 1)
                  if self.playback_mode.get() == "间隔播放" else None)
        validate_playback(frequency, period)
        return frequency, period

    def update_playback(self, *_):
        if hasattr(self, "chart"):
            self.chart.schedule()
        interval = self.playback_mode.get() == "间隔播放"
        self.period_entry.configure(state="normal" if interval else "disabled")
        self.unit_choice.configure(state="readonly" if interval else "disabled")
        if self.signal is None:
            self.playback_info.set("解析文件后显示单次播放和等待时间。")
            if hasattr(self, "import_button"):
                self.import_button.configure(state="disabled")
            return
        try:
            frequency, period = self.timing()
            self.playback_info.set(playback_text(frequency, period))
            self.import_button.configure(state="normal")
        except ValueError as exc:
            self.playback_info.set(str(exc))
            self.import_button.configure(state="disabled")

    def preview_settings(self):
        if self.signal is None:
            raise ValueError("等待预览")
        frequency = self.signal.frequency if self.use_rate.get() and self.signal.frequency else self.channel_frequency
        return "CUSTOM", frequency, 0, 0, 50, self.signal.points, 1, "归一化"

    def preview(self):
        if self.future is not None:
            return
        self.signal = None
        self.import_button.configure(state="disabled")
        try:
            channels = val(self.channels.get(), "通道数")
            selected = val(self.channel.get(), "导入通道")
            if not channels.is_integer() or not selected.is_integer():
                raise ValueError("通道编号和通道数请输入整数。")
            settings = dict(encoding=self.encoding.get(), byte_order="little" if self.byte_order.get() == "小端" else "big",
                            sample_rate=val(self.sample_rate.get(), "采样率"), channels=int(channels),
                            channel=int(selected), resample=self.resample.get())
        except ValueError as exc:
            self.feedback.set(str(exc))
            return
        self.preview_button.configure(state="disabled")
        self.feedback.set("正在解析信号文件…")
        self.future = self.worker.submit(load_signal, self.path, **settings)
        self.poll_id = self.after(40, self.poll)

    def poll(self):
        self.poll_id = None
        if not self.future.done():
            self.poll_id = self.after(40, self.poll)
            return
        future = self.future
        self.future = None
        self.preview_button.configure(state="normal")
        try:
            signal = future.result()
        except Exception as exc:
            self.feedback.set(f"无法读取：{exc}")
            return
        # Settings may have been edited while decoding.
        if self.feedback.get() == "参数已修改，请重新预览。":
            return
        self.show_signal(signal)

    def show_signal(self, signal):
        self.signal = signal
        details = f"{signal.description}\n原始 {signal.original_points:,} 点 → 上传 {len(signal.points):,} 点"
        if signal.duration:
            details += f" · 时长 {signal.duration:.6g} s · 重复频率 {signal.frequency:.8g} Hz"
        self.feedback.set(details)
        self.chart.schedule()
        self.update_playback()

    def accept(self):
        if self.signal is not None:
            try:
                _, period = self.timing()
            except ValueError:
                self.update_playback()
                return
            self.on_import(self.signal, self.use_rate.get(), period)
            self.close()

    def close(self):
        if self.poll_id is not None:
            self.after_cancel(self.poll_id)
        if self.future is not None: self.future.cancel()
        self.worker.shutdown(wait=False)
        self.destroy()
