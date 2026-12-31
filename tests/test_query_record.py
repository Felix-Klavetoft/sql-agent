import asyncio
import tracemalloc
from datetime import UTC, datetime

from sql_agent.query_record import QueryRecord, RecordStore
from sql_agent.query_runner import Column, Failure, Result


def record(sql: str = "SELECT 1") -> QueryRecord:
    answer = Failure(outcome="failed", message="")
    now = datetime.now(UTC)
    return QueryRecord(sql=sql, started_at=now, milliseconds=1, answer=answer)


def kept(store: RecordStore, *records: QueryRecord, wait: float = 0) -> list[bool]:
    async def add() -> list[bool]:
        for each in records:
            store.add(each)
        await asyncio.sleep(wait)
        return [store.get(each.id) == each for each in records]

    return asyncio.run(add())


def test_a_record_is_removed_after_its_time() -> None:
    store = RecordStore(seconds=0.05)

    assert kept(store, record()) == [True]
    assert kept(store, record(), wait=0.2) == [False]


def test_the_oldest_record_makes_room_when_there_are_too_many() -> None:
    assert kept(RecordStore(records=2), record(), record(), record()) == [
        False,
        True,
        True,
    ]


def test_the_oldest_record_makes_room_when_they_are_too_large() -> None:
    store = RecordStore(max_bytes=10_000)
    large = record("x" * 6_000)

    assert kept(store, large, record(), record("x" * 6_000)) == [False, True, True]


def record_of_small_values() -> QueryRecord:
    answer = Result(
        columns=(Column(name="country", type="text"),) * 200,
        rows=tuple(
            tuple(f"{letter}E" for letter in "SDNF" * 50) for _ in range(200)
        ),
        cut=False,
    )
    now = datetime.now(UTC)
    return QueryRecord(sql="SELECT 1", started_at=now, milliseconds=1, answer=answer)


def test_the_records_take_no_more_memory_than_the_limit() -> None:
    async def add_ten() -> tuple[int, bool]:
        store = RecordStore(max_bytes=1_000_000)
        before, _ = tracemalloc.get_traced_memory()
        for _ in range(9):
            store.add(record_of_small_values())
        now, _ = tracemalloc.get_traced_memory()
        last = record_of_small_values()
        store.add(last)
        return now - before, store.get(last.id) == last

    tracemalloc.start()
    try:
        bytes_taken, is_kept = asyncio.run(add_ten())
    finally:
        tracemalloc.stop()

    assert bytes_taken < 1_100_000
    assert is_kept


def test_a_record_that_had_to_go_leaves_nothing_behind() -> None:
    async def taken_by(records: int) -> int:
        store = RecordStore(records=10)
        tracemalloc.start()
        try:
            for _ in range(records):
                store.add(record())
            await asyncio.sleep(0)
            return tracemalloc.get_traced_memory()[0]
        finally:
            tracemalloc.stop()

    assert asyncio.run(taken_by(3_000)) < 200_000
