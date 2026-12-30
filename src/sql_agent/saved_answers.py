import os
from typing import Annotated, Literal
lazy from datetime import datetime
lazy from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from sql_agent.agent import Asked, Stopped
from sql_agent.handover import Answer, Filled, NoAnswer, QuestionBack
from sql_agent.query_record import QueryRecord
from sql_agent.service_client import ServiceError
from sql_agent.usage_log import open_for_the_owner
lazy from sql_agent.places import Cell, Doubt


class SavedAnswersError(Exception):
    pass


class Saved(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class SavedStop(Saved):
    outcome: Literal["stopped"] = "stopped"
    reason: str


class NotRun(Saved):
    reason: str


class SavedAnswer(Saved):
    question: str
    asked_at: datetime
    model: str | None
    outcome: Annotated[
        Answer | QuestionBack | NoAnswer | SavedStop,
        Field(discriminator="outcome"),
    ]
    sources: tuple[str, ...] = ()
    marked: tuple[tuple[Cell, ...], ...] = ()
    doubts: tuple[Doubt, ...] = ()
    attempts: tuple[QueryRecord | NotRun, ...]
    usd: float | None

    @classmethod
    def of(
        cls,
        asked: Asked,
        question: str,
        asked_at: datetime,
        model: str | None,
    ) -> SavedAnswer:
        outcome = asked.outcome
        filled = outcome if isinstance(outcome, Filled) else None
        return cls(
            question=question,
            asked_at=asked_at,
            model=model,
            outcome=(
                SavedStop(reason=outcome.reason)
                if isinstance(outcome, Stopped)
                else outcome.message
            ),
            sources=filled.sources if filled else (),
            marked=filled.marked if filled else (),
            doubts=filled.doubts if filled else (),
            attempts=tuple(
                one if isinstance(one, QueryRecord) else NotRun(reason=str(one))
                for one in asked.attempts
            ),
            usd=asked.usd,
        )

    def as_line(self) -> str:
        without_id = {"attempts": {"__all__": {"id"}}}
        return f"{self.model_dump_json(exclude=without_id)}\n"

    def asked(self) -> Asked:
        outcome = self.outcome
        return Asked(
            outcome=(
                Stopped(outcome.reason)
                if isinstance(outcome, SavedStop)
                else Filled(
                    outcome,
                    self.sources,
                    self.doubts,
                    marked=self.marked,
                )
            ),
            attempts=[
                one if isinstance(one, QueryRecord) else ServiceError(one.reason)
                for one in self.attempts
            ],
            usd=self.usd,
        )


def add_text(path: Path, text: str) -> None:
    try:
        with os.fdopen(open_for_the_owner(path), "a", encoding="utf-8") as file:
            if ends_inside_a_line(path) and text:
                file.write("\n")
            file.write(text)
    except OSError as error:
        message = f"{path} cannot be written: {error.strerror}."
        raise SavedAnswersError(message) from None


def ends_inside_a_line(path: Path) -> bool:
    return path.is_file() and not (path.read_bytes() or b"\n").endswith(b"\n")


def read_answers(path: Path) -> list[SavedAnswer]:
    try:
        lines = path.read_bytes().splitlines()
    except OSError as error:
        message = f"{path} cannot be read: {error.strerror}."
        raise SavedAnswersError(message) from None
    answers: list[SavedAnswer] = []
    for number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            answers.append(SavedAnswer.model_validate_json(line))
        except ValidationError:
            message = (
                f"Line {number} of {path} is not a saved answer."
                " Remove that line to see the others."
            )
            raise SavedAnswersError(message) from None
    if not answers:
        message = f"{path} has no saved answers."
        raise SavedAnswersError(message)
    return answers
