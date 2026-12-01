#!/usr/bin/env bash
# Checks before `make deploy-up` (M6; ADR 0040). The services validate their own
# configuration and refuse unsafe values at startup; this catches what Compose would not.
set -euo pipefail
cd "$(dirname "$0")"
env_file="${NEXUS_ENV_FILE:-.env}"
db_env_file="${NEXUS_DB_ENV_FILE:-$env_file.db}"
fail() { echo "preflight: $*" >&2; exit 1; }

# Docker Engine 28+ drops routed traffic from other hosts to unpublished container ports;
# older engines let a LAN neighbour reach the API and database directly (M6 audit F1).
engine="$(docker version --format '{{.Server.Version}}' 2>/dev/null || echo 0)"
(( ${engine%%.*} >= 28 )) || fail "Docker Engine $engine is too old: 28 or newer is required (unpublished ports)"

for f in "$env_file" "$db_env_file"; do
  [[ -f "$f" ]] || fail "deploy/$f is missing: run make deploy-init"
done
value() { grep -E "^$1=" "$2" | tail -1 | cut -d= -f2-; }

# deploy/.env is handed to the API and migration containers: no database credential may
# be in it, or the API would hold more than its runtime role (ADR 0040).
if grep -qE '^(POSTGRES_PASSWORD|POSTGRES_USER|NEXUS_OWNER_PASSWORD|NEXUS_APP_PASSWORD)=' "$env_file"; then
  fail "deploy/$env_file contains database credentials; they belong in deploy/$db_env_file only"
fi
if grep -q '__GENERATED__' "$db_env_file"; then
  fail "deploy/$db_env_file still holds template markers: run make deploy-init"
fi
admin="$(value POSTGRES_USER "$db_env_file")"
[[ "$admin" != nexus_owner && "$admin" != nexus_app && -n "$admin" ]] \
  || fail "POSTGRES_USER must be the administrator, not an application role"
passwords="$(for k in POSTGRES_PASSWORD NEXUS_OWNER_PASSWORD NEXUS_APP_PASSWORD; do value "$k" "$db_env_file"; done)"
[[ "$(sort -u <<< "$passwords" | grep -c .)" == 3 ]] \
  || fail "the administrator, owner and runtime passwords must be set and distinct"
[[ "$(stat -c '%a' "$db_env_file")" == 600 ]] || fail "deploy/$db_env_file must be mode 600 (chmod 600)"

domain="$(value NEXUS_DOMAIN "$env_file")"
if [[ -n "$domain" && "$domain" != localhost && -z "$(value ACME_EMAIL "$env_file")" ]]; then
  fail "ACME_EMAIL is required for a real domain (Let's Encrypt contact)"
fi
for image in "nexus-api:${NEXUS_VERSION:-local}" "nexus-web:${NEXUS_VERSION:-local}" "nexus-postgres:${NEXUS_VERSION:-local}" "nexus-caddy:${NEXUS_VERSION:-local}"; do
  docker image inspect "$image" >/dev/null 2>&1 || fail "image $image is missing: run make deploy-build"
done
echo "preflight ok"
