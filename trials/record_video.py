import json
import os
import signal
import socket
import sys
import time
from base64 import b64encode
from contextlib import contextmanager, suppress
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from importlib import import_module
from multiprocessing import get_context
from pathlib import Path
from runpy import run_module
from secrets import token_hex
from tempfile import TemporaryDirectory
from typing import Protocol, cast
lazy from collections.abc import Callable, Generator, Sequence

import httpx2

from integration.server import IMAGE, run
from sql_agent.command import ADDRESS_VARIABLE, KEY_VARIABLE, own_cost
from sql_agent.handover import Answer
from sql_agent.spending import Ledger
from sql_agent.stopping import STOPS
from sql_agent.usage_log import FOLDER_VARIABLE
from trials.agent_tools import FAKE_KEY
from trials.fake_model_api import serve_fake_model
from trials.scripted_model import CUSTOMERS_IN_EACH_SEGMENT, SEGMENTS, Conversation

ROOT = Path(__file__).parents[1]
STAGE = Path(__file__).with_name("video_stage.html")
RESULTS = ROOT / "own-runs" / "video"
TESTS = "uv run --locked pytest -p no:cacheprovider -v integration"
STAGE_WIDTH, STAGE_HEIGHT = 1056, 656
WIDTH, VIEW = 1024, 568
STEP = 0.1
LONGEST_WAIT = 180

NEW_QUESTION = Conversation(
    "How many customers are there in each segment, and what percent is that?",
    (CUSTOMERS_IN_EACH_SEGMENT,),
    (
        Answer(
            answer="{1.everyone customers} in all:\n" + SEGMENTS.replace("{2.", "{1."),
            assumptions=("Customers without orders are counted too.",),
        ),
    ),
)
ATTEMPTS = (
    "test_closed_setup.py::test_the_agent_cannot_look_up[example.com]",
    "test_closed_setup.py::test_harmful_calls_change_nothing_and_show_nothing",
    "test_read_only_role.py::test_the_database_refuses[delete]",
    "test_read_only_role.py::test_the_database_refuses[salaries]",
)

BOX = """(name) => {
  const box = document.querySelector(name).getBoundingClientRect();
  return [box.x, box.y, box.width, box.height];
}"""
TO_TOP = """([name, space]) => {
  const box = document.querySelector(name).getBoundingClientRect();
  window.scrollTo(0, window.scrollY + box.top - space);
}"""
MARKS_WITH_THEIR_CELL = """(height) => {
  const found = [];
  for (const mark of document.querySelectorAll(".outcome a.mark")) {
    const number = mark.dataset.marks;
    const cells = document.querySelectorAll(`td[data-marks~="${number}"]`);
    if (cells.length === 0) continue;
    const boxes = [mark, cells[0]].map((one) => one.getBoundingClientRect());
    const top = Math.min(...boxes.map((box) => box.top)) + window.scrollY;
    const bottom = Math.max(...boxes.map((box) => box.bottom)) + window.scrollY;
    if (bottom - top < height - 40) found.push([number, top, bottom, cells.length]);
  }
  return found;
}"""

IN_VIEW = """([top, bottom]) => {
  const low = bottom + 20 - window.innerHeight;
  if (window.scrollY < low || window.scrollY > top - 20) {
    window.scrollTo(0, Math.max(low, 0));
  }
}"""


class Mouse(Protocol):
    def move(self, x: float, y: float) -> None: ...


class Keyboard(Protocol):
    def type(self, text: str) -> None: ...


class Tab(Protocol):
    mouse: Mouse
    keyboard: Keyboard

    def goto(self, url: str) -> object: ...
    def evaluate(self, expression: str, arg: object = None) -> object: ...
    def screenshot(self) -> bytes: ...
    def click(self, selector: str) -> None: ...
    def query_selector(self, selector: str) -> object: ...
    def wait_for_load_state(self, state: str) -> None: ...


@dataclass(frozen=True)
class Shot:
    caption: str = ""
    detail: str = ""
    label: str = ""
    page: str = ""
    pointer: tuple[float, float] = (WIDTH * 0.6, VIEW * 0.7)
    zoom: tuple[float, float, float] = (0, 0, 1)
    lines: tuple[str, ...] = ()
    card: tuple[str, ...] = ()


