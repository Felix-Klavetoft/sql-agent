import asyncio
import secrets
from typing import NamedTuple
lazy from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

lazy from sql_agent.query_runner import Failure, Result


class QueryRecord(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str = Field(default_factory=secrets.token_urlsafe)
    sql: str
    started_at: datetime
    milliseconds: int
    answer: Result | Failure = Field(discriminator="outcome")


class Kept(NamedTuple):
    record: QueryRecord
    size: int


class RecordStore:
    def __init__(
        self,
        seconds: float = 3600,
        records: int = 1_000,
        max_bytes: int = 50_000_000,
    ) -> None:
        self.seconds = seconds
        self.max_records = records
        self.max_bytes = max_bytes
        self.kept: dict[str, Kept] = {}
        self.size = 0

    def add(self, record: QueryRecord) -> None:
        size = len(record.model_dump_json().encode())
        self.kept[record.id] = Kept(record, size)
        self.size += size
        while len(self.kept) > self.max_records or self.size > self.max_bytes:
            self.remove(next(iter(self.kept)))
        asyncio.get_running_loop().call_later(self.seconds, self.remove, record.id)

    def get(self, record_id: str) -> QueryRecord | None:
        kept = self.kept.get(record_id)
        return kept.record if kept else None

    def remove(self, record_id: str) -> None:
        if kept := self.kept.pop(record_id, None):
            self.size -= kept.size
