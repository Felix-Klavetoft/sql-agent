import asyncio

import pytest
lazy from fastapi import FastAPI
lazy from starlette.types import Message

from sql_agent import model_proxy, sql_service


@pytest.mark.parametrize(
    ("app", "path", "limit"),
    [
        (sql_service.app, "/queries", sql_service.MAX_BODY_BYTES),
        (model_proxy.create_app("key"), "/v1/messages", model_proxy.MAX_BODY_BYTES),
    ],
    ids=["service", "proxy"],
)
def test_a_body_without_a_length_is_refused_while_it_is_read(
    app: FastAPI,
    path: str,
    limit: int,
) -> None:
    part = b" " * 50_000
    read = 0
    sent: list[Message] = []

    async def receive() -> Message:
        nonlocal read
        read += len(part)
        return {"type": "http.request", "body": part, "more_body": read < 5 * limit}

    async def send(message: Message) -> None:
        sent.append(message)

    scope = {
        "type": "http",
        "method": "POST",
        "path": path,
        "query_string": b"",
        "headers": [(b"host", b"127.0.0.1"), (b"content-type", b"application/json")],
    }
    asyncio.run(app(scope, receive, send))

    assert sent[0]["status"] == 413
    assert read <= limit + len(part)
