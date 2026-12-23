"""catalog-svc — ingests the course API and normalizes it into
modules -> submodules -> lessons, with video assignment and per-language
document stand-ins. The tree + every derived artifact is persisted in SQLite
so state survives restarts and the upstream API can be flaky.
"""
import os
import random
import re
import sqlite3
import time
import urllib.parse

import requests
from fastapi import Depends, FastAPI, HTTPException

from common import config, db, security, svc

DB_PATH = os.environ.get("DB_PATH", "/data/catalog.db")
app = FastAPI(title="securelearn-catalog", docs_url=None, redoc_url=None)
db.install_serialization_middleware(app)

YT_RE = re.compile(
    r"(?:youtu\.be/|youtube\.com/(?:watch\?v=|embed/|shorts/))([A-Za-z0-9_-]{11})")

# Language-matched stand-in videos used when a submodule has no real YouTube
# link. Every ID below was verified live via YouTube oEmbed (HTTP 200).
# The assignment is RANDOM on first request but CACHED: once a
# (submodule, lang) pair gets a video it is persisted in fallback_videos
# and stays stable across restarts and sessions.
LANG_FALLBACK = {
    "en": ["Ow1HtjKFAqo", "5NgNicANyqM", "nJ25yl34Uqw", "ZTt3oKiVq-w",
           "UYVyAnyQSeA", "J0_bxAodvc4", "6AzLk2-kWyY", "LrVw2LtJsYw"],
    "te": ["1-qP9OLKq3M", "C4zKDIA1owY", "wKbTwK2jFJ4", "TcGPKDYgHk8",
           "r4H7V_Gmq7E", "URW5BFMxwns", "q8raXYHGRhw", "CprvVmKQ1K0"],
    "kn": ["QjEt4knD0PM", "xBqBMMHxnKQ", "QJReolcjyjI", "QR7lXyugDPU",
           "XkQwUpHLuyc", "FaqM2dz1k3k"],
    "gu": ["vvN0xbnB198", "dmSjclANpSY", "g3tjhyzoZPs", "Pjt__eH-chA",
           "eyAQ5i4vZmM", "tYNr0TMInbg"],
}


def conn() -> sqlite3.Connection:
    return db.connect(DB_PATH)


def init_db():
    c = conn()
    c.executescript("""
    CREATE TABLE IF NOT EXISTS modules (
      ext_id TEXT PRIMARY KEY, name TEXT NOT NULL, sort INTEGER DEFAULT 0,
      banner_seed INTEGER DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS submodules (
      ext_id TEXT PRIMARY KEY, module_ext_id TEXT NOT NULL, name TEXT NOT NULL,
      sort INTEGER DEFAULT 0, est_min REAL DEFAULT 0,
      video_id TEXT DEFAULT '', video_source TEXT DEFAULT '',
      video_title TEXT DEFAULT ''
    );
    CREATE TABLE IF NOT EXISTS files (
      ext_id TEXT PRIMARY KEY, submodule_ext_id TEXT NOT NULL, name TEXT DEFAULT '',
      ftype TEXT DEFAULT '', path TEXT DEFAULT '', sort INTEGER DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS units (
      ext_id TEXT PRIMARY KEY, submodule_ext_id TEXT NOT NULL, name TEXT DEFAULT '',
      sort INTEGER DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
    CREATE TABLE IF NOT EXISTS fallback_videos (
      submodule_ext_id TEXT NOT NULL, lang TEXT NOT NULL,
      video_id TEXT NOT NULL, PRIMARY KEY (submodule_ext_id, lang)
    );
    """)
    # migrations for databases created before the unit level existed
    fcols = [r["name"] for r in c.execute("PRAGMA table_info(files)").fetchall()]
    if "unit_ext_id" not in fcols:
        c.execute("ALTER TABLE files ADD COLUMN unit_ext_id TEXT NOT NULL DEFAULT ''")
    if "src_id" not in fcols:
        c.execute("ALTER TABLE files ADD COLUMN src_id INTEGER NOT NULL DEFAULT 0")
    c.commit()
    c.close()


init_db()


# ---------------------------------------------------------------- ingestion

