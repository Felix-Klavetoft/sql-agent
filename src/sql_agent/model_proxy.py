import json
import os
import sys
from contextlib import aclosing
from http import HTTPStatus
from pathlib import Path
from typing import Annotated, Any, Literal, Self
lazy from collections.abc import AsyncIterator

import httpx2
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    FailFast,
    Field,
    model_validator,
)

from sql_agent.api_key import is_one_key
from sql_agent.incoming import LimitedBody
from sql_agent.tool_names import OUR_TOOLS

KEY_FILE = Path("/run/secrets/anthropic-api-key")
ADDRESS_VARIABLE = "MODEL_API"
MODEL_API = "https://api.anthropic.com"
MODEL_SECONDS = 300
MAX_BODY_BYTES = 2_000_000
PASSED_ON = ("anthropic-version", "anthropic-beta", "content-type", "accept")
SENT_BACK = ("content-type", "retry-after", "request-id")
NOT_ALLOWED = "The proxy only passes on what the agent needs."
NOT_ONE_KEY = "The file with the API key has to hold one key and nothing else."
TOO_LARGE = f"The proxy passes on at most {MAX_BODY_BYTES:,} bytes."
UNREACHABLE = "The proxy cannot reach the model's API."

type OneByOne[Item] = Annotated[list[Item], FailFast()]
type OneOf[Block] = Annotated[Block, Field(discriminator="type")]


def one_of_our_tools(name: str) -> str:
    if name not in OUR_TOOLS:
        message = "not one of the agent's tools"
        raise ValueError(message)
    return name


class Closed(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FromTheModel(BaseModel):
    model_config = ConfigDict(extra="allow")

    @model_validator(mode="after")
    def has_only_single_values_in_unknown_fields(self) -> Self:
        unknown = (self.model_extra or {}).values()
        if any(isinstance(one, dict | list) for one in unknown):
            message = "an unknown field holds more than one value"
            raise ValueError(message)
        return self


class CacheControl(Closed):
    type: str
    ttl: str | None = None
    scope: str | None = None


class Text(Closed):
    type: Literal["text"]
    text: str
    cache_control: CacheControl | None = None


class ToolResult(Closed):
    type: Literal["tool_result"]
    tool_use_id: str
    content: str | OneByOne[Text] = ""
    is_error: bool | None = None
    cache_control: CacheControl | None = None


class TextFromTheModel(FromTheModel):
    type: Literal["text"]
    text: str
    citations: Annotated[list[Any], Field(max_length=0)] | None = None
    cache_control: CacheControl | None = None


class Thinking(FromTheModel):
    type: Literal["thinking"]


class RedactedThinking(FromTheModel):
    type: Literal["redacted_thinking"]


class ToolUse(Closed):
    type: Literal["tool_use"]
    id: str
    name: str
    input: dict[str, Any]
    cache_control: CacheControl | None = None


class Effort(Closed):
    effort: str


class ToTheModel(Closed):
    role: Literal["user", "system"]
    content: str | OneByOne[OneOf[Text | ToolResult]]
    output_config: Effort | None = None


class Reply(Closed):
    role: Literal["assistant"]
    content: (
        str | OneByOne[OneOf[TextFromTheModel | Thinking | RedactedThinking | ToolUse]]
    )


class Tool(Closed):
    name: Annotated[str, AfterValidator(one_of_our_tools)]
    description: str
    input_schema: dict[str, Any]


class Metadata(Closed):
    user_id: str


class ThinkingSettings(Closed):
    type: str
    display: str | None = None
    budget_tokens: int | None = None


class ClearThinking(Closed):
    type: Literal["clear_thinking_20251015"]
    keep: Literal["all"]


class ContextManagement(Closed):
    edits: OneByOne[ClearThinking]


class ModelRequest(Closed):
    model: str
    messages: OneByOne[Annotated[ToTheModel | Reply, Field(discriminator="role")]]
    system: str | OneByOne[Text]
    tools: OneByOne[Tool]
    max_tokens: int
    stream: bool
    metadata: Metadata | None = None
    thinking: ThinkingSettings | None = None
    context_management: ContextManagement | None = None
    output_config: Effort | None = None


def error(status: int, message: str) -> JSONResponse:
    detail = {"type": "proxy_error", "message": message}
    return JSONResponse({"type": "error", "error": detail}, status_code=status)


async def chunks(answer: httpx2.Response) -> AsyncIterator[bytes]:
    async with aclosing(answer):
        async for chunk in answer.aiter_bytes():
            yield chunk


async def whole(answer: httpx2.Response) -> bytes:
    async with aclosing(answer):
        return await answer.aread()


def create_app(key: str, address: str = MODEL_API) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(
        LimitedBody,
        max_bytes=MAX_BODY_BYTES,
        refusal=error(HTTPStatus.CONTENT_TOO_LARGE, TOO_LARGE),
    )
    http = httpx2.AsyncClient(
        base_url=address,
        headers={"x-api-key": key, "accept-encoding": "identity"},
        timeout=MODEL_SECONDS,
        trust_env=False,
    )

    @app.post("/v1/messages")
    async def messages(request: Request) -> Response:
        try:
            body = json.loads(await request.body())
            ModelRequest.model_validate(body)
        except ValueError, RecursionError:
            return error(HTTPStatus.FORBIDDEN, NOT_ALLOWED)
        passed_on = http.build_request(
            "POST",
            "/v1/messages",
            params={"beta": "true"},
            headers={
                name: request.headers[name]
                for name in PASSED_ON
                if name in request.headers
            },
            content=json.dumps(body),
        )
        try:
            answer = await http.send(passed_on, stream=True)
            refusal = None if answer.is_success else await whole(answer)
        except httpx2.TransportError, httpx2.DecodingError:
            return error(HTTPStatus.BAD_GATEWAY, UNREACHABLE)
        headers = {
            name: answer.headers[name] for name in SENT_BACK if name in answer.headers
        }
        if refusal is None:
            return StreamingResponse(chunks(answer), answer.status_code, headers)
        text = refusal.replace(key.encode(), b"[the key]")
        return Response(text, answer.status_code, headers)

    return app


def app_with_the_key() -> FastAPI:
    key = KEY_FILE.read_text(encoding="utf-8").strip()
    if not is_one_key(key):
        sys.exit(NOT_ONE_KEY)
    return create_app(key, os.environ.get(ADDRESS_VARIABLE, MODEL_API))
