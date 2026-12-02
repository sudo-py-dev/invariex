"""Check-then-act across an await: two withdrawals both pass the balance check."""

import asyncio


class Wallet:
    def __init__(self, balance):
        self.balance = balance

    async def withdraw(self, amount):
        if self.balance >= amount:
            await asyncio.sleep(0)  # e.g. a call to the payment provider
            self.balance -= amount
            return True
        return False


async def main():
    w = Wallet(1)
    results = await asyncio.gather(w.withdraw(1), w.withdraw(1))
    return w.balance, results


if __name__ == "__main__":
    print(asyncio.run(main()))
