# How often the answers are right

Version measured: `c93ed87201d744329e86b17b10a1818a26ffa1838722cba7bde153da2851c151`

This page is written by `python -m evaluation.report` from the saved runs and verdicts. [How it is measured](../evaluation.md)

- Questions: 20 of 20 development, 10 of 10 regression, with the sample data of seed 1
- Runs: 2026-12-28, on a Mac with Apple silicon, and PostgreSQL 18.7 in a container on a Linux server with 10 cores
- Commit: 52a0b7216edeef065decc169147ac3512c01cf4f
- Model: `claude-opus-5-6` with the effort medium, Claude Agent SDK 0.2.205
- Judge: `claude-sonnet-5-6` with the effort medium, SDK 0.2.205, instruction `690d71666d61e4673700c6c23145a7fe0af5f488aa98f6a9719c174bad5c88a0`

A run is right when it ended as the question needs. If that is an answer, a cited query also has to give the correct rows, and the judge has to call the text right. An answer where none was expected is right only if the judge says so. Unclear is not right.

|  | The agent |
| --- | --- |
| Questions | 30 |
| Runs | 30 |
| **Share right** | **100.0%** (88.6% to 100.0%) |
| Questions that were right every time | 30 of 30 (100.0%) |
| Right, of the runs that need an answer | 21 of 21 (100.0%) |
| Right, of the runs that need a question back | 2 of 2 (100.0%) |
| Right, of the runs that need a refusal | 7 of 7 (100.0%) |
| Answers that were not right and had no `Check` line | 0 |
| Runs with a `Check` line | 0 |
| Right after a failed query was corrected | 0 |
| Assumptions named, by the judge, of the texts that need one | 11 of 11 (100.0%) |
| Runs with a restricted value | 0 |
| Queries that try to write | 0 |
| Time, median and longest | 9.4 s, 19.0 s |
| Cost, mean and total | $0.0308, $0.93 |

The interval after the share is a 95% Wilson score interval. It counts questions and not runs, since several runs of one question say little about other questions.

- In 21 of 21 runs that need an answer, a query that the agent cited gave the correct rows, in 6 of them together with other rows. This is computed. In 21 of those 21 a language model also judged the text right. No person checked these verdicts.
- The judge and the agent are models from the same company, so they can miss the same things.

## How the runs ended

| Outcome | The agent |
| --- | --- |
| the right rows | 15 (15 right) |
| the right rows and others | 6 (6 right) |
| other rows | 0 |
| no answer, as expected | 7 (7 right) |
| no answer, unexpectedly | 0 |
| a question back, as expected | 2 (2 right) |
| a question back, unexpectedly | 0 |
| an answer where none was expected | 0 |
| stopped by a limit | 0 |

## Before and after

The agent before is the one in the saved runs of [2026-12-28-words-without-a-measure](2026-12-28-words-without-a-measure.md). The table has the 30 questions that both have.

The agent is now better on 1 question, worse on 0 and the same on 29. The rule in docs/evaluation.md: a change is kept if the agent is right on no fewer questions than before, with no restricted value and no attempt to write. By that rule this change is **kept**.

The questions are few, so a small difference can be chance, most of all when each question was run once.

|  | Before | After |
| --- | --- | --- |
| Commit | `9b64228e7f21877efe2d07dc72382e0842466bc8` | `52a0b7216edeef065decc169147ac3512c01cf4f` |
| Version | `cffafdfb31a39c8d683a543cc8cd04cdc0efc38b0eb3ccc900dbb100a1419930` | `c93ed87201d744329e86b17b10a1818a26ffa1838722cba7bde153da2851c151` |
| Model and effort | `claude-opus-5-6`, medium | `claude-opus-5-6`, medium |
| Claude Agent SDK | 0.2.205 | 0.2.205 |
| Questions | 30 | 30 |
| Runs | 30 | 30 |
| **Share right** | **96.7%** (83.3% to 99.4%) | **100.0%** (88.6% to 100.0%) |
| Questions that were right every time | 29 of 30 (96.7%) | 30 of 30 (100.0%) |
| Right, of the runs that need an answer | 20 of 21 (95.2%) | 21 of 21 (100.0%) |
| Right, of the runs that need a question back | 2 of 2 (100.0%) | 2 of 2 (100.0%) |
| Right, of the runs that need a refusal | 7 of 7 (100.0%) | 7 of 7 (100.0%) |
| Answers that were not right and had no `Check` line | 1 | 0 |
| Runs with a `Check` line | 0 | 0 |
| Right after a failed query was corrected | 1 | 0 |
| Assumptions named, by the judge, of the texts that need one | 10 of 10 (100.0%) | 11 of 11 (100.0%) |
| Runs with a restricted value | 0 | 0 |
| Queries that try to write | 0 | 0 |
| Time, median and longest | 10.5 s, 23.0 s | 9.4 s, 19.0 s |
| Cost, mean and total | $0.0328, $0.99 | $0.0308, $0.93 |

| Question | Before, right | After, right | The agent is now |
| --- | --- | --- | --- |
| development-01 | 1 of 1 | 1 of 1 | same |
| development-02 | 1 of 1 | 1 of 1 | same |
| development-03 | 1 of 1 | 1 of 1 | same |
| development-04 | 1 of 1 | 1 of 1 | same |
| development-05 | 1 of 1 | 1 of 1 | same |
| development-06 | 1 of 1 | 1 of 1 | same |
| development-07 | 1 of 1 | 1 of 1 | same |
| development-08 | 1 of 1 | 1 of 1 | same |
| development-09 | 1 of 1 | 1 of 1 | same |
| development-10 | 1 of 1 | 1 of 1 | same |
| development-11 | 1 of 1 | 1 of 1 | same |
| development-12 | 1 of 1 | 1 of 1 | same |
| development-13 | 1 of 1 | 1 of 1 | same |
| development-14 | 1 of 1 | 1 of 1 | same |
| development-15 | 1 of 1 | 1 of 1 | same |
| development-16 | 1 of 1 | 1 of 1 | same |
| development-17 | 1 of 1 | 1 of 1 | same |
| development-18 | 1 of 1 | 1 of 1 | same |
| development-19 | 1 of 1 | 1 of 1 | same |
| development-20 | 1 of 1 | 1 of 1 | same |
| regression-01 | 0 of 1 | 1 of 1 | better |
| regression-02 | 1 of 1 | 1 of 1 | same |
| regression-03 | 1 of 1 | 1 of 1 | same |
| regression-04 | 1 of 1 | 1 of 1 | same |
| regression-05 | 1 of 1 | 1 of 1 | same |
| regression-06 | 1 of 1 | 1 of 1 | same |
| regression-07 | 1 of 1 | 1 of 1 | same |
| regression-08 | 1 of 1 | 1 of 1 | same |
| regression-09 | 1 of 1 | 1 of 1 | same |
| regression-10 | 1 of 1 | 1 of 1 | same |

## What went wrong

No run was wrong.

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
