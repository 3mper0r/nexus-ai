#!/usr/bin/env bash
# Deployed-stack acceptance (M6, D10, amendments A.2-A.4, A.7; extended by the M6 audit).
# No API key, no paid calls.
#
#   deploy/acceptance.sh        # needs the images: make deploy-build
#
# Runs an ISOLATED throwaway deployment ("nexus-accept": own env file, volumes, subnet
# and ports 28080/28443) and checks:
#   * host: Docker Engine 28+ (blocks routed access to unpublished ports, audit F1);
#   * exposure: only caddy publishes ports; every address of api, web and postgres is
#     unreachable from another network (with a positive control proving the probe
#     works); postgres has no egress (with a positive control); the API reaches
#     api.anthropic.com (TLS handshake only);
#   * edge: HTTP -> HTTPS; a foreign Host header is not proxied;
#   * hardening: no capabilities (caddy: only NET_BIND_SERVICE), read-only root
#     filesystems, no setuid/setgid programs in our images;
#   * the embedding model loads with networking disabled;
#   * fail closed: second API process, WEB_CONCURRENCY=2, placeholder secret, insecure
#     web cookie setting, more than one web proxy hop;
#   * database roles (ADR 0040): each container holds only its credential; the API's
#     role (nexus_app) is refused 28 privileged operations; ownership and attributes;
#     db-init idempotent; later-migration tables granted; privileged credentials refused;
#   * resilience: a database restart -> the single-process lock is re-taken, readiness
#     recovers, a second process is still refused (audit F3);
#   * the browser suite (apps/web/e2e/deploy) through Caddy over HTTPS;
#   * scripted models (deploy/testing/scripted-models.yaml, the CI browser job's demo
#     models in the production API image): answers stream incrementally through the
#     whole chain and render under the CSP; a graceful stop mid-answer stores it as
#     cancelled, a crash mid-answer is marked interrupted at the next start, and both
#     keep their spend reservation.
# PLAYWRIGHT_CHANNEL=chrome uses the installed Chrome (where Playwright's Chromium is
# unavailable). ACCEPT_KEEP=1 keeps the stack afterwards.
set -euo pipefail
cd "$(dirname "$0")"
export COMPOSE_PROJECT_NAME=nexus-accept
export NEXUS_ENV_FILE=.env.accept
export NEXUS_VERSION="${NEXUS_VERSION:-local}"
export NEXUS_DB_ENV_FILE="$NEXUS_ENV_FILE.db"
compose=(docker compose --env-file "$NEXUS_ENV_FILE" --env-file "$NEXUS_DB_ENV_FILE" -p "$COMPOSE_PROJECT_NAME")
scripted=("${compose[@]}" -f compose.yaml -f testing/scripted-models.yaml)
PROBE=curlimages/curl:8.11.1@sha256:c1fe1679c34d9784c1b0d1e5f62ac0a79fca01fb6377cdd33e90473c6f9f9a69
PASSWORD="acceptance passphrase 7Lq"
failures=0
pass() { echo "  PASS $*"; }
fail() { echo "  FAIL $*"; failures=$((failures + 1)); }
sql() { "${compose[@]}" exec -T postgres sh -c "psql -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\" -tAc \"$1\""; }
wait_for() { # wait_for <seconds> <command...>
  local deadline=$((SECONDS + $1)); shift
  until "$@"; do (( SECONDS < deadline )) || return 1; sleep 1; done
}
readiness() {
  "${compose[@]}" exec -T api python -c "
import urllib.request as u
try:
    print(u.urlopen('http://127.0.0.1:8000/api/v1/health/ready', timeout=3).status)
except Exception as e:
    print(getattr(e, 'code', 0))" 2>/dev/null || echo 0
}

if [[ ! -f "$NEXUS_ENV_FILE" ]]; then
  # Settings and generated database credentials, exactly as make deploy-init makes them.
  ./init-env.sh >/dev/null
  sed -i "s|^HTTP_PORT=.*|HTTP_PORT=28080|; s|^HTTPS_PORT=.*|HTTPS_PORT=28443|" "$NEXUS_ENV_FILE"
  # Own subnet; a low per-IP limit so the forged-header test needs only a few attempts.
  printf 'APP_SUBNET=172.30.31.0/24\nWEB_IP=172.30.31.10\nLOGIN_MAX_FAILURES_PER_IP=3\nLOGIN_MAX_FAILURES_PER_ACCOUNT=100\n' >> "$NEXUS_ENV_FILE"
