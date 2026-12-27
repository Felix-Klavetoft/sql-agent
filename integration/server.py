import asyncio
import os
import secrets
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path
lazy from collections.abc import Generator

import psycopg

IMAGE = (
    "docker.io/library/postgres:18.7-alpine"
    "@sha256:8b91ad9fee480dd9c050dd82285299bd6922db2a7cf19afb00fdb936ec561ce5"
)
DATABASE = "wholesaler"
READER = "agent_reader"
SETUP = Path(__file__).parents[1] / "database"
START_SECONDS = 60


def run(
    program: str | Path,
    *arguments: str | Path,
    stdin: str = "",
    **variables: str,
) -> str:
    async def finish() -> tuple[int | None, str]:
        process = await asyncio.create_subprocess_exec(
            program,
            *arguments,
            env=os.environ | variables,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        output, _ = await process.communicate(stdin.encode())
        return process.returncode, output.decode()

    code, output = asyncio.run(finish())
    if code != 0:
        message = f"{program} {arguments[0]} ended with {code}: {output}"
        raise RuntimeError(message)
    return output


def podman(*arguments: str, stdin: str = "", **variables: str) -> str:
    return run("podman", *arguments, stdin=stdin, **variables)


class Server:
    def __init__(self) -> None:
        self.container = os.environ.get(
            "INTEGRATION_CONTAINER",
            f"sql-agent-{os.getpid()}",
        )
        self.admin_password = secrets.token_hex(16)
        self.reader_password = secrets.token_hex(16)
        self.port = 0

    def start(self) -> None:
        podman(
            "run",
            "--detach",
            f"--name={self.container}",
            "--publish=127.0.0.1::5432",
            "--memory=512m",
            "--ulimit=data=67108864",
            f"--volume={SETUP}:/docker-entrypoint-initdb.d:ro",
            f"--env=POSTGRES_DB={DATABASE}",
            "--env=POSTGRES_PASSWORD",
            IMAGE,
            POSTGRES_PASSWORD=self.admin_password,
        )
        address = podman("port", self.container, "5432/tcp")
        if not address:
            message = f"The database stopped at once:\n{self.log()}"
            raise RuntimeError(message)
        self.port = int(address.rpartition(":")[2])
        self.wait_until_it_answers()

    def wait_until_it_answers(self) -> None:
        deadline = time.monotonic() + START_SECONDS
        while True:
            try:
                self.connect_as_admin().close()
            except psycopg.OperationalError as error:
                state = podman("inspect", "--format={{.State.Status}}", self.container)
                if state.strip() != "running" or time.monotonic() > deadline:
                    message = f"{error}\n{self.log()}"
                    raise RuntimeError(message) from error
                time.sleep(0.2)
            else:
                return

    def set_reader_password(self) -> None:
        with self.connect_as_admin() as admin:
            admin.pgconn.change_password(
                READER.encode(),
                self.reader_password.encode(),
            )

    def run_psql(self, script: str) -> None:
        podman(
            "exec",
            "--interactive",
            self.container,
            "psql",
            "--username=postgres",
            f"--dbname={DATABASE}",
            "--quiet",
            stdin=script,
        )

    def log(self) -> str:
        return podman("logs", self.container)

    def signal(self, name: str, process: int) -> None:
        podman("exec", self.container, "kill", f"-{name}", str(process))

    def connect_as_admin(self) -> psycopg.Connection:
        return self.connect("postgres", self.admin_password, DATABASE)

    def connect_as_reader(self, database: str = DATABASE) -> psycopg.Connection:
        return self.connect(READER, self.reader_password, database)

    def connect(self, user: str, password: str, database: str) -> psycopg.Connection:
        return psycopg.connect(
            host="127.0.0.1",
            port=self.port,
            dbname=database,
            user=user,
            password=password,
            connect_timeout=5,
        )

    def remove(self) -> None:
        podman("rm", "--force", "--volumes", "--ignore", self.container)


@contextmanager
def running_server() -> Generator[Server]:
    server = Server()
    try:
        server.start()
        server.set_reader_password()
        yield server
    finally:
        server.remove()
