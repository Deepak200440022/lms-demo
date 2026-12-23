#!/usr/bin/env bash
# =========================================================
# SecureLearn — one-command installer / startup script.
# Idempotent: safe to re-run; keeps existing .env and certs.
#
#   ./scripts/install.sh              full setup + start + health-wait
#   ./scripts/install.sh --rebuild    force image rebuild (after code pulls)
#
# Requires: docker + compose plugin + openssl. Nothing else.
# =========================================================
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

REBUILD=0
[[ "${1:-}" == "--rebuild" ]] && REBUILD=1

step() { printf '\n\033[1;36m==> %s\033[0m\n' "$1"; }
die()  { printf '\n\033[1;31mERROR: %s\033[0m\n' "$1" >&2; exit 1; }

# ---- 1. prerequisites ----------------------------------------------------
step "Checking prerequisites"
command -v docker  >/dev/null 2>&1 || die "docker is not installed"
docker compose version >/dev/null 2>&1 || die "docker compose plugin missing"
docker info >/dev/null 2>&1 || die "docker daemon not running — start Docker and retry"
command -v openssl >/dev/null 2>&1 || die "openssl missing"

# ---- 2. server-side secrets (.env, gitignored) ----------------------------
step "Server-side secrets (.env)"
if [[ -f .env ]]; then
  echo ".env already exists — keeping it (secrets never change under a running install)."
else
  if [[ -z "${CATALOG_URL:-}" ]]; then
    echo "The content catalog source is NOT part of this repo (by design)."
    echo "You can paste its API URL now, or add it to .env later:"
    echo "    CATALOG_URL=<content-api>/lms/getAllActiveFiles"
    echo "    CATALOG_FILE_BASE=<content-api>/"
    read -r -p "CATALOG_URL (blank to skip): " CU || true
    [[ -n "${CU:-}" ]] && export CATALOG_URL="$CU"
  fi
  bash scripts/gen_env.sh
  grep -q '^CATALOG_URL=.' .env 2>/dev/null \
    || echo "   (catalog not configured — the app serves a clear setup error until .env is filled)"
fi

# ---- 3. TLS ----------------------------------------------------------------
step "Self-signed TLS certificate (POC)"
bash scripts/gen_certs.sh

# ---- 4. build + start -------------------------------------------------------
step "Building images"
if [[ $REBUILD -eq 1 ]]; then docker compose build --no-cache; else docker compose build; fi \
  || die "image build failed"
step "Starting containers"
docker compose up -d || die "docker compose up failed"

# ---- 5. wait until healthy --------------------------------------------------
step "Waiting for services to become healthy"
OK=0
for i in $(seq 1 40); do
  OK=1
  for p in auth catalog progress media assistant; do
    C=$(curl -sk -o /dev/null -w "%{http_code}" --max-time 5 "https://localhost:8443/api/$p/healthz" || true)
    [[ "$C" == "200" ]] || OK=0
  done
  [[ $OK -eq 1 ]] && break
  sleep 3
done
[[ $OK -eq 1 ]] || die "services did not become healthy — inspect with: docker compose logs"

# ---- 6. summary --------------------------------------------------------------
cat <<SUM

==============================================================
  SecureLearn is running
--------------------------------------------------------------
  URL          https://localhost:8443  (accept self-signed warning)
               http://localhost:8090  -> redirects to HTTPS
  Demo login   demo@securelearn.local / Demo@12345
  Languages    English / Telugu / Kannada / Gujarati (topbar)
  Theme        light/dark toggle in the topbar
--------------------------------------------------------------
  Day-2:
    docker compose up -d     start       docker compose down    stop
    docker compose logs -f   logs
    python3 scripts/e2e_test.py          run the 47-check suite
  Config (server-side only): .env — CATALOG_URL / CATALOG_FILE_BASE
==============================================================
SUM