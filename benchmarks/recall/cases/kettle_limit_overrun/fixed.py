import asyncio


class Coupons:
    def __init__(self):
        self.remaining = 1
        self.lock = asyncio.Lock()

    async def redeem(self):
        async with self.lock:
            if self.remaining > 0:
                await asyncio.sleep(0)
                self.remaining -= 1
                return True
            return False
