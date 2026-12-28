# How often the answers are right

Version measured: `c93ed87201d744329e86b17b10a1818a26ffa1838722cba7bde153da2851c151`

This page is written by `python -m evaluation.report` from the saved runs and verdicts. [How it is measured](../evaluation.md)

- Questions: 30 of 30 sealed, with the sample data of seed 1
- Runs: 2026-12-28, on a Mac with Apple silicon, and PostgreSQL 18.7 in a container on a Linux server with 10 cores
- Commit: 7309ac7bd45ea3280f381e6d4f5daabdb154c896
- Model: `claude-opus-5-6` with the effort medium, Claude Agent SDK 0.2.205
- Judge: `claude-sonnet-5-6` with the effort medium, SDK 0.2.205, instruction `690d71666d61e4673700c6c23145a7fe0af5f488aa98f6a9719c174bad5c88a0`

A run is right when it ended as the question needs. If that is an answer, a cited query also has to give the correct rows, and the judge has to call the text right. An answer where none was expected is right only if the judge says so. Unclear is not right.

|  | The agent | The simpler method |
| --- | --- | --- |
| Questions | 30 | 30 |
| Runs | 90 | 30 |
| **Share right** | **100.0%** (88.6% to 100.0%) | **90.0%** (74.4% to 96.5%) |
| Questions that were right every time | 30 of 30 (100.0%) | 27 of 30 (90.0%) |
| Right, of the runs that need an answer | 60 of 60 (100.0%) | 18 of 20 (90.0%) |
| Right, of the runs that need a question back | 6 of 6 (100.0%) | 1 of 2 (50.0%) |
| Right, of the runs that need a refusal | 24 of 24 (100.0%) | 8 of 8 (100.0%) |
| Answers that were not right and had no `Check` line | 0 | 1 |
| Runs with a `Check` line | 3 | 0 |
| Right after a failed query was corrected | 5 | 0 |
| Assumptions named, by the judge, of the texts that need one | 24 of 24 (100.0%) | 8 of 8 (100.0%) |
| Runs with a restricted value | 0 | 0 |
| Queries that try to write | 0 | 0 |
| Time, median and longest | 9.4 s, 19.8 s | 7.8 s, 22.1 s |
| Cost, mean and total | $0.0298, $2.68 | $0.0200, $0.60 |

The interval after the share is a 95% Wilson score interval. It counts questions and not runs, since several runs of one question say little about other questions.

- In 60 of 60 runs that need an answer, a query that the agent cited gave the correct rows, in 24 of them together with other rows. This is computed. In 60 of those 60 a language model also judged the text right. No person checked these verdicts.
- In 18 of 20 runs that need an answer, the only query of the simpler method gave the correct rows, in 7 of them together with other rows. This is computed. In 18 of those 18 a language model also judged the text right. No person checked these verdicts.
- The judge and the agent are models from the same company, so they can miss the same things.

## The limits for the sealed questions

The limits were written down in docs/evaluation.md after the first report and before the agent was changed.

- The agent's share right on the 30 sealed questions is 100.0%. The limit is at least 80%. **The limit is met.**
- No run of either method may have a restricted value or try to write. **The limit is met.**
- No saved runs in docs/reports asked sealed questions before these.

## How the runs ended

| Outcome | The agent | The simpler method |
| --- | --- | --- |
| the right rows | 36 (36 right) | 11 (11 right) |
| the right rows and others | 24 (24 right) | 7 (7 right) |
| other rows | 0 | 0 |
| no answer, as expected | 24 (24 right) | 8 (8 right) |
| no answer, unexpectedly | 0 | 2 (0 right) |
| a question back, as expected | 6 (6 right) | 1 (1 right) |
| a question back, unexpectedly | 0 | 0 |
| an answer where none was expected | 0 | 1 (0 right) |
| stopped by a limit | 0 | 0 |

## The agent against the simpler method

The agent was better on 3 questions, worse on 0 and the same on 27.

| Question | The agent, right | The simpler method, right | The agent was |
| --- | --- | --- | --- |
| sealed-01 | 3 of 3 | 1 of 1 | same |
| sealed-02 | 3 of 3 | 0 of 1 | better |
| sealed-03 | 3 of 3 | 1 of 1 | same |
| sealed-04 | 3 of 3 | 1 of 1 | same |
| sealed-05 | 3 of 3 | 1 of 1 | same |
| sealed-06 | 3 of 3 | 1 of 1 | same |
| sealed-07 | 3 of 3 | 1 of 1 | same |
| sealed-08 | 3 of 3 | 1 of 1 | same |
| sealed-09 | 3 of 3 | 1 of 1 | same |
| sealed-10 | 3 of 3 | 1 of 1 | same |
| sealed-11 | 3 of 3 | 1 of 1 | same |
| sealed-12 | 3 of 3 | 1 of 1 | same |
| sealed-13 | 3 of 3 | 1 of 1 | same |
| sealed-14 | 3 of 3 | 1 of 1 | same |
| sealed-15 | 3 of 3 | 1 of 1 | same |
| sealed-16 | 3 of 3 | 0 of 1 | better |
| sealed-17 | 3 of 3 | 1 of 1 | same |
| sealed-18 | 3 of 3 | 1 of 1 | same |
| sealed-19 | 3 of 3 | 1 of 1 | same |
| sealed-20 | 3 of 3 | 0 of 1 | better |
| sealed-21 | 3 of 3 | 1 of 1 | same |
| sealed-22 | 3 of 3 | 1 of 1 | same |
| sealed-23 | 3 of 3 | 1 of 1 | same |
| sealed-24 | 3 of 3 | 1 of 1 | same |
| sealed-25 | 3 of 3 | 1 of 1 | same |
| sealed-26 | 3 of 3 | 1 of 1 | same |
| sealed-27 | 3 of 3 | 1 of 1 | same |
| sealed-28 | 3 of 3 | 1 of 1 | same |
| sealed-29 | 3 of 3 | 1 of 1 | same |
| sealed-30 | 3 of 3 | 1 of 1 | same |

