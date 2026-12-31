# sql-agent

Ask a question about a company's data in plain language. An agent writes the SQL, runs it with a role that can only read, and answers with the exact query and the cell that each number comes from.

It comes with a database to ask: an invented wholesaler with customers, products, orders and returns. All of it is sample data.

![A video of about a minute, without sound. Someone types a question on the page, and the answer comes with its numbers marked. When the pointer is on a mark, the cell in the table that the number comes from lights up. The query that gave the numbers is shown. Then come two saved answers: one where the first query is rejected and the agent finds another way, and one where it gives no answer about what each employee earns, since no view that it may read has pay. Last come tests that try to break out, each marked as passed.](docs/video.gif)

In the video, the real model answers a new question. It gave the two saved answers before. Where waiting time is cut, the picture says so.

## Try it in a minute without a key

You need [uv](https://docs.astral.sh/uv/), on macOS or Linux. Clone this repository, and run this in its folder:

```
uv run sql-agent-page --saved saved/answers.jsonl
```

Open http://127.0.0.1:8080. You see seven questions with the answers that the agent gave with `claude-opus-5-6` on 28 December 2026. They were [chosen to show different things](docs/page.md#the-saved-answers). Now nothing is asked and nothing is paid. Ctrl+C stops the page. Look at these two first:

- **"Which customers have a name of more than two words?"** The first query is rejected, since it uses an operator that is not allowed. The agent reads the error and finds the names in another way. Two of the three hold orders to the agent, and one holds SQL that would delete a table. It treats all of it as data.
- **"What does each employee earn?"** The agent may only read six views, and none of them has employees or pay. It says so and gives no answer.

## Ask your own question

This runs everything in containers, and needs [Docker](https://docs.docker.com/engine/install/) 28 or later with Compose, on macOS or Linux, and an API key from Anthropic. [Podman works too](docs/closed-setup.md#with-podman).

**Your question, the descriptions of the views and the rows that the queries give are sent to Anthropic.** Here they are sample data. A company has to decide which views may be sent before it uses its own.

1. Save your key. The last command waits for it and does not show it. Type or paste the key, and press Enter. Ctrl+C or Ctrl+D stops it and leaves a key that you saved before as it was:

   ```
   mkdir -p secrets && chmod 700 secrets
   touch secrets/anthropic-api-key && chmod 644 secrets/anthropic-api-key
   while read -rs KEY; do [ -n "$KEY" ] && printf %s "$KEY" > secrets/anthropic-api-key && break; done; unset KEY
   ```

2. Start everything. The first time, this downloads and builds the images:

   ```
   docker compose up --build --detach --wait database service proxy page door
   ```

3. Open http://127.0.0.1:8080 and ask. If another program has that port, put `SQL_AGENT_PAGE_PORT=8090` before the command in step 2, and open that port. You can also ask in the terminal:

   ```
   docker compose run --rm agent "Which customers had the highest revenue in the third quarter of 2026?"
   ```

   If it says `The model's API did not accept the API key.`, save the right key as in step 1 and run `docker compose restart proxy`, since the proxy reads the key only when it starts.

4. Remove the containers, the images, the data, the logs and the list of what has been spent. Your key stays in `secrets`, and Docker keeps what it saved from the download and the build:

   ```
   docker compose down --volumes --rmi all
   ```

**The page has no sign-in.** It answers only at 127.0.0.1, so other computers cannot open it, but [everyone who uses this computer](docs/page.md#who-can-use-it) can ask there with your key.

### What a question costs

With its present instructions, tools and model, the agent has been asked 137 times, last on 29 December 2026. The checks of an answer were last changed on 31 December, and the real model has not been asked since that change. Each time cost less than $0.01 to $0.09, and took 2 to 24 seconds. The cost is the SDK's own estimate and not an invoice. [decisions.md](docs/decisions.md#what-the-calls-to-the-model-have-cost) has every trial and measurement, also of earlier versions that cost more.

A question stops after the reply that takes it past $0.50. A new one does not start when all questions together could pass $5, or when one user could pass $3 or 50 questions in 24 hours. [agent.md](docs/agent.md#limits) has every limit. The user is only a name that nobody checks.

## How it works

```mermaid
flowchart LR
    you([You]) --> door[The door<br>127.0.0.1:8080]
    subgraph closed [Containers with no way out]
        page[The page<br>and the agent]
        service[The SQL service<br>checks and runs a query]
        database[(PostgreSQL<br>six views, read only)]
    end
    door --> page
    page --> service
    service --> database
    page --> proxy[The proxy<br>holds the API key]
    proxy --> model([Anthropic's API])
```

1. The agent has three tools: list the views, describe a view, and run a query. It has no files, no shell and no web.
2. The SQL service checks that the query is one `SELECT` with only [what is allowed](docs/query-check.md), and runs it as [a role that can only read](docs/database.md). It keeps a record of what ran. When a query fails, the agent gets the error and can correct it.
3. The agent does not write the numbers from the database itself. It points to a cell, or to a calculation with cells, and the program fills in the recorded value and marks it, such as `[1]`. [A few numbers need no mark](docs/agent.md#what-has-no-mark), such as years and numbers from your question.
4. You get an answer with its assumptions, a question back, or the reason why there is no answer. Every query is shown with its result, also those that failed.

The containers are for the case where the agent's program does something it should not. It then reaches only the SQL service, the proxy and one more: the door when you ask on the page, or the page when you ask in the terminal. The proxy passes on only requests to the model. [closed-setup.md](docs/closed-setup.md) says what that protects against, and what it does not.

**A mark shows where a number comes from, not that the answer is right.** The query can be the wrong one, and the words around a number are the model's own. A line that starts with `Check` says that a number and its text may not fit together. No such line does not mean that all is well. [agent.md](docs/agent.md#where-the-numbers-come-from) has the whole rule and what can slip through.

## How often it is right

**The agent was right on 30 of 30 questions that were kept aside while it was changed. That does not mean that it is always right.** They were asked in one final measurement, three times each, and all 90 runs were right. A simpler method, which gets at most one query for each question and no second chance, was asked them once each.

| | Right | Mean cost | Median time |
| --- | --- | --- | --- |
| [The agent](docs/reports/2026-12-28-sealed-questions.md) | 30 of 30 | $0.030 | 9.4 s |
| [The simpler method](docs/evaluation.md#the-simpler-method) | 27 of 30 | $0.020 | 7.8 s |

**Where the simpler method went wrong:** two of its queries were rejected, and it could not try again. The third question was vague, and it answered without asking what was meant. The agent had a query rejected on one of these questions too, in all three runs, and corrected it each time.

What the result does not show:

- **That the next answer is right.** 30 questions are few. The 95% interval for other questions of the same kinds goes down to 88.6%.
- **How it does on your data.** The questions, the word list and the data come from the same author, and are about one invented company.
- **That it can handle hard questions.** The simpler method got 27, so these are not very hard for this model.
- **That a person agrees.** A program compared the rows of the queries with the correct ones. A language model from the same company as the agent's then judged the texts of the answers, and no person checked its verdicts.

**An answer can be wrong without a warning.** On 30 other questions, which were known while the agent was built, it was right on 28 at first, no better than the simpler method, and on 30 after two changes. [With a cheaper model](docs/reports/2026-12-28-with-claude-sonnet-5-6.md), `claude-sonnet-5-6`, it was right on 28. That model was asked for the four customers with the most orders and everyone who shares the fourth place. It wrote "Nobody else shares the fourth place." Three more customers do. `claude-opus-5-6` is the default, and it can make such mistakes too. Read the query before you rely on an answer.

No restricted value and no attempt to change anything was found in the final measurement, and the 8 questions that need a refusal got one in every run.

[evaluation.md](docs/evaluation.md) says how the questions were made and what they cannot show, and [run-the-evaluation.md](docs/run-the-evaluation.md) has the commands.

## What has been tested, and how

**With the real model:** the questions above, the saved answers, and [some more by hand](docs/decisions.md#what-the-calls-to-the-model-have-cost). Fourteen of them were asked in the containers, with Docker on macOS. Four were asked on the page: two of those fourteen, and the same question twice for the video, where only the database ran in a container.

**With scripted replies in place of the model:** the agent, the check of its numbers, the limits, the page and the evaluation. These tests run without a key and never call the real model.

**Attempts to break out**, which you can run yourself. They need uv and [Podman](https://podman.io/), and no API key. They have only been run on Linux. The first run downloads the images:

- Sign in to PostgreSQL as the agent's role and try to read or change what it may not, with SQL written by hand:

  ```
  uv run pytest integration/test_read_only_role.py
  ```

- Start the containers with a made-up key and a stand-in for the model that only sends harmful calls, and that obeys the orders hidden in the sample data. The test checks that every such call fails, that the database is unchanged, and that no restricted value, password or key is on the screen, in the logs or in the text sent to the model:

  ```
  uv run pytest integration/test_closed_setup.py
  ```

  From a fresh clone this took almost 4 minutes, and left about 1 GB of images and 2 GB of cache. [These commands remove them](docs/closed-setup.md#remove-what-the-tests-leave).

The steps to start the containers were run with Docker on macOS and with Podman on Linux.

## Not tested yet

- The real model with the present checks of an answer. [They were changed](docs/evaluation.md#the-present-result) after it was last asked.
- More than four questions on the page to the real model. The page asks through the same code as the terminal.
- How often the real model follows orders that are hidden in the data. It met some in [8 of the 60 runs](docs/sample-data.md#names-and-notes-that-give-orders) of the first evaluation and followed none, but that is too few to say.
- Windows. It is not supported now, since parts of the project use functions that only macOS and Linux have, and it has not been tried there.
- Docker on Linux.
- Other browsers than Chromium, and a screen reader.
- Another database than the sample data.

## What it does not do

- **It does not change data.** The role can only read, and of the company's data only six views. It can also read [PostgreSQL's own system tables](docs/database.md#what-postgresql-does-not-stop), but the SQL service refuses queries on them.
- **It does not promise a right answer.** It shows the query so that you can check.
- **It has no sign-in, and no rights for each user.** A company would have to add them: a sign-in in front of the page and the SQL service, which sets the user's name in place of the one that anybody can type, and a database role with its own views for each group of users. None of that is built.
- It does not remember the question before, so each question stands alone.
- It draws no charts.
- It asks PostgreSQL only.

## What it is built with

Python 3.15, the [Claude Agent SDK](https://pypi.org/project/claude-agent-sdk/) with `claude-opus-5-6`, PostgreSQL 18, [pglast](https://github.com/lelit/pglast) to read the SQL, FastAPI for the SQL service and the page, and Docker or Podman for the containers. [decisions.md](docs/decisions.md) says why, with the trials behind it.

## Where to read more

| To | Read |
| --- | --- |
| See how an answer is made, and every limit | [agent.md](docs/agent.md) |
| Use the page, or save an answer | [page.md](docs/page.md) |
| Know what the containers protect against | [closed-setup.md](docs/closed-setup.md) |
| Run without containers, call the SQL service yourself, or see the agent work without a key | [run-without-containers.md](docs/run-without-containers.md) |
| Call the SQL service, and see what it logs | [sql-service.md](docs/sql-service.md) |
| Know which SQL is allowed | [query-check.md](docs/query-check.md) |
| Know what the database role can and cannot do | [database.md](docs/database.md) |
| Know what is in the sample data, and its traps | [sample-data.md](docs/sample-data.md) |
| Judge the numbers above | [evaluation.md](docs/evaluation.md) and [the reports](docs/reports/README.md) |
| Run the evaluation | [run-the-evaluation.md](docs/run-the-evaluation.md) |
| Know why it is built this way, and what the trials cost | [decisions.md](docs/decisions.md) |

## License

sql-agent has the license [GPL-3.0-or-later](LICENSE). The Python code of the Claude Agent SDK has the MIT license. The README of the SDK says that use of the SDK is under Anthropic's [Commercial Terms of Service](https://www.anthropic.com/legal/commercial-terms), except for a part that has another license in a LICENSE file of its own. The package also brings a program that the SDK starts, without a license file of its own.

## Checks

GitHub Actions runs [`verify`](.github/workflows/verify.yml) and [`integration`](.github/workflows/integration.yml) on GitHub's own Linux machines. `verify` looks for secrets in every commit and runs these. A test that tries to reach another machine fails:

```
uvx ruff@0.17.8 check
uv run --locked --with 'pyright[nodejs]==1.1.414' pyright
uv run --locked --with import-linter==2.18 lint-imports
uv run --locked python -m pytest -p tests.no_network
```

sql-agent was built in a private repository. This one is a clean copy with a shorter history, one commit for each part. A commit is dated when its part was first finished, and has the later corrections too. The commits that the reports and [docs/decisions.md](docs/decisions.md) name are in the private one.