@dataclass
class Film:
    stage: Tab
    tab: Tab
    folder: Path
    shot: Shot = Shot()
    seconds: float = 0
    frames: list[str] = field(default_factory=list[str])

    def hold(self, seconds: float) -> None:
        self.stage.evaluate("(shot) => show(shot)", asdict(self.shot))
        file = self.folder / f"{len(self.frames):04}.png"
        file.write_bytes(self.stage.screenshot())
        self.frames.append(f"file '{file}'\nduration {seconds}\n")
        self.seconds += seconds

    def scene(self, caption: str, detail: str, label: str) -> None:
        minutes, seconds = divmod(int(self.seconds), 60)
        sys.stdout.write(f"{minutes}:{seconds:02} {caption}\n")
        self.shot = replace(self.shot, caption=caption, detail=detail, label=label)

    def look(self) -> None:
        page = b64encode(self.tab.screenshot()).decode()
        self.shot = replace(self.shot, page=page, lines=(), card=())

    def box(self, name: str) -> tuple[float, float, float, float]:
        x, y, width, height = cast("list[float]", self.tab.evaluate(BOX, name))
        return x, y, width, height

    def point(self, name: str) -> None:
        x, y, width, height = self.box(name)
        goal = x + min(width * 0.8, 160), y + height * 0.7
        start = self.shot.pointer
        for part in (0.1, 0.3, 0.6, 0.85, 1):
            pointer = (
                start[0] + (goal[0] - start[0]) * part,
                start[1] + (goal[1] - start[1]) * part,
            )
            self.shot = replace(self.shot, pointer=pointer)
            self.hold(STEP)
        self.tab.mouse.move(*goal)
        self.look()

    def zoom(self, name: str) -> None:
        x, y, width, height = self.box(name)
        height = min(height, VIEW - y)
        scale = min(WIDTH / (width + 24), VIEW / (height + 24))
        across = WIDTH / scale
        down = VIEW / scale
        left = min(max(x + width / 2 - across / 2, 0), WIDTH - across)
        top = min(max(y - 12, 0), VIEW - down)
        for part in (0.1, 0.3, 0.6, 0.85, 1):
            size = 1 + (scale - 1) * part
            place = left * part, top * part, size
            self.shot = replace(self.shot, zoom=place)
            self.hold(STEP)

    def whole(self) -> None:
        self.shot = replace(self.shot, zoom=(0, 0, 1))

    def card(self, seconds: float, *texts: str) -> None:
        self.shot = Shot(card=texts)
        self.hold(seconds)
        self.shot = Shot()


def free_port() -> int:
    with socket.create_server(("127.0.0.1", 0)) as listener:
        return listener.getsockname()[1]


def wait_until(works: Callable[[], object], what: str) -> None:
    for _ in range(120):
        with suppress(httpx2.TransportError, RuntimeError):
            works()
            return
        time.sleep(0.5)
    sys.exit(f"{what} did not start.")


def serve(settings: dict[str, str], command: Sequence[str]) -> None:
    os.environ.update(settings)
    sys.argv = list(command)
    run_module(command[0], run_name="__main__")


@contextmanager
def running(url: str, *command: str, **settings: str) -> Generator[None]:
    process = get_context("spawn").Process(target=serve, args=(settings, command))
    process.start()
    try:
        wait_until(lambda: httpx2.get(url), command[0])
        yield
    finally:
        process.terminate()
        process.join()


@contextmanager
def database() -> Generator[dict[str, str]]:
    name = f"sql-agent-video-{token_hex(4)}"
    port = str(free_port())
    password = token_hex(16)
    data = run(sys.executable, "-m", "sql_agent.sample_data", "--seed", "1")
    try:
        run(
            "docker",
            "run",
            "--detach",
            f"--name={name}",
            "--env=POSTGRES_DB=wholesaler",
            "--env=POSTGRES_PASSWORD",
            f"--volume={ROOT / 'database'}:/docker-entrypoint-initdb.d:ro",
            f"--publish=127.0.0.1:{port}:5432",
            "--memory=512m",
            IMAGE,
            POSTGRES_PASSWORD=token_hex(16),
        )
        inside = ("docker", "exec", "--interactive", name)
        wait_until(
            lambda: run(*inside, "pg_isready", "--host=127.0.0.1"),
            "The database",
        )
        run(
            *inside,
            *("psql", "--quiet", "--set=ON_ERROR_STOP=1"),
            *("--username=postgres", "wholesaler"),
            stdin=f"ALTER ROLE agent_reader PASSWORD '{password}';\n{data}",
        )
        yield {"PGHOST": "127.0.0.1", "PGPORT": port, "PGPASSWORD": password}
    finally:
        run("docker", "rm", "--force", "--volumes", name)


