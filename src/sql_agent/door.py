import asyncio
import sys
from contextlib import suppress
from functools import partial

PORT = 8000
BYTES = 65536


async def pass_on(source: asyncio.StreamReader, target: asyncio.StreamWriter) -> None:
    with suppress(ConnectionError):
        while data := await source.read(BYTES):
            target.write(data)
            await target.drain()
        target.write_eof()


async def connect(
    host: str,
    port: int,
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
) -> None:
    try:
        page_reader, page_writer = await asyncio.open_connection(host, port)
    except OSError:
        writer.close()
        return
    try:
        async with asyncio.TaskGroup() as both:
            both.create_task(pass_on(reader, page_writer))
            both.create_task(pass_on(page_reader, writer))
    finally:
        page_writer.close()
        writer.close()


async def serve(host: str, page: str) -> None:
    door = await asyncio.start_server(partial(connect, page, PORT), host, PORT)
    await door.serve_forever()


if __name__ == "__main__":
    with suppress(KeyboardInterrupt):
        asyncio.run(serve(*sys.argv[1:]))
