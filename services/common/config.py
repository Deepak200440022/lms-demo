"""Central config — every secret comes from the environment (.env, server-side only)."""
import os

JWT_SECRET = os.environ.get("JWT_SECRET", "dev-insecure-jwt-secret")
HMAC_SECRET = os.environ.get("HMAC_SECRET", "dev-insecure-hmac-secret")
INTERNAL_SERVICE_TOKEN = os.environ.get("INTERNAL_SERVICE_TOKEN", "")
ACCESS_TOKEN_TTL = int(os.environ.get("ACCESS_TOKEN_TTL", str(30 * 60)))       # 30 min
REFRESH_TOKEN_TTL = int(os.environ.get("REFRESH_TOKEN_TTL", str(7 * 24 * 3600)))  # 7 days

CATALOG_URL = os.environ.get("CATALOG_URL", "")
CATALOG_URL_VERIFY = os.environ.get("CATALOG_URL_VERIFY", "false").lower() == "true"

LLM_BASE_URL = os.environ.get("LLM_BASE_URL", "")
LLM_API_KEY = os.environ.get("LLM_API_KEY", "")
LLM_MODEL = os.environ.get("LLM_MODEL", "")

TRANSCRIPT_DIR = "/data/transcripts"
UPLOADS_DIR = "/data/uploads"
# base URL for the original program files (/uploads/... paths from the catalog)
# — configured via .env only (server-side); no defaults baked into the repo
CATALOG_FILE_BASE = os.environ.get("CATALOG_FILE_BASE", "")
MAX_FILE_BYTES = int(os.environ.get("MAX_FILE_BYTES", str(64 * 1024 * 1024)))
LANGS = ("en", "te", "kn", "gu")