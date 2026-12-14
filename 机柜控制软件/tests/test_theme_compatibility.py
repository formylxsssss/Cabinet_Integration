import importlib.util
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import Mock, patch


class ThemeCompatibilityTests(unittest.TestCase):
    def test_theme_uses_python38_font_api_without_new_nametofont_arguments(self):
        # Python 3.8.10 nametofont(name) accepts no root keyword. Its Font
        # constructor does support root/name/exists; exercise those old signatures.
        tkinter = types.ModuleType("tkinter")
        fonts = types.ModuleType("tkinter.font")
        ttk = types.ModuleType("tkinter.ttk")
        root = Mock()
        configured = []
        def nametofont(name):
            return Mock()
        def font(root=None, font=None, name=None, exists=False):
            configured.append((root, name, exists))
            return Mock()
        fonts.nametofont = nametofont
        fonts.Font = font
        fonts.families = lambda root=None, displayof=None: ("Noto Sans CJK SC",)
        tkinter.font, tkinter.ttk = fonts, ttk
        ttk.Style = lambda root=None: Mock()
        path = Path(__file__).resolve().parents[1] / "instrument_control/theme.py"
        spec = importlib.util.spec_from_file_location("td_theme_python38", path)
        module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"tkinter": tkinter, "tkinter.font": fonts, "tkinter.ttk": ttk}):
            spec.loader.exec_module(module)
            self.assertEqual(module.apply_theme(root), "Noto Sans CJK SC")
        self.assertEqual(configured, [(root, "TkDefaultFont", True)])


if __name__ == "__main__": unittest.main()
