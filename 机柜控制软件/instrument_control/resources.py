"""Track application-owned communication handles, including pending connections."""

from threading import Lock, Thread


class ResourceRegistry:
    def __init__(self):
        self.lock = Lock()
        self.resources = {}
        self.closing = False

    def add(self, resource):
        with self.lock:
            closing = self.closing
            if not closing:
                self.resources[id(resource)] = resource
        if closing:
            resource.close()
            raise RuntimeError("软件正在退出，已取消新连接。")

    def remove(self, resource):
        with self.lock:
            self.resources.pop(id(resource), None)

    def seal(self):
        with self.lock:
            self.closing = True

    def close_remaining(self):
        """Never wait for a blocked native close or send instrument commands here."""
        with self.lock:
            remaining = list(self.resources.values())
        threads = []
        for resource in remaining:
            def close(resource=resource):
                try:
                    abort = getattr(resource, "abort", None)
                    if abort:
                        abort()
                        wait = getattr(resource, "wait_closed", None)
                        if wait: wait()
                    else:
                        port = getattr(resource, "port", None)
                        if port is not None:
                            for name in ("cancel_read", "cancel_write"):
                                try:
                                    cancel = getattr(port, name, None)
                                    if cancel: cancel()
                                except (OSError, ValueError): pass
                        resource.close()
                    self.remove(resource)
                except Exception:
                    pass  # The bounded application exit is the last fallback.
            thread = Thread(target=close, daemon=True, name="instrument-handle-cleanup")
            thread.start()
            threads.append(thread)
        def close_manager():
            for thread in threads:
                thread.join(timeout=.2)
            from .visa_usb import close_resource_manager
            try: close_resource_manager()
            except Exception: pass
        manager_thread = Thread(target=close_manager, daemon=True, name="visa-manager-cleanup")
        manager_thread.start()
        return threads + [manager_thread]


registry = ResourceRegistry()
