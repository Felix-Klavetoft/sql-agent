import argparse
import sys
from itertools import chain

from evaluation.questions import AskedBack, Set, WithAnswer, questions_in
from evaluation.requirements import requirements


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="python -m evaluation",
        description="Show a question, what its answer needs and its correct queries.",
    )
    parser.add_argument("id", help="such as development-07")
    chosen: str = parser.parse_args().id
    for question in chain.from_iterable(map(questions_in, Set)):
        if question.id == chosen:
            break
    else:
        parser.error(f"there is no question {chosen}")
    queries = {}
    if isinstance(question, WithAnswer):
        queries = {
            "Correct query": question.sql,
            "The same, in another way": question.second_sql,
        }
    elif isinstance(question, AskedBack):
        queries = {
            f"One way to read it, {number}": sql
            for number, sql in enumerate(question.readings, start=1)
        }
    lines = [question.text, f"Expected: {question.expect}", *requirements(question)]
    for title, sql in queries.items():
        lines.extend(["", f"{title}:", sql])
    sys.stdout.write("\n".join([*lines, ""]))


if __name__ == "__main__":
    main()
