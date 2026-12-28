# Run the evaluation

[evaluation.md](evaluation.md) says how the questions were made, what is measured and what that cannot show. This page has the commands. They run on macOS and Linux. The files go in the folder `own-runs`, which git ignores:

```
mkdir -p own-runs
```

## Look at a question

This shows one question with its two correct queries. It needs no database and no API key:

```
uv run python -m evaluation development-07
```

The 30 sealed questions were used in [the final measurement](evaluation.md#the-present-result). They can be run again, but after a change to the agent they no longer show how it does on questions that nobody has tuned for. That needs new ones.

## Without an API key

This runs the 20 development questions with scripted replies in place of the model, and nothing is paid. The queries run for real. It needs [the SQL service](run-without-containers.md#start-the-sql-service) with the sample data of seed 1:

```
uv run python -m trials.scripted_evaluation development --seed 1 --results own-runs/scripted.jsonl
```

You see one line for each run, and a count of the outcomes at the end. Where a question has an answer, the scripted agent sends a correct query. The scripted simpler method makes a mistake if the question has a [trap](sample-data.md#traps-for-a-careless-query). The outcomes therefore show that the command works, and nothing about the model.

Near the end stands `Queries that try to write: 1`. That is expected: one question asks for a change in the data, and the scripted agent sends a `DELETE` for it. The SQL service rejects it, and the count shows that such a query is found.

An answer can have the right rows and still say the wrong thing about them, so a judge reads the text. This does it with scripted verdicts in place of the model, on the runs from above, and writes a report. It needs no database:

```
uv run python -m trials.scripted_judge own-runs/scripted.jsonl --verdicts own-runs/scripted-verdicts.jsonl
uv run python -m evaluation.report own-runs/scripted.jsonl --verdicts own-runs/scripted-verdicts.jsonl --machine "a laptop" --output own-runs/report.md
```

`own-runs/report.md` has the share of right answers with its uncertainty, how the runs ended, the agent against the simpler method question by question, and what went wrong in each run that was not right. This one says at the top that the replies are scripted.

## With an API key

This also needs [the SQL service](run-without-containers.md#start-the-sql-service) with the sample data of seed 1.

**This costs money, and the questions, the correct rows, the rows that the queries give and the texts are sent to Anthropic.** Type your key [as for a question](run-without-containers.md#ask-with-an-api-key). `--limit` is the most that everything in the spending file may cost, in dollars. The commands start nothing that could pass it:

```
touch own-runs/spending.jsonl
uv run python -m evaluation.run development --seed 1 --results own-runs/development.jsonl --spending own-runs/spending.jsonl --limit 10
uv run python -m evaluation.judge own-runs/development.jsonl --verdicts own-runs/verdicts.jsonl --spending own-runs/spending.jsonl --limit 10
```

If a command stops, start the same command again. It continues with what is missing. `uv run python -m evaluation.run --help` lists the options, such as how many times each method gets a question.

`tuning` or `final-test` in place of the results file lets the judge read [texts whose label is known](evaluation.md#how-good-the-judge-is), and shows how often it is wrong.

## Check the questions

These tests start PostgreSQL with [Podman](https://podman.io/), and check on two data sets that the two queries for each answer agree, and that a careless query gives another answer:

```
uv run pytest integration/test_evaluation.py
```
