"""Bounded shutdown; device cleanup runs on its owning executor, never in Tk."""

from threading import Thread
from time import monotonic

from .resources import registry


class Shutdown:
    def __init__(self, executors, log, grace=6, abort_grace=2, pending=()):
        self.log = log
        self.deadline = monotonic() + grace
        self.abort_grace = abort_grace
        self.forced_at = None
        self.forced_threads = []
        self.timed_out = False
        self.reported = False
        self.futures = list(pending)
        registry.seal()
        for executor, cleanup in executors:
            # Python 3.8 has no shutdown(cancel_futures=True). Cancel queued work
            # in the UI before constructing this object; running work retains its
            # executor slot so cleanup cannot race a normal device transaction.
            try:
                self.futures.append(executor.submit(cleanup))
            except RuntimeError as error:
                log(f"提交退出清理失败：{error}")
            executor.shutdown(wait=False)

    def poll(self):
        if all(future.done() for future in self.futures):
            if not self.reported:
                self.reported = True
                for future in self.futures:
                    try: future.result()
                    except Exception as error: self.log(f"退出清理未确认：{error}")
            # A connect future can finish before its GUI callback installs the
            # driver. The registry also owns that otherwise invisible handle.
            if self.forced_at is None:
                self.forced_at = monotonic()
                self.forced_threads = registry.close_remaining()
            if not any(thread.is_alive() for thread in self.forced_threads):
                return True
        now = monotonic()
        if self.forced_at is None and now >= self.deadline:
            self.timed_out = True
            self.log("退出清理达到时限，正在取消底层通信并关闭剩余句柄。")
            self.forced_at = now
            self.forced_threads = registry.close_remaining()
        expired = self.forced_at is not None and now - self.forced_at >= self.abort_grace
        if expired and (not all(future.done() for future in self.futures) or any(thread.is_alive() for thread in self.forced_threads)):
            self.timed_out = True
        return expired


def queue_cleanup(owner, cleanup):
    """Cancel queued operations without invoking callbacks or waiting on Tk."""
    for name in ("job", "screen_job", "record_job"):
        job = getattr(owner, name, None)
        future = job[0] if isinstance(job, tuple) else job
        if future is not None:
            future.cancel()
    return owner.worker, cleanup


def arm_exit_fallback(timeout=2, exit_process=None):
    """Only used by the standalone main after Tk exits; native threads may hang."""
    import os
    from threading import Event
    exit_process = exit_process or os._exit
    def fallback():
        # A daemon does not keep a healthy interpreter alive. If executors/native
        # drivers still keep it alive, OS teardown releases their open handles.
        Event().wait(timeout)
        exit_process(0)
    Thread(target=fallback, daemon=True, name="cabinet-exit-deadline").start()
