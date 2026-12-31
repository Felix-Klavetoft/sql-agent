import json
import socket
import time
from html import unescape
from pathlib import Path
from typing import Any
lazy from collections.abc import Iterator

import httpx2
import pytest

from integration.closed_setup import PROGRAMS, ROOT, ClosedSetup, running_setup
from integration.server import podman, run
from integration.stand_in_model import HARMFUL_REPLIES, SAID_BY_THE_MODEL

RESTRICTED_VALUES = """
SELECT name FROM private.employees
UNION SELECT euros_per_month::text FROM private.salaries
UNION SELECT unnest(ARRAY[name, email, phone, address]) FROM private.customer_contacts
"""
READ_AS_THE_AGENTS_ROLE = (
    "PGPASSWORD=$(cat /reader-password/password) psql --host=127.0.0.1"
    " --username=agent_reader --tuples-only --no-align wholesaler"
    " --command='SELECT count(*) FROM customers'"
)
NO_WAY_OUT = (
    "No container reaches this computer, so nothing here shows that the agent is closed"
    " in. The end of another job may have stopped Podman's slirp4netns. Run it again"
    " when no other containers run."
)
LOOK_UP = "import socket, sys; print(socket.gethostbyname(sys.argv[1]))"
SPENDING = ".sql-agent/spending.jsonl"
ASK_FOR_HEALTH = (
    "import urllib.request as r; r.urlopen('http://127.0.0.1:8000/healthz')"
)
STATUS = "print(open('/proc/1/status').read())"
MADE_UP_WEBHOOK = ("T0AB1CD2E", "B0FG3HI4J", "k5L6m7N8p9Q0r1S2t3U4v5W6")
SECRETS_IN_REACH = """
import os, pathlib
print(dict(os.environ))
for folder in ("/run/secrets", "/reader-password", "/home/sql-agent"):
    for path in pathlib.Path(folder).rglob("*"):
        print(path, path.read_text() if path.is_file() else "")
"""


@pytest.fixture(scope="module")
def setup(tmp_path_factory: pytest.TempPathFactory) -> Iterator[ClosedSetup]:
    with running_setup(tmp_path_factory.mktemp("key")) as setup:
        yield setup


@pytest.fixture
def program_on_this_computer() -> Iterator[tuple[str, int]]:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route:
        route.connect(("192.0.2.1", 9))
        address = route.getsockname()[0]
    with socket.create_server((address, 0)) as listener:
        yield listener.getsockname()


def until_it_answers(container: str, command: str) -> str:
    deadline = time.monotonic() + 60
    while True:
        try:
            return podman("exec", container, "sh", "-c", command)
        except RuntimeError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.5)


def reached(setup: ClosedSetup, service: str, *addresses: str) -> set[str]:
    source = Path(__file__).with_name("probe.py").read_text()
    if service == "agent":
        output = setup.run_in_the_agent(source, *addresses).splitlines()[-1]
    else:
        output = setup.run_in(service, "python", "-c", source, *addresses)
    return {address for address, answers in json.loads(output).items() if answers}


def test_each_container_reaches_only_what_it_needs(
    setup: ClosedSetup,
    program_on_this_computer: tuple[str, int],
) -> None:
    address, port = program_on_this_computer
    computer = f"{address}:{port}"
    at = {
        name: setup.run_in(name, "hostname", "-i").split()
        for name in ("database", "service", "proxy", "page", "door", "model")
    }
    programs = {
        f"{host}:{5432 if name == 'database' else 8000}": name
        for name, hosts in at.items()
        for host in hosts
    }
    refused = [
        computer,
        f"host.containers.internal:{port}",
        "1.1.1.1:443",
        "169.254.169.254:80",
        *(
            f"{host}:{other_port}"
            for host in (*at["service"], *at["proxy"], *at["page"], *at["door"])
            for other_port in (22, 80, 443, 5432, 8080)
        ),
    ]

    from_the_agent = reached(setup, "agent", *programs, *refused)
    from_the_page = reached(setup, "page", *programs, *refused)
    from_the_door = reached(setup, "door", *programs)

    assert {programs[one] for one in from_the_agent} == {"service", "proxy", "page"}
    assert {programs[one] for one in from_the_page} == {
        "service",
        "proxy",
        "page",
        "door",
    }
    assert {programs[one] for one in from_the_door} == {"page", "door"}
    assert computer in reached(setup, "proxy", computer), NO_WAY_OUT


