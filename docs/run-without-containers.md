# Run the parts without containers

[The README](../README.md#ask-your-own-question) runs everything in containers. Here the database runs in one container, and the SQL service, the command and the page run as programs on your computer. Use it to call the SQL service yourself, or to see the agent work without an API key.

**The agent is then not closed in.** It still has only its three tools, but its program can reach what you can reach. [The closed setup](closed-setup.md) says what the containers add.

You need [uv](https://docs.astral.sh/uv/) and [Podman](https://podman.io/), on macOS or Linux. The steps with the database were run on Linux.

## Fill the database with sample data

A generator writes the wholesaler's customers, products, orders and returns as a script for PostgreSQL's `psql`. [sample-data.md](sample-data.md) says what is in it.

1. In the folder of the repository, start a database with the tables, the views and the agent's role. The first time, this downloads PostgreSQL. The database answers only on this computer, at 127.0.0.1. The administrator's password is random and not saved anywhere. `--memory` limits the whole database, and `--ulimit` limits each query:

   ```
   podman run --detach --name wholesaler \
     --env POSTGRES_DB=wholesaler --env POSTGRES_PASSWORD_FILE=/proc/sys/kernel/random/uuid \
     --volume "$PWD/database:/docker-entrypoint-initdb.d:ro" \
     --publish 127.0.0.1:5432:5432 --memory 512m --ulimit data=67108864 \
     docker.io/library/postgres:18.7-alpine@sha256:8b91ad9fee480dd9c050dd82285299bd6922db2a7cf19afb00fdb936ec561ce5
   ```

2. Run this until it answers `127.0.0.1:5432 - accepting connections`:

   ```
   podman exec wholesaler pg_isready --host 127.0.0.1
   ```

3. Load the data:

   ```
   uv run python -m sql_agent.sample_data --seed 1 |
     podman exec --interactive wholesaler psql --username postgres wholesaler
   ```

For another data set, remove the database, start again from step 1 and use another seed in step 3. This removes it:

```
podman rm --force --volumes wholesaler
```

## Start the SQL service

The SQL service checks a query, runs it as a role that can only read, and answers with a record of what ran. It gives up on a query after 10 seconds, cuts a large result and takes 1,000 queries in an hour from each user. It has no sign-in and listens only on this computer. A log in `~/.sql-agent` has each query without its values. [sql-service.md](sql-service.md) has every request, answer and limit, and what the log saves.

1. Give the agent's role a password. It stays in this terminal, where the service reads it:

   ```
   export PGHOST=127.0.0.1 PGPASSWORD="$(openssl rand -hex 16)"
   echo "ALTER ROLE agent_reader PASSWORD '$PGPASSWORD'" |
     podman exec --interactive wholesaler psql --username postgres wholesaler
   ```

2. Start the service in the same terminal:

   ```
   uv run uvicorn sql_agent.sql_service:app --port 8000
   ```

Everything below runs in another terminal.

## Ask without an API key

This runs the whole chain with replies that are written by hand in [trials/scripted_model.py](../trials/scripted_model.py) in place of the model. The queries run for real in your database. The replies fit the sample data of seed 1:

```
uv run python -m trials.scripted_model corrected
```

The first query fails, and the second one is right. The first answer has a number without a source, so it goes back too, and you see the corrected one. These work too:

- `answered` gives an answer with two customers in a shared first place, and a difference that the command calculates.
- `doubted` gives a right answer with a line that says what to check, since the query only shows the month in which the orders are due.
- `asked-back` gives a question back.
- `refused` is a question about what employees earn.
- `query-limit` shows what happens when the agent asks for more queries than it has. One query could answer the question, but the scripted replies use one for each month.

## Ask with an API key

**The question, the descriptions of the views and the rows that the queries give are sent to Anthropic, and each question costs money.** [The README](../README.md#what-a-question-costs) says how much, and which limits there are.

1. Type your key. It is not shown, and it stays in this terminal:

   ```
   read -rs ANTHROPIC_API_KEY && export ANTHROPIC_API_KEY
   ```

2. Ask:

   ```
   uv run sql-agent "Which customers had the highest revenue in the third quarter of 2026?"
   ```

`uv run sql-agent --help` lists the options, such as another model or another limit. `--user anna` says who asks. Nothing checks the name, so it is no protection against someone who lies about it.

To ask in the browser, start the page in the same terminal, and open http://127.0.0.1:8080. It uses the same limits and the same list of what has been spent. [It has no sign-in](page.md#who-can-use-it):

```
uv run sql-agent-page
```

## Send a query yourself

1. Ask what a view holds. `http://127.0.0.1:8000/views` lists all six:

   ```
   curl http://127.0.0.1:8000/views/orders
   ```

2. Ask for the five customers with the most orders, and every customer that shares the fifth place:

   ```
   curl http://127.0.0.1:8000/queries --json '{"sql": "SELECT name, count(*) FROM orders JOIN customers ON customers.id = customer_id GROUP BY name ORDER BY 2 DESC FETCH FIRST 5 ROWS WITH TIES"}'
   ```

   The answer has the exact query, the columns with their types, and the rows. It also has an `id`. `http://127.0.0.1:8000/queries/<id>` gives the same record again, for an hour at most. A full store drops its oldest record earlier.

3. Ask for something that is not allowed:

   ```
   curl http://127.0.0.1:8000/queries --json '{"sql": "SELECT * FROM salaries"}'
   ```

   The outcome is `rejected`, and the message says which views there are.

## Check a query without a database

Before the SQL service runs a query, it checks that the query is one `SELECT` with only listed views, columns, functions, operators and types. The check can be tried on its own:

```
echo "SELECT name, pg_sleep(60) FROM customers" | uv run python -m sql_agent.query_check
```

It answers `accepted`, or `rejected:` with what is wrong and what is allowed. Here it answers that the function at character 14 is not allowed, and lists the functions that are. [query-check.md](query-check.md) has the whole list and what the check does not do.
