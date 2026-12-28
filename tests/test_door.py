import asyncio
from functools import partial

from sql_agent.door import connect

HALF_A_MEGABYTE = b"x" * 500_000


async def through_the_door(sent: bytes, *, page_is_there: bool = True) -> bytes:
    async def page(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(b"page: " + await reader.read(-1))
        await writer.drain()
        writer.close()

    async with asyncio.timeout(10):
        behind = await asyncio.start_server(page, "127.0.0.1", 0)
        pass_on = partial(connect, *behind.sockets[0].getsockname())
        if not page_is_there:
            behind.close()
        door = await asyncio.start_server(pass_on, "127.0.0.1", 0)
        reader, writer = await asyncio.open_connection(*door.sockets[0].getsockname())
        writer.write(sent)
        writer.write_eof()
        answer = await reader.read(-1)
        writer.close()
        door.close()
        behind.close()
    return answer


def test_the_door_passes_everything_on_both_ways() -> None:
    answer = asyncio.run(through_the_door(HALF_A_MEGABYTE))

    assert answer == b"page: " + HALF_A_MEGABYTE


def test_the_door_closes_when_the_page_is_not_there() -> None:
    assert asyncio.run(through_the_door(b"", page_is_there=False)) == b""
