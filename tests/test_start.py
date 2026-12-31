import asyncio
import io
import signal
import subprocess
import sys
from importlib.metadata import entry_points
from unittest.mock import Mock

import pytest

from sql_agent import query_check
from sql_agent.stopping import let_a_closed_terminal_end_the_program

CTRL_C_WHILE_IT_LOADS = """
import os, signal, sys
from importlib.metadata import entry_points

class Press:
    def find_spec(self, name, *_):
        if name == "pydantic":
            os.kill(os.getpid(), signal.SIGINT)

sys.meta_path.insert(0, Press())
[command] = entry_points(group="console_scripts", name=sys.argv[1])
command.load()()
"""


@pytest.mark.skipif(sys.platform == "win32", reason="os.kill ends it at once there")
@pytest.mark.parametrize("name", ["sql-agent", "sql-agent-page"])
def test_ctrl_c_while_a_command_loads_ends_it_without_a_word(name: str) -> None:
    async def run() -> tuple[bytes, int | None]:
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            *("-c", CTRL_C_WHILE_IT_LOADS, name, "--help"),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        shown, _ = await process.communicate()
        return shown, process.returncode

    shown, status = asyncio.run(run())

    assert shown == b""
    assert status


@pytest.mark.parametrize(
    ("name", "module"),
    [("sql-agent", "command"), ("sql-agent-page", "page_server")],
)
def test_ctrl_c_before_a_command_has_begun_gives_one_line(
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    module: str,
) -> None:
    pressed = Mock(side_effect=KeyboardInterrupt)
    monkeypatch.setattr(f"sql_agent.{module}.arguments", pressed)
    [command] = entry_points(group="console_scripts", name=name)

    with pytest.raises(SystemExit, match=r"^Stopped\.$"):
        command.load()()


def test_ctrl_c_while_the_query_check_waits_for_a_query_gives_one_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    waiting = Mock(spec=io.TextIOBase, read=Mock(side_effect=KeyboardInterrupt))
    monkeypatch.setattr(sys, "stdin", waiting)

    with pytest.raises(SystemExit, match=r"^Stopped\.$"):
        query_check.main()


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no SIGHUP")
def test_a_closed_terminal_stops_the_page_as_sigterm_does() -> None:
    assert sys.platform != "win32"
    stop = Mock()
    sigterm = signal.signal(signal.SIGTERM, stop)
    sighup = signal.signal(signal.SIGHUP, signal.SIG_DFL)
    try:
        let_a_closed_terminal_end_the_program()
        signal.raise_signal(signal.SIGHUP)
    finally:
        signal.signal(signal.SIGTERM, sigterm)
        signal.signal(signal.SIGHUP, sighup)

    stop.assert_called_once()