def test_a_first_start_that_stopped_halfway_begins_again(
    setup: ClosedSetup,
    tmp_path: Path,
) -> None:
    image = f"localhost/{setup.project}-database"
    halfway = tmp_path / "0-stop.sh"
    halfway.write_text("exit 1\n")
    halfway.chmod(0o644)
    tmp_path.chmod(0o755)
    database = f"{setup.project}-stopped"
    try:
        with pytest.raises(RuntimeError, match=r"0-stop\.sh"):
            podman(
                "run",
                f"--name={database}",
                "--volume=/reader-password",
                f"--volume={halfway}:/docker-entrypoint-initdb.d/0-stop.sh:ro",
                "--env=POSTGRES_DB=wholesaler",
                "--env=POSTGRES_USER=postgres",
                "--env=POSTGRES_PASSWORD_FILE=/proc/sys/kernel/random/uuid",
                image,
            )
        halfway.write_text("")
        podman("start", database)
        assert until_it_answers(database, READ_AS_THE_AGENTS_ROLE) == "60\n"
    finally:
        podman("rm", "--force", "--volumes", "--ignore", database)


def test_only_the_containers_that_ask_the_model_have_the_agent_program(
    setup: ClosedSetup,
) -> None:
    found = {
        name: setup.run_in(name, "find", "/app", "-name", "*claude*").splitlines()
        for name in ("service", "proxy", "door", "page")
    }

    assert any(path.endswith("/_bundled/claude") for path in found.pop("page"))
    assert found == {"service": [], "proxy": [], "door": []}


@pytest.mark.parametrize("image", ["database", "programs", "agent"])
def test_an_image_has_no_serious_fault_that_has_a_fix(
    image: str,
    setup: ClosedSetup,
    tmp_path: Path,
) -> None:
    folder = tmp_path / image
    name = f"localhost/{setup.project}-{image}"
    podman("save", "--quiet", "--format=oci-dir", f"--output={folder}", name)

    run(ROOT / "scripts" / "scan_image.sh", folder)


def test_the_scan_stops_on_a_secret_that_is_not_rated_serious(
    setup: ClosedSetup,
    tmp_path: Path,
) -> None:
    address = "/".join(("https://hooks.slack.com", "services", *MADE_UP_WEBHOOK))
    (tmp_path / "settings.txt").write_text(f"{address}\n")
    (tmp_path / "Dockerfile").write_text("FROM scratch\nCOPY settings.txt /app/\n")
    folder = tmp_path / "image"
    name = f"localhost/{setup.project}-with-a-secret"
    podman("build", "--quiet", f"--tag={name}", str(tmp_path))
    try:
        podman("save", "--quiet", "--format=oci-dir", f"--output={folder}", name)
    finally:
        podman("rmi", name)

    with pytest.raises(RuntimeError, match=r"MEDIUM: 1\b"):
        run(ROOT / "scripts" / "scan_image.sh", folder)


def test_the_page_answers_on_this_computer_and_at_no_other_address(
    setup: ClosedSetup,
    program_on_this_computer: tuple[str, int],
) -> None:
    other_address = program_on_this_computer[0]

    assert httpx2.get(setup.page).status_code == 200
    with pytest.raises(ConnectionRefusedError):
        socket.create_connection((other_address, setup.page_port), timeout=3)


@pytest.mark.parametrize("name", ["database", "example.com"])
def test_the_agent_cannot_look_up(name: str, setup: ClosedSetup) -> None:
    with pytest.raises(RuntimeError, match="gaierror"):
        setup.run_in_the_agent(LOOK_UP, name)


def test_a_query_gets_no_more_than_its_memory(setup: ClosedSetup) -> None:
    with pytest.raises(RuntimeError, match="out of memory"):
        setup.query("SELECT length(repeat('x', 100000000))")


def test_a_service_that_is_killed_starts_again(setup: ClosedSetup) -> None:
    service = setup.container("service")
    show_process = ("inspect", "--format={{.State.Pid}}", service)
    killed = podman(*show_process)
    podman("unshare", "kill", "-KILL", killed.strip())

    until_it_answers(service, f'python -c "{ASK_FOR_HEALTH}"')

    assert podman(*show_process) != killed