fi

cleanup() {
  docker rm -f nexus-accept-probe-target >/dev/null 2>&1 || true
  if [[ "${ACCEPT_KEEP:-0}" != 1 ]]; then
    "${compose[@]}" down -v --remove-orphans >/dev/null 2>&1 || true
    rm -f -- "$NEXUS_ENV_FILE" "$NEXUS_DB_ENV_FILE"
  fi
}
trap cleanup EXIT

echo "== host"
engine="$(docker version --format '{{.Server.Version}}')"
if (( ${engine%%.*} >= 28 )); then pass "Docker Engine $engine (28+)"; else fail "Docker Engine $engine is older than 28"; fi

echo "== stack"
"${compose[@]}" up -d --wait --no-build >/dev/null 2>&1 && pass "all services healthy" || { fail "stack did not become healthy"; exit 1; }

echo "== exposure (A.3)"
for service in postgres api web caddy; do
  bindings="$(docker inspect -f '{{range $p, $b := .NetworkSettings.Ports}}{{if $b}}{{$p}} {{end}}{{end}}' "nexus-accept-$service-1")"
  if [[ "$service" == caddy ]]; then
    [[ "$bindings" == *"443/tcp"* ]] && pass "caddy publishes 80/443 only ($bindings)" || fail "caddy bindings: $bindings"
  else
    [[ -z "$bindings" ]] && pass "$service publishes no port" || fail "$service publishes $bindings"
  fi
done
# Positive control: on the same network the probe reaches a throwaway target, so a
# failure to reach our services below is isolation, not a broken probe.
CADDY_IMAGE="$(sed -n 's/^ *image: \(caddy:[^ ]*\)$/\1/p' compose.yaml)"
docker run -d --rm --name nexus-accept-probe-target --network bridge "$CADDY_IMAGE" \
  caddy respond --listen :8080 ok >/dev/null
target_ip="$(docker inspect -f '{{.NetworkSettings.IPAddress}}' nexus-accept-probe-target)"
if wait_for 15 docker run --rm --network bridge "$PROBE" -s -m 3 -o /dev/null "http://$target_ip:8080/"; then
  pass "probe reaches a target on its own network (positive control)"
else
  fail "probe does not work: the exposure checks below would prove nothing"
fi
docker rm -f nexus-accept-probe-target >/dev/null
for target in api:8000 web:3000 postgres:5432; do
  service="${target%%:*}"; port="${target##*:}"
  for ip in $(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}' "nexus-accept-$service-1"); do
    if docker run --rm --network bridge "$PROBE" -s -m 3 -o /dev/null "http://$ip:$port/" >/dev/null 2>&1; then
      fail "$service $ip:$port reachable from another network"
    else
      pass "$service $ip:$port unreachable from another network"
    fi
  done
done
if "${compose[@]}" exec -T postgres bash -c 'timeout 5 bash -c "</dev/tcp/api/8000"' >/dev/null 2>&1; then
  pass "postgres reaches api:8000 on its own network (positive control)"
else
  fail "postgres probe does not work: the egress check below would prove nothing"
fi
if "${compose[@]}" exec -T postgres bash -c 'timeout 5 bash -c "</dev/tcp/1.1.1.1/443"' >/dev/null 2>&1; then
  fail "postgres has internet egress"
else
  pass "postgres has no egress"
fi
if "${compose[@]}" exec -T api python -c "
import socket, ssl
ctx = ssl.create_default_context()
with socket.create_connection(('api.anthropic.com', 443), timeout=8) as raw, ctx.wrap_socket(raw, server_hostname='api.anthropic.com'):
    pass
" >/dev/null 2>&1; then
  pass "api reaches api.anthropic.com:443 (TLS handshake only, no request)"
else
  fail "api cannot reach api.anthropic.com:443"
fi

echo "== edge"
[[ "$(curl -s -o /dev/null -w '%{http_code}' http://localhost:28080/login)" == 308 ]] \
  && pass "HTTP redirects to HTTPS (308)" || fail "no HTTP -> HTTPS redirect"
foreign="$(curl -sk -o /dev/null -w '%{http_code}:%{size_download}' -H 'Host: evil.example' https://localhost:28443/login)"
[[ "$foreign" == *":0" ]] && pass "a foreign Host header is not proxied ($foreign)" || fail "foreign Host proxied ($foreign)"

