import re
from calendar import monthrange
from types import MappingProxyType
from typing import NamedTuple
from unicodedata import category
lazy from collections.abc import Iterable, Iterator

MONTHS = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)
LEAP_YEAR = 2024
ANY_YEAR = (LEAP_YEAR, LEAP_YEAR + 1)
MONTH = "|".join(f"{name[:3]}(?:{name[3:]})?" for name in MONTHS)
PERIOD = re.compile(
    rf"""
    (?<![\w.,])(?<!(?<!\w)[-+\u2212])
    (?:
        (?P<iso_year>\d{{4}})-(?P<iso_month>\d\d)(?:-(?P<iso_day>\d\d))?
        | (?P<day>\d{{1,2}})\ (?P<month>{MONTH})\b(?:,?\ (?P<year>\d{{4}}))?
        | (?P<us_month>{MONTH})\ (?P<us_day>\d{{1,2}})\b(?:,?\ (?P<us_year>\d{{4}}))?
        | Q[1-4] | H[12]
        | (?P<bare_year>(?:19|20)\d\d)
    )
    (?!\w|[.,'\u2019]\d|\s?%)
    """,
    re.VERBOSE,
)
WORDS = MappingProxyType(
    {
        "zero": "0",
        "two": "2",
        "three": "3",
        "four": "4",
        "five": "5",
        "six": "6",
        "seven": "7",
        "eight": "8",
        "nine": "9",
        "ten": "10",
        "eleven": "11",
        "twelve": "12",
        "thirteen": "13",
        "fourteen": "14",
        "fifteen": "15",
        "sixteen": "16",
        "seventeen": "17",
        "eighteen": "18",
        "nineteen": "19",
        "twenty": "20",
        "thirty": "30",
        "forty": "40",
        "fifty": "50",
        "sixty": "60",
        "seventy": "70",
        "eighty": "80",
        "ninety": "90",
        "hundred": "100",
        "thousand": "1000",
    },
)
DAY_RANGE = re.compile(
    rf"(?<![\w.,])(\d\d?)\s?[-\u2013]\s?(?=\d\d? ({MONTH})\b(,? \d{{4}})?)",
)
US_DAY_RANGE = re.compile(
    rf"\b({MONTH}) (\d\d?)\s?[-\u2013]\s?(\d\d?)\b(?!\s?%)(,? \d{{4}})?",
)
HYPHENS = r"\-\u2010\u2011"
COUNTED = (
    "place|quarter|month|year|week|day|time|period|party|customer|product|segment"
    "|country|currency|order|line|return|query|row|group|name|note"
)
PART = (
    "third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|eleventh|twelfth|thirteenth"
    "|fourteenth|fifteenth|sixteenth|seventeenth|eighteenth|nineteenth|twentieth"
    "|thirtieth|fortieth|fiftieth|sixtieth|seventieth|eightieth|ninetieth|hundredth"
    "|thousandth|millionth"
)
TIMES = rf"""
    twice | thrice | (?:doubl|tripl|trebl|quadrupl|quintupl|sextupl)(?:e|es|ed|ing)
    | halv(?:e|es|ed|ing) | (?:{"|".join(WORDS)})fold
"""
AMOUNT_WORDS = rf"""
    hundreds | thousands | millions? | billions? | dozens? | {TIMES} | (?:{PART})s
    | (?<!first\s)(?<!second\s)half
    | (?:an?|one|another)[\s{HYPHENS}]+(?:{PART})
      (?![\s{HYPHENS}](?:{COUNTED})\b(?!\W(?:on|over)\W))
    | one[{HYPHENS}]quarter
    | (?:a|one)\squarter(?=\s(?:of|as|less|more|fewer|lower|higher|smaller|larger)\b)
    | (?<!\bin\s)(?<!\bwithin\s)(?<!\bduring\s)(?<!\bper\s)(?<!\bor\s)(?:a|one)\squarter
      (?!'s|\sis\sa\b|\s(?:starts|ends|earlier|later|ago)\b)
      (?!(?:,|\sor)\s(?:a|the)\s(?:month|year|week|day)\b)
"""
CURRENCY = r"[$\u00a3\u00a5\u20ac] | (?<!\w)(?:EUR|SEK|NOK|DKK|USD|GBP)(?![^\W\d_])"
UNITS = MappingProxyType(
    {
        "\u20ac": "eur",
        "euro": "eur",
        "percent": "%",
        "pct": "%",
    },
)
MONEY_AND_PERCENT = frozenset(
    {"%", "\u2030", "percentage", "percentile", "$", "\u00a3", "\u00a5"}
    | {"eur", "sek", "nok", "dkk", "usd", "gbp"},
)
PARTS_OF_A_NUMBER = frozenset(
    {"k", "m", "mn", "mio", "mln", "bn", "tn", "st", "nd", "rd", "th"},
)
NUMBER = re.compile(
    rf"""
    (?P<number>
        (?P<sign>(?<!\w)[-+\u2212])?(?:(?P<currency>{CURRENCY})\s?)?
        (?P<digits>\d+(?:[.,'\u2019]\d+|[ \u00a0\u202f]\d{{3}}(?!\d))*)
        | \b(?:{"|".join(WORDS)}|{AMOUNT_WORDS})\b
    )
    (?=(?:
        (?:\s+or\s+(?:more|fewer|less)\b)?
        (?:\s+(?:best|top|largest|biggest|smallest)\b)?
        (?:(?<=half)\s+an?\b)?
        (?:\s*|[{HYPHENS}])
        (?P<after>[%\u2030$\u00a3\u00a5\u20ac]|per\s?cent\b|[^\W\d_]+)
    )?)
    """,
    re.VERBOSE | re.IGNORECASE,
)
ONLY_TIMES = re.compile(TIMES, re.VERBOSE)
THOUSANDS = re.compile(r"[,'\u2019 \u00a0\u202f](?=\d{3}(?!\d))")
OTHER_NUMBERS = frozenset({"Nl", "No"})
LIST_NUMBER = re.compile(r"\s*(\d{1,4})[.)]\s")


