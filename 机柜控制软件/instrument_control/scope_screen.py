"""Aspect-preserving display of the instrument's screen image."""

import tkinter as tk

from PIL import Image, ImageTk


class ScopeScreen(tk.Canvas):
    def __init__(self, parent):
        super().__init__(parent, background="#101a26", highlightthickness=0, width=600, height=420)
        self.frame = None
        self.photo = None
        self.hint = "连接示波器后自动显示仪器屏幕"
        self.picture = self.create_image(0, 0)
        self.label = self.create_text(0, 0, fill="#c7d8e7", justify="center")
        self.bind("<Configure>", self.draw)

    def show(self, frame, hint=""):
        self.frame = frame
        self.hint = hint
        self.draw()

    def draw(self, _=None):
        width, height = self.winfo_width(), self.winfo_height()
        if width <= 1 or height <= 1:
            return
        self.coords(self.picture, width / 2, height / 2)
        self.coords(self.label, width / 2, height / 2)
        self.itemconfigure(self.label, text=self.hint if self.frame is None else "")
        if self.frame is None:
            self.itemconfigure(self.picture, image="")
            self.photo = None
            return
        scale = min(width / self.frame.width, height / self.frame.height)
        size = (max(1, round(self.frame.width * scale)), max(1, round(self.frame.height * scale)))
        image = self.frame.resize(size, Image.Resampling.BILINEAR)
        self.photo = ImageTk.PhotoImage(image, master=self)
        self.itemconfigure(self.picture, image=self.photo)
