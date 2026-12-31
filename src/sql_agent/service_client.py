import json
from http import HTTPStatus
from typing import NamedTuple
from urllib.parse import quote

import httpx2
from pydantic import BaseModel, TypeAdapter, ValidationError

from sql_agent.query_record import QueryRecord
from sql_agent.query_runner import View, ViewName
from sql_agent.users import DEFAULT_USER, USER_HEADER

ANSWER_SECONDS = 30
HIGHEST_PORT = 65535
NOT_AN_ADDRESS = (
    "Write the address with http:// first, such as http://127.0.0.1:8000."
)
UNREACHABLE = "The SQL service cannot be reached."
NOT_THE_SERVICE = "The answer is not one that the SQL service gives."


class ServiceError(Exception):
    pass


class NoServiceError(ServiceError):
    pass


class Refusal(BaseModel):
    detail: str


def http_client(url: str, user: str = DEFAULT_USER) -> httpx2.AsyncClient:
    address = httpx2.URL(url)
    if address.scheme not in {"http", "https"} or not address.host:
        raise ServiceError(NOT_AN_ADDRESS)
    if (address.port or 0) > HIGHEST_PORT:
        message = f"A port is at most {HIGHEST_PORT}."
        raise ServiceError(message)
    return httpx2.AsyncClient(
        base_url=url,
        headers={USER_HEADER: user},
        timeout=ANSWER_SECONDS,
        trust_env=False,
    )


class SqlService(NamedTuple):
    http: httpx2.AsyncClient

    async def views(self) -> list[ViewName]:
        return await self.send(TypeAdapter(list[ViewName]), "GET", "/views")

    async def view(self, name: str) -> View:
        path = f"/views/{quote(name, safe='')}"
        return await self.send(TypeAdapter(View), "GET", path)

    async def run(self, sql: str) -> QueryRecord:
        body = json.dumps({"sql": sql})
        return await self.send(TypeAdapter(QueryRecord), "POST", "/queries", body)

    async def send[T](
        self,
        answer: TypeAdapter[T],
        method: str,
        path: str,
        body: str | None = None,
    ) -> T:
        headers = {"Content-Type": "application/json"}
        try:
            response = await self.http.request(
                method,
                path,
                content=body,
                headers=headers,
            )
        except httpx2.TransportError:
            raise NoServiceError(UNREACHABLE) from None
        except httpx2.DecodingError:
            raise NoServiceError(NOT_THE_SERVICE) from None
        try:
            if response.status_code == HTTPStatus.OK:
                return answer.validate_json(response.content)
            message = Refusal.model_validate_json(response.content).detail
        except ValidationError:
            message = NOT_THE_SERVICE
        if response.status_code >= HTTPStatus.INTERNAL_SERVER_ERROR:
            raise NoServiceError(message)
        raise ServiceError(message)
