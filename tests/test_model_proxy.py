import asyncio
import json
import socket
import sys
from contextlib import contextmanager
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from typing import Any
lazy from collections.abc import Generator
lazy from pathlib import Path

import httpx2
import pytest
import uvicorn
from fastapi.testclient import TestClient
lazy from fastapi import FastAPI

from sql_agent import model_proxy, sql_service
from sql_agent.agent import Model, ask
from sql_agent.agent_program import DEFAULT_MODEL
from sql_agent.handover import Answer, Filled
from sql_agent.model_proxy import UNREACHABLE, app_with_the_key, create_app
from sql_agent.service_client import SqlService
from sql_agent.spending import Ledger
from tests.test_agent import (
    BAD_QUERY,
    GOOD_QUERY,
    LIST,
    DatabaseStandIn,
    say,
)
from trials.agent_tools import fake_model_access
from trials.fake_model_api import Reply, ToolCall, serve_fake_model

KEY = "the-real-key"
QUESTION: dict[str, Any] = {
    "model": "claude-opus-5-6",
    "messages": [{"role": "user", "content": "How many customers are there?"}],
    "system": [{"type": "text", "text": "Answer."}],
    "tools": [
        {
            "name": "mcp__sql__run_query",
            "description": "Run a query",
            "input_schema": {"type": "object"},
        },
    ],
    "max_tokens": 8000,
    "stream": True,
}
WEB_PAGE = {"type": "url", "url": "https://example.com/?customers=60"}
DOCUMENT = {"type": "document", "source": WEB_PAGE}
WITH_A_SOURCE = {"type": "text", "text": "Read this.", "source": WEB_PAGE}
SENT_BY_THE_AGENT = {"x-api-key": "the-proxy-has-the-key", "x-app": "cli"}


def test_the_proxy_adds_the_key_and_passes_on_the_reply() -> None:
    with serve_fake_model([Reply(text="Sixty.")]) as api:
        proxy = TestClient(create_app(KEY, api.url))
        answer = proxy.post("/v1/messages", json=QUESTION, headers=SENT_BY_THE_AGENT)

    assert answer.status_code == 200
    assert answer.headers["content-type"] == "text/event-stream"
    assert '"text": "Sixty."' in answer.text
    [request] = api.model_requests
    assert request.credentials == {KEY}
    assert json.loads(request.body) == QUESTION


@pytest.mark.parametrize(
    "change",
    [
        {"tools": [{"type": "web_fetch_20260209", "name": "web_fetch"}]},
        {"tools": [QUESTION["tools"][0] | {"type": "code_execution_20260120"}]},
        {"tools": [QUESTION["tools"][0] | {"name": "Bash"}]},
        {"mcp_servers": [{"type": "url", "url": "https://example.com/"}]},
        {"container": "container_1"},
        {"messages": [{"role": "user", "content": [WITH_A_SOURCE]}]},
        {"messages": [{"role": "assistant", "content": [WITH_A_SOURCE]}]},
        {"messages": [{"role": "user", "content": "Hi", "source": WEB_PAGE}]},
        {"messages": [{"role": "tool", "content": "Hi"}]},
        {"system": [WITH_A_SOURCE]},
        {"metadata": {"user_id": "x", "source": WEB_PAGE}},
        {"thinking": {"type": "adaptive", "source": WEB_PAGE}},
        {"output_config": {"effort": "medium", "source": WEB_PAGE}},
        {"context_management": {"edits": [{"type": "compact_20260112"}]}},
        {"messages": [{"role": "user", "content": [DOCUMENT]}]},
        {
            "messages": [
                {
                    "role": "user",
                    "content": [{"type": "tool_result", "content": [DOCUMENT]}],
                },
            ],
        },
    ],
)
def test_the_model_api_is_not_asked_to_reach_the_internet(
    change: dict[str, Any],
) -> None:
    with serve_fake_model([]) as api:
        proxy = TestClient(create_app(KEY, api.url))
        answer = proxy.post("/v1/messages", json=QUESTION | change)

    assert answer.status_code == 403
    assert api.model_requests == []


def test_no_other_request_is_passed_on() -> None:
    with serve_fake_model([]) as api:
        proxy = TestClient(create_app(KEY, api.url))
        statuses = [
            proxy.post("/v1/messages", content=b"not JSON").status_code,
            proxy.post("/v1/messages", content=b"[" * 100_000).status_code,
            proxy.get("/v1/messages").status_code,
            proxy.post("/v1/files", json=QUESTION).status_code,
            proxy.get("/v1/models").status_code,
            proxy.get("https://example.com/").status_code,
        ]

    assert statuses == [403, 403, 405, 404, 404, 404]
    assert api.model_requests == api.other_requests == []


