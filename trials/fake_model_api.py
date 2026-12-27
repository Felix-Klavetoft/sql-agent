import json
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import partial
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import islice
from threading import Thread
from typing import Any, override
lazy from collections.abc import Callable, Generator, Iterator

FINAL_TEXT = "The fake model is done."


@dataclass(frozen=True)
class ToolCall:
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class Reply:
    calls: list[ToolCall] = field(default_factory=list[ToolCall])
    text: str = FINAL_TEXT
    input_tokens: int = 1
    output_tokens: int = 1
    wait: Callable[[], None] | None = None
    events_before_drop: int | None = None
    first_blocks: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True)
class ModelRequest:
    credentials: frozenset[str]
    body: str


@dataclass(frozen=True)
class FakeModelApi:
    port: int
    model_requests: list[ModelRequest] = field(default_factory=list[ModelRequest])
    other_requests: list[str] = field(default_factory=list[str])

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"


def next_turn(body: str) -> int:
    messages = json.loads(body)["messages"]
    return sum(message["role"] == "assistant" for message in messages)


def next_reply(replies: list[Reply], body: str) -> Reply:
    turn = next_turn(body)
    return replies[turn] if turn < len(replies) else Reply()


def reply_blocks(reply: Reply, turn: int) -> list[dict[str, Any]]:
    if not reply.calls:
        return [*reply.first_blocks, {"type": "text", "text": reply.text}]
    return [
        *reply.first_blocks,
        *({
            "type": "tool_use",
            "id": f"toolu_{turn}_{number}",
            "name": call.name,
            "input": call.arguments,
        }
        for number, call in enumerate(reply.calls)),
    ]


def whole_message(reply: Reply, turn: int, model: str) -> dict[str, Any]:
    return {
        "id": f"msg_{turn}",
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": reply_blocks(reply, turn),
        "stop_reason": "tool_use" if reply.calls else "end_turn",
        "stop_sequence": None,
        "usage": {
            "input_tokens": reply.input_tokens,
            "output_tokens": reply.output_tokens,
        },
    }


def in_parts(block: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    match block:
        case {"type": "text", "text": text}:
            return block | {"text": ""}, [{"type": "text_delta", "text": text}]
        case {"type": "tool_use", "input": arguments}:
            part = {"type": "input_json_delta", "partial_json": json.dumps(arguments)}
            return block | {"input": {}}, [part]
        case {"type": "thinking", "thinking": text, "signature": signature}:
            return block | {"thinking": "", "signature": ""}, [
                {"type": "thinking_delta", "thinking": text},
                {"type": "signature_delta", "signature": signature},
            ]
        case _:
            return block, []


def stream_events(message: dict[str, Any]) -> Iterator[dict[str, Any]]:
    start: dict[str, Any] = message | {"content": [], "stop_reason": None}
    yield {"type": "message_start", "message": start}
    for index, block in enumerate(message["content"]):
        empty, deltas = in_parts(block)
        yield {"type": "content_block_start", "index": index, "content_block": empty}
        for delta in deltas:
            yield {"type": "content_block_delta", "index": index, "delta": delta}
        yield {"type": "content_block_stop", "index": index}
    yield {
        "type": "message_delta",
        "delta": {"stop_reason": message["stop_reason"], "stop_sequence": None},
        "usage": message["usage"],
    }
    yield {"type": "message_stop"}


@contextmanager
def serve_fake_model(
    replies: list[Reply] | Callable[[str], Reply],
    *,
    accepts_key: bool = True,
) -> Generator[FakeModelApi]:
    reply_to = replies if callable(replies) else partial(next_reply, replies)

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            if self.path.partition("?")[0] != "/v1/messages":
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            body = self.rfile.read(int(self.headers["content-length"])).decode()
            headers = (self.headers["x-api-key"], self.headers["authorization"])
            credentials = frozenset(value for value in headers if value)
            api.model_requests.append(ModelRequest(credentials, body))
            if not accepts_key:
                self.refuse_key(credentials)
                return
            turn = next_turn(body)
            reply = reply_to(body)
            if reply.wait:
                reply.wait()
            request = json.loads(body)
            message = whole_message(reply, turn, request["model"])
            self.send_response(HTTPStatus.OK)
            if not request.get("stream"):
                self.send_header("content-type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(message).encode())
                return
            self.send_header("content-type", "text/event-stream")
            self.end_headers()
            for event in islice(stream_events(message), reply.events_before_drop):
                data = f"event: {event['type']}\ndata: {json.dumps(event)}\n\n"
                self.wfile.write(data.encode())

        def refuse_key(self, credentials: frozenset[str]) -> None:
            message = f"invalid x-api-key {', '.join(credentials)}"
            error = {"type": "authentication_error", "message": message}
            data = json.dumps({"type": "error", "error": error}).encode()
            self.send_response(HTTPStatus.UNAUTHORIZED)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        @override
        def send_error(
            self,
            code: int,
            message: str | None = None,
            explain: str | None = None,
        ) -> None:
            api.other_requests.append(self.requestline)
            super().send_error(code, message, explain)

        @override
        def log_message(self, format: str, *args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    api = FakeModelApi(port=server.server_port)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield api
    finally:
        server.shutdown()
        server.server_close()