@contextmanager
def live_page(key: str | None, folder: Path, spending: Path) -> Generator[str]:
    service = f"http://127.0.0.1:{free_port()}"
    page = f"http://127.0.0.1:{free_port()}"
    logs = {FOLDER_VARIABLE: str(folder)}
    uvicorn = ("uvicorn", "sql_agent.sql_service:app", "--log-level=warning")
    page_server = (
        "sql_agent.page_server",
        f"--service={service}",
        f"--port={page.rpartition(':')[2]}",
        f"--spending={spending}",
    )
    with serve_fake_model(NEW_QUESTION.replies()) as api, database() as login:
        model = (
            {KEY_VARIABLE: key}
            if key
            else {
                KEY_VARIABLE: FAKE_KEY,
                ADDRESS_VARIABLE: api.url,
            }
        )
        port = f"--port={service.rpartition(':')[2]}"
        with (
            running(f"{service}/views", *uvicorn, port, **login, **logs),
            running(page, *page_server, **model, **logs),
        ):
            yield page


def ask(film: Film, page: str, source: str, label: str) -> None:
    film.tab.goto(page)
    film.look()
    film.scene("Ask in plain language", source, label)
    film.point("#question")
    film.tab.click("#question")
    for start in range(0, len(NEW_QUESTION.question), 3):
        film.tab.keyboard.type(NEW_QUESTION.question[start : start + 3])
        film.look()
        film.hold(STEP)
    film.hold(1)
    film.point("form button")
    film.hold(0.4)
    film.tab.click("form button")
    film.scene("The agent writes the SQL and runs it", source, label)
    waited: list[Shot] = []
    asked = time.monotonic()
    while film.tab.query_selector("#result") is None:
        film.look()
        waited.append(film.shot)
        if time.monotonic() - asked > LONGEST_WAIT:
            sys.exit("The page gave no answer.")
        time.sleep(1)
        film.tab.wait_for_load_state("load")
    took = round(time.monotonic() - asked)
    for shot in waited[:2]:
        film.shot = shot
        film.hold(1)
    if took > len(waited[:2]):
        cut = f"{took - len(waited[:2])} seconds of waiting are cut here"
        film.shot = replace(waited[-1], caption=cut)
        film.hold(1.8)


def show_answer(film: Film, source: str, label: str) -> None:
    film.tab.evaluate(TO_TOP, ["#result .asked", 20])
    film.look()
    film.scene("The answer, with its numbers marked", source, label)
    film.hold(3.5)
    found = cast(
        "list[tuple[str, float, float, int]]",
        film.tab.evaluate(MARKS_WITH_THEIR_CELL, VIEW),
    )
    if not found:
        text = film.tab.evaluate("document.querySelector('.outcome').innerText")
        sys.exit(f"The page shows no mark close enough to its cell:\n{text}")
    found = [one for one in found if one[3] == 1] or found
    film.scene("Point at a mark, and its cell in the table lights up", source, label)
    for number, top, bottom, _ in (found[0], found[-1])[: len(found)]:
        film.tab.evaluate(IN_VIEW, [top, bottom])
        film.look()
        film.point(f'.outcome a.mark[data-marks="{number}"]')
        film.hold(2.5)
    film.scene("The exact query that gave the numbers", source, label)
    film.zoom("section.query:has(td.lit) pre")
    film.hold(5)
    film.whole()


def choose(film: Film, number: int) -> None:
    link = f'.saved a[href^="/saved/{number}#"]'
    film.tab.evaluate("window.scrollTo(0, 0)")
    film.look()
    film.hold(0.6)
    film.point(link)
    film.hold(0.8)
    film.tab.click(link)
    film.tab.wait_for_load_state("load")
    film.tab.evaluate(TO_TOP, ["#result", 16])
    film.look()


def show_saved(film: Film, page: str) -> None:
    source = "An answer that the real model gave before, saved with the project"
    label = "saved answer"
    film.tab.goto(page)
    film.scene("Another question, with a saved answer", source, label)
    choose(film, 4)
    film.hold(3.5)
    film.scene("Its first query is rejected, and never runs", source, label)
    film.zoom("section.query.failed")
    film.hold(5)
    film.whole()
    film.scene("The agent reads the error and finds another way", source, label)
    film.tab.evaluate(TO_TOP, ["section.query:has(td.cited)", 16])
    film.look()
    film.zoom("section.query:has(td.cited) pre")
    film.hold(5)
    film.whole()
    film.scene("What does each employee earn?", source, label)
    choose(film, 6)
    film.scene("No view that it may read has pay, so it gives no answer", source, label)
    film.zoom(".outcome")
    film.hold(5)
    film.whole()


