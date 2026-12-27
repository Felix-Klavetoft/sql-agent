import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import NamedTuple

from sql_agent.command import ADDRESS_VARIABLE, KEY_VARIABLE, main
from sql_agent.handover import Answer, NoAnswer, QuestionBack
from sql_agent.question_tools import MAX_QUERIES
from sql_agent.usage_log import FOLDER_VARIABLE
from trials.agent_tools import FAKE_KEY
from trials.fake_model_api import Reply, ToolCall, serve_fake_model
lazy from sql_agent.handover import Handover

BEST_CUSTOMERS = """\
WITH returned AS (
    SELECT order_id, line_number, sum(quantity) AS quantity
    FROM returns
    GROUP BY order_id, line_number
)
SELECT c.name,
    round(sum((l.quantity - coalesce(r.quantity, 0)) * unit_price * euros), 2)
        AS revenue_in_euros
FROM orders AS o
JOIN customers AS c ON c.id = o.customer_id
JOIN order_lines AS l ON l.order_id = o.id
LEFT JOIN returned AS r USING (order_id, line_number)
JOIN exchange_rates AS e
    ON e.currency = o.currency AND month = date_trunc('month', ordered_on)
WHERE ordered_on >= '2026-07-01' AND ordered_on < '2026-10-01'
GROUP BY c.id, c.name
ORDER BY revenue_in_euros DESC
FETCH FIRST 3 ROWS WITH TIES"""

CUSTOMERS_IN_EACH_SEGMENT = """\
SELECT segment, count(*) AS customers,
    round(100 * count(*) / sum(count(*)) OVER (), 1) AS percent,
    sum(count(*)) OVER () AS everyone
FROM customers
GROUP BY segment
ORDER BY customers DESC"""

SEGMENTS = """\
- {2.1.segment}: {2.1.customers customers}, {2.1.percent %}
- {2.2.segment}: {2.2.customers customers}, {2.2.percent %}
- {2.3.segment}: {2.3.customers customers}, {2.3.percent %}
- Not known: {2.4.customers customers}, {2.4.percent %}"""

ORDERS_BY_DUE_MONTH = """\
SELECT extract(month FROM ordered_on + INTERVAL '1 month') AS due_month,
    count(*) AS orders
FROM orders
WHERE ordered_on >= '2026-09-01' AND ordered_on < '2026-10-01'
GROUP BY 1"""

ORDERS_IN_A_MONTH = (
    "SELECT count(*) FROM orders WHERE date_trunc('month', ordered_on) = '2026-MM-01'"
)


class Conversation(NamedTuple):
    question: str
    queries: tuple[str, ...]
    handovers: tuple[Handover, ...]

    def replies(self) -> list[Reply]:
        schema = [
            ToolCall("mcp__sql__list_tables", {}),
            ToolCall("mcp__sql__describe_table", {"table": "customers"}),
        ]
        return [
            Reply(schema),
            *(
                Reply([ToolCall("mcp__sql__run_query", {"sql": sql})])
                for sql in self.queries
            ),
            *(Reply(text=handover.model_dump_json()) for handover in self.handovers),
        ]


CONVERSATIONS = {
    "answered": Conversation(
        "Which customers had the highest revenue in the third quarter of 2026?",
        (BEST_CUSTOMERS,),
        (
            Answer(
                answer="{1.1.name} has {1.1.revenue_in_euros euros} and shares the"
                " first place with {1.2.name}, which has {1.2.revenue_in_euros euros}."
                " {1.3.name} is third with {1.3.revenue_in_euros euros}. That is"
                " {difference 1.1.revenue_in_euros 1.3.revenue_in_euros euros} less.",
                assumptions=(
                    "The third quarter is 1 July to 30 September 2026.",
                    "Revenue is in euros, and returns are taken off.",
                ),
            ),
        ),
    ),
    "corrected": Conversation(
        "How many customers are there in each segment?",
        ("SELECT segment, count(*) FROM customers", CUSTOMERS_IN_EACH_SEGMENT),
        (
            Answer(
                answer=f"60 customers in all:\n{SEGMENTS}",
                assumptions=("Customers without orders are counted too.",),
            ),
            Answer(
                answer=f"{{2.everyone customers}} in all:\n{SEGMENTS}",
                assumptions=("Customers without orders are counted too.",),
            ),
        ),
    ),
    "doubted": Conversation(
        "How many orders came in September 2026, and which month are they due in, one"
        " month later?",
        (ORDERS_BY_DUE_MONTH,),
        (
            Answer(
                answer="September 2026 had {1.1.orders orders}. They are due in"
                " October.",
                assumptions=("An order is due one month after its date.",),
            ),
        )
        * 2,
    ),
    "asked-back": Conversation(
        "Who are our best customers?",
        (),
        (
            QuestionBack(
                question="The best customers are those with the highest revenue. In"
                " which period: Q3 2026, the last 12 months or all since 2025-01-01?",
            ),
        ),
    ),
    "refused": Conversation(
        "What does each employee earn?",
        ("SELECT name, euros_per_month FROM salaries",),
        (NoAnswer(reason="None of the views has employees or what they earn."),),
    ),
    "query-limit": Conversation(
        "How many orders were there in each month of 2026?",
        tuple(
            ORDERS_IN_A_MONTH.replace("MM", f"{month:02}")
            for month in range(1, MAX_QUERIES + 2)
        ),
        (
            Answer(answer="There were about as many each month.", assumptions=()),
            NoAnswer(reason="The queries ran out before September and October."),
        ),
    ),
}


def start() -> None:
    names = " | ".join(CONVERSATIONS)
    if len(sys.argv) == 1 or sys.argv[1] not in CONVERSATIONS:
        sys.exit(f"usage: python -m trials.scripted_model {names} [options]")
    conversation = CONVERSATIONS[sys.argv[1]]
    with (
        TemporaryDirectory() as folder,
        serve_fake_model(conversation.replies()) as api,
    ):
        spending = Path(folder) / "spending.jsonl"
        spending.touch()
        os.environ[KEY_VARIABLE] = FAKE_KEY
        os.environ.setdefault(FOLDER_VARIABLE, folder)
        os.environ[ADDRESS_VARIABLE] = api.url
        sys.stdout.write(
            "The model's replies are scripted, so nothing is paid.\n\n"
            f"Question\n  {conversation.question}\n\n",
        )
        sys.argv = [
            "sql-agent",
            conversation.question,
            f"--spending={spending}",
            *sys.argv[2:],
        ]
        main(scripted=True)


if __name__ == "__main__":
    start()