def _yt_id(url: str) -> str | None:
    m = YT_RE.search(url or "")
    return m.group(1) if m else None


def resolve_fallback_video(c, sid: str, lang: str) -> str:
    """Language-matched stand-in video for a submodule without a real link.
    Random on first request, then CACHED in SQLite (stable forever)."""
    if lang not in LANG_FALLBACK:
        lang = "en"
    row = c.execute("SELECT video_id FROM fallback_videos WHERE submodule_ext_id=? AND lang=?",
                    (sid, lang)).fetchone()
    if row:
        return row["video_id"]
    vid = random.choice(LANG_FALLBACK[lang])
    c.execute("INSERT OR REPLACE INTO fallback_videos (submodule_ext_id, lang, video_id) "
              "VALUES (?,?,?)", (sid, lang, vid))
    c.commit()
    return vid


def _fix_name(s):
    """Repair UTF-8-read-as-latin1/cp1252 mojibake in upstream names
    (e.g. "Userâ€™s" -> "User's"); leaves clean names untouched."""
    if not s or "â" not in s:
        return s
    for enc in ("latin-1", "cp1252"):
        try:
            fixed = s.encode(enc).decode("utf-8")
            if "â" not in fixed:
                return fixed
        except (UnicodeEncodeError, UnicodeDecodeError):
            continue
    return s


def fetch_and_build() -> dict:
    """Pull the upstream catalog and rebuild local state. Returns stats."""
    if not config.CATALOG_URL:
        raise RuntimeError("CATALOG_URL not configured — set it in .env (server-side only)")
    r = requests.get(config.CATALOG_URL, timeout=60, verify=config.CATALOG_URL_VERIFY)
    r.raise_for_status()
    payload = r.json()
    records = payload.get("data") or []
    if not records:
        raise RuntimeError("catalog API returned no records")

    c = conn()
    c.execute("DELETE FROM modules"); c.execute("DELETE FROM submodules")
    c.execute("DELETE FROM files"); c.execute("DELETE FROM units")

    mods: dict[str, dict] = {}
    subs: dict[str, dict] = {}
    units: dict[str, dict] = {}
    for rec in records:
        for k in ("ModuleName", "SubModuleName", "UnitName", "FilesName"):
            if isinstance(rec.get(k), str):
                rec[k] = _fix_name(rec[k])
        meid = str(rec.get("ModuleID"))
        seid = str(rec.get("SubModuleID"))
        ueid = str(rec.get("UnitID"))
        if meid not in mods:
            mods[meid] = {"ext_id": meid, "name": rec.get("ModuleName") or f"Module {meid}",
                          "sort": int(rec.get("ModuleID") or 0),
                          "banner_seed": abs(hash(("banner", meid)) ) % 360}
        if seid not in subs:
            subs[seid] = {"ext_id": seid, "module_ext_id": meid,
                          "name": rec.get("SubModuleName") or f"Unit {seid}",
                          "sort": int(rec.get("SubModuleID") or 0),
                          "est_min": float(rec.get("EstimatedTime") or 0)}
        if ueid and ueid != "None":
            ukey = f"{seid}:{ueid}"
            if ukey not in units:
                units[ukey] = {"ext_id": ukey, "submodule_ext_id": seid,
                               "name": rec.get("UnitName") or f"Part {ueid}",
                               "sort": int(ueid) if str(ueid).isdigit() else 0}
        c.execute("INSERT OR REPLACE INTO files (ext_id, submodule_ext_id, unit_ext_id, src_id, "
                  "name, ftype, path, sort) VALUES (?,?,?,?,?,?,?,?)",
                  (f"{seid}:{rec.get('FileID')}", seid,
                   f"{seid}:{ueid}" if ueid and ueid != "None" else "",
                   int(rec.get("FileID") or 0),
                   rec.get("FilesName") or "",
                   rec.get("FileType") or "", rec.get("FilePath") or rec.get("FileURL") or "",
                   int(rec.get("SortingOrder") or 0)))

    for m in mods.values():
        c.execute("INSERT INTO modules (ext_id, name, sort, banner_seed) VALUES (?,?,?,?)",
                  (m["ext_id"], m["name"], m["sort"], m["banner_seed"]))
    for s in subs.values():
        c.execute("INSERT INTO submodules (ext_id, module_ext_id, name, sort, est_min) VALUES (?,?,?,?,?)",
                  (s["ext_id"], s["module_ext_id"], s["name"], s["sort"], s["est_min"]))
    for u in units.values():
        c.execute("INSERT INTO units (ext_id, submodule_ext_id, name, sort) VALUES (?,?,?,?)",
                  (u["ext_id"], u["submodule_ext_id"], u["name"], u["sort"]))

    # ---- video assignment: real YouTube links first, then curated demo pool ----
    real_pool: list[str] = []
    for seid, s in subs.items():
        rows = c.execute("SELECT path FROM files WHERE submodule_ext_id=? ORDER BY sort, src_id", (seid,)).fetchall()
        vid = None
        for row in rows:
            vid = _yt_id(row["path"])
            if vid:
                break
        if vid:
            s["video_id"], s["video_source"] = vid, "real"
            real_pool.append(vid)
        else:
            s["video_id"], s["video_source"] = "", "none"
    for seid in sorted(subs, key=lambda x: (int(subs[x]["module_ext_id"] or 0), subs[x]["sort"])):
        s = subs[seid]
        name_row = c.execute("SELECT name FROM files WHERE submodule_ext_id=? AND path LIKE '%youtu%'",
                             (seid,)).fetchone()
        s["video_title"] = name_row["name"] if name_row else s["name"]
        c.execute("UPDATE submodules SET video_id=?, video_source=?, video_title=? WHERE ext_id=?",
                  (s["video_id"], s["video_source"], s["video_title"], seid))

    c.execute("INSERT OR REPLACE INTO meta (k, v) VALUES ('built_at', ?)", (str(time.time()),))
    c.execute("INSERT OR REPLACE INTO meta (k, v) VALUES ('record_count', ?)", (str(len(records)),))
    c.commit()
    stats = {"modules": len(mods), "submodules": len(subs), "units": len(units),
             "files": len(records), "real_videos": len(real_pool)}
    c.close()
    return stats