@contextmanager
def serve(app: FastAPI) -> Generator[str]:
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
    with socket.create_server(("127.0.0.1", 0)) as listener:
        thread = Thread(target=server.run, kwargs={"sockets": [listener]})
        thread.start()
        try:
            yield f"http://127.0.0.1:{listener.getsockname()[1]}"
        finally:
            server.should_exit = True
            thread.join()


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="the agent runs on macOS and Linux",
)
def test_every_form_that_the_agents_program_sends_is_passed_on(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr("sql_agent.sql_service.QueryRunner", DatabaseStandIn)
    transport = httpx2.ASGITransport(app=sql_service.create_app())
    http = httpx2.AsyncClient(transport=transport, base_url="http://service")
    spending = tmp_path / "spending.jsonl"
    spending.touch()
    second = Answer(answer="There are {2.1.count customers}.", assumptions=())
    thought = {"type": "thinking", "thinking": "Let me look.", "signature": "c2ln"}
    replies = [
        Reply(
            LIST.calls,
            first_blocks=(
                thought | {"a_new_number": 1},
                {"type": "redacted_thinking", "data": "c2ln"},
                {"type": "text", "text": "I look.", "citations": []},
            ),
        ),
        Reply([*BAD_QUERY.calls, ToolCall("Bash", {})], first_blocks=(thought,)),
        replace(GOOD_QUERY, first_blocks=(thought,)),
        Reply(text="not in the form", first_blocks=(thought,)),
        replace(say(second), first_blocks=(thought,)),
    ]
    with serve_fake_model(replies) as api, serve(create_app(KEY, api.url)) as proxy:
        access = fake_model_access(api) | {"ANTHROPIC_BASE_URL": proxy}
        model = Model(DEFAULT_MODEL, access)
        ledger = Ledger(spending, "question", limit_usd=5)
        asked = asyncio.run(ask("How many?", SqlService(http), ledger, model, 30))

    assert isinstance(asked.outcome, Filled)
    assert asked.outcome.message.model_dump()["answer"] == "There are 60 customers [1]."
    last = json.loads(api.model_requests[-1].body)
    kinds = {
        block["type"]
        for message in last["messages"]
        if isinstance(message["content"], list)
        for block in message["content"]
    }
    assert kinds == {
        "redacted_thinking",
        "text",
        "thinking",
        "tool_result",
        "tool_use",
    }
    assert '"a_new_number": 1' in api.model_requests[-1].body


@contextmanager
def answer_with(raw: bytes) -> Generator[str]:
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.rfile.read(int(self.headers["content-length"]))
            self.wfile.write(raw)

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.handle_request)
        thread.start()
        yield f"http://127.0.0.1:{server.server_port}"
        thread.join()


@pytest.mark.parametrize(
    "raw",
    [
        b"HTTP/1.1 401 X\r\ncontent-encoding: gzip\r\ncontent-length: 4\r\n\r\ntext",
        b"HTTP/1.1 529 X\r\ncontent-length: 9\r\n\r\ntext",
    ],
    ids=["not decoded", "broken off"],
)
def test_an_error_that_cannot_be_read_gets_the_proxys_own_message(raw: bytes) -> None:
    with answer_with(raw) as address:
        proxy = TestClient(create_app(KEY, address))
        answer = proxy.post("/v1/messages", json=QUESTION)

    assert answer.status_code == 502
    assert answer.json()["error"]["message"] == UNREACHABLE


def test_an_error_that_repeats_the_key_is_shown_without_it() -> None:
    with serve_fake_model([], accepts_key=False) as api:
        proxy = TestClient(create_app(KEY, api.url))
        answer = proxy.post("/v1/messages", json=QUESTION)

    assert answer.status_code == 401
    assert "invalid x-api-key [the key]" in answer.text
    assert KEY not in answer.text


def test_the_agent_is_told_when_the_model_api_cannot_be_reached() -> None:
    with serve_fake_model([]) as api:
        pass
    answer = TestClient(create_app(KEY, api.url)).post("/v1/messages", json=QUESTION)

    assert answer.status_code == httpx2.codes.BAD_GATEWAY


@pytest.mark.parametrize("text", ["", "\n", "two keys", "one\ntwo", "clé"])
def test_a_file_without_one_key_stops_the_proxy_and_is_not_shown(
    text: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    file = tmp_path / "key"
    file.write_text(text, encoding="utf-8")
    monkeypatch.setattr(model_proxy, "KEY_FILE", file)

    with pytest.raises(SystemExit) as stopped:
        app_with_the_key()

    assert stopped.value.code == model_proxy.NOT_ONE_KEY
