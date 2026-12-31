import asyncio
import json
import os
import secrets
import signal
import socket
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Any
lazy from collections.abc import Generator

from integration.server import DATABASE, podman

ROOT = Path(__file__).parents[1]
KEY_FILE_VARIABLE = "SQL_AGENT_KEY_FILE"
PAGE_PORT_VARIABLE = "SQL_AGENT_PAGE_PORT"
COMPOSE_FILES = ("compose.yaml", "podman-compose.yaml", "integration/compose.yaml")
PROGRAMS = ("database", "service", "proxy", "page", "door")
START_SECONDS = 180
NOT_ENDED_WITH_THE_JOB = {"RUNNER_TRACKING_ID": ""}
SHOW_RECEIVED = (
    "import urllib.request as r;"
    "print(r.urlopen('http://127.0.0.1:8000/received').read().decode())"
)


class ClosedSetup:
    def __init__(self, folder: Path) -> None:
        name = os.environ.get("INTEGRATION_CONTAINER", f"sql-agent-{os.getpid()}")
        self.project = f"{name}-closed"
        self.key = f"made-up-{secrets.token_hex(16)}"
        self.key_file = folder / "key"
        self.key_file.write_text(f"{self.key}\n")
        with socket.create_server(("127.0.0.1", 0)) as listener:
            self.page_port = listener.getsockname()[1]
        self.page = f"http://127.0.0.1:{self.page_port}"

    def compose(
        self,
        *arguments: str,
        seconds: float | None = None,
    ) -> tuple[int | None, str]:
        async def finish() -> tuple[int | None, str]:
            process = await asyncio.create_subprocess_exec(
                sys.executable,
                "-m",
                "podman_compose",
                f"--project-name={self.project}",
                *(f"--file={ROOT / file}" for file in COMPOSE_FILES),
                "--podman-build-args=--layers=false",
                *arguments,
                env=os.environ
                | NOT_ENDED_WITH_THE_JOB
                | {
                    KEY_FILE_VARIABLE: str(self.key_file),
                    PAGE_PORT_VARIABLE: str(self.page_port),
                },
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            try:
                async with asyncio.timeout(seconds):
                    output, _ = await process.communicate()
            finally:
                if sys.platform != "win32" and process.returncode is None:
                    os.killpg(process.pid, signal.SIGKILL)
                    await process.wait()
            return process.returncode, output.decode()

        return asyncio.run(finish())

    def start(self) -> None:
        code, output = self.compose("build", "database", "service", "agent")
        if code != 0:
            message = f"build ended with {code}: {output}"
            raise RuntimeError(message)
        up = ("up", "--detach", "--no-build", *PROGRAMS, "model")
        try:
            code, output = self.compose(*up, seconds=START_SECONDS)
        except TimeoutError:
            message = (
                f"The containers did not start in {START_SECONDS} seconds:\n"
                f"{self.states_and_logs()}"
            )
            raise RuntimeError(message) from None
        if code != 0:
            message = f"up ended with {code}: {output}\n{self.states_and_logs()}"
            raise RuntimeError(message)

    def states_and_logs(self) -> str:
        states = podman(
            "ps",
            "--all",
            f"--filter=label=io.podman.compose.project={self.project}",
            "--format={{.Names}}: {{.Status}}",
        )
        names = [line.partition(":")[0] for line in states.splitlines()]
        logs = (f"The log of {name}:\n{podman('logs', name)}" for name in names)
        return "\n".join((states, *logs))

    def ask(self, question: str) -> str:
        _, output = self.compose("run", "--rm", "-T", "agent", question)
        return output

    def run_in_the_agent(self, source: str, *arguments: str) -> str:
        entrypoint = ("--entrypoint", "python")
        options = ("--rm", "-T", "--no-deps", *entrypoint)
        code, output = self.compose("run", *options, "agent", "-c", source, *arguments)
        if code != 0:
            raise RuntimeError(output)
        return output

    def run_in(self, service: str, *command: str) -> str:
        return podman("exec", self.container(service), *command)

    def container(self, service: str) -> str:
        return f"{self.project}_{service}_1"

    def logs(self) -> str:
        return "\n".join(
            podman("logs", self.container(service)) for service in (*PROGRAMS, "model")
        )

    def query(self, sql: str) -> str:
        options = ("--username=postgres", "--tuples-only", "--no-align")
        return self.run_in("database", "psql", *options, DATABASE, f"--command={sql}")

    def dump(self) -> str:
        options = ("--username=postgres", "--restrict-key=same")
        return self.run_in("database", "pg_dump", *options, DATABASE)

    def received(self) -> list[dict[str, Any]]:
        return json.loads(self.run_in("model", "python", "-c", SHOW_RECEIVED))

    def remove(self) -> None:
        self.compose("down", "--volumes", "--rmi", "all")


@contextmanager
def running_setup(folder: Path) -> Generator[ClosedSetup]:
    setup = ClosedSetup(folder)
    try:
        setup.start()
        yield setup
    finally:
        setup.remove()