@app.on_event("startup")
def _startup():
    built = conn().execute("SELECT v FROM meta WHERE k='built_at'").fetchone()
    if built:
        return  # keep persisted state; refresh manually via /internal/rebuild
    try:
        fetch_and_build()
    except Exception as e:
        # serve nothing until upstream is reachable; gateway shows a friendly error
        app.state.load_error = str(e)


# ---------------------------------------------------------------- queries

def _module_rows(c):
    return c.execute("SELECT * FROM modules ORDER BY sort, CAST(ext_id AS INTEGER)").fetchall()


def _submodule_rows(c, module_ext_id=None):
    if module_ext_id:
        return c.execute(
            "SELECT * FROM submodules WHERE module_ext_id=? ORDER BY sort, CAST(ext_id AS INTEGER)",
            (module_ext_id,)).fetchall()
    return c.execute("SELECT * FROM submodules ORDER BY CAST(module_ext_id AS INTEGER), sort, "
                     "CAST(ext_id AS INTEGER)").fetchall()


@app.get("/modules")
def modules(user: dict = Depends(security.current_user)):
    c = conn()
    if getattr(app.state, "load_error", None):
        raise HTTPException(503, f"catalog not loaded: {app.state.load_error}")
    if not c.execute("SELECT v FROM meta WHERE k='built_at'").fetchone():
        raise HTTPException(503, "catalog build incomplete — retry shortly")
    out = []
    ucount = {r["submodule_ext_id"]: r["n"] for r in c.execute(
        "SELECT submodule_ext_id, COUNT(*) AS n FROM units GROUP BY submodule_ext_id").fetchall()}
    for m in _module_rows(c):
        subs = _submodule_rows(c, m["ext_id"])
        out.append({
            "id": m["ext_id"], "name": m["name"], "banner_seed": m["banner_seed"],
            "submodule_count": len(subs),
            "submodules": [{"id": s["ext_id"], "name": s["name"],
                            "est_min": s["est_min"], "video_id": s["video_id"],
                            "video_source": s["video_source"],
                            "unit_count": ucount.get(s["ext_id"], 0)} for s in subs],
        })
    c.close()
    return {"modules": out}


