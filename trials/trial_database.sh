#!/usr/bin/env bash
set -euo pipefail

engine=${1:?usage: trial_database.sh <podman or docker> <command> [argument...]}
shift
folder=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
password=$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n')
container=$("$engine" run --rm --detach --memory 512m --publish 127.0.0.1:15432:5432 --env POSTGRES_DB=wholesaler --env "POSTGRES_PASSWORD=$password" docker.io/library/postgres:18.7-alpine@sha256:8b91ad9fee480dd9c050dd82285299bd6922db2a7cf19afb00fdb936ec561ce5)
trap '"$engine" rm --force "$container" > /dev/null' EXIT

for _ in {1..120}; do
	if "$engine" exec "$container" pg_isready --quiet --host 127.0.0.1; then
		break
	fi
	sleep 0.5
done
"$engine" exec --interactive "$container" psql --username postgres --dbname wholesaler --no-psqlrc --quiet --set ON_ERROR_STOP=1 < "$folder/wholesaler.sql"
echo 'the trial database answers on 127.0.0.1:15432'

"$@"
