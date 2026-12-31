import asyncio
from collections import deque
from typing import NamedTuple
lazy from collections.abc import Awaitable, Callable, Iterable

from sql_agent.agent import RESERVED_USD
from sql_agent.agent_program import only_environment
lazy from sql_agent.spending import SpendingFileError


class NotMeasuredError(Exception):
    pass


class Lost(NamedTuple):
    error: Exception
    usd: float


class Done[R](NamedTuple):
    result: R
    unlisted: SpendingFileError | None


def paid(usd: float | None) -> float:
    return RESERVED_USD if usd is None else usd


def with_notes(error: Exception) -> str:
    return "\n".join([str(error), *getattr(error, "__notes__", ())])


async def do_all[J, R](
    jobs: Iterable[J],
    at_once: int,
    do: Callable[[J], Awaitable[Done[R] | Lost]],
    save: Callable[[R], None],
) -> None:
    left = deque(jobs)
    lost: list[Lost] = []
    unlisted: list[SpendingFileError] = []

    async def work() -> None:
        while left:
            job = left.popleft()
            try:
                done = await do(job)
                if isinstance(done, Lost):
                    left.clear()
                    lost.append(done)
                    return
                if done.unlisted:
                    left.clear()
                    unlisted.append(done.unlisted)
                save(done.result)
            except BaseException:
                left.clear()
                raise

    with only_environment({}):
        workers = (work() for _ in range(at_once))
        endings = await asyncio.gather(*workers, return_exceptions=True)
    errors = [*filter(None, endings), *(one.error for one in lost), *unlisted]
    if errors:
        costs = [one.usd for one in lost if one.usd]
        if costs:
            errors[0].add_note(
                f"Runs that were paid for and not saved: {len(costs)}."
                f" They count as ${sum(costs):.4f} in the spending file.",
            )
        if unlisted:
            errors[0].add_note(
                "Results that were paid for, and whose cost is not in the spending"
                f" file: {len(unlisted)}. It has ${RESERVED_USD:.2f} for each of them.",
            )
        raise errors[0]
