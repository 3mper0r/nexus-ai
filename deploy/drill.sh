#!/usr/bin/env bash
# Backup and restore drill in an ISOLATED deployment (M6, amendment A.6).
#
#   deploy/drill.sh            # needs the images: make deploy-build
#
# Uses its own Compose project ("nexus-drill"), its own generated env file and its own
# volumes; it never touches the development database or another deployment.
#   1. start the drill stack; seed two users, two ingested documents, conversations;
#   2. fingerprint the data (row counts, digests of documents and chunks incl. vectors);
#   3. back up; DESTROY the drill volumes; start a fresh empty stack;
#   4. restore; fingerprint again; the fingerprints must be identical;
#      ownership (nexus_owner) and the API role's grants are re-established (ADR 0040);
#   5. a damaged backup (truncated, with a matching checksum) must fail to restore and
#      leave the data and the running services unchanged (audit F4);
#   6. remove the drill stack and its volumes (DRILL_KEEP=1 keeps them).
set -euo pipefail
cd "$(dirname "$0")"
export COMPOSE_PROJECT_NAME=nexus-drill
export NEXUS_ENV_FILE=.env.drill
export NEXUS_VERSION="${NEXUS_VERSION:-local}"
export NEXUS_DB_ENV_FILE="$NEXUS_ENV_FILE.db"
compose=(docker compose --env-file "$NEXUS_ENV_FILE" --env-file "$NEXUS_DB_ENV_FILE" -p "$COMPOSE_PROJECT_NAME")

if [[ ! -f "$NEXUS_ENV_FILE" ]]; then
  # Settings and generated database credentials, exactly as make deploy-init makes them.
  ./init-env.sh >/dev/null
  sed -i "s|^HTTP_PORT=.*|HTTP_PORT=18080|; s|^HTTPS_PORT=.*|HTTPS_PORT=18443|" "$NEXUS_ENV_FILE"
  # Its own subnet, so it can run next to another deployment on this host.
  printf 'APP_SUBNET=172.30.21.0/24\nWEB_IP=172.30.21.10\n' >> "$NEXUS_ENV_FILE"
fi

fingerprint() {
  "${compose[@]}" exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tA -c "
    SELECT json_build_object(
      '"'"'users'"'"', (SELECT count(*) FROM users),
      '"'"'documents'"'"', (SELECT count(*) FROM documents),
      '"'"'chunks'"'"', (SELECT count(*) FROM chunks),
      '"'"'conversations'"'"', (SELECT count(*) FROM conversations),
      '"'"'documents_digest'"'"', (SELECT md5(string_agg(id::text || owner_id::text || sha256 || status, '"'"','"'"' ORDER BY id)) FROM documents),
      '"'"'chunks_digest'"'"', (SELECT md5(string_agg(id::text || md5(text) || md5(embedding::text), '"'"','"'"' ORDER BY id)) FROM chunks),
      '"'"'revision'"'"', (SELECT version_num FROM alembic_version))"'
}

cleanup() {
  if [[ "${DRILL_KEEP:-0}" != 1 ]]; then
    "${compose[@]}" down -v --remove-orphans >/dev/null 2>&1 || true
    rm -f -- "$NEXUS_ENV_FILE" "$NEXUS_DB_ENV_FILE"
    rm -f -- backups/nexus-nexus-drill-*.dump backups/nexus-nexus-drill-*.dump.sha256 \
      backups/drill-damaged.dump backups/drill-damaged.dump.sha256
  fi
}
trap cleanup EXIT

echo "== 1. drill stack up"
"${compose[@]}" up -d --wait --no-build >/dev/null 2>&1

echo "== seed: accounts with nexus-admin (sign-up is closed), data through the API"
for who in drill-a drill-b; do
  echo "drill passphrase for testing 42" | "${compose[@]}" exec -T api nexus-admin create-user --email "$who@example.com" --password-stdin >/dev/null
