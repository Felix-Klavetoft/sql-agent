import re
import time
from collections import Counter, deque

USER_HEADER = "X-User"
DEFAULT_USER = "test-user"
QUERIES_PER_HOUR = 1_000
USERS_PER_HOUR = 1_000
QUESTIONS_PER_DAY = 50
USD_PER_DAY = 3.0
USER_FORM = (
    "A user's name is 1 to 32 of the characters a to z, 0 to 9 and -,"
    " and does not start with -."
)
TOO_MANY_QUERIES = (
    "This user has sent {} queries in the last hour, and one user cannot send more."
    " Try again later."
)
TOO_MANY_USERS = (
    f"{USERS_PER_HOUR:,} users have sent queries in the last hour, so no other user can"
    " send one. Try again later."
)
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")


def is_user_name(text: str) -> bool:
    return NAME.fullmatch(text) is not None


class TooManyQueriesError(Exception):
    pass


class QueryCount:
    def __init__(self, per_hour: int, seconds: float = 3600) -> None:
        self.per_hour = per_hour
        self.seconds = seconds
        self.sent: deque[tuple[float, str]] = deque()
        self.in_the_last_hour: Counter[str] = Counter()

    def add(self, user: str) -> None:
        now = time.monotonic()
        while self.sent and self.sent[0][0] <= now - self.seconds:
            _, earlier = self.sent.popleft()
            self.in_the_last_hour[earlier] -= 1
            if not self.in_the_last_hour[earlier]:
                del self.in_the_last_hour[earlier]
        if self.in_the_last_hour[user] >= self.per_hour:
            raise TooManyQueriesError(TOO_MANY_QUERIES.format(self.per_hour))
        is_new = user not in self.in_the_last_hour
        if is_new and len(self.in_the_last_hour) >= USERS_PER_HOUR:
            raise TooManyQueriesError(TOO_MANY_USERS)
        self.sent.append((now, user))
        self.in_the_last_hour[user] += 1