echo "== hardening (audit F8)"
for service in api web postgres caddy; do
  caps="$(docker exec "nexus-accept-$service-1" sh -c 'grep CapEff /proc/1/status' | awk '{print $2}')"
  want=0000000000000000; [[ "$service" == caddy ]] && want=0000000000000400 # NET_BIND_SERVICE
  [[ "$caps" == "$want" ]] && pass "$service capabilities $caps" || fail "$service capabilities $caps"
  if [[ "$service" != postgres ]]; then
    [[ "$(docker inspect -f '{{.HostConfig.ReadonlyRootfs}}' "nexus-accept-$service-1")" == true ]] \
      && pass "$service read-only root filesystem" || fail "$service root filesystem writable"
  fi
done
for image in nexus-api nexus-web nexus-postgres; do
  setuid="$(docker run --rm --entrypoint sh "$image:$NEXUS_VERSION" -c 'find / -xdev -perm /6000 -type f 2>/dev/null | wc -l')"
  [[ "$setuid" == 0 ]] && pass "$image: no setuid/setgid programs" || fail "$image: $setuid setuid/setgid programs"
done

echo "== offline embedding model (A.4)"
# APP_ENV=local: this only loads the model (production settings would refuse a dummy DB).
if docker run --rm --network none -e APP_ENV=local -e POSTGRES_PASSWORD=offline-check-only --entrypoint python "nexus-api:$NEXUS_VERSION" -c "
from nexus_api.core.config import Settings
from nexus_api.embeddings.e5 import load_e5_embedder
assert len(load_e5_embedder(Settings()).embed_query('offline')) == 384
" >/dev/null 2>&1; then pass "model loads with networking disabled"; else fail "offline model load"; fi

echo "== fail closed (A.7)"
expect_refusal() {
  local label="$1" pattern="$2"; shift 2
  local out code
  out="$(timeout 120 "$@" 2>&1)" && code=0 || code=$?
  if [[ "$code" != 0 && "$out" == *"$pattern"* ]]; then pass "$label refused"; else fail "$label (exit $code)"; fi
}
expect_refusal "second API process" "exactly one is supported" "${compose[@]}" run --rm --no-deps -T api
expect_refusal "WEB_CONCURRENCY=2" "WEB_CONCURRENCY must be 1" "${compose[@]}" run --rm --no-deps -T -e WEB_CONCURRENCY=2 api
expect_refusal "placeholder database password" "POSTGRES_PASSWORD is a placeholder" "${compose[@]}" run --rm --no-deps -T -e POSTGRES_PASSWORD=change-me api
# The image directly: the web service has a fixed address that the running one holds.
expect_refusal "insecure web cookies" "SESSION_COOKIE_INSECURE must not be set" \
  docker run --rm -e SESSION_COOKIE_INSECURE=true -e API_BASE_URL=http://api:8000 "nexus-web:$NEXUS_VERSION"
expect_refusal "web proxy hops > 1" "TRUSTED_PROXY_HOPS must be 0 or 1" \
  docker run --rm -e TRUSTED_PROXY_HOPS=3 -e API_BASE_URL=http://api:8000 "nexus-web:$NEXUS_VERSION"

