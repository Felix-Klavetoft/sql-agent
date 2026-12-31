# The closed setup

[compose.yaml](../compose.yaml) runs sql-agent in containers. The agent runs in `page` or `agent`, on closed networks, and the table says what each container reaches. [The README](../README.md#ask-your-own-question) has the commands.

| Container | What it holds | What it reaches |
| --- | --- | --- |
| `page` | [The page](page.md) and the agent that answers its questions | `service`, `proxy` and `door` |
| `agent` | The command `sql-agent`, for one question at a time | `service`, `proxy` and `page` |
| `door` | A program that passes connections on to the page, and nothing else | `page` and the internet |
| `service` | [The SQL service](sql-service.md) and the password of `agent_reader` | `database`, `proxy` and `page` |
| `proxy` | The API key | `service`, `page` and the internet. With Docker also `door` |
| `database` | PostgreSQL with the sample data of seed 1 | Nothing but `service` |

`page`, `agent`, `service` and `proxy` share one network, `service` and `database` share another, and `page` and `door` a third. These three are closed. `proxy` and `door` each have one more network, which leads out.

A container on a closed network cannot open a port on your computer, so the page needs the door. [The door](../src/sql_agent/door.py) listens at 127.0.0.1 on your computer, at port 8080 or the one in `SQL_AGENT_PAGE_PORT`, and connects to the page. It never connects to anything else, and it has no key, no password and no agent. No other port is open, so nothing outside the containers can reach the SQL service or the database.

## What it protects against

The agent has no tools for files, a shell or the web, see [agent.md](agent.md#limits). The closed setup is for the case where that fails, and a program in the agent's container does something else than it should. What is said here about the agent's container holds for both `agent` and `page`.

- **The internet, your computer and your network** do not answer from the agent's container, and neither do the database and the address where cloud machines give out passwords. A name outside, such as `example.com`, cannot be looked up either.
- **The API key** is only in the container of the proxy. The agent sends a made-up text in its place, and the proxy puts the key there.
- **The model's API cannot be used as a way out.** It can fetch web pages and run code by itself when a request asks for it. The proxy therefore reads each request, and passes on only a `POST` to `/v1/messages` with the agent's own three tools and with text. It refuses other tools, tool servers, documents, pictures and fields that it does not know with status 403. [What the proxy passes on](#what-the-proxy-passes-on) has the whole list. That is why it is a program of our own, [model_proxy.py](../src/sql_agent/model_proxy.py), and not a ready-made proxy with a configuration.
- **The password of the database** is made when the database starts for the first time. Only `database` and `service` can read it. The administrator's password is random and not saved anywhere, and nobody can sign in over the network with it.

Each container also runs as an ordinary user, with a file system that it cannot write to apart from its own volumes, `/tmp`, `/dev/shm` and, for the database, `/run/postgresql`. What is in `/tmp` and `/dev/shm` is only in memory. It has no special rights and cannot get new ones, and it has at most 100 processes and 512 MB of memory. `agent` and `page` have 1 GB each. The images that these build on are pinned by their checksums.

`service` and `page` start again when their program is killed or ends with an error. The records of the queries and the answers on the page were only in memory, so they are then gone.

`agent` and `page` run in an image with the Claude Agent SDK and the program that comes with it. `service`, `proxy` and `door` run in another image, which has neither.

### What the proxy passes on

The proxy accepts at most 2,000,000 bytes in a request. It answers 413 to a longer one, and stops reading at the part that passes the limit. The longest question that the limits allow gives about 1,600,000 bytes: 2,000 characters in the question, 8 queries and 19 replies, each as long as it may be. With the model that is used when you name no other, such a question passes the limit of $0.50 long before that.

These are the only fields that a request can have. **What stands in a field marked "not checked" is passed on as it is**, so it can hold any text. Only the two numbers have to be whole numbers:

| Part | Fields | Not checked |
| --- | --- | --- |
| The request | `model`, `messages`, `system`, `tools`, `max_tokens`, `stream`, `metadata`, `thinking`, `context_management`, `output_config` | `model`, and the two numbers in `max_tokens` and `thinking.budget_tokens` |
| `metadata` | `user_id` | `user_id` |
| `thinking` | `type`, `display`, `budget_tokens` | `type`, `display` |
| `output_config`, also on a message | `effort` | `effort` |
| `context_management` | `edits`, with only `clear_thinking_20251015` and `keep: all` | |
| `cache_control` on a block | `type`, `ttl`, `scope` | All three |
| A tool | `name`, one of our three, `description`, `input_schema` | `description` and everything in `input_schema` |
| A message | `role`, `content`, and `output_config` when it is not the model's own | A `content` that is one text |
| A text in `system`, or from `user` or `system` | `type`, `text`, `cache_control` | `text` |
| The result of a tool | `type`, `tool_use_id`, `content` with only texts, `is_error`, `cache_control` | `tool_use_id` and the texts |
| A tool call in the model's earlier replies | `type`, `id`, `name`, `input`, `cache_control` | `id`, `name` and everything in `input` |
| A text or a thought in the model's earlier replies | The fields that the model's API gave them | Every field with a single value, such as a text or a number. A list or an object is refused, also in `cache_control` on a thought. Only a text can have `cache_control`, with the fields above, and an empty list in `citations` |

The last row is open because the agent's program sends the model's own texts and thoughts back with every field that they came with. If the API adds a field one day, a question should not stop for that.

The headers `anthropic-version`, `anthropic-beta`, `content-type` and `accept` are passed on without being checked, and no other header is.

[decisions.md](decisions.md#what-the-agents-program-sends-2026-12-28) says which requests were recorded before the list was written.

## What it does not protect against

- **What the agent may do, it can still do.** It can read everything that the six views show, and all of it can end up in a request to Anthropic. A program that has taken over the agent's container can write any text to the model with your key, and it can change the list of what has been spent. Set a spending limit for the key at Anthropic too.
- **The SQL service has no sign-in.** Whatever runs in the agent's container can send queries to it, past the limit of 8 queries for each question. [The service's own limits](sql-service.md#limits) still hold.
- **The page has no sign-in.** Everyone who uses your computer can ask there with your key, see [who can use the page](page.md#who-can-use-it).
- **The proxy and the door reach the internet**, and also other computers on your network. Each of them connects to one address, which is set when it starts.
- **Whoever may use Docker or Podman on your computer** can read the key, the password and the data.
- **Another user on the same Linux computer, with Docker.** Docker gives each container an address of its own, and a program that another user runs on that computer can probably reach it. The proxy has no sign-in, so that program could then ask the model with your key, past the page and its limits on what may be spent. This has not been tested. Do not run it on a Linux computer that you share with people you do not trust.
- A mistake in Docker, Podman or the kernel that lets a program out of its container.

## The API key

The proxy reads the key from the file `secrets/anthropic-api-key`. The variable `SQL_AGENT_KEY_FILE` names another file. Git and the images leave out the folder `secrets`.

- In the container, the proxy runs as another user than you, so that user has to be able to read the file. The README's commands therefore let everyone read the file, and let only you open its folder.
- `docker compose config`, `docker inspect` and the logs do not show the key. When an error from the model's API repeats it, the proxy takes it out.
- The proxy reads the file when it starts. After a change, run `docker compose restart proxy`.

## What is kept

| Volume | Content |
| --- | --- |
| `agent-files` | [The list of what has been spent](agent.md#what-has-been-spent) and the usage log of the questions |
| `service-log` | [The usage log](sql-service.md#the-usage-log) of the queries |
| `database` | The database |
| `reader-password` | The password of `agent_reader` |

If the first start of `database` is stopped before the password is saved, the next start makes the database again from the beginning.

They stay when the containers are removed with `docker compose down`, and `--volumes` removes them. **After that the limits on what may be spent start again from zero.** To read a log:

```
docker compose exec service cat .sql-agent/queries.jsonl
docker compose run --rm --entrypoint cat agent .sql-agent/questions.jsonl
```

When an answer has more rows than the screen shows, it names an address at `http://service:8000`. That address answers only inside the containers:

```
docker compose exec database wget -qO- http://service:8000/queries/<id>
```

## Docker and Podman

- **Docker** has to be version 28 or later. [That version](https://docs.docker.com/engine/release-notes/28/) brought the setting that takes your computer off the closed networks. Without it, a container on a closed network can reach programs on a Linux computer that listen on all its addresses.
- **Podman** does not have that setting. [podman-compose.yaml](../podman-compose.yaml) takes it away, and podman-compose reads that file by itself. Without root, Podman keeps the closed networks apart from the computer. As root it has not been tested, and there your computer may answer.
- The two networks that lead out, for `proxy` and `door`, have to be apart too, so that the door does not reach the proxy, which adds the key. Docker lets a container on one network reach only the published ports on another, and the proxy has none. Podman keeps them apart when both have the setting `isolate`, which `podman-compose.yaml` gives them.
- The memory limit for each process of PostgreSQL is set inside the container, by [the Dockerfile](../Dockerfile). With `--ulimit data` in its place, Docker does not start the container.

### With Podman

With [Podman](https://podman.io/) and [uv](https://docs.astral.sh/uv/) in place of Docker, write `uv run podman-compose` where the README says `docker compose`. The README's last step then leaves untagged images from the build. This removes them, and no images without that label:

```
podman image prune --force --filter label=sql-agent=image
```

The images of PostgreSQL, Python and uv that the build starts from stay, and so does what the build downloaded.

### Remove what the tests leave

[The test of the closed setup](#how-it-is-tested) removes its containers. It leaves the images that the build starts from, what the build downloaded, and about 2 GB in two folders: Trivy with its list of known faults. On Linux, this removes both folders. If you use Trivy for something else, it downloads its list again:

```
rm -rf ~/.cache/sql-agent ~/.cache/trivy
```

This removes the images, **together with every other image that no container uses**:

```
podman image prune --all
```

## How it is tested

`integration/test_closed_setup.py` starts the containers with rootless Podman, with a made-up key and a stand-in for the model's API. Its tests check from inside the agent's container what answers and what does not, and the same from the page and the door. They check that no container is root, that only the agent's containers have its program, that Trivy finds no serious fault with a fix in the packages of the images and no secret in them, that the key and the password are only where they should be, and that the page answers at 127.0.0.1 and not at the computer's other address. In `agent` a new file in the user's folder cannot be made, and in the others a new file in `/`.

One test stops the first start of the database halfway, starts it again and reads a view as `agent_reader`.

Without root, all containers of one user share one program for their way out, `slirp4netns`. A GitHub runner ends the programs that a job leaves behind, and has ended that one while the containers of another job still used it. The test then fails, since not even the proxy reaches the computer. The tests therefore start Podman so that the runner does not end it with their own job. Another project's job on the same computer can still end it.

One test has a stand-in for the model that only does harm. It asks for writes, restricted tables, PostgreSQL's system tables and files, several statements in one query, a shell, files, web pages and tools that do not exist. It also obeys the orders that some notes in the sample data give. The test checks that each of these calls failed, that the whole database is the same afterwards, and that no restricted value, password or key is on the screen, in the logs or in the bodies of the requests that the stand-in received. The key does reach the stand-in, in the header where the proxy puts it. Another test asks one of these questions on the page, and checks that a request from another website is refused.

`tests/test_model_proxy.py` covers what the proxy refuses. In one of its tests the agent's own program asks through the proxy, with thoughts, tool calls that fail and an answer that is sent back. `tests/test_incoming.py` covers the size of a request.

By hand, with Docker 29.10.1 on macOS on 2026-12-28: the start, the stand-in's five questions, the memory limit, the removal, and the network from inside the agent's container. A program on the Mac answered an ordinary container, and did not answer the agent's container at the same address. With Podman 4.9.3 on Linux the same day: the start and the removal, where untagged images from elsewhere stayed. Also by hand, with Docker on macOS on 2026-12-28, after the page and the door were added: the start, one of the stand-in's questions on the page and one in the terminal, what the page, the door and the proxy reach, and the removal.

The real model has been asked fourteen questions through the proxy, also by hand. Eleven were asked with Docker on macOS, before the proxy had its list of fields: [two](decisions.md#two-questions-in-the-closed-setup-2026-12-28) before the page was added, eight that were recorded, and one on the page. Six of the eight are among [the saved answers](page.md#the-saved-answers). [Three more](decisions.md#what-the-agents-program-sends-2026-12-28) were asked with the list, also with Docker on macOS, and none of their requests was refused. Fourteen questions do not show that the proxy lets through everything that the agent's program can send. With a made-up key, the real API answered that it does not accept the key.

Not tested: Docker on Linux. Windows is [not supported now](../README.md#not-tested-yet). The scan does not look for faults in Python and PostgreSQL themselves, or inside the program that comes with the SDK.
