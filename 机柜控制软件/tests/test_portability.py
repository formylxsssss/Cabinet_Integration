import ast
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from instrument_control.visa_usb import list_usb, usb_identity, resource_manager


class PortabilityTests(unittest.TestCase):
    def test_decimal_and_hex_usb_ids_are_equivalent(self):
        self.assertEqual(usb_identity("USB0::0x1AB1::0x0641::SERIAL::INSTR"), (6833, 1601))
        self.assertEqual(usb_identity("USB0::6833::1601::SERIAL::0::INSTR"), (6833, 1601))
        self.assertEqual(usb_identity("USB0::0X1AB1::0X0610::SERIAL::INSTR"), (6833, 1552))
        self.assertIsNone(usb_identity("USB0::invalid::1601::SERIAL::INSTR"))
        self.assertIsNone(usb_identity("TCPIP0::host::INSTR"))

    def test_usb_scan_preserves_backend_address_and_filters_numeric_model(self):
        addresses = ("USB0::6833::1601::GEN::0::INSTR", "USB0::0x1AB1::0x0610::SCOPE::INSTR", "ASRL1::INSTR")
        with patch("instrument_control.visa_usb.resource_manager", return_value=Mock(list_resources=lambda _: addresses)):
            self.assertEqual(list_usb(0x0641), [addresses[0]])
            self.assertEqual(list_usb(0x0610), [addresses[1]])
            self.assertEqual(set(list_usb()), set(addresses[:2]))

    def test_linux_uses_python_backend_and_windows_keeps_ni(self):
        for platform, backend in (("linux", "@py"), ("win32", "@ivi")):
            resource_manager.cache_clear()
            with patch("instrument_control.visa_usb.sys.platform", platform), patch("pyvisa.ResourceManager") as manager:
                resource_manager()
                manager.assert_called_once_with(backend)
        resource_manager.cache_clear()

    def test_source_parses_as_python_38(self):
        root = Path(__file__).resolve().parents[1]
        for path in [root / "main.py", root / "安装修复.py", root / "启动器.py", root / "示波器通信进程.py", *root.joinpath("instrument_control").glob("*.py"), *root.joinpath("deploy/linux").glob("*.py")]:
            with self.subTest(path=path.name):
                ast.parse(path.read_text(encoding="utf-8"), filename=str(path), feature_version=8)


if __name__ == "__main__":
    unittest.main()
