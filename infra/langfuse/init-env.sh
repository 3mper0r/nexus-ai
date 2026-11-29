#!/usr/bin/env sh
# Generates infra/langfuse/.env with random secrets and project API keys (once).
# The file is git-ignored. Copy LANGFUSE_PUBLIC_KEY/LANGFUSE_SECRET_KEY into the root
# .env (with TRACING_ENABLED=true) to send traces to this instance.
set -eu
target="$(dirname "$0")/.env"
if [ -f "$target" ]; then echo "$target exists; not overwriting."; exit 0; fi
r() { openssl rand -hex "$1"; }
umask 077
cat > "$target" <<ENV
LF_POSTGRES_PASSWORD=$(r 16)
LF_CLICKHOUSE_PASSWORD=$(r 16)
LF_MINIO_PASSWORD=$(r 16)
LF_REDIS_PASSWORD=$(r 16)
LF_SALT=$(r 16)
LF_ENCRYPTION_KEY=$(r 32)
LF_NEXTAUTH_SECRET=$(r 32)
LF_ADMIN_PASSWORD=$(r 12)
LANGFUSE_PUBLIC_KEY=pk-lf-$(r 12)
LANGFUSE_SECRET_KEY=sk-lf-$(r 16)
ENV
echo "Wrote $target (admin@nexus.local; password in LF_ADMIN_PASSWORD)."
