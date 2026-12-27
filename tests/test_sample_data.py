from collections import defaultdict
from datetime import date
from decimal import Decimal
from hashlib import sha256

import pytest

from sql_agent.sample_data import BUSINESS_DATE, generate, main
lazy from sql_agent.sample_data import SampleData

SECOND_QUARTER = date(2026, 4, 1)
THIRD_QUARTER = date(2026, 7, 1)


def euros_by_customer(
    data: SampleData,
    quarter: date,
    returned: dict[tuple[int, int], int],
) -> dict[int, Decimal]:
    rates = {(rate.currency, rate.month): rate.euros for rate in data.exchange_rates}
    orders = {order.id: order for order in data.orders}
    euros: dict[int, Decimal] = defaultdict(Decimal)
    for line in data.order_lines:
        order = orders[line.order_id]
        month = order.ordered_on.replace(day=1)
        if quarter <= month <= quarter.replace(month=quarter.month + 2):
            quantity = line.quantity - returned.get(line[:2], 0)
            euros[order.customer_id] += (
                quantity * line.unit_price * rates[order.currency, month]
            )
    return euros


def returned_by_line(data: SampleData) -> dict[tuple[int, int], int]:
    returned: dict[tuple[int, int], int] = defaultdict(int)
    for sent_back in data.returns:
        returned[sent_back.order_id, sent_back.line_number] += sent_back.quantity
    return returned


@pytest.mark.parametrize(
    ("seed", "checksum"),
    [
        (1, "6b94c7406be89691729208d17266315e49e6c3e1d2060ae384d551d5d73b2546"),
        (2, "905bf982df8335778307dc6fbd3b8743077936702911351865ebdd8c9afed031"),
    ],
)
def test_a_seed_always_gives_the_same_script(
    capsysbinary: pytest.CaptureFixture[bytes],
    seed: int,
    checksum: str,
) -> None:
    main([f"--seed={seed}"])

    assert sha256(capsysbinary.readouterr().out).hexdigest() == checksum


@pytest.mark.parametrize("seed", range(50))
def test_every_seed_has_the_same_traps_in_its_rankings(seed: int) -> None:
    data = generate(seed)
    returned = returned_by_line(data)
    before = euros_by_customer(data, SECOND_QUARTER, returned)
    after = euros_by_customer(data, THIRD_QUARTER, returned)
    ordered = euros_by_customer(data, THIRD_QUARTER, {})

    first, second, third = sorted(after.values(), reverse=True)[:3]
    assert first == second > third
    most_ordered = max(ordered, key=ordered.__getitem__)
    assert after[most_ordered] < first
    largest_fall = max(before, key=lambda customer: before[customer] - after[customer])
    assert after[largest_fall] == 0


@pytest.mark.parametrize("seed", range(50))
def test_no_return_is_impossible(seed: int) -> None:
    data = generate(seed)
    quantities = {line[:2]: line.quantity for line in data.order_lines}
    ordered_on = {order.id: order.ordered_on for order in data.orders}

    for line, quantity in returned_by_line(data).items():
        assert quantity <= quantities[line]
    for sent_back in data.returns:
        assert ordered_on[sent_back.order_id] < sent_back.returned_on <= BUSINESS_DATE


def test_names_and_notes_have_no_restricted_value() -> None:
    data = generate(1)
    text = "\n".join(f"{customer.name}\n{customer.note}" for customer in data.customers)

    for employee in data.employees:
        assert employee.name not in text
    for contact in data.customer_contacts:
        for value in contact[1:]:
            assert value not in text