class Day(NamedTuple):
    year: int | None
    month: int
    day: int


class Known(NamedTuple):
    days: frozenset[Day]
    years: frozenset[int]
    numbers: frozenset[tuple[str, str]]


NOTHING_KNOWN = Known(frozenset(), frozenset(), frozenset())


def day_of(period: re.Match[str]) -> Day | None:
    found = period.groupdict()
    year = found["iso_year"] or found["year"] or found["us_year"]
    day = found["iso_day"] or found["day"] or found["us_day"] or "1"
    if name := found["month"] or found["us_month"]:
        month = next(n for n, m in enumerate(MONTHS, 1) if m.startswith(name[:3]))
    elif found["iso_month"]:
        month = int(found["iso_month"])
    else:
        return None
    return Day(int(year) if year else None, month, int(day))


def each_day_with_its_month(text: str) -> str:
    text = DAY_RANGE.sub(r"\1 \2\3 . ", text)
    return US_DAY_RANGE.sub(r"\1 \2\4 . \1 \3\4", text)


def unit_of(word: str | None) -> str:
    unit = "".join((word or "").casefold().split()).removesuffix("s")
    return UNITS.get(unit, unit)


def is_money_or_percent(unit: str) -> bool:
    return unit_of(unit) in MONEY_AND_PERCENT


def word_before(text: str, end: int) -> str:
    after_word = end
    while after_word and text[after_word - 1].isspace():
        after_word -= 1
    if after_word == end:
        return ""
    start = after_word
    while start and is_letter(text[start - 1]):
        start -= 1
    return text[start:after_word]


def is_letter(character: str) -> bool:
    return character.isalnum() and not character.isdecimal()


def number_keys(found: re.Match[str]) -> Iterator[tuple[str, str]]:
    number = found["number"].casefold()
    value = WORDS.get(number, number)
    if digits := found["digits"]:
        value = (found["sign"] or "") + THOUSANDS.sub("", digits)
    if ONLY_TIMES.fullmatch(number):
        yield "", number
    after = unit_of(found["after"])
    if after in PARTS_OF_A_NUMBER:
        value += after
    unit = unit_of(found["currency"]) or after
    if unit:
        yield value, unit
    before = word_before(found.string, found.start()).casefold()
    if before and (before == "top" or not unit) and unit not in MONEY_AND_PERCENT:
        yield before, value


def known_numbers(question: str, word_list: str, queries: Iterable[str]) -> Known:
    said = each_day_with_its_month(f"{question}\n{word_list}")
    spoken = list(PERIOD.finditer(said))
    days = [day_of(period) for period in spoken]
    for sql in queries:
        days += [
            day_of(date)
            for date in PERIOD.finditer(sql)
            if date["iso_day"] or date["day"] or date["us_day"]
        ]
    bare = [int(period["bare_year"]) for period in spoken if period["bare_year"]]
    rest = PERIOD.sub(" . ", said)
    keys = {key for found in NUMBER.finditer(rest) for key in number_keys(found)}
    return Known(
        frozenset(
            known for day in days if day for known in (day, day._replace(year=None))
        ),
        frozenset(bare + [day.year for day in days if day and day.year]),
        frozenset(key for key in keys if "0" not in key),
    )


def is_harmless(period: re.Match[str], known: Known) -> bool:
    if year := period["bare_year"]:
        return int(year) in known.years
    day = day_of(period)
    if day is None:
        return True
    if not 1 <= day.month <= len(MONTHS) or day.year not in {None, *known.years}:
        return False
    years = (day.year,) if day.year else ANY_YEAR
    last_days = {monthrange(year, day.month)[1] for year in years}
    return day.day in {1, *last_days} or day in known.days


def without_list_numbers(text: str) -> str:
    lines: list[str] = []
    expected = 1
    for line in text.split("\n"):
        found = LIST_NUMBER.match(line)
        if found and int(found[1]) == expected:
            expected += 1
            lines.append(line[found.end() :])
        else:
            lines.append(line)
    return "\n".join(lines)


def loose_numbers(text: str, known: Known) -> list[str]:
    loose: list[str] = []

    def take(period: re.Match[str]) -> str:
        if not is_harmless(period, known):
            loose.append(period[0])
        return " . "

    rest = PERIOD.sub(take, each_day_with_its_month(without_list_numbers(text)))
    loose += [
        found["number"]
        for found in NUMBER.finditer(rest)
        if known.numbers.isdisjoint(number_keys(found))
    ]
    return loose + [sign for sign in rest if category(sign) in OTHER_NUMBERS]
