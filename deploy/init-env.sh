#!/usr/bin/env bash
# Create the deployment's configuration from the templates (M6; ADR 0040):
#   deploy/.env     application and deployment settings (from .env.production.example)
#   deploy/.env.db  database credentials, every password generated (from .env.db.example)
# Never overwrites an existing file and never prints a secret.
#   NEXUS_ENV_FILE=.env.x deploy/init-env.sh     # another deployment: .env.x and .env.x.db
set -euo pipefail
cd "$(dirname "$0")"
env_file="${NEXUS_ENV_FILE:-.env}"
db_env_file="${NEXUS_DB_ENV_FILE:-$env_file.db}"
for f in "$env_file" "$db_env_file"; do
  if [[ -e "$f" ]]; then
    echo "deploy/$f already exists; not touching it." >&2
    exit 1
  fi
done
umask 077
generate() { python3 -c 'import secrets; print(secrets.token_urlsafe(32))'; }
cp .env.production.example "$env_file"
if [[ -n "${NEXUS_DOMAIN:-}" && "${NEXUS_DOMAIN}" != "localhost" ]]; then
  sed -i "s|^NEXUS_DOMAIN=.*|NEXUS_DOMAIN=${NEXUS_DOMAIN}|; s|^HSTS_MAX_AGE=.*|HSTS_MAX_AGE=31536000|" "$env_file"
fi
sed "s|^POSTGRES_PASSWORD=__GENERATED__$|POSTGRES_PASSWORD=$(generate)|; \
     s|^NEXUS_OWNER_PASSWORD=__GENERATED__$|NEXUS_OWNER_PASSWORD=$(generate)|; \
     s|^NEXUS_APP_PASSWORD=__GENERATED__$|NEXUS_APP_PASSWORD=$(generate)|" .env.db.example > "$db_env_file"
echo "deploy/$env_file and deploy/$db_env_file created (mode 600)."
echo "Review NEXUS_DOMAIN, ACME_EMAIL and REGISTRATION_ENABLED in deploy/$env_file."
