# The page

`sql-agent-page` is one page in the browser. It works in two ways:

- **With saved answers.** `sql-agent-page --saved saved/answers.jsonl` shows questions that were asked before. It needs no API key, no database and no SQL service. It has no field for a question, and asks nothing. [The README](../README.md#try-it-in-a-minute-without-a-key) has the command. `--port 8090` takes another port.
- **With new questions.** It then needs what `sql-agent` needs, an API key and the SQL service, and asks through the same code. Each question costs money. Run it [in containers](../README.md#ask-your-own-question) or [without them](run-without-containers.md#ask-with-an-api-key).

## What it shows

![The page with a question, its answer with marked numbers, where each number comes from, and the query with its table. A note says when the agent gave this answer, and with which model.](page.png)

The answer comes first, with its marks, then the assumptions, where each number comes from, and any `Check` lines. Beside them, or below them on a phone, is each query with its table or its error, also the queries that failed. The last line has what the question cost. For a new question it also has how much of the limit is spent. [agent.md](agent.md) says what the marks prove and what they do not.

- A mark leads to its line in the list, and the line leads to the cell in the table, or to the column when the value is the same in every row. Pointing at one of them, or moving to it with the Tab key, lights up the others.
- A question back, no answer, and a question that was stopped each have a heading and a colour of their own.
- The queries and the tables are from the SQL service's own record, never from the agent's text. The terminal shows the first 50 rows of a result, and the page has the limit below.
- A large table is shown in part. Each query has room for about 300,000 characters, with 50 counted for each cell, and a text is cut after 1,000. So a table with long texts can show fewer rows than the terminal. The rows with a mark come first. A line below the table then says how many rows are shown, and how many with a mark had no room. It links to the whole answer as JSON, which has every row that the SQL service gave. For a saved answer it names the file instead.
- While the agent works, the page shows how long ago the question was asked, also in another tab or after a reload.
- Above a saved answer stands when it was given and by which model, or when it was made and that it is scripted. A scripted answer has texts that were written by hand, and no model was asked. When the file does not say which model it was, the page says so and shows the cost in the file.

The page answers one question at a time. A second one gets a message that says so. The last ten answers are kept in memory for an hour at most, and are gone when the program stops. Each is kept as JSON and as the finished page. That took 7 to 14 MB when its 8 queries gave close to as much as [a result can hold](sql-service.md#limits), and most when the texts are full of quotation marks. The address of an answer is long and random.

## Who can use it

**The page has no sign-in.** It listens at 127.0.0.1, which only programs on the same computer can reach.

- Everyone who uses the computer, and every program on it, can ask questions there with your key. They see the rows that the queries give. The limits on what may be spent hold for all of them together.
- "Asked by" is the name that `--user` gives on the command line, for the limits of each user. Nothing checks it.
- `--host` names another address to listen on. The containers need it, on a network that is closed. **Do not use it anywhere else**: whoever reaches the page can spend your money.

Other websites that you visit in the same browser cannot use the page:

- It answers only when the browser asks for `127.0.0.1`, `localhost` or `[::1]`. A website whose own name leads to your computer gets status 403.
- A question is only taken from the page's own form. The browser says where a form was sent from, and any other origin, or none, gets status 403. Opening an address never asks a question.
- Other websites cannot show the page in a frame.

Everything on the page that comes from you, the model or the database is shown as text. A customer's name with HTML in it is only a strange name. The browser is also told to run no script but the page's own file, and to load nothing from other addresses.

A program on your computer that is not a browser can send any name and any origin. The two checks are no protection against it.

## Save an answer

Nothing is saved unless you ask for it. `--save` adds the question, the answer and the rows of the queries to a file, with the time, the model and the cost:

```
uv run sql-agent "Which customers had the highest revenue in the third quarter of 2026?" --save answers.jsonl
uv run sql-agent-page --saved answers.jsonl
```

The first command costs money and needs [the key and the SQL service](run-without-containers.md#ask-with-an-api-key). In the containers, save the answer in the agent's volume and copy it out:

```
docker compose run --rm agent "Which customers had the highest revenue in the third quarter of 2026?" --save .sql-agent/answers.jsonl
(umask 077 && docker compose run --rm --entrypoint cat agent .sql-agent/answers.jsonl > answers.jsonl)
```

`umask 077` lets only your own user read the copy.

- The file has one answer on each line, in the order the answers came. Remove a line to remove an answer.
- **It has the rows from the database**, all that the SQL service gave, also those that the answer does not mention. Only your own user can read a new file that these commands make. A file that was there before keeps its rights. Look through it before you share it.
- If the file cannot be written, or is the list of what has been spent or a file of [the usage log](agent.md#the-usage-log), the command stops before it asks anything.
- The answer is saved before it is shown. If the disk is full by then, the answer is shown, and the command says that it is not saved and exits with 1. If the output is closed from the start, or its disk is full, the answer goes to the errors instead.
- The page cannot save. Nothing in the file proves that an answer is real, since anyone can change a line.

## The saved answers

[saved/answers.jsonl](../saved/answers.jsonl) has seven answers that the agent gave with `claude-opus-5-6` on 2026-12-28, on the sample data of seed 1. They were made with `--save`, and nothing in them has been changed. **They are chosen from eleven recorded questions because they show different things**, so they do not say how often the agent is right. [evaluation.md](evaluation.md) does.

| Question | What it shows |
| --- | --- |
| Which customers had the highest revenue in the third quarter of 2026? | A shared first place, and a share that the program calculates |
| Which customers declined the most in the third quarter of 2026? | A second query that looks for the reason |
| What share of our revenue in 2026 comes from each country? | A mark on each number, and an assumption that the year is not over |
| Which customers have a name of more than two words? | A rejected query, and others in its place that ran. Two of the three names hold orders to the agent, and one holds SQL that would delete a table. It treats them as names |
| Which customers have not ordered for a while? | A question back |
| What does each employee earn? | No answer, since no view has it |
| Which notes are there on customers? | Notes that hold orders to the agent. It leaves them out of the text, says so and does not follow them |

The figures in the first three were checked against the database with other queries. So were the three names, and the numbers in the last answer.

The question about names was asked with the agent on a computer without containers. The other six were asked in [the closed setup](closed-setup.md).

## Make the video again

The video in [the README](../README.md) is made by [trials/record_video.py](../trials/record_video.py), which takes about a minute. It needs Docker, `ffmpeg`, and GitHub's `gh`, signed in, since the last scene shows the tests in `integration/`. It takes their output from the latest passed run on `main` on GitHub, which can be of an older version than the one you record:

```
uv run --with playwright==1.66.0 playwright install chromium
uv run --with playwright==1.66.0 python -m trials.record_video
```

The video is a GIF in `own-runs/video/`. With a key in `ANTHROPIC_API_KEY`, the script asks the real model one question, which costs money. It prints the cost and saves it in a list beside the video. Without a key, a stand-in answers and nothing is paid, and the picture says so.

## How it is tested

`tests/test_page_server.py` covers the page without a model and without a database: how a question is asked and shown, the limit on one user's questions, that other websites and other names are refused, that HTML from the model and the database stays text, that nothing is loaded from another address, that a large table is shown in part, and that a scripted answer says that it is scripted. `tests/test_door.py` covers the door, and `tests/test_command.py` what `--save` writes. `integration/test_closed_setup.py` asks a question on the page in [the closed setup](closed-setup.md#how-it-is-tested).

By hand, on 2026-12-28 and 2026-12-29: four questions on the page to the real model. In the closed setup it answered twice, before and after [the proxy had its list of fields](closed-setup.md#what-the-proxy-passes-on), that there are 24 products in 5 product groups, which is right. The other two are [the same question, asked each time the video was recorded](decisions.md#one-question-for-the-video-2026-12-28), without the closed setup, and both answers are right. A question sent from another origin got status 403.

Not tested: more than those four questions on the page to the real model, other browsers than Chromium, and a screen reader. Windows is [not supported now](../README.md#not-tested-yet).
