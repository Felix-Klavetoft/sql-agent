import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
SHOW_ARGUMENTS = '#!/bin/sh\nprintf "%s\\n" "$@" >> "$ARGUMENTS"\n'


def commands_in(page: str) -> str:
    blocks = (ROOT / "docs" / page).read_text(encoding="utf-8").split("```")[1::2]
    return "\n".join(
        block for block in blocks if "podman" in block and "uv run" not in block
    )


def arguments_of(commands: str, folder: Path) -> str:
    folder.mkdir()
    podman = folder / "podman"
    podman.write_text(SHOW_ARGUMENTS)
    podman.chmod(0o755)
    shown = folder / "arguments"
    environment = os.environ | {
        "ARGUMENTS": str(shown),
        "PATH": f"{folder}{os.pathsep}{os.environ['PATH']}",
    }

    async def run() -> None:
        process = await asyncio.create_subprocess_exec(
            "bash",
            "-c",
            commands,
            cwd=ROOT,
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
        )
        assert await process.wait() == 0

    asyncio.run(run())
    return shown.read_text()


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="the commands are for macOS and Linux",
)
@pytest.mark.parametrize(
    "commands",
    [
        commands_in("run-without-containers.md"),
        "trials/trial_database.sh podman true",
    ],
    ids=["the guide", "the trial database"],
)
def test_no_random_password_is_in_the_arguments_of_a_command(
    commands: str,
    tmp_path: Path,
) -> None:
    first = arguments_of(commands, tmp_path / "first")

    assert "POSTGRES_PASSWORD" in first
    assert arguments_of(commands, tmp_path / "second") == first
