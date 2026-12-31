import os
import sys
lazy import fcntl
lazy from io import FileIO
lazy from pathlib import Path


def for_the_owner(path: str, flags: int) -> int:
    return os.open(path, flags, mode=0o600)


def add_lines(path: Path, lines: bytes) -> None:
    if path.exists() and not path.is_file():
        with path.open("ab") as pipe:
            pipe.write(lines)
        return
    with open(path, "ab+", buffering=0, opener=for_the_owner) as file:
        if sys.platform != "win32":
            fcntl.flock(file, fcntl.LOCK_EX)
        write_whole(file, lines)


def write_whole(file: FileIO, lines: bytes) -> None:
    size = file.seek(0, os.SEEK_END)
    left = lines
    if size and lines:
        file.seek(-1, os.SEEK_END)
        left = lines if file.read(1) == b"\n" else b"\n" + lines
    try:
        while left:
            left = left[file.write(left) :]
    except BaseException:
        file.truncate(size)
        raise
