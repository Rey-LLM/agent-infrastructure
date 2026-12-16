#!/usr/bin/env bash
# Run from the repository root on a disposable Docker Engine host.
set -euo pipefail
project="agentos-smoke-$(openssl rand -hex 8)"
export AGENTOS_DB_PASSWORD="$(openssl rand -hex 32)"
export AGENTOS_AUTH_JWT_SECRET="$(openssl rand -hex 32)"
export AGENTOS_WORKSPACE_ID=review AGENTOS_DB_USER=agentos AGENTOS_DB_NAME=agentos
compose() { docker compose -p "$project" -f docker-compose.yml "$@"; }
cleanup() { compose --profile setup down --volumes --remove-orphans --rmi local; }
trap cleanup EXIT

compose --profile setup config --quiet
compose --profile setup build
compose --profile setup run --rm migrate
compose up -d --wait --wait-timeout 100 agentos

verify() {
  local base=http://127.0.0.1:8765
  curl --max-time 5 -fsS "$base/health/ready"
  test "$(curl --max-time 5 -sS -o /dev/null -w '%{http_code}' "$base/api/v1/runs")" = 401
  compose exec -T agentos python - <<'PY'
import json, os, time, urllib.request
import jwt

assert os.getuid() == 10001
assert os.statvfs("/").f_flag & os.ST_RDONLY
with open("/etc/agentos/hosted-auth.json") as config:
    identity = json.load(config)
claims = dict(iss=identity["issuer"], aud=identity["audience"], exp=int(time.time())+60,
              sub="smoke", role="viewer", workspace_id="review")
token = jwt.encode(claims, os.environ["AGENTOS_AUTH_JWT_SECRET"], algorithm="HS256")
req = urllib.request.Request("http://127.0.0.1:8765/api/v1/workspaces/review",
                             headers={"Authorization": "Bearer " + token})
with urllib.request.urlopen(req, timeout=5) as reply:
    assert reply.status == 200
print("Verified private workspace and non-root read-only runtime")
PY
}
verify
compose restart agentos
compose up -d --wait --wait-timeout 100 agentos
verify
