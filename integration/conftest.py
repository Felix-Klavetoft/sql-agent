from pathlib import Path
lazy from collections.abc import Iterator

import pytest
lazy import psycopg

from integration.server import running_server
from sql_agent.usage_log import FOLDER_VARIABLE
lazy from integration.server import Server


@pytest.fixture(scope="session", autouse=True)
def log_folder(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    folder = tmp_path_factory.mktemp("usage")
    with pytest.MonkeyPatch.context() as environment:
        environment.setenv(FOLDER_VARIABLE, str(folder))
        yield folder


@pytest.fixture(scope="module")
def server() -> Iterator[Server]:
    with running_server() as server:
        with server.connect_as_admin() as admin:
            admin.execute(Path(__file__).with_name("rows.sql").read_bytes())
        yield server


@pytest.fixture
def reader(server: Server) -> Iterator[psycopg.Connection]:
    with server.connect_as_reader() as reader:
        yield reader
        reader.rollback()


@pytest.fixture
def admin(server: Server) -> Iterator[psycopg.Connection]:
    with server.connect_as_admin() as admin:
        yield admin
        admin.rollback()
