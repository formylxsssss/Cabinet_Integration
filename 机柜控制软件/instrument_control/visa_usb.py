"""USB VISA connection shared by instrument drivers."""

from functools import lru_cache
import re
import sys
from .resources import registry


class CommunicationError(Exception):
    pass


@lru_cache(maxsize=1)
def resource_manager():
    backend = "@ivi" if sys.platform == "win32" else "@py"
    try:
        import pyvisa

        return pyvisa.ResourceManager(backend)
    except Exception as exc:
        dependency = "NI-VISA（含 USBTMC 驱动）" if backend == "@ivi" else "PyVISA-py、PyUSB 和 libusb"
        raise CommunicationError(
            f"无法启动 USB VISA。请检查 PyVISA 和 {dependency}。\n{exc}"
        ) from exc


def is_usb_instrument(address):
    return re.fullmatch(r"USB\d*::.+::INSTR", address, re.IGNORECASE) is not None


def usb_identity(address):
    """VISA backends may use decimal or 0x-prefixed vendor/product IDs."""
    if not is_usb_instrument(address):
        return None
    try:
        values = address.split("::")[1:3]
        if len(values) != 2:
            return None
        return tuple(int(value, 16 if value.lower().startswith("0x") else 10) for value in values)
    except ValueError:
        return None


def list_usb(product=None):
    manager = resource_manager()
    try:
        addresses = sorted(addr for addr in manager.list_resources("USB?*::INSTR") if is_usb_instrument(addr))
        if product is not None:
            addresses = [address for address in addresses if usb_identity(address) == (0x1AB1, product)]
        return addresses
    except Exception as exc:
        raise CommunicationError(f"扫描 USB 仪器失败。\n{exc}") from exc


class UsbVisa:
    def __init__(self, address):
        if not is_usb_instrument(address):
            raise CommunicationError("请选择 USB VISA 地址。")
        self.manager = resource_manager()
        self.device = None
        try:
            self.device = self.manager.open_resource(address, open_timeout=3000)
            self.device.timeout = 4000
            self.device.write_termination = "\n"
            # DG4202 can return two newlines before USBTMC end-of-message.
            # Read the whole USB message so the next query sees only its own reply.
            self.device.read_termination = None
            registry.add(self)
        except Exception as exc:
            self.close()
            raise CommunicationError(f"无法打开 USB 仪器。\n{address}\n{exc}") from exc

    def query(self, command):
        try:
            reply = self.device.query(command).strip()
        except Exception as exc:
            raise CommunicationError(f"读取失败 {command}\n{exc}") from exc
        if not reply:
            raise CommunicationError(f"仪器返回空响应 {command}")
        return reply

    def query_block(self, command):
        try:
            self.device.write(command)
            reply = self.device.read_raw(size=256 * 1024)
        except Exception as exc:
            raise CommunicationError(f"读取失败 {command}\n{exc}") from exc
        if reply[:1] != b"#" or not reply[1:2].isdigit():
            raise CommunicationError(f"仪器未返回二进制数据块 {command}")
        digits = int(reply[1:2])
        start = 2 + digits
        length = reply[2:start]
        if not length.isdigit() or len(reply) < start + int(length):
            raise CommunicationError(f"仪器返回的二进制数据块不完整 {command}")
        return reply[start:start + int(length)]

    def write(self, command):
        try:
            self.device.write(command)
        except Exception as exc:
            raise CommunicationError(f"发送失败 {command[:70]}\n{exc}") from exc

    def close(self):
        # PyVISA shares the manager across instruments for the lifetime of the process.
        # Closing it here would also close every other open USB instrument session.
        if self.device is not None:
            try:
                self.device.close()
            finally:
                self.device = None
                registry.remove(self)


def close_resource_manager():
    if resource_manager.cache_info().currsize:
        try:
            resource_manager().close()
        finally:
            resource_manager.cache_clear()
