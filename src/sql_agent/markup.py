from html import escape
from string.templatelib import Template
from types import MappingProxyType
from unicodedata import category, name
lazy from collections.abc import Iterable

ROUND = MappingProxyType({"Ps": "(", "Pe": ")"})

type Part = Template | str | int | Iterable[Part] | None


def visible(text: str, keep: str = "") -> str:
    return "".join(
        character
        if character in keep or character.isprintable() or category(character) == "Zs"
        else character.encode("unicode_escape").decode()
        for character in text
    )


def is_a_bracket(character: str) -> bool:
    return character not in "{}" and "BRACKET" in name(character, "")


def with_round_brackets(text: str) -> str:
    return "".join(
        ROUND.get(category(one), one) if is_a_bracket(one) else one
        for one in text
    )


def as_html(part: Part) -> str:
    match part:
        case None:
            return ""
        case str() | int():
            return escape(visible(str(part), "\n\t"))
        case Template():
            return "".join(
                one if isinstance(one, str) else as_html(one.value) for one in part
            )
        case _:
            return "".join(map(as_html, part))
