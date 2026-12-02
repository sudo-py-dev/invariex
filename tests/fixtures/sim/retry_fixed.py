"""Same protocol, but the server dedupes by request id."""

import asyncio


async def main(net):
    balance = {"n": 0}
    seen = set()

    async def server(reader, writer):
        while True:
            line = await reader.readline()
            if not line:
                return
            rid = line.split()[0]
            if rid not in seen:
                seen.add(rid)
                balance["n"] += 10
            writer.write(b"ok\n")

    net.listen("bank", server)
    reader, writer = await net.open_connection("bank")
    for _ in range(5):
        writer.write(b"req-1 deposit 10\n")
        try:
            await asyncio.wait_for(reader.readline(), timeout=0.2)
            break
        except asyncio.TimeoutError:
            continue
    await asyncio.sleep(1)
    return balance["n"]


def CHECK(result):
    return result in (0, 10)  # all five tries can be lost, but never applied twice
