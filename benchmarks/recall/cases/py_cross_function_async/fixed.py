import asyncio


class ImageCache:
    def __init__(self):
        self._images = {}
        self._lock = asyncio.Lock()

    async def _render(self, name):
        await asyncio.sleep(0)
        self._images[name] = object()

    async def get(self, name):
        async with self._lock:
            if name not in self._images:
                await self._render(name)
            return self._images[name]
