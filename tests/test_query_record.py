import asyncio
from datetime import UTC, datetime

from sql_agent.query_record import QueryRecord, RecordStore
from sql_agent.query_runner import Failure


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