done
pdf_b64="$("${compose[@]}" exec -T api python -c "
import base64, sys
from nexus_api.evaluation.pdf import make_pdf
sys.stdout.write(base64.b64encode(make_pdf([['Drill page one: records are kept for three years.'], ['Drill page two: backups run nightly.']])).decode())
")"
"${compose[@]}" exec -T -e PDF_B64="$pdf_b64" web node -e '
const api = "http://api:8000/api/v1";
const pdf = Buffer.from(process.env.PDF_B64, "base64");
async function json(r) { if (!r.ok) throw new Error(`${r.status} ${await r.text()}`); return r.status === 204 ? null : r.json(); }
(async () => {
  for (const who of ["drill-a", "drill-b"]) {
    const email = `${who}@example.com`;
    const s = await json(await fetch(`${api}/auth/login`, { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ email, password: "drill passphrase for testing 42" }) }));
    const h = { Authorization: `Bearer ${s.session_token}`, "X-CSRF-Token": s.csrf_token };
    const form = new FormData();
    form.set("file", new Blob([pdf], { type: "application/pdf" }), `${who}.pdf`);
    const doc = await json(await fetch(`${api}/documents`, { method: "POST", headers: h, body: form }));
    for (let i = 0; i < 100; i++) {
      const d = await json(await fetch(`${api}/documents/${doc.id}`, { headers: h }));
      if (d.status === "ready") break;
      if (d.status === "failed") throw new Error("ingestion failed");
      await new Promise((r) => setTimeout(r, 200));
    }
    await json(await fetch(`${api}/conversations`, { method: "POST", headers: { ...h, "Content-Type": "application/json" }, body: "{}" }));
  }
  console.log("seeded");
})().catch((e) => { console.error(e.message); process.exit(1); });
'

echo "== 2. fingerprint before"
before="$(fingerprint)"
echo "$before"

echo "== 3. back up, destroy, start empty"
file="$(./backup.sh)"
echo "backup: $file ($(du -h "$file" | cut -f1))"
"${compose[@]}" down -v >/dev/null 2>&1
"${compose[@]}" up -d --wait --no-build >/dev/null 2>&1
echo "empty after destroy: $(fingerprint)"

echo "== 4. restore and compare"
RESTORE_CONFIRM=nexus-drill ./restore.sh "$file" >/dev/null 2>&1
after="$(fingerprint)"
echo "$after"
if [[ "$before" != "$after" ]]; then
  echo "DRILL FAILED: fingerprints differ" >&2
  exit 1
fi
echo "restored data is identical"
# Ownership and privileges after a restore (ADR 0040): the dump carries none; db-init
# hands everything to nexus_owner and grants nexus_app its rows again.
privileges="$("${compose[@]}" exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tAc "
  SELECT (SELECT count(*) FROM pg_tables WHERE schemaname = '"'"'public'"'"' AND tableowner <> '"'"'nexus_owner'"'"')
    || '"'"' '"'"' || has_table_privilege('"'"'nexus_app'"'"', '"'"'documents'"'"', '"'"'INSERT'"'"')
    || '"'"' '"'"' || has_table_privilege('"'"'nexus_app'"'"', '"'"'alembic_version'"'"', '"'"'SELECT'"'"')"')"
if [[ "$privileges" != "0 true false" ]]; then
  echo "DRILL FAILED: ownership or grants after restore: '$privileges'" >&2
  exit 1
fi
echo "drill-c passphrase for testing 42" | "${compose[@]}" exec -T api nexus-admin create-user --email drill-c@example.com --password-stdin >/dev/null \
  || { echo "DRILL FAILED: the API role cannot write after the restore" >&2; exit 1; }
echo "ownership and grants re-established; the API role writes again"
before="$(fingerprint)" # the new account is part of the data from here on

echo "== 5. a damaged backup must change nothing"
head -c 4000 "$file" > backups/drill-damaged.dump
(cd backups && sha256sum drill-damaged.dump > drill-damaged.dump.sha256)
if RESTORE_CONFIRM=nexus-drill ./restore.sh backups/drill-damaged.dump >/dev/null 2>&1; then
  echo "DRILL FAILED: a truncated backup restored" >&2
  exit 1
fi
unchanged="$(fingerprint)"
healthy="$("${compose[@]}" ps --format '{{.Service}}={{.Health}}' | grep -c '=healthy')"
if [[ "$unchanged" != "$before" || "$healthy" != 4 ]]; then
  echo "DRILL FAILED: the failed restore changed data or left services down ($healthy healthy)" >&2
  exit 1
fi
echo "DRILL PASSED: restored data is identical; a damaged backup changed nothing"