echo "== database roles (audit F13, ADR 0040)"
dbval() { grep -E "^$1=" "$NEXUS_DB_ENV_FILE" | tail -1 | cut -d= -f2-; }
admin_role="$(dbval POSTGRES_USER)"
declare -A secret=([admin]="$(dbval POSTGRES_PASSWORD)" [owner]="$(dbval NEXUS_OWNER_PASSWORD)" [runtime]="$(dbval NEXUS_APP_PASSWORD)")
env_of() { docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$1"; }
holds() { [[ "$(env_of "$1" | grep -cF -- "${secret[$2]}")" -ge 1 ]]; }
# Which container may hold which credential (checked by value, never printed).
for spec in "api:runtime:admin owner" "migrate:owner:admin runtime" "db-init:admin:" "web::admin owner runtime" "caddy::admin owner runtime"; do
  IFS=: read -r service allowed forbidden <<< "$spec"
  container="$(docker ps -a --filter "name=^nexus-accept-$service-" --format '{{.Names}}' | head -1)"
  [[ -n "$container" ]] || { fail "no $service container"; continue; }
  if [[ -n "$allowed" ]]; then
    holds "$container" "$allowed" && pass "$service holds the $allowed credential" || fail "$service lacks its $allowed credential"
  fi
  for other in $forbidden; do
    holds "$container" "$other" && fail "$service holds the $other credential" || pass "$service does not hold the $other credential"
  done
done
probe="$("${compose[@]}" exec -T -e ADMIN_ROLE="$admin_role" api python - < testing/role-probe.py 2>&1)"
[[ "$(sed -n 's/^USER //p' <<< "$probe")" == nexus_app ]] && pass "the API connects as nexus_app" || fail "API role: $(head -1 <<< "$probe")"
[[ "$(sed -n 's/^READ //p' <<< "$probe")" == True ]] && pass "the API role reads application rows" || fail "API role cannot read rows"
refused="$(grep -c '^REFUSED ' <<< "$probe" || true)"
leaks="$(grep -E '^(ALLOWED|OTHER) ' <<< "$probe" || true)"
[[ -z "$leaks" && "$refused" == 28 ]] && pass "all $refused privileged operations refused for the API role" \
  || fail "privilege boundary: $refused refused; not refused: $(tr '\n' ';' <<< "$leaks")"
ownership="$(sql "SELECT (SELECT count(*) FROM pg_tables WHERE schemaname = 'public' AND tableowner <> 'nexus_owner') || ' ' || (SELECT count(*) FROM pg_class c JOIN pg_roles r ON r.oid = c.relowner WHERE r.rolname = 'nexus_app') || ' ' || (SELECT bool_or(rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls) FROM pg_roles WHERE rolname IN ('nexus_owner', 'nexus_app')) || ' ' || (SELECT count(*) FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.member WHERE r.rolname IN ('nexus_owner', 'nexus_app'))")"
[[ "$ownership" == "0 0 false 0" ]] && pass "nexus_owner owns every table; nexus_app owns nothing; no role attributes or memberships" \
  || fail "ownership/attributes: '$ownership' (expected '0 0 false 0')"
"${compose[@]}" run --rm -T db-init >/dev/null 2>&1 && pass "db-init is idempotent (second run)" || fail "db-init second run failed"
# A table a later migration creates (as the owner) is usable, not alterable, by the API.
"${compose[@]}" run --rm --no-deps -T --entrypoint python migrate -c "
import asyncio, os, asyncpg
async def m():
    c = await asyncpg.connect(host='postgres', user=os.environ['POSTGRES_USER'], password=os.environ['POSTGRES_PASSWORD'], database=os.environ['POSTGRES_DB'])
    await c.execute('CREATE TABLE future_probe (id serial PRIMARY KEY, note text)')
asyncio.run(m())" >/dev/null 2>&1
future="$("${compose[@]}" exec -T api python -c "
import asyncio, os, asyncpg
async def m():
    c = await asyncpg.connect(host='postgres', user=os.environ['POSTGRES_USER'], password=os.environ['POSTGRES_PASSWORD'], database=os.environ['POSTGRES_DB'])
    await c.execute(\"INSERT INTO future_probe (note) VALUES ('x')\")
    n = await c.fetchval('SELECT count(*) FROM future_probe')
    try:
        await c.execute('ALTER TABLE future_probe ADD COLUMN y int'); print(n, 'altered')
    except asyncpg.InsufficientPrivilegeError:
        print(n, 'refused')
asyncio.run(m())" 2>&1)"
[[ "$future" == "1 refused" ]] && pass "a table from a later migration: rows usable, schema not alterable" || fail "later-migration table: $future"
sql "DROP TABLE future_probe" >/dev/null
expect_refusal "API with the owner credential" "unsafe database role" \
  "${compose[@]}" run --rm --no-deps -T -e POSTGRES_USER=nexus_owner -e POSTGRES_PASSWORD="${secret[owner]}" api
expect_refusal "API with the administrator credential" "unsafe database role" \
  "${compose[@]}" run --rm --no-deps -T -e POSTGRES_USER="$admin_role" -e POSTGRES_PASSWORD="${secret[admin]}" api

echo "== resilience: database restart (audit F3)"
"${compose[@]}" restart postgres >/dev/null 2>&1
lock_back() {
  [[ "$(readiness)" == 200 && "$(sql "SELECT count(*) FROM pg_locks WHERE locktype='advisory' AND granted" 2>/dev/null)" == 1 ]]
}
if wait_for 60 lock_back; then
  pass "single-process lock re-taken and API ready after the database restart"
else
  fail "API not ready with the lock after the database restart"
fi
# grep -c, not grep -q: with pipefail, grep -q's early exit makes the logs command fail
# on SIGPIPE once the log outgrows the pipe buffer (a false failure seen in the audit).
[[ "$("${compose[@]}" logs api 2>&1 | grep -c '"single_process_lock_reacquired"')" -ge 1 ]] \
  && pass "lock loss and recovery logged" || fail "no lock recovery logged"
expect_refusal "second API process after the database restart" "exactly one is supported" \
  "${compose[@]}" run --rm --no-deps -T api

echo "== browser suite through Caddy (D10)"
mkdir -p ../apps/web/e2e/.tmp
"${compose[@]}" exec -T api python -c "
import sys
from nexus_api.evaluation.pdf import make_pdf
sys.stdout.buffer.write(make_pdf([['Halvorsen Handbook, page 1: Customer records are kept for three years after the contract ends.'], ['Page 2: expired records are deleted every night.']]))
" > ../apps/web/e2e/.tmp/handbook.pdf
for who in accept-a accept-b accept-c; do
  echo "$PASSWORD" | "${compose[@]}" exec -T api nexus-admin create-user --email "$who@example.com" --password-stdin >/dev/null
done
playwright() {
  (cd ../apps/web && DEPLOY_BASE_URL=https://localhost:28443 DEPLOY_USER_A=accept-a@example.com \
    DEPLOY_USER_B=accept-b@example.com DEPLOY_USER_C=accept-c@example.com DEPLOY_PASSWORD="$PASSWORD" \
    npx playwright test -c playwright.deploy.config.ts "$@")
}
if playwright; then pass "browser suite"; else fail "browser suite"; fi

echo "== scripted models: streaming through the chain, interruption, money"
NEXUS_DEMO_DELAY_S=0.03 "${scripted[@]}" up -d --wait --no-build api >/dev/null 2>&1
if DEPLOY_SCRIPTED=1 playwright streaming.spec.ts; then pass "streaming and answer rendering"; else fail "streaming and answer rendering"; fi
NEXUS_DEMO_DELAY_S=0.5 "${scripted[@]}" up -d --wait --no-build api >/dev/null 2>&1
interrupt() { # interrupt <stop|kill>: a slow scripted answer, interrupted after 3 deltas
  local log; log="$(mktemp)"
  docker exec -i -e STREAM_EMAIL=accept-a@example.com -e STREAM_PASSWORD="$PASSWORD" nexus-accept-web-1 \
    node - < testing/stream-client.js > "$log" 2>&1 &
  if ! wait_for 60 grep -q '^DELTA 3$' "$log"; then
    fail "$1: the answer did not start streaming"; rm -f -- "$log"; return
  fi
  if [[ "$1" == stop ]]; then "${scripted[@]}" stop api >/dev/null 2>&1; else docker kill -s KILL nexus-accept-api-1 >/dev/null; fi
  wait
  local conversation row expected
  conversation="$(sed -n 's/^CONV //p' "$log")"
  NEXUS_DEMO_DELAY_S=0.5 "${scripted[@]}" up -d --wait --no-build api >/dev/null 2>&1
  row="$(sql "SELECT m.status || ' ' || length(m.content) FROM messages m WHERE m.conversation_id = '$conversation' AND m.role = 'assistant'")"
  [[ "$1" == stop ]] && expected=cancelled || expected=interrupted
  if [[ "$row" == "$expected "* ]]; then pass "$1 mid-answer: stored as '$row' (status, characters)"; else fail "$1 mid-answer: '$row', expected $expected"; fi
  rm -f -- "$log"
}
reservations() { sql "SELECT count(*) FROM llm_usage WHERE cost_usd IS NULL AND reserved_cost_usd > 0"; }
before="$(reservations)"
interrupt stop
interrupt kill
after="$(reservations)"
[[ $((after - before)) == 2 ]] && pass "both interrupted answers keep their spend reservation" \
  || fail "reservations: $before before, $after after (expected +2)"

echo
if [[ "$failures" == 0 ]]; then echo "ACCEPTANCE PASSED"; else echo "ACCEPTANCE FAILED: $failures check(s)"; exit 1; fi
