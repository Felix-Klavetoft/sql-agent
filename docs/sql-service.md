# The SQL service

The SQL service is the only part of sql-agent that has a database password. It [checks a query](query-check.md), runs it as the role `agent_reader`, limits it and keeps a record of it. [run-without-containers.md](run-without-containers.md#start-the-sql-service) says how to start it.

**It has no sign-in.** Everyone who can reach its port can run queries and read the views. `uvicorn` listens on 127.0.0.1 unless you give it another `--host`. In [the closed setup](closed-setup.md) it listens on all addresses of its container, and only the other containers reach it.

**It answers only when it is asked for as `127.0.0.1`, `localhost`, `[::1]` or `service`**, which is its name in the containers. A website whose own name leads to your computer gets status 403. So does a request to another address of your computer, also when `--host` names that address. A program that is not a browser can send any name, so this is no protection against it.

## Who asks

A client names its user in the header `X-User`, such as `X-User: anna`. Without the header, the user is `test-user`. A name is 1 to 32 of the characters `a` to `z`, `0` to `9` and `-`, and does not start with `-`.

**The name is no protection against someone who lies about it.** The service believes every name. Whoever takes a new name gets new limits, and whoever takes your name uses up yours. The names stand in for a sign-in, so that the limits for each user can be tried.

## Requests

| Request | Answer |
| --- | --- |
| `GET /views` | The name and description of each view |
| `GET /views/{name}` | The view's description, and each column with its type and description |
| `POST /queries` with `{"sql": "..."}` | Checks and runs the query, and answers with its record |
| `GET /queries/{id}` | The same record again, for an hour at most |
| `GET /healthz` | `{"status":"ok"}` when the service runs. It does not ask the database |

The descriptions are the comments in [database/3-views.sql](../database/3-views.sql), read from PostgreSQL.

| Status | When |
| --- | --- |
| 200 | The query has a record, also when it was rejected or failed |
| 403 | It was asked for under another name than its own |
| 404 | There is no such view or record |
| 413 | The body is longer than 100,000 bytes. The service stops reading at the part that passes the limit |
| 422 | The body is not JSON with a text in `sql`, or the text is longer than 5,000 characters. Or the user's name has another form |
| 429 | The user has sent 1,000 queries in the last hour, or the user is new and 1,000 others have sent queries in that hour. The query did not run and has no record |
| 503 | The database cannot be reached or did not describe its views, or none of the service's 4 places was free within 5 seconds. The query did not run and has no record |

## The record

| Field | Content |
| --- | --- |
| `id` | 32 random bytes as text |
| `sql` | The query, exactly as it was sent |
| `started_at` | When the request came, in UTC |
| `milliseconds` | The time until the answer was ready, with the wait for a connection |
| `answer` | The result or the error |

The `answer` has an `outcome`:

- `succeeded` comes with `columns`, `rows` and `cut`. Each column has a name and a type. Each value is the text that PostgreSQL writes for it, or `null`, so a number is never rounded. Times with a time zone are in UTC.
- `rejected` means that the check stopped the query, and PostgreSQL never got it.
- `failed` means that PostgreSQL answered with an error, or that the connection to it was lost.
- `timed_out` means that the service gave up on the query after 10 seconds, or that PostgreSQL cancelled it.

The last three have a `message`. An error from PostgreSQL also has its five-character code, `sqlstate`. A lost connection has none.

**The message is always the service's own text.** PostgreSQL's errors can quote a value from a row, as in `invalid input syntax for type integer: "Harbor Hotel"`. The service uses only the error's code and its place in the query.

## Limits

| Limit | Value | What it covers |
| --- | --- | --- |
| Work | 5,000 characters, 1,664 columns in each `SELECT`, and 50,000 characters when it is written out | What a query may ask for. [query-check.md](query-check.md#how-much-a-query-may-do) says how it is counted |
| Time | 10 seconds | Running one query and reading its rows. The service then asks PostgreSQL to cancel the query, and answers at most 3 seconds later. It also sets PostgreSQL's `statement_timeout` to 12 seconds, as a second layer |
| Rows | 1,000 | One result. A longer result is cut, and `cut` is `true` |
| Bytes | 1,000,000 | The rows of one result, as the JSON text that the answer has. The row that passes the limit is left out, and `cut` is `true`. A single row that is too wide gives a cut result without rows |
| Memory | 64 MiB | Each PostgreSQL process, and a query has one process. It covers all steps of a query together, but not the memory that PostgreSQL's processes share. `work_mem` would not do that, since it counts for each sort and each hash table |
| Temporary files | 64 MiB | What one connection has on disk at the same time |
| Places | 4 | Queries that run at once in this service. Another query waits for at most 5 seconds. PostgreSQL accepts 8 connections for the role |
| Queries of one user | 1,000 in an hour | Every query that the service takes, also one that is rejected or does not run. The count is in the service's memory, so it starts again from zero when the service restarts |
| Users | 1,000 in an hour | The names that the service counts queries for. A name that it already counts is still answered when there is no room for a new one |
| Records | An hour, 1,000 records and 50,000,000 bytes as JSON text | All records together, in the service's memory, where each is kept as that text. When there is no room, the oldest record goes first |

### A query that PostgreSQL does not stop

PostgreSQL acts on a cancel, and on `statement_timeout`, only at certain points in its work. Between two such points it can work for a long time on one row, for example with `LIKE` on a very long text or arithmetic on very long numbers. Two things limit that:

- **The check rejects the queries that make such values.** On 2026-12-28, 19 kinds of heavy query, each as large as the check accepts, were sent to PostgreSQL 18.7 in a container with 2 processors and cancelled after 0.1 seconds. Each had ended 0.2 seconds after its start. Before the check counted this, it accepted two queries with `LIKE` that ran for 13 and 19 seconds in such a container, although PostgreSQL was to cancel them after 1 second.
- **A query keeps its place until PostgreSQL has ended it.** The service waits on the query's own connection, also after the answer `timed_out`, and frees the place when PostgreSQL has answered or the connection is gone. When the network to PostgreSQL goes silent, the service gives up on the connection after about 25 seconds. A query that goes on can therefore block one of the 4 places, but it cannot leave PostgreSQL with more than 4 connections from this service. When all 4 are taken, a new query and `GET /views` get status 503 with `Too many queries run at once. Try again.`

Still possible:

- A query that passes the check and goes on for longer than those that were measured. It holds one place until it ends.
- PostgreSQL hangs without closing its connections, such as in a paused container. Each query that ran then holds its place until PostgreSQL goes on or the connection is closed.
- One user can take all 4 places with slow queries, for 10 seconds at a time.
- A service that is killed and started again does not know about the queries that ran before. PostgreSQL notices within about a second that their connections are gone, unless it is between two such points. Until then they count towards the role's 8 connections.

The memory limit, the temporary files and the role's 8 connections are set outside the service:

- **The memory limit is set where PostgreSQL starts**, with `--ulimit data=67108864` in [the command that starts it](run-without-containers.md#fill-the-database-with-sample-data), and with `ulimit -d` in [the Dockerfile](../Dockerfile). PostgreSQL has no such setting of its own. A query that needs more gets an error, and other connections go on. Without the limit, a query that tried to build a text of 1.2 GB in a container with 512 MB was killed on 2026-12-27, and PostgreSQL restarted all its processes.
- **The memory limit also protects the service.** The service reads one row at a time, and has the whole row in memory before it can count its bytes.
- **The limits on temporary files and on the role's connections** are in [database/1-roles.sql](../database/1-roles.sql). The role cannot change them.

## One connection for each query

The service opens a new connection for each query and closes it afterwards, also when the query failed, was stopped or was cut. Nothing that a query leaves in its session can reach the next one.

- The query runs in a read-only transaction that is never committed.
- When the caller goes away, the query goes on until it is done or out of time.
- When the service is killed, PostgreSQL notices that the connection is gone and stops the query, with the same exception as for [the time limit](#limits).

## The password

PostgreSQL's client library reads the password from the environment variable `PGPASSWORD`, or from the file that `PGPASSFILE` names. The service's own code never reads it. `PGHOST` and `PGPORT` say where the database is. The service sets the encoding, the form of dates and the time zone itself, so `PGCLIENTENCODING`, `PGDATESTYLE`, `PGTZ` and `PGOPTIONS` do not change a result. The database `wholesaler` and the role `agent_reader` are fixed in the code.

## The usage log

The service adds a line of JSON to `~/.sql-agent/queries.jsonl` for each query that it takes. The command `sql-agent` adds one to `~/.sql-agent/questions.jsonl` for each question, see [agent.md](agent.md#the-usage-log).

| Field | Content |
| --- | --- |
| `time` | When the query came, in UTC |
| `user` | The name in `X-User` |
| `query` | The query without its values, or `null` |
| `milliseconds` | The same as in the record |
| `rows` | How many rows the result has, or `null` when there is no result |
| `outcome` | The same as in the record, or `not_run` for a query that got status 503 |
| `sqlstate` | PostgreSQL's code for the error, or `null` |

**The log has no result rows and no values from the query.** Each text and number, `true` and `false` are saved as `?`, and comments are left out. A name that is not a view, a listed column, a listed function or a listed type is saved as `name1`, `name2` and so on, since a name can also repeat the question. That includes the names of restricted tables. When such a name is also a word in SQL, such as `year`, the word is replaced in the whole query. The query `SELECT name AS harbor FROM customers WHERE id = 7` is saved as `SELECT name AS name1 FROM customers WHERE id = ?`. When the query cannot be read as one SQL statement, `query` is `null`.

- **Who can read it:** the user on the computer that started the service. The service makes the file with the rights `0600`.
- **How large it gets:** 10,000,000 bytes. A full file becomes `queries.old.jsonl` and replaces the one before it, so the two files together have at most 20,000,000 bytes.
- **Where it is:** the environment variable `SQL_AGENT_LOG_FOLDER` names another folder. The service makes the folder if it does not exist.
- **What is not in it:** a query with status 422 or 429, and the requests for views and records.
- When the file cannot be written, the query still gets its answer, and the service's own output says that the log cannot be written.

## PostgreSQL's own log

PostgreSQL's errors can quote a value from a row, and its log also repeats the query. [database/1-roles.sql](../database/1-roles.sql) therefore sets three things for `agent_reader`, which the role cannot change:

- `log_min_messages = fatal`: an error in a query is not logged. A connection that is refused or ended is.
- `log_min_error_statement = panic`: the query is not logged with it.
- `track_activities = off`: the query is not shown in the list of sessions, and not logged when its process is killed.

When a query runs out of memory, PostgreSQL also logs how its memory was used, and that list has the first 100 bytes of the statement. No setting turns it off. The service therefore starts each statement with 100 characters of its own.

What remains: the log still has the errors and queries of other roles, such as `postgres`. You no longer see the role's errors there. The code of each error is in the usage log.

## What it does not do

- It does not check who a user is. See [Who asks](#who-asks).
- It does not keep the path of a request out of `uvicorn`'s output, and the path of a record has its `id`.
- It does not know what a question means. A query can be accepted, run and still give a wrong answer.

## How it is tested

`integration/test_sql_service.py` runs the service against PostgreSQL 18.7. The attempts to break out in [database.md](database.md) are sent to it too, apart from the three without a test, and each is rejected. The tests also cover the limits, the errors, a connection that PostgreSQL ends, a query that passed the check by mistake, and a query whose process in PostgreSQL is stopped, so that it does not act on a cancel. One test puts a marked text in the data and in queries, and searches for it in the usage log, in PostgreSQL's log and in what the service logs. `tests/test_query_record.py` and `tests/test_sql_service.py` need no database. They cover the limit for two users at once and the usage log.
