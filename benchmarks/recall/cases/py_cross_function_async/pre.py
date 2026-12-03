import asyncio


class ImageCache:
    def __init__(self):
        self._images = {}

    async def _render(self, name):
        await asyncio.sleep(0)  # stand-in for real rendering I/O
        self._images[name] = object()

    async def get(self, name):
        if name not in self._images:
            await self._render(name)  # two callers can both pass the check
        return self._images[name]
