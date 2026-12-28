from html import escape
from string.templatelib import Template
from unicodedata import category
lazy from collections.abc import Iterable

type Part = Template | str | int | Iterable[Part] | None


def visible(text: str, keep: str = "") -> str:
    return "".join(
        character
        if character in keep or character.isprintable() or category(character) == "Zs"
        else character.encode("unicode_escape").decode()
        for character in text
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