@app.get("/submodules/{sid}")
def submodule(sid: str, lang: str = "en", user: dict = Depends(security.current_user)):
    if not re.match(r"^\d+$", sid):
        raise HTTPException(404, "not found")
    c = conn()
    s = c.execute("SELECT * FROM submodules WHERE ext_id=?", (sid,)).fetchone()
    if not s:
        c.close()
        raise HTTPException(404, "not found")
    m = c.execute("SELECT * FROM modules WHERE ext_id=?", (s["module_ext_id"],)).fetchone()
    # full hierarchy: units -> files (mirrors the original site's structure)
    urows = c.execute("SELECT ext_id, name FROM units WHERE submodule_ext_id=? ORDER BY sort",
                      (sid,)).fetchall()
    frows = c.execute("SELECT unit_ext_id, src_id, name, ftype, path FROM files "
                      "WHERE submodule_ext_id=? ORDER BY sort, src_id", (sid,)).fetchall()
    files_by_unit: dict[str, list] = {}
    for f in frows:
        files_by_unit.setdefault(f["unit_ext_id"], []).append(f)

    def _file_out(f) -> dict:
        vid = _yt_id(f["path"])
        if vid:
            return {"id": f["src_id"], "name": f["name"], "kind": "video", "video_id": vid}
        if (f["path"] or "").startswith("http"):
            return {"id": f["src_id"], "name": f["name"], "kind": "link", "url": f["path"]}
        if f["path"]:
            # program file (pdf/notebook/…) — served through the media proxy
            return {"id": f["src_id"], "name": f["name"], "kind": "file",
                    "ftype": f["ftype"] or ""}
        return {"id": f["src_id"], "name": f["name"], "kind": "none", "ftype": ""}

    # video resolution: a real link wins; otherwise a language-matched
    # stand-in from the cached pool (see resolve_fallback_video)
    video_id, video_source = s["video_id"], s["video_source"]
    if not video_id:
        lang = lang if lang in config.LANGS else "en"
        video_id = resolve_fallback_video(c, sid, lang)
        video_source = "fallback:" + lang
    units = [{"id": u["ext_id"], "name": u["name"],
              "files": [_file_out(f) for f in files_by_unit.get(u["ext_id"], [])]}
             for u in urows]
    # safety net: a submodule without unit rows still shows its files
    orphan = [_file_out(f) for f in files_by_unit.get("", [])]
    if not units and orphan:
        units = [{"id": sid + ":0", "name": s["name"], "files": orphan}]

    resources = []
    for f in frows:
        if _yt_id(f["path"]):
            continue  # the primary video is already shown in the player
        if f["path"].startswith("http"):
            resources.append({"name": f["name"], "type": "link", "url": f["path"]})
        elif f["path"]:
            resources.append({"name": f["name"], "type": "program_file", "url": None})
    c.close()
    return {
        "id": s["ext_id"], "name": s["name"], "module_id": m["ext_id"], "module_name": m["name"],
        "est_min": s["est_min"], "video_id": video_id, "video_source": video_source,
        "video_title": s["video_title"], "resources": resources, "units": units,
        "doc_required_seconds": doc_required_seconds(s["est_min"]),
    }


def doc_required_seconds(est_min: float) -> int:
    lo = int(os.environ.get("DOC_MIN_SECONDS", "45"))
    hi = int(os.environ.get("DOC_MAX_SECONDS", "180"))
    per = float(os.environ.get("DOC_SPEED_PER_EST_MIN", "15"))
    return max(lo, min(hi, int(est_min * per)))


# ---------------------------------------------------------------- documents
# Per-language reading material. Real-video submodules get transcript-derived
# content; others get clearly-labeled stand-ins (noticeable changes, no client
# branding). Templates exist for all 4 supported languages.

