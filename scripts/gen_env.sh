#!/usr/bin/env bash
# Generates .env with fresh secrets + extracts LLM config from the local
# opencode config INTO THE SERVER-SIDE .env ONLY. Nothing is ever printed.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ENV_FILE="$ROOT/.env"

if [[ -f "$ENV_FILE" ]]; then
  echo ".env already exists — keeping it."
  exit 0
fi

{
  echo "# SecureLearn LMS — server-side secrets. NEVER ship this file to clients."
  echo "JWT_SECRET=$(openssl rand -hex 32)"
  echo "HMAC_SECRET=$(openssl rand -hex 32)"
  echo "INTERNAL_SERVICE_TOKEN=$(openssl rand -hex 32)"
  # Content-source API endpoints: provided via the environment at setup time
  # and stored ONLY in .env (gitignored). Never hardcode them in this script.
  echo "CATALOG_URL=${CATALOG_URL:-}"
  echo "CATALOG_FILE_BASE=${CATALOG_FILE_BASE:-}"
  echo "MAX_FILE_BYTES=${MAX_FILE_BYTES:-67108864}"
  echo "CATALOG_URL_VERIFY=false"
  # Gating thresholds (defaults are production-sane; e2e tests override)
  echo "VIDEO_PASS_RATIO=0.40"
  echo "DOC_MIN_SECONDS=45"
  echo "DOC_MAX_SECONDS=180"
  echo "DOC_PASS_SCROLL=0.98"
  echo "DOC_SPEED_PER_EST_MIN=15"
  echo "BOT_PASS_RATIO=0.80"
  echo "BOT_ROUNDS=3"
  echo "BOT_QUESTIONS_PER_ROUND=3"
} > "$ENV_FILE"
chmod 600 "$ENV_FILE"

# --- LLM config (OpenAI-compatible), read from opencode.json, redacted output ---
python3 - "$ENV_FILE" <<'PYEOF'
import json, re, sys
env_path = sys.argv[1]
# local opencode config (private machine path — never hardcode usernames;
# override with OPENCODE_CONFIG if your config lives elsewhere)
src = os.environ.get("OPENCODE_CONFIG",
                     os.path.expanduser("~/.config/opencode/opencode.json"))
try:
    raw = open(src).read()
    raw = re.sub(r",\s*([}\]])", r"\1", raw)  # tolerate trailing commas
    cfg = json.loads(raw)
    prov = cfg.get("providers", {})
    for name, p in prov.items():
        s = p.get("settings", {}) or {}
        base = s.get("baseURL") or s.get("base_url")
        key = s.get("apiKey") or s.get("api_key")
        models = p.get("models", {}) or {}
        model = next(iter(models.keys()), None)
        if base and key:
            with open(env_path, "a") as f:
                f.write(f"LLM_BASE_URL={base}\n")
                f.write(f"LLM_API_KEY={key}\n")
                f.write(f"LLM_MODEL={model or 'default'}\n")
            print(f"LLM config extracted from provider '{name}' into .env (key hidden).")
            break
    else:
        print("No LLM provider found — assistant will run in fallback mode.")
except Exception as e:
    print(f"Could not extract LLM config ({e}); assistant will run in fallback mode.")
PYEOF

echo "Wrote $ENV_FILE"