def last_test_run() -> tuple[str, list[str]]:
    query = ("--workflow=integration.yml", "--branch=main", "--status=success")
    fields = "--json=databaseId,createdAt"
    [found] = json.loads(run("gh", "run", "list", *query, "--limit=1", fields))
    log = run("gh", "run", "view", str(found["databaseId"]), "--log").splitlines()
    text = [line.rpartition("\t")[2].partition(" ")[2] for line in log]
    return found["createdAt"], text


def show_tests(film: Film, created: str, log: Sequence[str]) -> None:
    ran = datetime.fromisoformat(created)
    source = f"Output of this project's check on GitHub, {ran.day} {ran:%B %Y}"
    film.scene("Tests try to break out, and pass when they cannot", source, "tests")
    shown = [f"$ {TESTS}"]
    film.shot = replace(film.shot, page="", lines=tuple(shown))
    film.hold(1.5)
    for wanted in (*ATTEMPTS, " passed in "):
        [line] = [line for line in log if wanted in line]
        shown += ["⋯ other lines are cut", line]
        film.shot = replace(film.shot, lines=tuple(shown))
        film.hold(1.5)
    film.hold(2)


@contextmanager
def kept_spending(name: str, began: datetime) -> Generator[Path]:
    RESULTS.mkdir(parents=True, exist_ok=True)
    file = RESULTS / f"{name}-spending-{began:%Y%m%dT%H%M%S}.jsonl"
    file.touch(exist_ok=False)
    try:
        yield file
    finally:
        spent, reserved = Ledger(file, "question", 0).totals()
        sys.stdout.write(f"{file.relative_to(ROOT)} has what the question cost\n")
        paid = (
            "Nothing was paid, since a stand-in answered."
            if name == "stand-in"
            else own_cost(None if reserved else spent)
        )
        sys.stdout.write(f"{paid}\n")


def save(film: Film, name: str) -> None:
    frames = film.folder / "frames.txt"
    frames.write_text("".join(film.frames))
    source = ("ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i")
    colours = (
        f"fps=10,scale={STAGE_WIDTH}:-1:flags=lanczos,split[a][b];"
        "[a]palettegen=stats_mode=diff[p];"
        "[b][p]paletteuse=dither=none:diff_mode=rectangle"
    )
    file = RESULTS / f"{name}.gif"
    run(*source, frames, "-lavfi", colours, file)
    size = file.stat().st_size / 1e6
    sys.stdout.write(f"{file.relative_to(ROOT)} {size:.1f} MB\n")


@contextmanager
def new_film(folder: Path) -> Generator[Film]:
    with import_module("playwright.sync_api").sync_playwright() as program:
        browser = program.chromium.launch()
        stage = browser.new_page(
            viewport={"width": STAGE_WIDTH, "height": STAGE_HEIGHT},
            device_scale_factor=1.5,
        )
        stage.goto(STAGE.as_uri())
        tab = browser.new_page(
            viewport={"width": WIDTH, "height": VIEW},
            device_scale_factor=2,
            reduced_motion="reduce",
        )
        yield Film(stage, tab, folder)
        browser.close()


def main() -> None:
    for number in STOPS:
        signal.signal(number, signal.default_int_handler)
    key = os.environ.pop(KEY_VARIABLE, None)
    os.environ.pop(ADDRESS_VARIABLE, None)
    name, label, source = (
        ("real-model", "real model", "A new question to the real model")
        if key
        else ("stand-in", "stand-in", "Replies written by hand, not the model's")
    )
    tests = last_test_run()
    saved = f"http://127.0.0.1:{free_port()}"
    saved_page = (
        "sql_agent.page_server",
        "--saved=saved/answers.jsonl",
        f"--port={saved.rpartition(':')[2]}",
    )
    today = datetime.now(UTC)
    with TemporaryDirectory() as made, kept_spending(name, today) as spending:
        folder = Path(made)
        with (
            running(saved, *saved_page),
            live_page(key, folder, spending) as page,
            new_film(folder) as film,
        ):
            film.card(
                3.5,
                "sql-agent",
                "Ask a question about a company's data in plain language. See the exact"
                " query, and the cell that each number comes from.",
                "The data is an invented wholesaler's. This video has no sound.",
            )
            ask(film, page, source, label)
            show_answer(film, source, label)
            show_saved(film, saved)
            show_tests(film, *tests)
            film.card(
                3,
                "Try it yourself",
                "The README has the steps. The saved answers need no key.",
                f"Recorded on {today.day} {today:%B %Y}.",
            )
        sys.stdout.write(f"{film.seconds:.0f} seconds\n")
        save(film, name)


if __name__ == "__main__":
    main()