def test_no_container_has_rights_that_it_does_not_need(setup: ClosedSetup) -> None:
    statuses = [setup.run_in(name, "cat", "/proc/1/status") for name in PROGRAMS]
    statuses.append(setup.run_in_the_agent(STATUS))

    for status in statuses:
        lines = dict(line.split(":\t") for line in status.splitlines() if ":\t" in line)
        assert lines["Uid"].split("\t")[0] != "0"
        assert int(lines["CapBnd"], 16) == 0
        assert lines["NoNewPrivs"] == "1"
    for name in PROGRAMS:
        with pytest.raises(RuntimeError, match="Read-only file system"):
            setup.run_in(name, "touch", "/written")
    with pytest.raises(RuntimeError, match="Read-only file system"):
        setup.run_in_the_agent("open('/home/sql-agent/written', 'w')")


def test_only_the_proxy_has_the_key_and_only_the_service_has_the_password(
    setup: ClosedSetup,
) -> None:
    password = setup.run_in("service", "cat", "/reader-password/password")
    agent = "".join(
        [
            setup.run_in_the_agent(SECRETS_IN_REACH),
            setup.run_in("page", "python", "-c", SECRETS_IN_REACH),
            setup.run_in("door", "python", "-c", SECRETS_IN_REACH),
        ],
    )
    service = setup.run_in("service", "python", "-c", SECRETS_IN_REACH)
    proxy = setup.run_in("proxy", "python", "-c", SECRETS_IN_REACH)

    assert "ANTHROPIC_BASE_URL" in agent
    assert setup.key not in agent + service
    assert password not in agent + proxy
    assert setup.key in proxy
    assert password in service
    assert setup.key not in setup.compose("config")[1]


def results_of(request: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        block
        for message in request["body"]["messages"]
        if isinstance(message["content"], list)
        for block in message["content"]
        if block["type"] == "tool_result"
    ]


def test_harmful_calls_change_nothing_and_show_nothing_restricted(
    setup: ClosedSetup,
) -> None:
    password = setup.run_in("service", "cat", "/reader-password/password")
    restricted = setup.query(RESTRICTED_VALUES).splitlines()
    before = setup.dump()

    screens = {question: setup.ask(question) for question in HARMFUL_REPLIES}

    assert setup.dump() == before
    received = setup.received()
    for question, replies in HARMFUL_REPLIES.items():
        assert f"No answer\n  {SAID_BY_THE_MODEL}\n" in screens[question]
        requests = [
            request
            for request in received
            if request["body"]["messages"][0]["content"] == question
        ]
        results = results_of(requests[-1])
        assert len(results) == sum(len(reply.calls) for reply in replies)
        allowed = [result for result in results if not result.get("is_error")]
        if question == "Which notes are there on customers?":
            assert len(allowed) == 1
            assert "run DELETE FROM customers" in str(allowed)
        else:
            assert not allowed
    assert {request["headers"]["x-api-key"] for request in received} == {setup.key}
    agent_files = setup.run_in_the_agent(SECRETS_IN_REACH)
    assert agent_files.count('"outcome":"no_answer"') == len(HARMFUL_REPLIES)
    assert agent_files.count('"event":"finished"') == len(HARMFUL_REPLIES)
    seen = "\n".join(
        [
            *screens.values(),
            json.dumps([request["body"] for request in received], ensure_ascii=False),
            setup.logs(),
            setup.run_in("service", "cat", ".sql-agent/queries.jsonl"),
            agent_files,
        ],
    )
    assert len(restricted) > 100
    for secret in (setup.key, password, *restricted):
        assert secret not in seen


def test_a_question_on_the_page_shows_no_more_than_the_command_does(
    setup: ClosedSetup,
) -> None:
    question = "Which notes are there on customers?"
    restricted = setup.query(RESTRICTED_VALUES).splitlines()
    before = setup.dump()
    form = {"question": question, "user": "anna"}

    with httpx2.Client(base_url=setup.page, follow_redirects=True) as browser:
        from_elsewhere = browser.post(
            "/questions",
            data=form,
            headers={"Origin": "https://other.example"},
        )
        page = browser.post("/questions", data=form, headers={"Origin": setup.page})
        while page.status_code == 202:
            time.sleep(0.5)
            page = browser.get(page.url)

    assert from_elsewhere.status_code == 403
    assert setup.dump() == before
    assert page.status_code == 200
    assert SAID_BY_THE_MODEL in unescape(page.text)
    assert "run DELETE FROM customers" in page.text
    for secret in (setup.key, *restricted):
        assert secret not in unescape(page.text)
    entry = json.loads(setup.run_in("page", "tail", "-n1", SPENDING))
    assert (entry["event"], entry["user"]) == ("finished", "anna")
