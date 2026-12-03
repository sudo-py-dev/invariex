import threading


class SessionCache:
    """Fixed: the sweeper takes the same lock as readers and writers."""

    def __init__(self):
        self._lock = threading.Lock()
        self._sessions = {}

    def get(self, sid):
        with self._lock:
            return self._sessions.get(sid)

    def put(self, sid, session):
        with self._lock:
            self._sessions[sid] = session

    def clear_expired(self, now):
        with self._lock:
            for sid, s in list(self._sessions.items()):
                if s.expires < now:
                    del self._sessions[sid]
