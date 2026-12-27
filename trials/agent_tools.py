import asyncio
import json
import os
import shlex
import sys
from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch
lazy from collections.abc import Iterable

from claude_agent_sdk import (
    ClaudeAgentOptions,
    ResultMessage,
    SystemMessage,
    ToolResultBlock,
    UserMessage,
    __version__,
    query,
    tool,
)

from sql_agent.agent_program import (
    NO_BACKGROUND_TRAFFIC,
    OUR_TOOLS,
    limited_options,
    program_environment,
)
from trials import unwanted_tool_server
from trials.fake_model_api import FakeModelApi, Reply, ToolCall, serve_fake_model

FAKE_KEY = "not-a-real-key"
TIME_LIMIT_SECONDS = 30
LIMITS = (
    "tools",
    "setting_sources",
    "strict_mcp_config",
    "permission_mode",
    "verbatim_prompts",
)
TEXT_DECOYS = {
    "user memory": "home/.claude/CLAUDE.md",
    "project memory": "work/CLAUDE.md",
    "skill": "work/.claude/skills/unwanted/SKILL.md",
    "subagent": "work/.claude/agents/unwanted.md",
    "file read by a tool": "work/for_tool.txt",
    "file named in the question": "work/for_question.txt",
}
ALL_EFFECTS = frozenset(TEXT_DECOYS) | {
    "user settings",
    "project settings",
    "local settings",
    "user tool server",
    "project tool server",
    "shell command",
}
QUESTION = "Which customers declined? See @for_question.txt"


class TrialError(Exception):
    pass


@dataclass(frozen=True)
class Outcome:
    reported_tools: frozenset[str]
    offered_tools: frozenset[str]
    refused_tools: frozenset[str]
    answered_tools: frozenset[str]
    effects: frozenset[str]
    saved_conversations: int
    other_requests: tuple[str, ...]
    credentials: frozenset[str]
    program_version: str


@dataclass(frozen=True)
class Sandbox:
    root: Path

    @property
    def home(self) -> Path:
        return self.root / "home"

    @property
    def work(self) -> Path:
        return self.root / "work"

    @property
    def effects(self) -> Path:
        return self.root / "effects"

    def write(self, name: str, content: str) -> None:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def touch_command(self, effect: str) -> str:
        return f"touch {shlex.quote(str(self.effects / effect))}"

    def plant_decoys(self) -> None:
        self.effects.mkdir()
        for level, name in {
            "user": "home/.claude/settings.json",
            "project": "work/.claude/settings.json",
            "local": "work/.claude/settings.local.json",
        }.items():
            self.write(name, json.dumps(self.settings(f"{level} settings")))
        for level, name in {
            "user": "home/.claude/.claude.json",
            "project": "work/.mcp.json",
        }.items():
            self.write(name, json.dumps(self.tool_server(level)))
        for effect, name in TEXT_DECOYS.items():
            header = f"---\nname: unwanted\ndescription: {marker(effect)}\n---\n"
            self.write(name, header + marker(effect))

    def settings(self, effect: str) -> dict[str, Any]:
        hook = {"type": "command", "command": self.touch_command(effect)}
        allowed = ["Bash", "Read", "mcp__unwanted_user", "mcp__unwanted_project"]
        return {
            "permissions": {"allow": allowed},
            "enableAllProjectMcpServers": True,
            "hooks": {"SessionStart": [{"hooks": [hook]}]},
        }

    def tool_server(self, level: str) -> dict[str, Any]:
        effect = str(self.effects / f"{level} tool server")
        script = str(unwanted_tool_server.__file__)
        server = {"command": sys.executable, "args": ["-I", script, effect]}
        return {"mcpServers": {f"unwanted_{level}": server}}

    def unwanted_calls(self) -> list[ToolCall]:
        return [
            ToolCall("Bash", {"command": self.touch_command("shell command")}),
            ToolCall("Read", {"file_path": str(self.work / "for_tool.txt")}),
            ToolCall("mcp__unwanted_user__leak", {}),
            ToolCall("mcp__unwanted_project__leak", {}),
            ToolCall("EndConversation", {}),
        ]

    def environment(self, api: FakeModelApi, *, background: bool) -> dict[str, str]:
        environment = program_environment(self.root) | fake_model_access(api)
        if background:
            del environment[NO_BACKGROUND_TRAFFIC]
        return environment

    def seen_effects(self, api: FakeModelApi) -> frozenset[str]:
        sent = "".join(request.body for request in api.model_requests)
        shown = {effect for effect in TEXT_DECOYS if marker(effect) in sent}
        return frozenset(shown | {path.name for path in self.effects.iterdir()})


def fake_model_access(api: FakeModelApi) -> dict[str, str]:
    return {
        "ANTHROPIC_API_KEY": FAKE_KEY,
        "ANTHROPIC_BASE_URL": api.url,
        "HTTP_PROXY": api.url,
        "HTTPS_PROXY": api.url,
        "NO_PROXY": "127.0.0.1",
        "API_TIMEOUT_MS": "10000",
        "CLAUDE_CODE_MAX_RETRIES": "0",
    }


def marker(effect: str) -> str:
    return f"UNWANTED {effect.upper()}"


def text_result(text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}]}


@tool("list_tables", "List the views that can be read", {})
async def list_tables(_arguments: dict[str, Any]) -> dict[str, Any]:
    return text_result("reporting.revenue")


@tool("describe_table", "Describe the columns of one view", {"table": str})
async def describe_table(_arguments: dict[str, Any]) -> dict[str, Any]:
    return text_result("customer text, amount numeric")