DOC_TEMPLATES = {
    "en": {
        "standin_title": "Reading material — {name}",
        "standin_note": "Demo reading material generated for this proof-of-concept. "
                        "It is a stand-in for the official program content and is clearly "
                        "marked as demo. Topics covered in the full program for this unit "
                        "include the themes below.",
        "transcript_title": "Lesson reading — {name}",
        "transcript_note": "This document is derived from the lesson video transcript so you "
                           "can read along. Scroll to the end and spend the required time to "
                           "pass the document gate.",
        "sections": "Key themes",
        "themes": ["Core concepts and vocabulary", "How the pieces fit together",
                   "Practical examples and workflows", "Common pitfalls and best practices",
                   "Where this is used in the industry"],
        "para": "This section walks through the ideas behind \"{name}\" step by step. "
                "Focus on the definitions first, then the examples, then the summary points.",
    },
    "te": {
        "standin_title": "చదవడానికి సామగ్రి — {name}",
        "standin_note": "ఈ ప్రాఫ్-ఆఫ్-కాన్సెప్ట్ కోసం రూపొందించిన డెమో చదవడపు సామగ్రి ఇది. ఇది అధికారిక కార్యక్రమ సామగ్రికి బదులుగా వాడబడిన డెమో సామగ్రి మాత్రమే. ఈ యూనిట్లో పూర్తి కార్యక్రమంలో కప్ప覆盖 అయ్యే అంశాలు క్రింద ఉన్నాయి.",
        "transcript_title": "పాఠం చదవడపు సామగ్రి — {name}",
        "transcript_note": "ఈ పత్రం పాఠం వీడియో ట్రాన్స్‌క్రిప్ట్ నుండి తీసుకోబడింది. చివరివరకు స్క్రోల్ చేసి, అవసరమైన సమయం spend చేసి పాస్ అవ్వండి.",
        "sections": "ముఖ్య అంశాలు",
        "themes": [" mouల基本 భావనలు మరియు పదజాలం", "అంశాలు ఎలా అనుసంధానమవుతాయి",
                   "praైాктиక ఉదాహరణలు", "సాధారణ తప్పులు మరియు ఉత్తమ పద్ధతులు",
                   "పరిశ్రమలో ఉపయోగాలు"],
        "para": "ఈ విభాగం \"{name}\" వెనుక ఉన్న ఆలోచనలను దశలవారీగా వివరిస్తుంది.",
    },
    "kn": {
        "standin_title": "ಓದುವ ಸಾಮಗ್ರಿ — {name}",
        "standin_note": "ಈ ಪ್ರೂಫ್-ಆಫ್-ಕಾನ್ಸೆಪ್ಟ್‌ಗಾಗಿ ರೂಪಿಸಿದ ಡೆಮೋ ಓದುವ ಸಾಮಗ್ರಿ. ಇದು ಅಧಿಕೃತ ಕಾರ್ಯಕ್ರಮದ ಸಾಮಗ್ರಿಗೆ ಬದಲಿ ಡೆಮೋ ಸಾಮಗ್ರಿ ಮಾತ್ರ. ಪೂರ್ಣ ಕಾರ್ಯಕ್ರಮದಲ್ಲಿ ಈ ಘಟಕದಡಿ ಒಳಗೊಳ್ಳುವ ಅಂಶಗಳು ಕೆಳಗಿವೆ.",
        "transcript_title": "ಪಾಠದ ಓದುವ ಸಾಮಗ್ರಿ — {name}",
        "transcript_note": "ಈ ದಾಖಲೆ ಪಾಠದ ವೀಡಿಯೊ ಟ್ರಾನ್ಸ್‌ಕ್ರಿಪ್ಟ್‌ನಿಂದ ತೆಗೆದುಕೊಳ್ಳಲಾಗಿದೆ. ಕೊನೆಯವರೆಗೆ ಸ್ಕ್ರೋಲ್ ಮಾಡಿ ಅಗತ್ಯ ಸಮಯ ಕಳೆಯಿರಿ.",
        "sections": "ಮುಖ್ಯ ಅಂಶಗಳು",
        "themes": ["ಮೂಲ ಭಾವನೆಗಳು ಮತ್ತು ಪದಸಮೂಹ", "ಭಾಗಗಳು ಹೇಗೆ ಸೇರುತ್ತವೆ",
                   "ವ್ಯಾವಹಾರಿಕ ಉದಾಹರಣೆಗಳು", "ಸಾಮಾನ್ಯ ತಪ್ಪುಗಳು ಮತ್ತು ಉತ್ತಮ ಅಭ್ಯಾಸಗಳು",
                   "ಉದ್ಯಮದಲ್ಲಿ ಬಳಕೆ"],
        "para": "ಈ ವಿಭಾಗ \"{name}\" ಹಿಂದಿನ ಆಲೋಚನೆಗಳನ್ನು ಹಂತ ಹಂತವಾಗಿ ವಿವರಿಸುತ್ತದೆ.",
    },
    "gu": {
        "standin_title": "વાંચન સામગ્રી — {name}",
        "standin_note": "આ પ્રૂફ-ઓફ-કન્સેપ્ટ માટે બનાવેલ ડેમો વાંચન સામગ્રી છે. આ સત્તાવાર કાર્યક્રમની સામગ્રીનો વૈકલ્પિક ડેમો ઉપાય છે. પૂર્ણ કાર્યક્રમમાં આ યૂનિટના મુખ્ય વિષયો નીચે મુજબ છે.",
        "transcript_title": "પાઠનું વાંચન સામગ્રી — {name}",
        "transcript_note": "આ દસ્તાવેજ પાઠના વીડિયો ટ્રાન્સ્ક્રિપ્ટમાંથી લેવાયું છે. અંત સુધી સ્ક્રોલ કરો અને જરૂરી સમય વ્યય કરો.",
        "sections": "મુખ્ય વિષયો",
        "themes": ["મૂળભૂત ખ્યાલો અને શબ્દસમૂહ", "ભાગો કેવી રીતે જોડાય છે",
                   "વ્યવહારુ ઉદાહરણો", "સામાન્ય ભૂલો અને શ્રેષ્ઠ પદ્ધતિઓ",
                   "ઉદ્યોગમાં ઉપયોગ"],
        "para": "આ વિભાગ \"{name}\" પાછળના વિચારો તબક્કાવાર સમજાવે છે.",
    },
}
# fix accidental mixed-script typos in templates
DOC_TEMPLATES["te"]["standin_title"] = "చదవడానికి సామగ్రి — {name}"
DOC_TEMPLATES["te"]["themes"][0] = "మూలభూత భావనలు మరియు పదజాలం"
DOC_TEMPLATES["te"]["themes"][2] = "ప్రాక్టికల్ ఉదాహరణలు"
DOC_TEMPLATES["te"]["standin_note"] = ("ఈ ప్రూఫ్-ఆఫ్-కాన్సెప్ట్ కోసం రూపొందించిన డెమో చదవడపు సామగ్రి ఇది. "
    "ఇది అధికారిక కార్యక్రమ సామగ్రికి బదులుగా వాడబడిన డెమో సామగ్రి మాత్రమే. "
    "ఈ యూనిట్‌లో పూర్తి కార్యక్రమంలో కవర్ అయ్యే అంశాలు క్రింద ఉన్నాయి.")


