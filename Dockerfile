FROM ghcr.io/astral-sh/uv:0.13.10@sha256:a3ea1357342c1a4bf9a0c53a3deb1b55379aefa037338d8113d5771efa01774f AS uv

FROM docker.io/library/python:3.15.3-slim-trixie@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a AS build
LABEL sql-agent=image
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock README.md LICENSE ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-default-groups --no-install-project
COPY src src
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-default-groups --no-editable
RUN .venv/bin/python -m sql_agent.sample_data --seed 1 > sample-data.sql

FROM build AS build-agent
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-dev --no-editable

FROM docker.io/library/python:3.15.3-slim-trixie@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a AS base
LABEL sql-agent=image
RUN pip uninstall --yes --root-user-action=ignore pip
RUN useradd --create-home sql-agent && install --directory --owner=sql-agent --mode=700 /home/sql-agent/.sql-agent
ENV PATH=/app/.venv/bin:$PATH
USER sql-agent
WORKDIR /home/sql-agent

FROM base AS agent
COPY --from=build-agent /app/.venv /app/.venv

FROM base AS programs
LABEL org.opencontainers.image.source=https://github.com/Felix-Klavetoft/sql-agent
LABEL org.opencontainers.image.licenses=GPL-3.0-or-later
COPY --from=build /app/.venv /app/.venv

FROM docker.io/library/postgres:18.7-alpine@sha256:8b91ad9fee480dd9c050dd82285299bd6922db2a7cf19afb00fdb936ec561ce5 AS database
LABEL sql-agent=image
LABEL org.opencontainers.image.source=https://github.com/Felix-Klavetoft/sql-agent
LABEL org.opencontainers.image.licenses="GPL-3.0-or-later AND PostgreSQL"
RUN apk upgrade --no-cache && rm /usr/local/bin/gosu
RUN install -d -o postgres /reader-password
COPY database containers/5-reader-password.sh /docker-entrypoint-initdb.d/
COPY LICENSE /usr/share/licenses/sql-agent/LICENSE
COPY --from=build /app/sample-data.sql /docker-entrypoint-initdb.d/4-sample-data.sql
USER postgres
ENTRYPOINT ["sh", "-c", "[ -s /reader-password/password ] || rm -rf \"$PGDATA\"; ulimit -d 65536 && exec docker-entrypoint.sh \"$@\"", "sh"]
CMD ["postgres"]
