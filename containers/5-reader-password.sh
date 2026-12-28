#!/bin/sh
set -eu
password=$(cat /proc/sys/kernel/random/uuid)
echo "ALTER ROLE agent_reader PASSWORD '$password'" |
    psql --set ON_ERROR_STOP=1 --quiet --username "$POSTGRES_USER" --dbname "$POSTGRES_DB"
printf %s "$password" > /reader-password/password
