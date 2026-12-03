"""Filesystem TOCTOU engine: stat in one executor hop, open in a later one."""

from invariex.fstoctou import analyze_source

RACY = """
import asyncio

class FileResponse:
    async def prepare(self, request):
        loop = asyncio.get_event_loop()
        file_path, st, enc = await loop.run_in_executor(None, self._stat, request)
        size = st.st_size
        fobj = await loop.run_in_executor(None, file_path.open, "rb")
        return await self._send(fobj, size)
"""

FIXED_ONE_HOP = """
import asyncio

class FileResponse:
    async def prepare(self, request):
        loop = asyncio.get_event_loop()
        result, fobj, st, enc = await loop.run_in_executor(None, self._make, request)
        size = st.st_size
        await loop.sendfile(request.transport, fobj, 0, size)
"""

NO_STAT_FLOW = """
import asyncio

async def copy(src, dst):
    loop = asyncio.get_event_loop()
    data = await loop.run_in_executor(None, src.read)
    await loop.run_in_executor(None, dst.write, data)
"""


def test_stat_then_open_in_separate_hops_flagged():
    reps = analyze_source(RACY)
    assert len(reps) == 1
    assert reps[0].function == "prepare" and reps[0].open_line > reps[0].stat_line


def test_stat_and_open_in_one_hop_is_clean():
    assert analyze_source(FIXED_ONE_HOP) == []


def test_no_stat_flow_is_clean():
    assert analyze_source(NO_STAT_FLOW) == []


def test_syntax_error_is_clean():
    assert analyze_source("def broken(:") == []
