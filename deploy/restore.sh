#!/usr/bin/env bash
# Restore a NEXUS database backup (M6, ADR 0036). Replaces the database of the target
# deployment, but only once the backup has restored completely (M6 audit F4).
#
#   deploy/restore.sh deploy/backups/nexus-nexus-prod-20261130T120000Z.dump
#   RESTORE_CONFIRM=nexus-prod deploy/restore.sh <file>     # non-interactive
#   RESTORE_ALLOW_UNVERIFIED=1 ...                          # a backup without .sha256
#
# 1. Checks: the file exists, its SHA-256 file matches (required), it is a pg_dump
#    archive, and the target deployment's database is running.
# 2. Confirmation: type the Compose project name.
# 3. Stops caddy, web and api; restores into a scratch database "<db>_restore" in one
#    transaction. If that fails, the scratch database is dropped, the services start
#    again on the UNCHANGED data, and the script exits 1.
# 4. Swaps: the current database becomes "<db>_pre_restore" (kept for undo; the one
#    from an earlier restore is replaced), the restored one takes its name.
# 5. Re-applies roles, ownership and grants (db-init; the dump carries none), migrates
#    (a backup may be older than the code) and starts everything.
# Undo a restore: see docs/deployment.md (Restore).
set -euo pipefail
file="${1:?usage: restore.sh <backup.dump>}"
file="$(cd "$(dirname "$file")" && pwd)/$(basename "$file")" # before changing directory
cd "$(dirname "$0")"
env_file="${NEXUS_ENV_FILE:-.env}"
project="${COMPOSE_PROJECT_NAME:-nexus-prod}"
export NEXUS_ENV_FILE="$env_file"
db_env_file="${NEXUS_DB_ENV_FILE:-$env_file.db}"
export NEXUS_DB_ENV_FILE="$db_env_file"
compose=(docker compose --env-file "$env_file" --env-file "$db_env_file" -p "$project")
fail() { echo "restore: $*" >&2; exit 1; }

[[ -f "$file" ]] || fail "no such file: $file"
if [[ -f "$file.sha256" ]]; then
  (cd "$(dirname "$file")" && sha256sum -c --status "$(basename "$file").sha256") \
    || fail "checksum mismatch: refusing to restore $file"
elif [[ "${RESTORE_ALLOW_UNVERIFIED:-0}" == 1 ]]; then
  echo "warning: restoring $file without a checksum (RESTORE_ALLOW_UNVERIFIED=1)" >&2
else
  fail "no checksum file $file.sha256 (set RESTORE_ALLOW_UNVERIFIED=1 to restore anyway)"
fi
[[ "$(head -c 5 "$file")" == "PGDMP" ]] || fail "$file is not a pg_dump custom-format archive"
[[ "$("${compose[@]}" ps --status running --services 2>/dev/null | grep -cx postgres)" == 1 ]] \
  || fail "the database of project '$project' is not running (make deploy-up first)"

confirm="${RESTORE_CONFIRM:-}"
if [[ -z "$confirm" ]]; then
  read -r -p "This replaces the database of project '$project'. Type the project name: " confirm
fi
[[ "$confirm" == "$project" ]] || fail "not confirmed; nothing changed"

psql_admin() {
  "${compose[@]}" exec -T postgres sh -c "psql -v ON_ERROR_STOP=1 -q -U \"\$POSTGRES_USER\" -d postgres $1"
}

echo "stopping caddy, web and api"
"${compose[@]}" stop caddy web api >/dev/null
psql_admin '-c "DROP DATABASE IF EXISTS \"${POSTGRES_DB}_restore\" WITH (FORCE)" -c "CREATE DATABASE \"${POSTGRES_DB}_restore\""'
echo "restoring into the scratch database"
if ! "${compose[@]}" exec -T postgres sh -c \
    'pg_restore -U "$POSTGRES_USER" -d "${POSTGRES_DB}_restore" --no-owner --no-privileges --exit-on-error --single-transaction' < "$file"; then
  psql_admin '-c "DROP DATABASE IF EXISTS \"${POSTGRES_DB}_restore\" WITH (FORCE)"' || true
  "${compose[@]}" up -d --wait --no-build >/dev/null 2>&1 || true
  fail "the backup did not restore; the current database is unchanged and the services were started again"
fi
echo "swapping databases (previous one kept as <db>_pre_restore)"
psql_admin '-c "DROP DATABASE IF EXISTS \"${POSTGRES_DB}_pre_restore\" WITH (FORCE)" -c "ALTER DATABASE \"${POSTGRES_DB}\" RENAME TO \"${POSTGRES_DB}_pre_restore\"" -c "ALTER DATABASE \"${POSTGRES_DB}_restore\" RENAME TO \"${POSTGRES_DB}\""'
# Ownership and grants come from db-init, never from the dump (ADR 0040): restored
# objects belong to the administrator until db-init hands them to the owner role.
"${compose[@]}" run --rm db-init
"${compose[@]}" run --rm migrate
"${compose[@]}" up -d --wait --no-build
echo "restored $file into project $project"
