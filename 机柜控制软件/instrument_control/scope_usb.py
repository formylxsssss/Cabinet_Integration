"""DHO USB transport with bounded, large USBTMC requests on PyVISA-py."""

import struct
import sys
from time import monotonic

from .visa_usb import CommunicationError, UsbVisa

MAX_MESSAGE = 16 * 1024 * 1024


def definite_block(reply):
    reply = reply.lstrip(b"\r\n")
    if reply[:1] != b"#" or reply[1:2] not in b"123456789" or not reply[1:2]:
        raise CommunicationError(f"屏幕数据块头无效，起始字节：{reply[:24]!r}")
    digits = int(reply[1:2])
    length = reply[2:2 + digits]
    start = 2 + digits
    if len(length) != digits or not length.isdigit():
        raise CommunicationError("屏幕数据块长度字段不完整。")
    size = int(length)
    if not 0 < size <= MAX_MESSAGE or len(reply) < start + size:
        raise CommunicationError("屏幕数据块不完整或超出允许大小。")
    if reply[start + size:].strip(b"\r\n"):
        raise CommunicationError("屏幕数据块后存在额外数据，通信状态未确认。")
    return reply[start:start + size]


def clear_tmc(interface, timeout=1.2):
    """USBTMC class clear, bounded independently of vendor abort implementations."""
    deadline = monotonic() + timeout
    device = interface.usb_dev
    index = interface.usb_intf.bInterfaceNumber
    def remaining():
        left = deadline - monotonic()
        if left <= 0:
            raise CommunicationError("USB 通信缓冲清理超时，请拔插示波器 USB 后重新连接。")
        return max(1, min(200, int(left * 1000)))
    reply = bytes(device.ctrl_transfer(0xA1, 5, 0, index, 1, timeout=remaining()))
    if reply != b"\x01":
        raise CommunicationError(f"USB 通信缓冲无法清理，状态 {reply.hex()}；请拔插示波器 USB。")
    for _ in range(32):
        reply = bytes(device.ctrl_transfer(0xA1, 6, 0, index, 2, timeout=remaining()))
        if len(reply) != 2 or reply[0] not in (1, 2):
            raise CommunicationError(f"USB 通信缓冲清理状态无效：{reply.hex()}。")
        if reply[0] == 1:
            # USBTMC clear recovers the device-side FIFO; clearing only OUT halt
            # follows the class clear sequence and does not reset instrument state.
            device.clear_halt(interface.usb_send_ep.bEndpointAddress)
            return
        if reply[1] & 1:
            try:
                interface.usb_recv_ep.read(64 * 1024, timeout=remaining())
            except Exception as error:
                # An empty FIFO may time out while the clear is pending.
                if getattr(error, "errno", None) != 110 and type(error).__name__ != "USBTimeoutError":
                    raise
    raise CommunicationError("USB 通信缓冲清理未完成，请拔插示波器 USB。")


