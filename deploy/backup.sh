#!/usr/bin/env bash
# Back up the NEXUS database (M6, ADR 0036): pg_dump custom format, from inside the
# database container, to deploy/backups/ with a SHA-256 file and retention.
#
#   deploy/backup.sh                       # project nexus-prod, env deploy/.env
#   COMPOSE_PROJECT_NAME=x NEXUS_ENV_FILE=.env.x deploy/backup.sh
#
# Everything a user stored lives in PostgreSQL (documents, chunks, conversations,
# accounts); there is no separate file store. Prints the path of the new backup.
set -euo pipefail
cd "$(dirname "$0")"
env_file="${NEXUS_ENV_FILE:-.env}"
project="${COMPOSE_PROJECT_NAME:-nexus-prod}"
out="${BACKUP_DIR:-backups}"
keep="${BACKUP_KEEP:-14}"
export NEXUS_ENV_FILE="$env_file"
db_env_file="${NEXUS_DB_ENV_FILE:-$env_file.db}"
export NEXUS_DB_ENV_FILE="$db_env_file"
compose=(docker compose --env-file "$env_file" --env-file "$db_env_file" -p "$project")

mkdir -p "$out" && chmod 700 "$out"
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
file="$out/nexus-$project-$stamp.dump"
umask 077
# A failed or interrupted dump never leaves a file that looks like a backup (audit F7).
trap 'rm -f -- "$file.partial"' EXIT
"${compose[@]}" exec -T postgres sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --format=custom --compress=6' > "$file.partial"
[[ -s "$file.partial" ]] || { echo "backup failed: empty dump" >&2; rm -f "$file.partial"; exit 1; }
mv "$file.partial" "$file"
(cd "$out" && sha256sum "$(basename "$file")" > "$(basename "$file").sha256")

# Retention: keep the newest $keep backups of this project.
mapfile -t old < <(ls -1t "$out"/nexus-"$project"-*.dump 2>/dev/null | tail -n +"$((keep + 1))")
for f in "${old[@]}"; do rm -f -- "$f" "$f.sha256"; done
echo "$file"
