import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("td_offline_installer", ROOT / "安装修复.py")
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


class LinuxInstallerTests(unittest.TestCase):
    def test_only_pinned_libraries_are_selected_and_pip_is_not_needed(self):
        wheels = installer.select_wheels(ROOT / "wheels")
        self.assertEqual(len(wheels), 6)
        self.assertFalse(any(path.name.startswith("pip-") for path in wheels))

    def test_all_pinned_wheels_can_be_unpacked_into_one_private_directory(self):
        with tempfile.TemporaryDirectory() as temporary:
            destination = Path(temporary) / "vendor"
            destination.mkdir()
            installer.unpack_wheels(installer.select_wheels(ROOT / "wheels"), destination)
            self.assertEqual(len(list(destination.glob("*.dist-info"))), 6)
            self.assertTrue((destination / "PIL/Image.py").is_file())
            self.assertTrue(list(destination.glob("PIL/*.so")))
            self.assertTrue((destination / "pyvisa_py/__init__.py").is_file())

    def test_unsafe_wheel_and_unknown_install_scheme_are_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            destination = root / "vendor"
            destination.mkdir()
            for name in ("../outside.py", "example.data/purelib/file.py"):
                archive = root / "bad.whl"
                with zipfile.ZipFile(archive, "w") as output:
                    output.writestr(name, "pass")
                with self.assertRaises(ValueError):
                    installer.unpack_wheels([archive], destination)
            self.assertFalse((root / "outside.py").exists())

    def run_install(self, root, validation_fails=False):
        target = root / "installed"
        commands = []
        def run(command, **kwargs):
            commands.append(command)
            self.assertEqual(command[0], sys.executable)
            self.assertIn("-I", command)
            self.assertIn("-S", command)
            self.assertFalse(any(value in {"pip", "venv", "apt", "apt-get"} for value in command))
            if validation_fails:
                raise subprocess.CalledProcessError(1, command)
            return subprocess.CompletedProcess(command, 0)
        with patch.object(installer.sys, "platform", "linux"), \
             patch.object(installer.sys, "version_info", (3, 8, 10)), \
             patch.object(installer.os, "geteuid", return_value=1000, create=True), \
             patch.object(installer.platform, "machine", return_value="x86_64"), \
             patch.object(installer.platform, "libc_ver", return_value=("glibc", "2.31")), \
             patch.object(installer.ctypes.util, "find_library", return_value="libusb-1.0.so.0"), \
             patch.object(installer.subprocess, "run", side_effect=run), \
             patch.object(installer.shutil, "which", return_value=None), \
             patch.dict(sys.modules, {"tkinter": types.ModuleType("tkinter")}), \
             patch.dict(os.environ, {"XDG_DATA_HOME": str(root / "menu")}), \
             patch.object(sys, "argv", ["安装修复.py", "--offline", "--prefix", str(target)]):
            installer.main()
        return target, commands

    def test_install_writes_private_launcher_without_touching_system_packages(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target, commands = self.run_install(root)
            self.assertEqual(len(commands), 1)
            self.assertTrue((target / "vendor/PIL/Image.py").is_file())
            self.assertTrue((target / "安装修复.py").is_file())
            self.assertTrue((target / "示波器通信进程.py").is_file())
            self.assertNotIn(".venv", (target / "启动.sh").read_text(encoding="utf-8"))
            self.assertIn("启动器.py", (target / "启动.sh").read_text(encoding="utf-8"))
            self.assertTrue((root / "menu/applications/td-cabinet.desktop").is_file())

    def test_failed_import_check_keeps_previous_vendor_and_does_not_install_launcher(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            vendor = root / "installed/vendor"
            vendor.mkdir(parents=True)
            (vendor / "previous.txt").write_text("keep", encoding="utf-8")
            with self.assertRaises(subprocess.CalledProcessError):
                self.run_install(root, validation_fails=True)
            self.assertEqual((vendor / "previous.txt").read_text(encoding="utf-8"), "keep")
            self.assertFalse((root / "installed/启动.sh").exists())


if __name__ == "__main__": unittest.main()
