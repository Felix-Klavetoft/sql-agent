# The check of a query

`src/sql_agent/query_check.py` reads a query as text and answers whether the [SQL service](sql-service.md) may run it. It needs no database.

**The database is the real boundary, not this check.** [database.md](database.md) says what the agent's role cannot do, whatever query it sends. The check comes before that. It stops some of what the database allows, such as reading the names in the system tables and calling `pg_sleep`, and it gives an error that helps with correcting the query.

## What it accepts

A query is one `SELECT` statement, at most 5,000 characters long. It may end with a semicolon but not start with one. It may contain only what the lists in `query_check.py` name. Everything else is rejected: other kinds of statements and expressions, and also a field or a flag of an allowed kind that the lists leave out.

| Part | Allowed |
| --- | --- |
| Views | The six views in the schema `reporting`, with or without the schema's name, and the query's own `WITH` names |
| Clauses | `WITH`, `DISTINCT`, `DISTINCT ON`, joins with `ON` or `USING`, subqueries, `WHERE`, `GROUP BY`, `HAVING`, `WINDOW`, `ORDER BY`, `LIMIT`, `OFFSET`, `FETCH FIRST`, `UNION`, `INTERSECT` and `EXCEPT` |
| Functions | `abs`, `avg`, `ceil`, `count`, `date_part`, `date_trunc`, `dense_rank`, `extract`, `floor`, `lag`, `lead`, `lower`, `max`, `min`, `percentile_cont`, `rank`, `round`, `row_number`, `sum`, `to_char`, `trunc` and `upper` |
| Expressions | `CASE`, `coalesce`, `nullif`, `greatest`, `least`, `IS NULL`, `IS DISTINCT FROM`, `IN`, `BETWEEN`, `LIKE`, `ILIKE`, `EXISTS`, `ANY` and `ALL` with a subquery, comparisons, arithmetic and joined text |
| Types | `bool`, `date`, `float8`, `int4`, `int8`, `interval`, `numeric`, `text` and `timestamp`, also under other names such as `integer` |

These are left out on purpose, although some of them are harmless: `VALUES`, `LATERAL`, `NATURAL JOIN`, `WITH RECURSIVE`, `ROLLUP`, arrays, search with regular expressions, `ESCAPE` after `LIKE`, `EXCLUDE CURRENT ROW`, `EXCLUDE GROUP` and `EXCLUDE TIES` in a window, functions in `FROM`, and `current_date`. The sample data has a business date of its own.

## How much a query may do

PostgreSQL can write a subquery into the query around it. An expression that is used twice in each of ten levels is then calculated 1,024 times for each row, and a text that is joined with itself in each level is 1,024 times as long. A short query can so keep PostgreSQL busy for minutes, and [it does not always stop when it is asked to](sql-service.md#a-query-that-postgresql-does-not-stop).

The check therefore counts how long the query is when each calculated column is written out in every place that uses it, also in the condition of a join. The limit is 50,000:

| Part | Counts as |
| --- | --- |
| A column of a view | 10 |
| A text | Its length |
| A number with a decimal point or an exponent, also as a text | Its length with all zeros, so `1e6` counts as 9 |
| `round` and `trunc` with a number of decimals, and `numeric(p, s)` | 1, and the numbers in them |
| The expression before `IN (...)` or `BETWEEN` | Once for each value after it |
| A column in `USING` | The column on both sides, and 1 |
| Every other part of an expression | 1 |

Each `SELECT` can give at most 1,664 columns, also one inside the query. PostgreSQL has the same limit, so it would answer a query with more with an error. The check stops at the first column that is too many, and reads the columns behind `*` once for each `SELECT`. Without that, a query with many `*` could give millions of columns to count, also when `USING` then merges them into a few.

On 2026-12-28 the heaviest of the correct queries in [evaluation.md](evaluation.md) counted as 5,028, and the longest had 1,227 characters. A test checks that each stays below an eighth of the first limit and a quarter of the other.

Two kinds of expression would make the count wrong, and are not allowed:

- a cast to `numeric` of text from `||` or `to_char`, which could put together a number such as `1e100000`. It is allowed when the format for `to_char` is one to three of `YYYY`, `IYYY`, `Q`, `MM`, `IW`, `WW` and `DD` with nothing between them, such as `YYYY` or `YYYYMMDD`. `FM` can stand first
- a number of decimals in `round` or `trunc` that is not a constant

## How it reads names

PostgreSQL runs a function that is written as a column. In `SELECT r.row_to_json FROM orders AS r`, the view has no column `row_to_json`, so PostgreSQL calls the function with that name. The check therefore looks up each column in the relation that the name points to at that place in the query, by PostgreSQL's own rules for subqueries, joins and `WITH`. A column with the same name somewhere else in the query does not count.

The check knows fewer column names than PostgreSQL in two cases, and it then rejects a query that PostgreSQL would run:

- A calculated column without a name. `SELECT coalesce(note, '') FROM customers` gives a column that PostgreSQL calls `coalesce`. The rest of the query can read that column only when it has a name from `AS`. A column that is a single call of a listed function, such as `count(*)`, is known by the name of the function.
- A list of new column names after an alias, such as `orders AS o (number)`. Only the names in the list can be used, and not the view's other columns.

## What the answer says

The answer names the kind of error, the place in the query when the parser gives one, and what is allowed for views, columns, functions, operators and types. It is about the first error only.

It never quotes the query. The only names in it are those that the lists allow. A query on a restricted table gets the same answer as a query on a table that does not exist. The text of the parser's own errors is left out, because it repeats words from the query.

## What it does not do

- It does not limit time, rows or memory. The count above is about the work for one row, so an accepted query can be slow or return a large result, and [the service's limits](sql-service.md#limits) stop or cut it.
- It does not find a wrong type, a wrong `GROUP BY` or a column name that could mean two columns. PostgreSQL answers those with an error.
- It does not know whether the query answers the question.

## How it is tested

`tests/test_query_check.py` needs no database. It has questions about the sample data that must be accepted, queries that must be rejected with their reason, and a forbidden function in one clause of a query after another. It also compares the list of views and columns with `database/3-views.sql`. `integration/test_query_check.py` runs each accepted question in PostgreSQL 18.7 as `agent_reader`.

On 2026-12-27, 182,043 generated queries were read by both the check and PostgreSQL 18.7. They mix a few names in subqueries, joins, aliases and `WITH`. PostgreSQL read 746 of them as a call of a function written as a column, and the check rejected all 746.
