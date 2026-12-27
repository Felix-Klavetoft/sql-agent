import asyncio
import os
from contextlib import aclosing, contextmanager, suppress
from dataclasses import replace
from http import HTTPStatus
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, NamedTuple, cast
lazy from collections.abc import AsyncGenerator, Generator, Mapping

import claude_agent_sdk
from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKError,
    CLIConnectionError,
    CLINotFoundError,
    ResultError,
    ResultMessage,
    SdkMcpTool,
    StreamEvent,
    SystemMessage,
    create_sdk_mcp_server,
    query,
)

from sql_agent.tool_names import OUR_TOOLS

BUNDLED_PROGRAM = Path(claude_agent_sdk.__file__).parent / "_bundled" / "claude"
DEFAULT_MODEL = "claude-opus-5-6"
NO_BACKGROUND_TRAFFIC = "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"
MAX_OUTPUT_TOKENS = 8000
TIME_LIMIT = "error_time_limit"
LOST_REQUEST = "error_request_without_answer"
MODEL_API_ERROR = "error_from_model_api_"
CANNOT_START = "error_in_start: "


class UnwantedToolsError(Exception):
    pass


class Tokens(NamedTuple):
    read: int
    written: int


class ProgramRun(NamedTuple):
    outcome: str
    text: str
    messages: list[object]
    end: ResultMessage | None

    @property
    def usd(self) -> float | None:
        if self.end is None or self.end.total_cost_usd is None:
            return None
        return round(self.end.total_cost_usd, 6)

    @property
    def tokens(self) -> Tokens | None:
        if self.end is None or not self.end.model_usage:
            return None
        used = self.end.model_usage.values()
        kinds = ("inputTokens", "cacheCreationInputTokens", "cacheReadInputTokens")
        return Tokens(
            read=sum(model[kind] for model in used for kind in kinds),
            written=sum(model["outputTokens"] for model in used),
        )

    @property
    def final_usd(self) -> float | None:
        if self.outcome.startswith(CANNOT_START):
            return 0
        return self.usd if every_cost_is_known(self.messages) else None


def limited_options(work: Path, tools: list[SdkMcpTool[Any]]) -> ClaudeAgentOptions:
    server = create_sdk_mcp_server("sql", tools=tools)
    return ClaudeAgentOptions(
        model=DEFAULT_MODEL,
        cli_path=BUNDLED_PROGRAM,
        cwd=work,
        mcp_servers={"sql": server},
        allowed_tools=sorted(OUR_TOOLS),
        tools=[],
        setting_sources=[],
        strict_mcp_config=True,
        permission_mode="dontAsk",
        verbatim_prompts=True,
        include_partial_messages=True,
        extra_args={"no-session-persistence": None},
    )


def program_environment(root: Path) -> dict[str, str]:
    return {
        "PATH": "/usr/bin:/bin",
        "HOME": str(root / "home"),
        "TMPDIR": str(root),
        "CLAUDE_CONFIG_DIR": str(root / "home" / ".claude"),
        "CLAUDE_CODE_MAX_OUTPUT_TOKENS": str(MAX_OUTPUT_TOKENS),
        "ENABLE_TOOL_SEARCH": "false",
        NO_BACKGROUND_TRAFFIC: "1",
    }


@contextmanager
def program_folder() -> Generator[Path]:
    with TemporaryDirectory() as folder:
        yield Path(folder).resolve()


@contextmanager
def only_environment(variables: Mapping[str, str]) -> Generator[None]:
    before = dict(os.environ)
    os.environ.clear()
    os.environ.update(variables)
    try:
        yield
    finally:
        os.environ.clear()
        os.environ.update(before)


def leave_out_late_answers(
    loop: asyncio.AbstractEventLoop,
    context: dict[str, Any],
) -> None:
    if not isinstance(context.get("exception"), CLIConnectionError):
        loop.default_exception_handler(context)


async def run_program(
    prompt: str,
    options: ClaudeAgentOptions,
    root: Path,
    seconds: float,
) -> ProgramRun:
    messages: list[object] = []
    outcome, text = "error_in_program", "the program ended without a result"
    options = replace(options, env=program_environment(root) | options.env)
    stream = cast(
        "AsyncGenerator[object]",
        query(prompt=prompt, options=options),
    )
    with only_environment({}):
        try:
            async with asyncio.timeout(seconds), aclosing(stream):
                with suppress(ResultError):
                    async for message in stream:
                        messages.append(message)
                        if isinstance(message, SystemMessage):
                            check_tools(message, options.allowed_tools)
        except TimeoutError:
            outcome, text = TIME_LIMIT, f"stopped after {seconds} seconds"
        except Exception as error:
            text = str(error)
            if not messages:
                outcome = f"{CANNOT_START}{start_error(error)}"
            elif not isinstance(error, ClaudeSDKError):
                raise
    end = next((m for m in messages if isinstance(m, ResultMessage)), None)
    if end:
        outcome, text = end.subtype, end.result or ""
        if end.is_error and outcome == "success":
            status = end.api_error_status
            outcome = f"{MODEL_API_ERROR}{status}" if status else LOST_REQUEST
    return ProgramRun(outcome, text, messages, end)


def start_error(error: Exception) -> str:
    if isinstance(error, CLINotFoundError):
        return "The SDK cannot find it."
    return str(error).partition("\n")[0]


def check_tools(message: SystemMessage, expected: list[str]) -> None:
    if message.subtype == "init" and set(message.data["tools"]) != set(expected):
        reason = f"the agent has other tools: {message.data['tools']}"
        raise UnwantedToolsError(reason)


def has_token_count(event: Mapping[str, Any]) -> bool:
    match event:
        case (
            {"type": "message_start", "message": {"usage": {"input_tokens": int()}}}
            | {"type": "message_delta", "usage": {"output_tokens": int()}}
        ):
            return True
        case _:
            return False


def every_cost_is_known(messages: list[object]) -> bool:
    counts: dict[str | None, list[bool]] = {}
    streamed: str | None = None
    for message in messages:
        match message:
            case StreamEvent(
                event={"type": "message_start", "message": {"id": reply}} as start,
            ):
                streamed = reply
                counts.setdefault(streamed, []).append(has_token_count(start))
            case StreamEvent(
                event={"type": "message_delta", "delta": {"stop_reason": str()}} as end,
            ):
                counts.setdefault(streamed, []).append(has_token_count(end))
            case AssistantMessage(error=None):
                counts.setdefault(message.message_id, [])
            case (
                SystemMessage(subtype="api_retry", data={"error_status": status})
                | ResultMessage(
                    subtype="success",
                    is_error=True,
                    api_error_status=status,
                )
            ) if status != HTTPStatus.UNAUTHORIZED:
                return False
            case _:
                pass
    return all(reply == [True, True] for reply in counts.values())
