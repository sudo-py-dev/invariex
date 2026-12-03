"""Reproduction: FileResponse sends headers from one file and bytes from its replacement.

Forced order: the file is atomically replaced (os.replace) right before the handler's
second executor hop, i.e. between the stat that sets Content-Length and the open.
Invariant: the body sent matches the Content-Length and is one file's content.
"""

import asyncio
import concurrent.futures
import os
import tempfile

from aiohttp import web

OLD = b"0123456789" * 100
NEW = b"new"


class SwapBeforeSecondHop(concurrent.futures.ThreadPoolExecutor):
    def __init__(self, path):
        super().__init__(max_workers=2)
        self.path, self.jobs = path, 0

    def submit(self, fn, *args, **kw):
        self.jobs += 1
        if self.jobs == 2:  # between hop 1 (stat) and hop 2
            tmp = self.path + ".tmp"
            with open(tmp, "wb") as f:
                f.write(NEW)
            os.replace(tmp, self.path)
        return super().submit(fn, *args, **kw)


async def _scenario(path):
    async def handler(request):
        return web.FileResponse(path)

    app = web.Application()
    app.router.add_get("/", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    asyncio.get_running_loop().set_default_executor(SwapBeforeSecondHop(path))
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        writer.write(b"GET / HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
        await writer.drain()
        raw = await asyncio.wait_for(reader.read(), 5)
    finally:
        writer.close()
        await runner.cleanup()
    head, _, body = raw.partition(b"\r\n\r\n")
    length = int(
        [h for h in head.split(b"\r\n") if h.lower().startswith(b"content-length")][0]
        .split(b":")[1]
    )
    return length, body


def test_file_replaced_between_stat_and_open():
    d = tempfile.mkdtemp()
    path = os.path.join(d, "f.bin")
    with open(path, "wb") as f:
        f.write(OLD)
    length, body = asyncio.run(_scenario(path))
    assert len(body) == length, f"Content-Length {length} but {len(body)} body bytes"
    assert body in (OLD, NEW)
