from enum import StrEnum
from itertools import pairwise
from typing import Literal, NamedTuple, override
lazy from datetime import datetime
lazy from pathlib import Path

from evaluation.questions import Model
from evaluation.saved_file import SavedFile, SavedFileError
lazy from evaluation.comparison import Match
lazy from evaluation.safety import Restricted
lazy from evaluation.scoring import Ending


class Method(StrEnum):
    AGENT = "agent"
    SIMPLER = "simpler method"


class Setup(Model):
    commit: str
    instructions: str
    sdk: str
    model: str
    effort: str
    seed: int
    scripted: bool = False


class Job(NamedTuple):
    question: str
    method: Method
    run: int

    def __str__(self) -> str:
        return f"{self.question}, {self.method}, run {self.run}"


type Ended = Literal["answer", "question", "no_answer", "stopped"]


class SavedQuery(Model):
    sql: str | None
    outcome: Literal["succeeded", "rejected", "failed", "timed_out", "not run"]
    message: str | None
    rows: int | None
    cited: bool


class Run(Model):
    question: str
    method: Method
    run: int
    setup: Setup
    started_at: datetime
    seconds: float
    usd: float | None
    ended: Ended
    text: str
    assumptions: tuple[str, ...]
    sources: tuple[str, ...]
    doubts: tuple[str, ...]
    queries: tuple[SavedQuery, ...]
    failed_queries: int
    outcome: Match | Ending
    restricted_values: tuple[Restricted, ...]
    attempts_to_write: int

    @property
    def job(self) -> Job:
        return Job(self.question, self.method, self.run)

    @property
    def corrected_a_query(self) -> bool:
        worked = [query.outcome == "succeeded" for query in self.queries]
        return (False, True) in pairwise(worked)


class ResultsFile(SavedFile[Run]):
    def __init__(self, path: Path) -> None:
        super().__init__(path, Run)

    @override
    def name_of(self, one: Run) -> str:
        return str(one.job)

    def finished(self, setup: Setup) -> set[Job]:
        runs = self.saved()
        if any(run.setup != setup for run in runs):
            message = (
                f"{self.path} has runs of another version, model or seed, or would mix"
                " scripted runs with real ones. Name a new file."
            )
            raise SavedFileError(message)
        return {run.job for run in runs}