def read_tmc_message(interface, timeout=4.5, chunk_size=64 * 1024, binary=False):
    """Read one EOM-delimited USBTMC message, not one endpoint packet at a time.

    Used only for the pinned PyVISA-py USBTMC interface. No global monkey patch.
    The separate process also enforces a deadline if a native call ignores one.
    """
    deadline = monotonic() + timeout
    result = bytearray()
    packet = int(interface.usb_recv_ep.wMaxPacketSize)
    def remaining():
        seconds = deadline - monotonic()
        if seconds <= 0:
            raise CommunicationError("USB 数据传输超过整次读取时限。")
        return max(1, min(2000, int(seconds * 1000)))
    while True:
        requested = min(chunk_size, MAX_MESSAGE - len(result))
        if requested <= 0:
            raise CommunicationError("USB 消息超过允许大小或缺少结束标志。")
        interface._btag = interface._btag % 255 + 1
        tag = interface._btag
        request = struct.pack("BBBx", 2, tag, tag ^ 255) + struct.pack("<LBBxx", requested, 0, 0)
        if interface.usb_send_ep.write(request, timeout=remaining()) != len(request):
            raise CommunicationError("USB 数据请求未完整发送。")
        # A USBTMC message can span several libusb reads. Do not issue another
        # REQUEST until the declared payload of this message has been consumed.
        size = ((requested + 12 + packet - 1) // packet) * packet
        raw = bytearray()
        def more():
            part = bytes(interface.usb_recv_ep.read(size, timeout=remaining()))
            remaining()
            if not part:
                raise CommunicationError(f"USB 数据包提前结束：已收 {len(raw)} 字节，请求 {requested} 字节。")
            raw.extend(part)
            if len(raw) > MAX_MESSAGE + 15:
                raise CommunicationError("USB 数据包超过允许大小。")
        while len(raw) < 12:
            more()
        if raw[0] != 2 or raw[1] != tag or raw[2] != (tag ^ 255):
            raise CommunicationError(f"USB 数据包标识不匹配：期望 {tag}，包头 {bytes(raw[:12]).hex()}；已停止使用此会话。")
        count = struct.unpack_from("<L", raw, 4)[0]
        if count > MAX_MESSAGE - len(result):
            raise CommunicationError(f"USB 声明长度超限：{count}，请求 {requested}，已收 {len(raw) - 12}。")
        if count > requested:
            # Permit a firmware oversized reply only if its definite IEEE block
            # independently establishes exactly the same bounded payload length.
            while len(raw) < min(12 + count, 23): more()
            body = bytes(raw[12:])
            digits = int(body[1:2]) if body[:1] == b"#" and body[1:2] in b"123456789" and body[1:2] else 0
            length = body[2:2 + digits]
            expected = 2 + digits + int(length) if digits and len(length) == digits and length.isdigit() else -1
            if not binary or result or count not in (expected, expected + 1, expected + 2):
                raise CommunicationError(f"USB 声明长度与请求不符：声明 {count}，请求 {requested}，已收 {len(raw) - 12}。")
        try:
            while len(raw) < 12 + count:
                more()
        except Exception as error:
            raise CommunicationError(f"USB 分段数据未收全：声明 {count}，已收 {len(raw) - 12}，请求 {requested}，标识 {tag}；{error}") from error
        extra = bytes(raw[12 + count:])
        if extra and (len(extra) > ((-count) % 4) or extra.strip(b"\x00")):
            raise CommunicationError(f"USB 数据包尾部异常：声明 {count}，额外 {len(extra)} 字节。")
        result.extend(raw[12:12 + count])
        if raw[8] & 1:
            return bytes(result)
        if count == 0:
            raise CommunicationError("USB 返回空数据且没有结束标志。")
        remaining()


class ScopeUsbVisa(UsbVisa):
    def __init__(self, address):
        super().__init__(address)
        try:
            interface = self._python_usb_interface()
            if interface is not None:
                clear_tmc(interface)
        except Exception:
            self.close()
            raise

    def _python_usb_interface(self):
        if not sys.platform.startswith("linux"):
            return None
        sessions = getattr(self.device.visalib, "sessions", {})
        session = sessions.get(self.device.session)
        interface = getattr(session, "interface", None)
        if interface is not None and type(interface).__module__ == "pyvisa_py.protocols.usbtmc" and type(interface).__name__ == "USBTMC":
            return interface
        return None

    def _message(self, command, binary=False):
        interface = self._python_usb_interface()
        try:
            self.device.write(command)
            if interface is not None:
                return read_tmc_message(interface, binary=binary)
            return self.device.read_raw(size=256 * 1024)
        except Exception as error:
            if interface is not None:
                try: clear_tmc(interface)
                except Exception as cleanup:
                    raise CommunicationError(f"{error}；清理残留数据失败：{cleanup}") from error
            raise

    def query(self, command):
        try:
            reply = self._message(command).decode("ascii").strip()
            if not reply:
                raise ValueError("收到空应答。")
            return reply
        except Exception as error:
            raise CommunicationError(f"示波器查询失败 {command}：{error}") from error

    def query_block(self, command):
        try:
            return definite_block(self._message(command, binary=True))
        except Exception as error:
            raise CommunicationError(f"示波器屏幕读取失败 {command}：{error}") from error