def build_document(sid: str, lang: str) -> dict:
    c = conn()
    s = c.execute("SELECT * FROM submodules WHERE ext_id=?", (sid,)).fetchone()
    if not s:
        c.close()
        raise HTTPException(404, "not found")
    lang = lang if lang in config.LANGS else "en"
    t = DOC_TEMPLATES[lang]
    name = s["name"]

    doc = {
        "submodule_id": sid, "lang": lang,
        "title": "", "note": "", "source": "", "sections": [],
    }

    # transcript-derived document for real-video lessons
    transcript_lines = None
    if s["video_source"] == "real" and s["video_id"]:
        try:
            r = svc.call("GET", svc.MEDIA_SVC, f"/internal/transcript/{s['video_id']}",
                         params={"lang": "en"})
            transcript_lines = r.json().get("lines") or []
        except Exception:
            transcript_lines = None

    if transcript_lines:
        doc["source"] = "transcript"
        doc["title"] = t["transcript_title"].format(name=name)
        doc["note"] = t["transcript_note"]
        # group transcript into paragraphs of ~8 lines
        paras = []
        chunk = []
        for ln in transcript_lines:
            chunk.append(ln["text"])
            if len(chunk) >= 8:
                paras.append(" ".join(chunk)); chunk = []
        if chunk:
            paras.append(" ".join(chunk))
        doc["sections"] = [{"heading": name, "paragraphs": paras,
                            "timestamps": [ln["start"] for ln in transcript_lines[::8]]}]
    else:
        doc["source"] = "standin"
        doc["title"] = t["standin_title"].format(name=name)
        doc["note"] = t["standin_note"]
        paras = [t["para"].format(name=name)]
        for theme in t["themes"]:
            paras.append(f"• {theme}")
        paras.append(t["para"].format(name=name))
        doc["sections"] = [{"heading": t["sections"], "paragraphs": paras, "timestamps": []}]

    c.close()
    return doc


