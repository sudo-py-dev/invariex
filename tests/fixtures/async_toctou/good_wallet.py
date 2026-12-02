"""Same wallet, check and act under one asyncio.Lock: no race."""

import asyncio


class Wallet:
    def __init__(self, balance):
        self.balance = balance
        self.lock = asyncio.Lock()

    async def withdraw(self, amount):
        async with self.lock:
            if self.balance >= amount:
                await asyncio.sleep(0)
                self.balance -= amount
                return True
            return False

    async def read(self):
        return self.balance
