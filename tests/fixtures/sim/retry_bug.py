"""A client retries a deposit when the reply is slow. The server is not idempotent."""

import asyncio


async def main(net):
    balance = {"n": 0}

    async def server(reader, writer):
        while True:
            line = await reader.readline()
            if not line:
                return
            balance["n"] += 10  # applied on every delivery, retried or not
            writer.write(b"ok\n")

    net.listen("bank", server)
    reader, writer = await net.open_connection("bank")
    for _ in range(5):
        writer.write(b"deposit 10\n")
        try:
            await asyncio.wait_for(reader.readline(), timeout=0.2)
            break
        except asyncio.TimeoutError:
            continue
    await asyncio.sleep(1)
    return balance["n"]


def CHECK(result):
    return result == 10  # one deposit of 10, however many retries
