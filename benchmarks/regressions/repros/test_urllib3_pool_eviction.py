"""Reproduction: PoolManager evicts (and closes) a pool another thread is about to use.

Schedule (forced, deterministic):
  T0: pm.urlopen(A) resolves its pool via connection_from_host, then pauses
  T1: pm.urlopen(B) with num_pools=1 evicts A's pool (dispose_func closes it)
  T0: resumes and sends its request on the evicted pool
Invariant: a request issued through PoolManager.urlopen must not fail because a
different thread's request evicted the pool it resolved.
"""

import http.server
import threading

import urllib3


class _Ok(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *a):
        pass


def _server():
    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Ok)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s


def test_pool_evicted_while_request_in_progress():
    a, b = _server(), _server()
    try:
        pm = urllib3.PoolManager(num_pools=1, retries=False)
        resolved = threading.Event()
        evicted = threading.Event()
        original = pm.connection_from_host
        t0 = threading.current_thread()

        def paused(*args, **kw):
            pool = original(*args, **kw)
            if threading.current_thread() is t0:
                resolved.set()
                assert evicted.wait(10), "T1 never evicted"
            return pool

        pm.connection_from_host = paused

        def t1():
            assert resolved.wait(10)
            pm.request("GET", "http://127.0.0.1:%d/" % b.server_port)
            evicted.set()

        th = threading.Thread(target=t1)
        th.start()
        r = pm.request("GET", "http://127.0.0.1:%d/" % a.server_port)
        th.join(10)
        assert r.status == 200 and r.data == b"ok"
    finally:
        a.shutdown()
        b.shutdown()