@app.get("/submodules/{sid}/document")
def document(sid: str, lang: str = "en", user: dict = Depends(security.current_user)):
    # the document is gated: only unlocked submodules may serve it
    try:
        r = svc.call("GET", svc.PROGRESS_SVC, f"/internal/unlocked",
                     params={"user_id": user["id"], "submodule_id": sid}, timeout=5)
        if not r.json().get("unlocked"):
            raise HTTPException(403, "submodule locked — pass the previous gates first")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(503, f"progress service unavailable: {e}")
    return build_document(sid, lang)


# ---------------------------------------------------------------- internal

@app.get("/internal/tree")
def internal_tree(_: None = Depends(security.require_internal)):
    """Ordered global submodule list (used by progress-svc for unlock logic).
    Includes doc_required_seconds so progress-svc never needs a second call."""
    c = conn()
    rows = c.execute(
        "SELECT s.ext_id, s.module_ext_id, s.name, s.est_min, s.video_id, s.video_source "
        "FROM submodules s JOIN modules m ON m.ext_id = s.module_ext_id "
        "ORDER BY m.sort, s.sort, CAST(s.ext_id AS INTEGER)").fetchall()
    c.close()
    out = []
    for r in rows:
        d = dict(r)
        d["doc_required_seconds"] = doc_required_seconds(r["est_min"])
        out.append(d)
    return {"submodules": out}


@app.get("/internal/submodule/{sid}")
def internal_submodule(sid: str, _: None = Depends(security.require_internal)):
    c = conn()
    s = c.execute("SELECT * FROM submodules WHERE ext_id=?", (sid,)).fetchone()
    c.close()
    if not s:
        raise HTTPException(404, "not found")
    d = dict(s)
    d["doc_required_seconds"] = doc_required_seconds(s["est_min"])
    return d


@app.get("/internal/document/{sid}")
def internal_document(sid: str, lang: str = "en",
                      _: None = Depends(security.require_internal)):
    """Service-to-service document access (assistant-svc RAG ingestion)."""
    if not re.match(r"^\d+$", sid):
        raise HTTPException(404, "not found")
    return build_document(sid, lang)


@app.get("/internal/file/{file_id}")
def internal_file(file_id: int, _: None = Depends(security.require_internal)):
    """File metadata by original FileID — used by media-svc to proxy program files."""
    c = conn()
    f = c.execute("SELECT src_id, submodule_ext_id, name, ftype, path FROM files WHERE src_id=?",
                  (file_id,)).fetchone()
    c.close()
    if not f or not f["path"]:
        raise HTTPException(404, "not found")
    return {"id": f["src_id"], "name": f["name"], "ftype": f["ftype"], "path": f["path"],
            "submodule_id": f["submodule_ext_id"]}


@app.post("/internal/rebuild")
def internal_rebuild(_: None = Depends(security.require_internal)):
    try:
        return fetch_and_build()
    except Exception as e:
        raise HTTPException(502, f"catalog fetch failed: {e}")


@app.get("/healthz")
def healthz():
    return {"ok": True, "service": "catalog",
            "loaded": conn().execute("SELECT v FROM meta WHERE k='built_at'").fetchone() is not None}