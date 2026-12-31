import sys
from contextlib import contextmanager
from functools import partial
lazy import resource
lazy from collections.abc import Callable, Generator
lazy from pathlib import Path

import pytest


@contextmanager
def full_disk() -> Generator[Callable[[Path, int], None]]:
    if sys.platform == "win32":
        pytest.skip("Windows has no limit on the size of a file")
    set_limit = partial(resource.setrlimit, resource.RLIMIT_FSIZE)
    before = resource.getrlimit(resource.RLIMIT_FSIZE)

    def leave_room(path: Path, characters: int) -> None:
        set_limit((path.stat().st_size + characters, before[1]))

    try:
        yield leave_room
    finally:
        set_limit(before)
