"""Per-scope USB worker process. Native driver hangs cannot block GUI shutdown."""

import os
from pathlib import Path
import pickle
import signal
from queue import Empty, Queue
import struct
import subprocess
import sys
from threading import Event, Lock, Thread
from time import monotonic

from .visa_usb import CommunicationError
from .resources import registry

MAX_FRAME = 32 * 1024 * 1024


def receive(stream):
    def exact(size):
        parts = bytearray()
        while len(parts) < size:
            chunk = stream.read(size - len(parts))
            if not chunk:
                raise EOFError("示波器通信进程已退出。")
            parts.extend(chunk)
        return bytes(parts)
    size = struct.unpack("!I", exact(4))[0]
    if not 0 < size <= MAX_FRAME:
        raise ValueError("示波器进程报文长度无效。")
    return pickle.loads(exact(size))


def send(stream, value):
    data = pickle.dumps(value, protocol=4)
    if len(data) > MAX_FRAME:
        raise ValueError("示波器报文超过大小限制。")
    data = struct.pack("!I", len(data)) + data
    offset = 0
    while offset < len(data):
        count = stream.write(data[offset:])
        if not count:
            raise OSError("示波器进程管道已关闭。")
        offset += count
    stream.flush()


def worker_main():
    if sys.platform.startswith("linux"):
        # A native USB call may never return to notice pipe EOF. Ask Linux to
        # terminate this private worker if the owning application disappears.
        import ctypes
        parent = os.getppid()
        if ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGKILL, 0, 0, 0) != 0:
            raise OSError(ctypes.get_errno(), "无法设置示波器子进程退出保护")
        if parent == 1 or os.getppid() != parent:
            return
    def binary_stream(stream, descriptor, mode):
        if stream is not None:
            return stream.buffer
        if os.name == "nt":
            # A windowed frozen executable has None stdio even when Popen passed
            # real pipe handles; attach those handles without creating a console.
            import ctypes
            import msvcrt
            kernel = ctypes.windll.kernel32
            kernel.GetStdHandle.restype = ctypes.c_void_p
            handle = kernel.GetStdHandle(-10 if descriptor == 0 else -11)
            if handle in (None, ctypes.c_void_p(-1).value):
                raise OSError("示波器进程没有有效的通信管道。")
            descriptor = msvcrt.open_osfhandle(handle, os.O_BINARY | (os.O_RDONLY if mode == "rb" else os.O_WRONLY))
            return os.fdopen(descriptor, mode, buffering=0)
        return os.fdopen(os.dup(descriptor), mode, buffering=0)
    incoming = binary_stream(sys.stdin, 0, "rb")
    outgoing = binary_stream(sys.stdout, 1, "wb")
    sys.stdout = sys.stderr  # Library diagnostics must never corrupt the binary pipe.
    send(outgoing, (0, True, {"pid": os.getpid()}))
    from .scope_usb import ScopeUsbVisa
    connection = None
    try:
        while True:
            identifier, method, arguments = receive(incoming)
            try:
                if method == "ping":
                    result = "scope-worker-ready"
                elif method == "open" and connection is None:
                    connection = ScopeUsbVisa(*arguments)
                    result = None
                elif method in {"query", "query_block", "write", "close"} and connection is not None:
                    result = getattr(connection, method)(*arguments)
                else:
                    raise ValueError("无效的示波器进程操作。")
                send(outgoing, (identifier, True, result))
                if method == "close":
                    return
            except Exception as error:
                send(outgoing, (identifier, False, f"{type(error).__name__}: {error}"))
                return  # Never reuse a potentially unsynchronized USB session.
    except (EOFError, BrokenPipeError):
        pass
    finally:
        if connection is not None:
            try: connection.close()
            except Exception: pass


class ScopeProcess:
    def __init__(self, command=None, timeout=7):
        self.failed = False
        self.closed = False
        self.timeout = timeout
        self.cancelled = Event()
        self.lock = Lock()
        self.responses = Queue()
        self.identifier = 0
        self.worker_pid = None
        self.reaped = Event()
        if command is None:
            if getattr(sys, "frozen", False):
                command = [sys.executable, "--scope-worker"]
            else:
                command = [sys.executable, "-I", "-B", "-X", "utf8", str(Path(__file__).resolve().parents[1] / "示波器通信进程.py")]
        options = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
        self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=None if sys.stderr is not None else subprocess.DEVNULL,
                                        bufsize=0, **options)
        Thread(target=self._receive, daemon=True, name="scope-rpc-reader").start()
        registry.add(self)

    def _receive(self):
        try:
            while not self.cancelled.is_set():
                response = receive(self.process.stdout)
                if response[0] == 0 and response[1] and isinstance(response[2], dict):
                    self.worker_pid = int(response[2]["pid"])
                else:
                    self.responses.put(response)
        except Exception as error:
            self.responses.put((None, False, str(error)))

    def call(self, method, *arguments):
        if self.cancelled.is_set():
            raise CommunicationError("示波器会话已取消，请重新连接。")
        with self.lock:
            if self.cancelled.is_set():
                raise CommunicationError("示波器会话已取消，请重新连接。")
            self.identifier += 1
            identifier = self.identifier
            deadline = monotonic() + self.timeout
            try:
                send(self.process.stdin, (identifier, method, arguments))
                while not self.cancelled.is_set():
                    remaining = deadline - monotonic()
                    if remaining <= 0:
                        raise CommunicationError(f"示波器 {method} 超过 {self.timeout:g} 秒，已取消 USB 会话；请重新连接。")
                    try:
                        reply_id, success, result = self.responses.get(timeout=min(.05, remaining))
                    except Empty:
                        continue
                    if reply_id != identifier or not success:
                        raise CommunicationError(str(result))
                    return result
                raise CommunicationError("示波器通信已取消。")
            except Exception as error:
                self.failed = True
                self.abort()
                if isinstance(error, CommunicationError): raise
                raise CommunicationError(f"示波器通信进程异常：{error}") from error

    def open(self, address): self.call("open", address)
    def query(self, command): return self.call("query", command)
    def query_block(self, command): return self.call("query_block", command)
    def write(self, command): return self.call("write", command)

    def abort(self):
        if self.cancelled.is_set():
            return
        self.closed = True
        self.cancelled.set()
        # Never join a process, close a blocked pipe or run USB cleanup in Tk.
        Thread(target=self._reap, daemon=True, name="scope-rpc-cleanup").start()

    def _reap(self):
        try:
            if self.worker_pid and self.worker_pid != self.process.pid:
                # One-file launchers can have a separate native bootloader parent.
                # Stop the actual USB-owning child too, using its private handshake.
                try: os.kill(self.worker_pid, signal.SIGTERM)
                except OSError: pass
            if self.process.poll() is None:
                self.process.terminate()
            try: self.process.wait(timeout=.5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=.5)
        except (OSError, subprocess.TimeoutExpired):
            pass
        finally:
            for stream in (self.process.stdin, self.process.stdout):
                try: stream.close()
                except (OSError, ValueError): pass
            registry.remove(self)
            self.reaped.set()

    def wait_closed(self, timeout=1.5):
        return self.reaped.wait(timeout)

    def close(self):
        self.abort()
