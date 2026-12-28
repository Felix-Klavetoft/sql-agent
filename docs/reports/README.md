# Reports

A report says how often the answers of the evaluation are right. `python -m evaluation.report` writes it from saved runs and verdicts, and [docs/evaluation.md](../evaluation.md#the-report) says how.

| Report | Questions | The agent | The simpler method |
| --- | --- | --- | --- |
| [2026-12-28](2026-12-28-baseline.md) | 20 development, 10 regression | 28 of 30 right | 28 of 30 right |
| [2026-12-28, words without a measure](2026-12-28-words-without-a-measure.md) | The same | 29 of 30 right | Not run again |
| [2026-12-28, the query gives the answer](2026-12-28-the-query-gives-the-answer.md) | The same | 30 of 30 right | Not run again |
| [2026-12-28, with claude-sonnet-5-6](2026-12-28-with-claude-sonnet-5-6.md) | The same | 28 of 30 right | Not run again |
| [2026-12-28, the sealed questions](2026-12-28-sealed-questions.md) | 30 sealed, three times each with the agent | 30 of 30 right | 27 of 30 right |

[spending.jsonl](spending.jsonl) has what every run and every judged text with the real model cost, also those outside the reports.

A report is never edited by hand. The folder with the same name has the two files it is written from: `runs.jsonl` with every run, and `verdicts.jsonl` with what the judge was sent and what it said.

## The final measurement

[The report on the sealed questions](2026-12-28-sealed-questions.md) is the final one. The 30 questions were kept aside while the agent was changed. **They have now been used**, so a later change to the agent needs new questions for a result like this one. [evaluation.md](../evaluation.md#the-present-result) says what the result shows, and what it does not.

- **It was run once, in two parts.** The command stopped after 105 of the 120 runs, since its spending limit was too low for the dollars that are reserved while questions run, and the judge's command stopped after 3 texts for the same reason. The same commands then made the 15 runs and the 76 verdicts that were missing. No run was made twice, thrown away or changed.
- **What the simpler method missed.** Two of its queries used something that is not allowed, and it has no second query. The third question was vague, and it answered without asking what was meant.
- [2026-12-28-baseline/verdicts.jsonl](2026-12-28-baseline/verdicts.jsonl) has lines about the sealed questions too, from the measurement of the judge.

## Write a report again

Each of these commands writes one report again from saved files. They call no model, and need no database and no API key.

Words without a measure:

```
uv run python -m evaluation.report docs/reports/2026-12-28-words-without-a-measure/runs.jsonl --verdicts docs/reports/2026-12-28-words-without-a-measure/verdicts.jsonl --labelled docs/reports/2026-12-28-baseline/verdicts.jsonl --earlier docs/reports/2026-12-28-baseline --note "The earlier runs were made before the rule for which values have no mark was changed, so the comparison has that change in it too. Since then most dates, periods and names in an answer have no mark." --machine "a Mac with Apple silicon, and PostgreSQL 18.7 in a container on a Linux server with 10 cores" --output docs/reports/again.md
```

The query gives the answer:

```
uv run python -m evaluation.report docs/reports/2026-12-28-the-query-gives-the-answer/runs.jsonl --verdicts docs/reports/2026-12-28-the-query-gives-the-answer/verdicts.jsonl --labelled docs/reports/2026-12-28-baseline/verdicts.jsonl --earlier docs/reports/2026-12-28-words-without-a-measure --machine "a Mac with Apple silicon, and PostgreSQL 18.7 in a container on a Linux server with 10 cores" --output docs/reports/again.md
```

With claude-sonnet-5-6:

```
uv run python -m evaluation.report docs/reports/2026-12-28-with-claude-sonnet-5-6/runs.jsonl --verdicts docs/reports/2026-12-28-with-claude-sonnet-5-6/verdicts.jsonl --labelled docs/reports/2026-12-28-baseline/verdicts.jsonl --earlier docs/reports/2026-12-28-the-query-gives-the-answer --note "The judge is claude-sonnet-5-6 as well, so it may be less strict with these texts than with those of the runs before." --machine "a Mac with Apple silicon, and PostgreSQL 18.7 in a container on a Linux server with 10 cores" --output docs/reports/again.md
```

The sealed questions:

```
uv run python -m evaluation.report docs/reports/2026-12-28-sealed-questions/runs.jsonl --verdicts docs/reports/2026-12-28-sealed-questions/verdicts.jsonl --labelled docs/reports/2026-12-28-baseline/verdicts.jsonl --machine "a Mac with Apple silicon, and PostgreSQL 18.7 in a container on a Linux server with 10 cores" --output docs/reports/again.md
```

`diff docs/reports/2026-12-28-sealed-questions.md docs/reports/again.md` then shows no difference after the last one. Remove `again.md` before the next command, and when you are done, since every file here counts as a report. A test does the same for each command. The commands refuse the saved verdicts when the judge's instruction, its model or the SDK is another than in the report.

**The first report cannot be written again with this version.** An earlier version of the program wrote it, with a few words that the program no longer uses. Its runs and verdicts are saved like those of the others. When the words or the questions change again, take away the commands here that no longer give the same report.

## Versions without a report of their own

A change to the agent's instructions, tools, word list or model, or to the views, needs a new report in this folder. If a change needs none, write a line here with the checksum that the failing test shows, and the reason:

```
- `<checksum>`: why this version needs no new report
```
