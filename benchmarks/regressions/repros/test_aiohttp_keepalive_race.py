"""Reproduction: keepalive timer closes a connection whose next request already arrived.

Forced order inside one event-loop iteration (both are plain loop callbacks):
  1. data_received(request 2) completes the idle waiter future
  2. the keepalive timer callback (_process_keepalive) runs before start() resumes
Invariant: a request fully received on a keep-alive connection gets a response.
"""

import asyncio

from aiohttp import web

REQ = b"GET / HTTP/1.1\r\nHost: x\r\n\r\n"


async def _read_response(reader):
    head = await reader.readuntil(b"\r\n\r\n")
    length = int(
        [h for h in head.split(b"\r\n") if h.lower().startswith(b"content-length")][0]
        .split(b":")[1]
    )
    return head, await reader.readexactly(length)


async def _scenario():
    async def handler(request):
        return web.Response(text="ok")

    server = web.Server(handler, keepalive_timeout=30)
    loop = asyncio.get_running_loop()
    srv = await loop.create_server(server, "127.0.0.1", 0)
    port = srv.sockets[0].getsockname()[1]
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        writer.write(REQ)
        await writer.drain()
        _, body = await _read_response(reader)
        assert body == b"ok"
        await asyncio.sleep(0.05)  # handler goes idle, waiting for request 2

        proto = server.connections[0]
        assert proto._waiter is not None and not proto._waiter.done()
        proto._next_keepalive_close_time = loop.time() - 1  # keepalive deadline passed
        proto.data_received(REQ)  # request 2 arrives
        proto._process_keepalive()  # the timer fires in the same iteration

        _, body2 = await asyncio.wait_for(_read_response(reader), 5)
        assert body2 == b"ok", "request 2 got no response"
    finally:
        writer.close()
        srv.close()
        await server.shutdown(1)


def test_keepalive_timer_vs_arriving_request():
    asyncio.run(_scenario())
