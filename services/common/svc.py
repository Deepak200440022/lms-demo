"""Internal service-to-service HTTP client (docker network only)."""
import requests

from . import config

TIMEOUT = 90


def call(method: str, base: str, path: str, *, json=None, params=None, timeout=TIMEOUT):
    """Call another microservice with the shared internal token. Returns Response."""
    url = f"{base}{path}"
    headers = {"X-Internal-Token": config.INTERNAL_SERVICE_TOKEN}
    r = requests.request(method, url, json=json, params=params, headers=headers, timeout=timeout)
    r.raise_for_status()
    return r


AUTH_SVC = "http://auth:8001"
CATALOG_SVC = "http://catalog:8002"
PROGRESS_SVC = "http://progress:8003"
MEDIA_SVC = "http://media:8004"
ASSISTANT_SVC = "http://assistant:8005"