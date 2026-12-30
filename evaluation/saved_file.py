import os
import sys
from contextlib import contextmanager
from dataclasses import dataclass
lazy import fcntl
lazy from collections.abc import Generator
lazy from pathlib import Path

from pydantic import ValidationError

lazy from evaluation.questions import Model


class SavedFileError(Exception):
    pass


@dataclass(frozen=True)
class SavedFile[T: Model]:
    path: Path
    form: type[T]

    @contextmanager
    def held(self) -> Generator[None]:
        try:
            handle = os.open(self.path, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o666)
        except OSError as error:
            message = f"{self.path} cannot be opened: {error.strerror}."
            raise SavedFileError(message) from None
        try:
            self.lock(handle)
            yield
        finally:
            os.close(handle)

    def lock(self, handle: int) -> None:
        if sys.platform == "win32":
            return
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            message = f"{self.path} is in use. The command is already running with it."
            raise SavedFileError(message) from None

    def saved(self) -> list[T]:
        if not self.path.exists():
            return []
        saved: list[T] = []
        lines = self.path.read_bytes().split(b"\n")
        for number, line in enumerate(lines, start=1):
            if not line:
                continue
            try:
                saved.append(self.form.model_validate_json(line))
            except ValidationError:
                name = self.form.__name__.lower()
                message = (
                    f"{self.path}: line {number} is not a saved {name}."
                    " Remove that line to go on without it."
                )
                raise SavedFileError(message) from None
        return saved

    def add(self, one: T) -> None:
        with self.path.open("ab+") as file:
            start = b""
            if file.tell():
                file.seek(-1, os.SEEK_END)
                start = b"" if file.read() == b"\n" else b"\n"
            file.write(start + one.model_dump_json().encode() + b"\n")
