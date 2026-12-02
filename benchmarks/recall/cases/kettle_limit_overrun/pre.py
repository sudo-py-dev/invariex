import asyncio


class Coupons:
    def __init__(self):
        self.remaining = 1

    async def redeem(self):
        if self.remaining > 0:
            await asyncio.sleep(0)
            self.remaining -= 1
            return True
        return False
