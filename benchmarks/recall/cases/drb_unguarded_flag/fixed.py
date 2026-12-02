import threading


class Gate:
    def __init__(self):
        self._lock = threading.Lock()
        self.opened = False

    def open_gate(self):
        with self._lock:
            self.opened = True

    def is_open(self):
        with self._lock:
            return self.opened
