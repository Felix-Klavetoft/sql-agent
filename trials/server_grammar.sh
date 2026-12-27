#!/usr/bin/env bash
set -euo pipefail

engine=${1:?usage: python -m trials.query_rules --queries | server_grammar.sh <podman or docker> [<PostgreSQL version>]}
image=docker.io/library/postgres:${2:-18.7}
container=$("$engine" run --rm --detach --network none --env POSTGRES_HOST_AUTH_METHOD=trust "$image")
trap '"$engine" rm --force "$container" > /dev/null' EXIT

run_sql() {
	"$engine" exec "$container" psql --username postgres --host 127.0.0.1 --no-psqlrc --tuples-only --no-align "$@" < /dev/null
}

for _ in {1..60}; do
	if run_sql --command 'SELECT 1' > /dev/null 2>&1; then
		break
	fi
	sleep 0.5
done
version=$(run_sql --command 'SHOW server_version')
echo "PostgreSQL $version"

count=0
different=0
while IFS= read -r -d '' parser && IFS= read -r -d '' sql; do
	errors=$(run_sql --set VERBOSITY=sqlstate --command BEGIN --command 'SELECT 1/0' --command "$sql" 2>&1 > /dev/null || true)
	if [ "${errors%%$'\n'*}" != 'ERROR:  22012' ]; then
		echo "the transaction did not fail first: $errors"
		exit 1
	fi
	server=accepted
	if [[ "$errors" == *42601* ]]; then
		server=rejected
	fi
	count=$((count + 1))
	if [ "$server" != "$parser" ]; then
		different=$((different + 1))
		echo "the server $server and the parser $parser: $sql"
	fi
done
echo "$count queries, $different with another answer than the parser's grammar"

echo 'A function written as a column, on a view with the columns id and amount:'
run_sql --quiet --command 'CREATE SCHEMA reporting' --command 'CREATE VIEW reporting.revenue AS SELECT 1 AS id, 2 AS amount' --command 'SELECT r.row_to_json FROM reporting.revenue r'
[ "$count" -gt 0 ] && [ "$different" -eq 0 ]