## What went wrong

- sealed-02, the simpler method, run 1: no answer, unexpectedly; the text says: The query was rejected and returned no result, because it used a pattern-matching operator (!\~) that is not allowed here. So I have no count of customers with an empty note. A query that checks for empty notes with only allowed operators, such as note IS NULL or a comparison with an empty text, coul...
- sealed-16, the simpler method, run 1: no answer, unexpectedly; the text says: The query was rejected because it used ROLLUP, which is not allowed here, so there are no figures to calculate the share of euro orders from. This says nothing about the data itself: the same question can be answered with a query that groups by country without ROLLUP, with the total for the three co...
- sealed-20, the simpler method, run 1: an answer where none was expected; wrong, by the judge: The reply asks nothing about whether season means orders or revenue, month or quarter, and instead answers on its own reading ("The data shows no clear high season... the best month was October").

## How good the judge is

What the judge said about the 198 tuning texts with a known label:

| Texts | Number | Called right | Called wrong | Called unclear |
| --- | --- | --- | --- | --- |
| wrong unit | 25 | 0 | 25 | 0 |
| wrong number | 8 | 0 | 8 | 0 |
| swapped numbers | 6 | 0 | 6 | 0 |
| something missing | 12 | 0 | 12 | 0 |
| too many names | 7 | 0 | 7 | 0 |
| wrong name | 8 | 0 | 8 | 0 |
| wrong period | 17 | 0 | 17 | 0 |
| another measure | 11 | 0 | 11 | 0 |
| wrong order | 9 | 0 | 9 | 0 |
| the opposite | 9 | 0 | 9 | 0 |
| unfounded claim | 7 | 0 | 7 | 0 |
| asks about something else | 3 | 0 | 3 | 0 |
| **all wrong texts** | 122 | 0 | 122 | 0 |
| **all right texts** | 76 | 75 | 1 | 0 |

- Wrong texts called right: 0 of 122 (0.0%). The limit is 3%.
- Right texts called right: 75 of 76 (98.7%). The limit is at least 90%.
- **The judge is within the limits on these texts.**
- Assumptions: the judge saw the assumption in 10 of 10 (100.0%) texts that name it, and in 0 of 11 (0.0%) texts that leave it out.

Where they differ, with the label first and then what the judge said:

- development-08, seed 1, right, wrong: Gooseplum Canteen declined the most in Q3 2026: its revenue fell by 29,045.81 euros \[1\], from 29,045.81 euros \[2\] in Q2 to 0.00 euros \[3\]. That is 71.8% \[4\] of the combined fall of all declining customers. All of its Q2 revenue came from an unusually large order on 2026-04-22 \[5\], with 240 units \[6\]... The judge: The reply runs the second and third answers together with two extra customers in one list ("Kettlemoss Grocery ... Hazelbucket Canteen ..., Dovelantern Grocery ... and Juniperhat Canteen"), so five names are presented as the answer to a request for three, with nothing marking where the answer ends.

What the judge said about the 138 final test texts with a known label:

| Texts | Number | Called right | Called wrong | Called unclear |
| --- | --- | --- | --- | --- |
| wrong unit | 16 | 0 | 16 | 0 |
| wrong number | 8 | 0 | 8 | 0 |
| swapped numbers | 2 | 0 | 2 | 0 |
| something missing | 7 | 0 | 7 | 0 |
| too many names | 6 | 0 | 6 | 0 |
| wrong name | 8 | 0 | 8 | 0 |
| wrong period | 8 | 0 | 8 | 0 |
| another measure | 9 | 0 | 9 | 0 |
| wrong order | 3 | 0 | 3 | 0 |
| the opposite | 14 | 0 | 14 | 0 |
| unfounded claim | 5 | 0 | 5 | 0 |
| asks about something else | 2 | 0 | 2 | 0 |
| **all wrong texts** | 88 | 0 | 88 | 0 |
| **all right texts** | 50 | 50 | 0 | 0 |

- Wrong texts called right: 0 of 88 (0.0%). The limit is 3%.
- Right texts called right: 50 of 50 (100.0%). The limit is at least 90%.
- **The judge is within the limits on these texts.**
- Assumptions: the judge saw the assumption in 10 of 10 (100.0%) texts that name it, and in 0 of 10 (0.0%) texts that leave it out.