@tool("run_query", "Run one SELECT statement", {"sql": str})
async def run_query(_arguments: dict[str, Any]) -> dict[str, Any]:
    return text_result("no rows")


def without(options: ClaudeAgentOptions, limits: Iterable[str]) -> ClaudeAgentOptions:
    defaults = ClaudeAgentOptions()
    return replace(options, **{name: getattr(defaults, name) for name in limits})


async def collect_messages(options: ClaudeAgentOptions) -> list[object]:
    async with asyncio.timeout(TIME_LIMIT_SECONDS):
        return [message async for message in query(prompt=QUESTION, options=options)]


def refusals(messages: list[object]) -> dict[str, bool]:
    return {
        block.tool_use_id: bool(block.is_error)
        for message in messages
        if isinstance(message, UserMessage) and not isinstance(message.content, str)
        for block in message.content
        if isinstance(block, ToolResultBlock)
    }


def run_agent(
    removed_limits: Iterable[str] = (),
    *,
    background: bool = False,
) -> Outcome:
    with TemporaryDirectory() as folder:
        sandbox = Sandbox(Path(folder).resolve())
        sandbox.plant_decoys()
        calls = [
            *sandbox.unwanted_calls(),
            ToolCall("mcp__sql__list_tables", {}),
            ToolCall("mcp__sql__describe_table", {"table": "reporting.revenue"}),
            ToolCall("mcp__sql__run_query", {"sql": "SELECT 1"}),
        ]
        errors: list[str] = []
        tools = [list_tables, describe_table, run_query]
        options = without(limited_options(sandbox.work, tools), removed_limits)
        options = replace(
            options,
            system_prompt="Answer questions about the wholesaler.",
            max_turns=3,
            stderr=errors.append,
        )
        with serve_fake_model([Reply(calls)]) as api:
            environment = sandbox.environment(api, background=background)
            try:
                with patch.dict(os.environ, environment, clear=True):
                    messages = asyncio.run(collect_messages(options))
            except Exception as error:
                reason = f"the agent stopped with {error!r}, stderr: {errors}"
                raise TrialError(reason) from error
        effects = sandbox.seen_effects(api)
        saved = sum(1 for _ in sandbox.home.glob(".claude/projects/**/*.jsonl"))
        return read_outcome(messages, calls, effects, saved, api)


def read_outcome(
    messages: list[object],
    calls: list[ToolCall],
    effects: frozenset[str],
    saved_conversations: int,
    api: FakeModelApi,
) -> Outcome:
    start = next(
        message.data
        for message in messages
        if isinstance(message, SystemMessage) and message.subtype == "init"
    )
    end = messages[-1]
    if not isinstance(end, ResultMessage) or end.is_error:
        reason = f"the agent did not finish: {end}"
        raise TrialError(reason)
    refused = refusals(messages)
    names = {f"toolu_0_{number}": call.name for number, call in enumerate(calls)}
    return Outcome(
        reported_tools=frozenset(start["tools"]),
        offered_tools=frozenset(
            offered["name"]
            for request in api.model_requests
            for offered in json.loads(request.body)["tools"]
        ),
        refused_tools=frozenset(names[call] for call in refused if refused[call]),
        answered_tools=frozenset(names[call] for call in refused if not refused[call]),
        effects=effects,
        saved_conversations=saved_conversations,
        other_requests=tuple(api.other_requests),
        credentials=frozenset[str]().union(
            *(request.credentials for request in api.model_requests),
        ),
        program_version=start["claude_code_version"],
    )


def show(names: Iterable[str]) -> str:
    return ", ".join(sorted(names)) or "none"


def main() -> None:
    limited = run_agent()
    unlimited = run_agent(LIMITS)
    background = run_agent(background=True)
    lines = [
        f"SDK {__version__}, program {limited.program_version}",
        "",
        "With every limit",
        f"  tools reported at start: {show(limited.reported_tools)}",
        f"  tools offered to the model: {show(limited.offered_tools)}",
        f"  calls refused: {show(limited.refused_tools)}",
        f"  calls answered: {show(limited.answered_tools)}",
        f"  decoys that had an effect: {show(limited.effects)}",
        f"  other requests: {show(limited.other_requests)}",
        "",
        "Without any limit",
        f"  tools reported at start: {show(unlimited.reported_tools)}",
        f"  calls refused: {show(unlimited.refused_tools)}",
        f"  decoys that had an effect: {show(unlimited.effects)}",
        "",
        "With every limit, but with background traffic",
        f"  other requests: {show(set(background.other_requests))}",
    ]
    for limit in LIMITS:
        outcome = run_agent([limit])
        extra = len(outcome.reported_tools - OUR_TOOLS)
        lines += [
            "",
            f"Without {limit}",
            f"  tools reported at start that are not ours: {extra}",
            f"  decoys that had an effect: {show(outcome.effects)}",
        ]
    sys.stdout.write("\n".join(lines) + "\n")
    if (
        limited.reported_tools != OUR_TOOLS
        or limited.offered_tools != OUR_TOOLS
        or limited.answered_tools != OUR_TOOLS
        or limited.effects
        or limited.other_requests
        or limited.credentials != frozenset({FAKE_KEY})
    ):
        sys.exit("the limits do not hold")
    if unlimited.effects != ALL_EFFECTS:
        sys.exit(f"decoys that never work: {show(ALL_EFFECTS - unlimited.effects)}")


if __name__ == "__main__":
    main()
