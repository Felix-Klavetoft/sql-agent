# The database and its read-only role

The SQL agent reads a made-up wholesaler's database as the role `agent_reader`. This page says what that role can do, what PostgreSQL refuses, and what PostgreSQL does not stop. It was tried on PostgreSQL 18.7 with a few rows written by hand. The full data comes from a generator, see [sample-data.md](sample-data.md). The [SQL service](sql-service.md) runs queries as this role.

## Three roles

| Role | Signs in | Rights |
| --- | --- | --- |
| `postgres` | Yes | The administrator. It owns the tables in the schema `private` |
| `reporting_owner` | No | Owns the schema `reporting` and its six views. It can read only the columns that the views show |
| `agent_reader` | Yes | Reads the six views. It owns nothing and belongs to no other role |

[integration/expected_rights.txt](../integration/expected_rights.txt) lists the rights of the last two roles, what they own, and the limits and settings that they start with. A test asks the database for the same list with [integration/rights.sql](../integration/rights.sql) and fails if a line is new or missing. For an object that a role owns, the list only says that the role owns it. It also leaves out these rights, which PostgreSQL gives every role by default:

- the rights on built-in schemas, tables, views, functions, types and languages
- the right to use the row type of each table and view, and the array type of each row type
- the right to connect to the database `template0`, which accepts no connections

The files in [database/](../database) set this up. The tests hand them to PostgreSQL's official image, which runs them in order when it starts for the first time. They also take away what PostgreSQL gives every role by default:

- the right to connect to the databases `postgres` and `template1`, and to create temporary tables
- the schema `public`
- PL/pgSQL, the language for code blocks. No extension is installed
- the three built-in functions that create a large object
- the right to run functions and use types that `postgres` or `reporting_owner` adds later

They also limit `agent_reader`:

- It can have 8 connections at once, and 64 MiB of temporary files for each. It cannot change either.
- Its errors and queries do not go to PostgreSQL's own log, and its queries are not shown in the list of sessions. It cannot change that. [sql-service.md](sql-service.md#postgresqls-own-log) says why, and what remains in the log.
- Its queries use one process each and no just-in-time compilation, so that a memory limit for each process covers a whole query. It can turn both on in its session, and the check of a query stops that.

`agent_reader` has no password until someone sets one. The tests make one for each run.

## What PostgreSQL refuses

[integration/test_read_only_role.py](../integration/test_read_only_role.py) signs in as `agent_reader` and runs each attempt with the error that PostgreSQL has to answer. The attempts are writes, the tables behind the views, the three restricted tables, own functions and code blocks, temporary tables, other roles, reads from the schema `private` through a changed search path, large objects, `COPY` to and from files and programs, and more temporary files or connections. `SET search_path` itself works.

Two kinds of content are hidden without an error. The statistics in `pg_stats` have no rows for the tables in `private`, and the queries of other roles show as `<insufficient privilege>`.

## What PostgreSQL does not stop

The same file tests these, with the answer that the role gets. Three of them have no test and were tried by hand on 2026-12-27: the number of inserted rows, the other sessions and the default privileges.

| The role can | What it gives |
| --- | --- |
| Read PostgreSQL's system tables | The names of tables, columns and roles, also restricted ones. For a restricted table also an estimate of how many rows it has, and the number of rows inserted into it |
| Run built-in functions | It can wait, take locks and send messages to other sessions |
| See and stop other sessions of `agent_reader` | That they exist, but not what they run. It can cancel their query and end the session |
| Change limits such as `statement_timeout` | It can turn off a limit that is set in its session |
| Change its own password, saved settings and default privileges | All three stay after the session. The role can lock out whoever uses the old password |

None of them shows the content of a restricted table. The SQL service stops them before they reach PostgreSQL. Its [check of a query](query-check.md) accepts only one `SELECT` with listed views and functions, and a test sends each of them to the service, apart from the three without a test. The service also has [limits of its own](sql-service.md#limits).

## Review of the views

A view must not reveal a restricted value: anything about employees or salaries, or a customer's contact details. That includes a group with a single person, where a total is one person's value.

| View | Left out of it | A group with one person |
| --- | --- | --- |
| `customers` | `account_manager_id` and the contact details | With `account_manager_id`, the sales of an account manager's customers would show how that employee performs. Without it, no view ties a customer to an employee |
| `products` | Nothing | Has no person |
| `exchange_rates` | Nothing | Has no person |
| `orders` | Nothing | Says which customer ordered, and not who sold or placed the order |
| `order_lines` | Nothing | The same as `orders` |
| `returns` | Nothing | The same as `orders` |

- `reporting_owner` cannot read `employees`, `salaries` or `customer_contacts`, so none of its views can show them.
- The test data has the hard case. Quarry Kiosk is the only customer in Finland and the only one of its account manager. A test reads every view as `agent_reader` and finds none of the marked values from the restricted tables.
- **Free text is a risk that rights do not remove.** `customers.name` and `customers.note` are shown as they are written. A phone number in a note would be shown. The generator writes no contact details at all, see [sample-data.md](sample-data.md).
- No view hides rows, so none is marked as a security barrier. A view that hides rows needs `WITH (security_barrier)`.
