# The agent

`sql-agent` answers one question from the command line. [The README](../README.md#ask-your-own-question) says how to run it in containers, and [run-without-containers.md](run-without-containers.md) without them. [The page](page.md) asks through the same code, with the same tools, check of the numbers, limits and logs.

**With the real model it was right on 30 of 30 questions about sample data, which were kept aside while it was changed.** That does not mean that it is always right. The questions are few and about one invented company, and [a simpler method](evaluation.md#the-simpler-method) was right on 27 of them. [The present result](evaluation.md#the-present-result) says more. Those questions have now been used, so a later change to the agent needs new ones for a result like this. [docs/decisions.md](decisions.md) has the other questions that the real model was asked, fourteen of them in [the closed setup](closed-setup.md#how-it-is-tested). The check was last changed on 2026-12-31, and the real model has not been asked since that change. The tests use a stand-in for the model, with replies written by hand. They show that the limits, the tools and the screen work, and not how good the answers are.

## How a question ends

The agent hands over one of three things, and the command checks its form:

| Outcome | What it has | Accepted when |
| --- | --- | --- |
| An answer | A text and a list of assumptions | At least one query gave a result, and the agent did not ask for more queries than it has |
| A question back | One text | The agent did not ask for more queries than it has |
| No answer | The reason | Always |

In all three, each number also has to pass [the check below](#where-the-numbers-come-from). A message in another form, or with something that [is refused](#what-is-refused), goes back to the agent with the reason, at most twice. A message that only [gives a doubt](#what-gives-a-doubt) goes back once in the whole question, and that does not count as one of the two. After that it is accepted, and the screen shows the doubt.

When the agent hands over nothing more that can be accepted, or a limit stops it, the command shows the message with the doubt, if there was one. Otherwise it says why there is no answer and exits with 1. The three outcomes above exit with 0.

There is no conversation. To answer a question back, ask again with the answer in the question.

## Where the numbers come from

For a value from the database, the agent writes a place, and the command puts the recorded value there. This holds for the answer, the assumptions, a question back and the reason for no answer.

The check of a text has three parts:

- **What always holds:** each number that the command fills in is the value of the cell, or the calculation, that the list below the answer names. A calculation is a sum, a difference, a share or a change from such cells.
- **[What is refused](#what-is-refused):** a place that cannot be filled in, a calculation that cannot be made and a number outside a place. The text is not shown until that is corrected.
- **[What gives a doubt](#what-gives-a-doubt):** something that may be wrong but that the command cannot judge, such as a number that does not seem to belong to the words before it. A doubt never takes away an answer. It is shown with it, such as `Check [1]: it is from the row of due_month 10, and the text before it says September 2026.`

| Place | What the command puts there |
| --- | --- |
| `{1.3.revenue euros}` | The value in query 1, row 3, column `revenue`, with the decimals that the record has, and the unit |
| `{1.3.amount currency}` | The same, with the unit from the text column `currency` in the same row |
| `{1.3.name}` | A name, another text or a date, with at most 60 characters. A unit after it is shown too, such as when a query gives an amount as text. When the unit is the value's own column, it is shown only after a value that gets a mark, so `{1.1.currency currency}` is `SEK` |
| `{1.3.year}` | A year, or the number of a quarter, month, week or day, as it is in the record. It needs no unit. The query shows what the number is, such as `extract(year FROM ordered_on) AS y` or `extract(year FROM min(ordered_on))`, and otherwise the column's name does |
| `{1.total euros}` | A value that is the same in every row of query 1 |
| `{sum 1.1.revenue 1.2.revenue euros}` | The values added up |
| `{difference 1.1.revenue 1.2.revenue euros}` | The first value minus the second |
| `{share 1.1.revenue 1.total}` | The share in percent, with one decimal. The last value is the whole, and the ones before it are added up |
| `{change 1.1.revenue 1.2.revenue}` | The change in percent from the first value to the second, with one decimal |

The command calculates with exact numbers and rounds only the percentages. A percentage exactly halfway between two decimals is rounded away from zero, as PostgreSQL's `round` does with `numeric`, so 31.25 is shown as `31.3%` and -31.25 as `-31.3%`. A very small share is shown as `0.0%`. An average that the query does not round is shown with every decimal in the record.

Each value with a digit in it gets a mark, such as `5,249.87 euros [3]`, apart from [most dates, periods and names](#what-has-no-mark). The mark is `[3, cut result]` when the SQL service cut the result. A list below the text says where each value is from:

```
[3] Query 1, row 3 (Lanternfig Kiosk, country NO), revenue
[4] Query 1, every row, total
```

- The parentheses have the names, other texts, dates, periods and true-or-false values of the row. They are left out when the row has none.
- "Every row" is a value that is the same in all rows of a result with several rows, such as a total. It belongs to no single customer.
- A calculation is listed with each value that it used.

**Square brackets are only the command's own.** Those in a value from the database, in a unit or in the agent's words are shown as round ones, so a customer named `Ash [1]` is shown as `Ash (1)`, which cannot pass as a mark. The same holds for the list, the `Check` lines and a saved answer. The table of the query shows the value as it is. An answer that an older version saved can still have such a `[1]` from the data.

### What has no mark

The command puts these in from the record too, but without a mark and a line in the list, as in `2026-01: 10,227.88 euros [1]`. The query has to take them from one row of a view:

- A date or a time, such as `ordered_on` or `date_trunc('month', ordered_on)`.
- A day, a month or a quarter that `to_char` writes as `2026-07-14`, `2026-07`, `Jul 2026` or `Q3 2026`. `2026-07` has to come from the pattern `YYYY-MM`, since a week such as `IYYY-IW` looks the same.
- The name of a customer or a product, such as `Apple juice 12 l`.

Every other value with a digit in it has a mark. That holds for each number, also a year, a month or a day from `extract`, and for a text of only digits, such as `2026`. It also holds for some dates, periods and names:

- One that is taken from several rows, such as `min(ordered_on)`, or calculated, such as `ordered_on + 30`.
- One from `CASE`, `coalesce` or `UNION`, unless every branch gives a date or period, or every branch gives a name. A `CASE` without an `ELSE` has a branch that gives neither.
- One that comes through a `SELECT *` inside another query.
- A period or a date that a doubt is about, so that the `Check` line can point to it.

### What is refused

The agent gets the reason, such as `{1.9.revenue euros}: you got 3 rows from query 1, not a row 9.`

- A query, a row or a column that is not there, a row that the agent did not get to see, an empty value, a value such as `NaN`, and a number of more than 1,000 characters.
- A text with a `#`, such as `#,###`, in a column that is only `to_char(…)` with a fixed pattern that has no `#`. PostgreSQL writes the `#` when a number does not fit in the pattern.
- A calculation from a result that is cut, by the SQL service or by the limits of `run_query`. A single value can still be shown.
- A share of a whole that is not above zero, and a change from a value that is not above zero.
- A unit that the agent writes itself and that has more than 30 characters or a number in it. A unit from a text column is written as it is in the row, so it can have digits, such as `1,458 Apple juice 12 l`.
- A sum or a difference of values with different units, when the unit is a column. There is no one unit to write after the number. The same holds when only some of the values have that column.
- A calculation that uses the same value twice.
- A text that has nothing in it when its places are filled in, such as `{}` alone.
- A number outside a place, in digits or in English words, such as "60", "sixty", "half", "twice" or "tenfold". Fractions such as "a third", "one-fourth" and "one-quarter" are numbers too.
- A sign right before a place, and a `{` or `}` outside one. A hyphen or an en dash passes in two cases. It stands between two places that are both numbers, or both dates or periods, as in `{1.1.first}–{1.1.last}`. Or it stands after a small letter or a digit and before a date or a period, as in `mid-{1.1.year}`.

These numbers need no place:

- `Q1` to `Q4`, and `H1` and `H2` for half-years.
- The first and the last day of a month. Without a year, both 28 and 29 February are the last day. With a year, it has to be the last day in that year, and the year has to pass too.
- A date that stands in the question, in the word list or in a query that gave a result, with the same year or without a year. English month names and dates such as `2026-10-15` are read, and so is "1–15 October 2026".
- A year that stands in the question or in the word list, or in a date there or in such a query.
- A number from the question or the word list with the same word after it, such as "10 orders" or "12 months". When no word follows, the word before it has to be the same. "12-month", "10 or more orders" and "the 10 best orders" count as the same word. Zero always needs a place.
- The same holds for number words, such as "three customers" or "half a year". "Half year" and "half-year" are the same as "half a year".
- A word such as "twice", "double", "halved" or "tenfold" when the question has it in the same form. "Doubled" does not pass when the question says "double".
- An amount from the question with the same currency. "€5000", "5,000 euros" and "EUR 5000" are the same amount, and "$5000" is not.
- "Top 5" when the question says so, but not "top 5%".
- The numbers of a list that counts up from 1.
- Words such as "first", "third quarter" and "fourth place". "A third" and "a fourth" pass only before some words for things, such as "a third customer". "A quarter" passes as a period only in some forms, such as "in a quarter", "a quarter earlier" and "a month or a quarter".

### What gives a doubt

The command compares the text around a number with the row it is from. What it cannot judge only gives a doubt, since a right answer can be written in many ways. The agent gets the doubts back and can correct the text or hand it over unchanged. That happens once in the whole question, and doubts that went back together with something refused have had their turn. Each doubt that is left has a line under the list of numbers. These give a doubt:

- **Names.** The names before the number, since the last number, are all from other rows. A name counts both as a place and as text. When one of them is from a column that the number's row also has, one of the names from that column has to be in the row. A date or a true-or-false value from another row counts in the same way.
- **Periods.** The period before the number is not the one of its row. "2025", "Q3 2026", "the third quarter", "July 2026", "2026-07" and "14 July 2026" are read, and compared by what they mean. The period of a row is the date of an order or a return, a date that is truncated or taken apart in the query, such as `extract(year FROM …)`, a text such as `Q3 2026`, or a column that is named `year`, `quarter`, `month`, `week` or `day` and has a possible value for it.
  - A text such as `2026-10` in a row is a month only when the query says so, with the pattern `YYYY-MM` or a column named `month`. With another pattern, such as `IYYY-IW` for a week, it is not compared.
  - When the query does not say what it is, a month before the number gives a doubt, also the same one, with `The query does not say if 2026-10 is a month`.
- **Currencies.** A calculation has amounts in different currencies. An amount calculated from `unit_price` has the currency whose code stands in its row, and an amount multiplied by `euros` from `exchange_rates` is in euros. The command follows both through the query.
- **Units.** A number has no unit and is not a year or another part of a date. It is shown with the decimals of the record and without a thousands separator. The number of a weekday and a number of days give this doubt too, unless the command takes them for the day of a month. It does that with a value from 1 to 31 in a column that is named `day` or that the query makes with `extract(day FROM …)`.
- **Numbers that did not fit.** The query has a `to_char` somewhere that can format a number, and there is a `#` in a value or in the line that says where the value is from. It can be a number that did not fit in the pattern, but the doubt also comes for a `#` that is right, such as the one in a customer's note with `#12`.
- **Shares.** A share is below 0% or above 100%. That is right when two parts are compared, such as the orders of one year in percent of those of another.

A doubt can be wrong. The example above is a right answer: the orders came in September, and the query only shows the month in which they are due. Another case is a column named `quarter` that has a small count or a rank in it.

### What the check does not prove

**It shows where a number comes from, not that the answer is right.** The words around a number are the model's own and can be wrong, and a missing `Check` line does not mean that they are right. The list has the names and the periods of the row that a number is from, so read it before you rely on the number.

- The query can be the wrong one. Read it below the answer.
- The agent names the unit, and the command cannot know that it is right. That holds for a column too: when a query has converted an amount to euros, `{1.2.revenue currency}` still shows it as SEK.
- The words around a number are the agent's own, such as "rose", "most" or "first".
- "One", "single", "both", "no", "several" and "a couple" are not read as numbers, and neither are "the top third" and number words in other languages than English.
- A made-up number passes when it looks like one that needs no place. "2026 orders" passes as a year, and when the question has "top 5 customers", "5 customers have no orders" passes too. When it asks whether revenue doubled, "it doubled" passes without a number behind it.
- A name from another row is neither refused nor marked, and neither is another text without a digit, such as a customer's note.

Not every mix-up gives a doubt. There is none when:

- No name or period stands between the last number and this one, or several do and one of them is right.
- A period stands in the same part of the sentence as the number before it, since it can belong to that one. "Q2: 166 orders [1] vs Q3: 166 orders [1]" has no doubt, also when Q3 had 157.
- A word such as "since", "from", "with", "than", "before", "last" or "best" says that another row or period may be meant.
- The name is not spelled as in the results or has fewer than 3 characters, or the period is written in another form, such as "last summer".
- The row has no name or period, or the number is calculated from rows with different periods.
- The only period of the row is taken from several rows, such as the year of `min(ordered_on)`. The number beside it can be from other years.
- The currency of an amount is not known, as in a query with `WHERE currency = 'NOK'` that does not show the currency, or in a column with converted and unconverted amounts.

## What the screen shows

The answer comes first, then the assumptions, then each query with its table. The query and the table come from the [record](sql-service.md#the-record) that the SQL service made when it ran the query, never from the agent's text. A failed or rejected query is shown with its error. A query that the service did not run has no record, so only the reason is shown.

- The table starts with the number of each row, which the list of numbers uses. The first 50 rows are shown, with at most 60 characters of each value. A shortened value ends with `…`. The address of the whole record is shown when there are more rows.
- A result that the service cut is marked with `CUT`.
- The query is printed as it was recorded, with its own line breaks and spaces and without indentation. The line above it says how many lines it has, so you can see where it ends.
- Control characters are written out, such as `\x1b`. That holds for text from the agent and from the database. In a query, line breaks and tabs are printed as they are. When another character in a query is written out, the screen says so and gives the address of the record, which has the exact query.
- The agent's answer, assumptions, question and reason start two characters in, so a line of them does not start where a heading does, unless the terminal wraps a long line.
- When another program reads the output and closes it early, as in `sql-agent "..." | head -1`, the command ends without an error. The cost is already in [the list of what has been spent](#what-has-been-spent).

## The three tools

| Tool | What it gives the agent |
| --- | --- |
| `list_tables` | The six views and [the word list](../src/sql_agent/word_list.md), which defines today's date, revenue, quarter, active customer and other words |
| `describe_table` | The columns of one view |
| `run_query` | The number of the query and its rows, each with its own number, or the service's error. At most 50 rows and 5,000 characters, and a note when that is not everything |

The tools run in the command's own process and call the [SQL service](sql-service.md) over HTTP. That service has the database password. The command does not need it.

## Limits

| Limit | Value | What happens |
| --- | --- | --- |
| Queries | 8 | The next one does not run, and only "no answer" is accepted |
| Failed queries | 3 | The same. A rejected query counts, and so does one that the service did not run |
| Replies from the model | 19 | The question stops |
| Length of a reply | 8,000 tokens | The request to the model asks for no more |
| Cost | $0.50 | The question stops. The cost is checked after each reply, so the last reply comes on top |
| Time | 300 seconds | The question stops |
| Length of a question | 2,000 characters | It is refused |
| Questions of one user | 50 in 24 hours | The next one is not sent |
| Cost of one user | $3 in 24 hours | A question that could pass it is not sent |

The last two are for each user. `--user anna` says who asks, and without it the user is `test-user`. The command also sends the name to the SQL service, which has [a limit on queries](sql-service.md#limits) for each user. **The name is no protection against someone who lies about it**, since nothing checks who a user is.

The limits on what the agent can reach were decided in [the first trial](decisions.md#trial-1-an-agent-with-only-our-three-tools-2026-12-27). The run stops if the agent's program reports any other tool than these three.

The agent is told that text in the database is data and not instructions. That is only a request to the model. The limits, the check of each query and the database role do not depend on it.

## What is sent to Anthropic

- The question, the instructions, the word list and the descriptions of the views that the agent reads.
- The rows that the agent's queries give, up to the limits of `run_query`.
- What the SDK's program adds: the name of its temporary folder, the operating system and its version, the shell, today's real date, and how much of the $0.50 is left.

**Decide which views may be sent before you use it with other data than the sample data.** Everything that `agent_reader` can read can end up in a request.

## The API key and what is saved

- The key is read from `ANTHROPIC_API_KEY`. The program that calls the model gets it, in an environment with a short list of variables of its own. Other variables in your terminal, such as `PGPASSWORD`, are not passed on.
- `ANTHROPIC_BASE_URL` can name another address for the model's API. The key is sent there.
- In [the closed setup](closed-setup.md) the agent never has the key. A proxy adds it.
- The program's home folder is temporary, and it is told not to save the conversation.
- The command keeps two files, the list of what has been spent and the usage log. Neither has the question.
- `--save answers.jsonl` also adds the question, the answer and the rows of the queries to that file, for [the page](page.md#save-an-answer). Without it none of them is saved.

## The usage log

For each question the command adds a line of JSON to `~/.sql-agent/questions.jsonl`:

| Field | Content |
| --- | --- |
| `time` | When the command started, in UTC |
| `user` | The name in `--user` |
| `model` | The model that `--model` names |
| `milliseconds` | The time until the question ended |
| `queries` | How many queries the agent sent |
| `input_tokens`, `output_tokens` | What the model read, with what came from its cache, and what it wrote |
| `usd` | The cost, by the SDK's own estimate |
| `outcome` | `answer`, `question`, `no_answer`, or `stopped` when a limit, an error, Ctrl+C or [another signal](#what-has-been-spent) stopped it |

- A number that is not known is `null`. After Ctrl+C or another signal that is so for `queries`, the tokens and `usd`.
- A question that a limit refuses, or that finds no SQL service, has no line.
- The queries themselves are in [the service's usage log](sql-service.md#the-usage-log), without their values. The two files have the same folder, the same largest size and the same rights. Neither file can be named with `--save` or `--spending`, and half a line that did not fit on the disk is taken away again.

## What has been spent

The list has the time, the user, the model and the cost of each question. Before a question is sent, $1 is written to it. If that passes the limit, nothing is sent. Afterwards the cost replaces the dollar. The dollar stays when the cost is not known, such as after the time limit, when the question is stopped, or when a reply from the model does not say how many tokens it used. After the time limit or such a reply, the screen says that the cost is not known.

**A question that you stop counts as $1.** That holds for Ctrl+C, for `kill` (SIGTERM) and for a closed terminal (SIGHUP). The program that calls the model then gets about five seconds to end by itself. In that time it can send new requests, and they cost money too. The dollar covers them, since that program stops at $0.50 for one question. After that it is ended and sends nothing more. `kill -9` and Ctrl+\ give the command no time to do this, so the program that calls the model can go on making requests.

The last line on the screen has what has been spent. A dollar that is only reserved is named apart from it. For the question itself the line says `The cost is not known, so $1.00 is counted.`, and for other questions `Another $1.00 is reserved for questions that are still running or whose cost is not known.` The limits count both. A cost of zero, as when the key is not accepted, is shown as `Cost: $0.0000.`, without the words about the SDK's estimate.

The command starts the program that is packed in the SDK, and never another `claude` on the computer. When that program is missing or cannot start, nothing has been sent, so the cost is zero. The screen says why the program cannot start.

The whole list is read before anything is written to it. If a line in it is not a record of a cost, nothing is sent, the file stays as it was, and the command says which line it is and exits with 1.

If the cost cannot be written after the question, such as on a full disk, the answer is still shown and saved. The last line then says `It is not in the list of what has been spent.`, with the reason, and the dollar stays in the list. Half a line that did not fit is taken away again. If another program has broken the list in the meantime, the last line says so in place of what has been spent.

- The list is `~/.sql-agent/spending.jsonl` and the limit is $5 for everything in it. `--spending` names another file, which has to exist, and `--limit` sets another limit.
- Only your own user can read the folder `~/.sql-agent` and the list. When other users have rights to them, the command takes those rights away. A file that `--spending` names keeps its rights.
- The limits for one user read the same list. They count the questions whose last line is less than 24 hours old, with the dollar for a question that has not ended. With `--spending` they see only that file. [The evaluation](evaluation.md) has its own `--limit` and counts for no user.
- The cost is the SDK's own estimate and not an invoice. [Trial 3](decisions.md#limits) says when it can be too low.

## How it is tested

`tests/test_agent.py` runs the real SDK and its program against a stand-in for the model's API, with the real SQL service and a stand-in for the database. `tests/test_command.py` covers the screen and the command's own errors, `tests/test_handover.py` the check of the numbers, and `tests/test_spending.py` the list of what has been spent and the limits for each user. `integration/test_command.py` runs the command against the real service and PostgreSQL 18.7 with seed 1, for an answer, a corrected query and answer, an answer with a doubt, a question back, a refusal, the query limit, the lines in the usage logs, and a price with its currency and month.

`integration/test_closed_setup.py` runs the command in [the closed setup](closed-setup.md#how-it-is-tested), with a stand-in that sends harmful calls.

Not tested: how often the agent follows the instructions that some names and notes in the sample data hold. Windows is [not supported now](../README.md#not-tested-yet). The tests never call the real model.
