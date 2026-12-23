"""media-svc — server-side YouTube transcript proxy + program-file proxy.

All transcript fetching happens HERE (never in the browser). Tracks are
selected by language preference: requested lang -> English variants ->
Hindi -> first available. Cached on a shared volume.

Program files (the original PDFs/notebooks from the course catalog) are
fetched once from the upstream API, cached on disk under /data/uploads,
and served through this authenticated endpoint — the browser never talks
to the upstream server and never sees its URLs.
"""
import os
import re
import threading

from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import FileResponse

from common import config, security, svc

app = FastAPI(title="securelearn-media", docs_url=None, redoc_url=None)

VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
TRANSCRIPT_DIR = os.environ.get("TRANSCRIPT_DIR", config.TRANSCRIPT_DIR)
UPLOADS_DIR = os.environ.get("UPLOADS_DIR", config.UPLOADS_DIR)

_file_lock = threading.Lock()

_lock = threading.Lock()
_cache: dict[str, dict] = {}

LANG_PRIORITY = ["en", "en-US", "en-GB", "en-IN", "hi", "hi-IN"]


def _lang_rank(code: str, wanted: str) -> tuple:
    """Lower is better. Exact match on wanted lang first, then English chain."""
    c = code.lower()
    w = (wanted or "en").lower()
    if c == w or c.startswith(w + "-") or c.split("-")[0] == w:
        return (0, c)
    for i, pref in enumerate(LANG_PRIORITY):
        if c == pref or c.startswith(pref.split("-")[0]):
            return (1, i)
    return (2, c)


def _fetch(video_id: str, wanted: str) -> dict | None:
    try:
        from youtube_transcript_api import YouTubeTranscriptApi
    except ImportError:
        return None
    try:
        api = YouTubeTranscriptApi()
        tracks = list(api.list(video_id))
        if not tracks:
            return None
        best = min(tracks, key=lambda t: _lang_rank(t.language_code, wanted))
        fetched = api.fetch(video_id, languages=[best.language_code])
        lines = [{"start": round(s.start, 2), "text": s.text.strip()}
                 for s in fetched if s.text and s.text.strip()]
        if not lines:
            return None
        return {
            "video_id": video_id,
            "lang": best.language_code,
            "is_generated": bool(getattr(best, "is_generated", False)),
            "available": sorted({t.language_code for t in tracks}),
            "lines": lines,
        }
    except Exception:
        return None


def get_transcript(video_id: str, wanted: str = "en") -> dict | None:
    if not VIDEO_ID_RE.match(video_id):
        return None
    key = f"{video_id}:{wanted}"
    with _lock:
        if key in _cache:
            return _cache[key]
    # disk cache: store per preferred lang
    os.makedirs(TRANSCRIPT_DIR, exist_ok=True)
    path = os.path.join(TRANSCRIPT_DIR, f"{video_id}.{wanted}.json")
    if os.path.exists(path):
        try:
            import json
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            with _lock:
                _cache[key] = data
            return data
        except Exception:
            pass
    data = _fetch(video_id, wanted)
    if data:
        try:
            import json
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
        except Exception:
            pass
        with _lock:
            _cache[key] = data
    return data


@app.get("/transcript/{video_id}")
def transcript(video_id: str, lang: str = "en", user: dict = Depends(security.current_user)):
    wanted = lang if lang in config.LANGS else "en"
    data = get_transcript(video_id, wanted)
    if data is None:
        raise HTTPException(404, "no transcript available for this video")
    return data


@app.get("/internal/transcript/{video_id}")
def internal_transcript(video_id: str, lang: str = "en",
                        _: None = Depends(security.require_internal)):
    data = get_transcript(video_id, lang if lang in config.LANGS else "en")
    if data is None:
        raise HTTPException(404, "no transcript available")
    return data


@app.get("/healthz")
def healthz():
    return {"ok": True, "service": "media"}


# ---------------------------------------------------------- program files

_SAFE_UPLOAD_RE = re.compile(r"^/?uploads/[A-Za-z0-9._-]+$")
_CONTENT_TYPES = {
    "application/pdf": "application/pdf",
    "application/x-ipynb+json": "application/json",
    "text/x-python": "text/plain",
    "text/plain": "text/plain",
    "text/html": "text/html",
    "text/csv": "text/csv",
    "application/yaml": "text/yaml",
    "image/png": "image/png",
    "image/jpeg": "image/jpeg",
    "application/octet-stream": "application/octet-stream",
}


def _file_meta(file_id: int) -> dict:
    with _file_lock:
        return svc.call("GET", svc.CATALOG_SVC, f"/internal/file/{file_id}", timeout=30).json()


def _cached_file(meta: dict) -> tuple[str, str]:
    """Return (local_path, content_type) for catalog file meta, downloading once."""
    path = meta.get("path") or ""
    # only same-shape upstream upload paths are allowed (no URLs, no traversal)
    if not _SAFE_UPLOAD_RE.match(path):
        raise HTTPException(400, "unsupported file path")
    ftype = meta.get("ftype") or "application/octet-stream"
    ext = os.path.splitext(path)[1] or ".bin"
    local = os.path.join(UPLOADS_DIR, f"{meta['id']}{ext}")
    if os.path.exists(local) and os.path.getsize(local) > 0:
        return local, ftype
    if not config.CATALOG_FILE_BASE:
        raise HTTPException(503, "CATALOG_FILE_BASE not configured (server-side .env)")
    url = config.CATALOG_FILE_BASE.rstrip("/") + "/" + path.lstrip("/")
    import requests
    with requests.get(url, timeout=120, stream=True,
                      verify=config.CATALOG_URL_VERIFY) as r:
        r.raise_for_status()
        ctype = (r.headers.get("Content-Type") or "").split(";")[0].strip()
        if ctype and ctype != "text/html":
            ftype = ctype  # trust the upstream content type when present
        os.makedirs(UPLOADS_DIR, exist_ok=True)
        tmp = local + ".part"
        total = 0
        with open(tmp, "wb") as f:
            for chunk in r.iter_content(65536):
                total += len(chunk)
                if total > config.MAX_FILE_BYTES:
                    f.close(); os.remove(tmp)
                    raise HTTPException(413, "file too large to cache")
                f.write(chunk)
        os.replace(tmp, local)
    return local, ftype


@app.get("/file/{file_id}")
def program_file(file_id: int, user: dict = Depends(security.current_user)):
    """Authenticated proxy for original program files (PDFs, notebooks, ...).

    Same access rule as the document gate: the file's submodule must be
    unlocked for this user. The browser gets our URL only — upstream
    host/paths stay server-side.
    """
    if file_id <= 0:
        raise HTTPException(404, "not found")
    meta = _file_meta(file_id)
    owner = str(meta.get("submodule_id") or "")
    if owner:
        try:
            r = svc.call("GET", svc.PROGRESS_SVC, "/internal/unlocked",
                         params={"user_id": user["id"], "submodule_id": owner}, timeout=5)
            if not r.json().get("unlocked"):
                raise HTTPException(403, "submodule locked — pass the previous gates first")
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(503, f"progress service unavailable: {e}")
    local, ftype = _cached_file(meta)
    media_type = _CONTENT_TYPES.get(ftype, "application/octet-stream")
    return FileResponse(local, media_type=media_type)


@app.get("/internal/file/{file_id}")
def internal_program_file(file_id: int, _: None = Depends(security.require_internal)):
    local, ftype = _cached_file(_file_meta(file_id))
    return {"path": local, "ftype": ftype}