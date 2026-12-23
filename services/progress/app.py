"""progress-svc — THE gating brain. All pass/fail decisions are made here,
on the server clock. The client is untrusted: heartbeats are replay-protected
by nonce, watch-time is computed from SERVER wall time (2x speed and big
skips simply do not accumulate).

Gates per submodule (logical OR — passing ANY ONE unlocks the next one):
  1. video — >= VIDEO_PASS_RATIO of duration in *verified* watch time
  2. doc   — scrolled to >= DOC_PASS_SCROLL AND elapsed >= per-submodule time limit
  3. bot   — assessment passed via assistant-svc (internal call only)

The three gates are ALTERNATIVE paths: a learner may complete a submodule by
watching, by reading, or by passing the AI assessment — whichever they do.
"""
import json
import os
import re
import sqlite3
import threading
import time

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field

from common import config, db, security, svc

DB_PATH = os.environ.get("DB_PATH", "/data/progress.db")
app = FastAPI(title="securelearn-progress", docs_url=None, redoc_url=None)
db.install_serialization_middleware(app)

GATES = ("video", "doc", "bot")
HB_MAX_WALL = 12.0        # max seconds of watch-time creditable per heartbeat
MAX_FORWARD_JUMP = 15.0   # forward seek bigger than this => not counted
NONCE_TTL = 600

# Order + doc-required + module cache: persisted in SQLite, refreshed by a
# BACKGROUND thread. Requests NEVER make blocking catalog calls — that removes
# the catalog->progress->catalog deadlock cycle entirely.
_order: list[str] = []
_order_mod: dict[str, str] = {}   # sid -> module ext id (modules are independent)
_docreq: dict[str, int] = {}
_cache_ready = threading.Event()


def conn() -> sqlite3.Connection:
    return db.connect(DB_PATH)


def init_db():
    c = conn()
    c.executescript("""
    CREATE TABLE IF NOT EXISTS gates (
      user_id INTEGER NOT NULL,
      submodule_id TEXT NOT NULL,
      gate TEXT NOT NULL,
      status TEXT NOT NULL DEFAULT 'pending',   -- pending|in_progress|passed
      data TEXT NOT NULL DEFAULT '{}',
      updated_at REAL NOT NULL,
      PRIMARY KEY (user_id, submodule_id, gate)
    );
    CREATE TABLE IF NOT EXISTS nonces (
      user_id INTEGER NOT NULL,
      nonce TEXT NOT NULL,
      created_at REAL NOT NULL,
      PRIMARY KEY (user_id, nonce)
    );
    CREATE TABLE IF NOT EXISTS order_cache (
      idx INTEGER PRIMARY KEY,
      sid TEXT NOT NULL,
      doc_required INTEGER NOT NULL DEFAULT 45,
      module TEXT NOT NULL DEFAULT ''
    );
    """)
    c.commit()
    cols = [r["name"] for r in c.execute("PRAGMA table_info(order_cache)").fetchall()]
    if "module" not in cols:
        c.execute("ALTER TABLE order_cache ADD COLUMN module TEXT NOT NULL DEFAULT ''")
    c.commit()
    c.close()


def _load_order_cache():
    global _order, _docreq, _order_mod
    c = conn()
    rows = c.execute("SELECT sid, doc_required, module FROM order_cache ORDER BY idx").fetchall()
    c.close()
    _order = [r["sid"] for r in rows]
    _docreq = {r["sid"]: r["doc_required"] for r in rows}
    _order_mod = {r["sid"]: r["module"] for r in rows}


init_db()
# populate the order cache from the persisted table before serving traffic
if conn().execute("SELECT COUNT(*) n FROM order_cache").fetchone()["n"]:
    _load_order_cache()


def _refresh_order_cache():
    """Background refresh — the ONLY place progress talks to catalog."""
    try:
        r = svc.call("GET", svc.CATALOG_SVC, "/internal/tree", timeout=15)
        items = r.json().get("submodules", [])
        if not items:
            return False
        c = conn()
        c.execute("DELETE FROM order_cache")
        for i, it in enumerate(items):
            c.execute("INSERT INTO order_cache (idx, sid, doc_required, module) VALUES (?,?,?,?)",
                      (i, it["ext_id"], int(it.get("doc_required_seconds", 45)),
                       str(it.get("module_ext_id", ""))))
        c.commit()
        c.close()
        _load_order_cache()
        _cache_ready.set()
        return True
    except Exception:
        return False


def _order_refresher():
    # first attempt right away (catalog may still be booting), then every 60s
    for attempt in range(10):
        if _refresh_order_cache():
            break
        time.sleep(3 + attempt * 2)
    while True:
        time.sleep(60)
        _refresh_order_cache()


threading.Thread(target=_order_refresher, daemon=True, name="order-refresher").start()


# ---------------------------------------------------------------- tree access

def submodule_order() -> list[str]:
    if _order:
        return _order
    # cold start fallback: one bounded synchronous attempt, never block long
    if not _cache_ready.is_set():
        _refresh_order_cache()
    return _order


def doc_required(sid: str) -> int:
    return _docreq.get(sid, int(os.environ.get("DOC_MIN_SECONDS", "45")))


# ---------------------------------------------------------------- state helpers

def get_gate(c: sqlite3.Connection, user_id: int, sid: str, gate: str) -> dict:
    row = c.execute("SELECT status, data FROM gates WHERE user_id=? AND submodule_id=? AND gate=?",
                    (user_id, sid, gate)).fetchone()
    if not row:
        return {"status": "pending", "data": {}}
    return {"status": row["status"], "data": json.loads(row["data"] or "{}")}


def put_gate(c: sqlite3.Connection, user_id: int, sid: str, gate: str,
             status: str, data: dict):
    c.execute("""INSERT INTO gates (user_id, submodule_id, gate, status, data, updated_at)
                 VALUES (?,?,?,?,?,?)
                 ON CONFLICT(user_id, submodule_id, gate)
                 DO UPDATE SET status=excluded.status, data=excluded.data, updated_at=excluded.updated_at""",
              (user_id, sid, gate, status, json.dumps(data), time.time()))


def any_passed(c: sqlite3.Connection, user_id: int, sid: str) -> bool:
    """OR-gating: the submodule is complete when ANY ONE gate is passed."""
    return any(get_gate(c, user_id, sid, g)["status"] == "passed" for g in GATES)


def is_unlocked(c: sqlite3.Connection, user_id: int, sid: str) -> bool:
    order = submodule_order()
    if sid not in order:
        return False
    idx = order.index(sid)
    if idx == 0:
        return True
    prev = order[idx - 1]
    # Modules are INDEPENDENT programs: the first unit of any module is open
    # from the start. Sequencing (and the OR gates) apply only WITHIN a module.
    if _order_mod.get(sid) != _order_mod.get(prev):
        return True
    return any_passed(c, user_id, prev)


def check_nonce(c: sqlite3.Connection, user_id: int, nonce: str):
    if not nonce or not re.match(r"^[A-Za-z0-9_-]{8,64}$", nonce):
        raise HTTPException(400, "bad nonce")
    now = time.time()
    c.execute("DELETE FROM nonces WHERE created_at < ?", (now - NONCE_TTL,))
    try:
        c.execute("INSERT INTO nonces (user_id, nonce, created_at) VALUES (?,?,?)",
                  (user_id, nonce, now))
    except sqlite3.IntegrityError:
        raise HTTPException(409, "replayed heartbeat")


# ---------------------------------------------------------------- heartbeat models

class HeartbeatIn(BaseModel):
    submodule_id: str = Field(min_length=1, max_length=32)
    gate: str
    nonce: str
    data: dict = Field(default_factory=dict)


# ---------------------------------------------------------------- video gate

def accumulate_video(c: sqlite3.Connection, user_id: int, sid: str, d: dict) -> dict:
    now = time.time()
    st = get_gate(c, user_id, sid, "video")
    data = st["data"]

    position = d.get("position")
    duration = d.get("duration")
    hidden = bool(d.get("hidden", False))
    if not isinstance(position, (int, float)) or not isinstance(duration, (int, float)):
        raise HTTPException(400, "position/duration required")
    if not (0 <= duration <= 14400) or not (-30 <= position <= duration + 60):
        raise HTTPException(400, "implausible playback values")

    if st["status"] == "passed":
        return {"gate": "video", "status": "passed", **data}

    last_ts = data.get("last_server_ts")
    last_pos = data.get("last_position")
    verified = float(data.get("verified", 0.0))

    if last_ts is not None and not hidden:
        wall = min(now - float(last_ts), HB_MAX_WALL)
        if wall > 1.0:  # ignore sub-second flapping
            jump = float(position) - float(last_pos or 0.0)
            rate = jump / wall
            # Rules: 2x speed does not count; big forward skips do not count;
            # hidden tab does not count; only honest 1x-ish forward playback counts.
            if 0 < rate <= 1.05 and jump <= MAX_FORWARD_JUMP:
                verified += wall * min(rate, 1.05)
            # backward seeks / pauses / fast-forward / hidden: no credit

    data.update(verified=round(verified, 2), duration=float(duration),
                last_server_ts=now, last_position=float(position))

    ratio = float(os.environ.get("VIDEO_PASS_RATIO", "0.40"))
    required = round(ratio * float(duration), 2)
    data["required"] = required

    if verified >= required and required > 0:
        data["passed_at"] = now
        put_gate(c, user_id, sid, "video", "passed", data)
        status = "passed"
    else:
        data["progress"] = round(min(1.0, verified / required) if required > 0 else 0, 4)
        put_gate(c, user_id, sid, "video", "in_progress", data)
        status = "in_progress"
    return {"gate": "video", "status": status, **data}


# ---------------------------------------------------------------- doc gate

def accumulate_doc(c: sqlite3.Connection, user_id: int, sid: str, d: dict) -> dict:
    now = time.time()
    # OR-gating: the document is an independent path — no video prerequisite
    st = get_gate(c, user_id, sid, "doc")
    data = st["data"]
    if st["status"] == "passed":
        return {"gate": "doc", "status": "passed", **data}

    hidden = bool(d.get("hidden", False))
    scroll = d.get("scroll")
    if not isinstance(scroll, (int, float)) or not (0 <= scroll <= 1):
        raise HTTPException(400, "scroll 0..1 required")

    required = doc_required(sid)
    elapsed = float(data.get("elapsed", 0.0))
    last_ts = data.get("last_server_ts")

    if last_ts is not None and not hidden:
        elapsed += min(now - float(last_ts), HB_MAX_WALL)
    if last_ts is None and not hidden:
        data["started_at"] = now

    max_scroll = max(float(data.get("max_scroll", 0.0)), float(scroll))
    data.update(elapsed=round(elapsed, 2), max_scroll=round(max_scroll, 4),
                required=required, last_server_ts=now)
    data["time_progress"] = round(min(1.0, elapsed / required), 4) if required else 0
    data["scroll_progress"] = round(min(1.0, max_scroll / float(os.environ.get("DOC_PASS_SCROLL", "0.98"))), 4)

    if elapsed >= required and max_scroll >= float(os.environ.get("DOC_PASS_SCROLL", "0.98")):
        data["passed_at"] = now
        put_gate(c, user_id, sid, "doc", "passed", data)
        status = "passed"
    else:
        put_gate(c, user_id, sid, "doc", "in_progress", data)
        status = "in_progress"
    return {"gate": "doc", "status": status, **data}


# ---------------------------------------------------------------- endpoints

@app.post("/heartbeat")
def heartbeat(body: HeartbeatIn, user: dict = Depends(security.current_user)):
    if not re.match(r"^\d+$", body.submodule_id):
        raise HTTPException(400, "bad submodule id")
    c = conn()
    try:
        check_nonce(c, user["id"], body.nonce)
        if not is_unlocked(c, user["id"], body.submodule_id):
            c.commit()
            raise HTTPException(403, "submodule locked")
        if body.gate == "video":
            out = accumulate_video(c, user["id"], body.submodule_id, body.data)
        elif body.gate == "doc":
            out = accumulate_doc(c, user["id"], body.submodule_id, body.data)
        else:
            raise HTTPException(403, "bot gate is decided by the assessment service only")
        c.commit()
        return out
    finally:
        c.close()


def gate_view(c: sqlite3.Connection, user_id: int, sid: str) -> dict:
    out = {}
    for g in GATES:
        st = get_gate(c, user_id, sid, g)
        out[g] = {"status": st["status"], "data": st["data"]}
    return out


@app.get("/state")
def state(submodule_id: str, user: dict = Depends(security.current_user)):
    c = conn()
    if not re.match(r"^\d+$", submodule_id):
        c.close()
        raise HTTPException(400, "bad submodule id")
    unlocked = is_unlocked(c, user["id"], submodule_id)
    gates = gate_view(c, user["id"], submodule_id) if unlocked else \
        {g: {"status": "locked", "data": {}} for g in GATES}
    c.close()
    return {"submodule_id": submodule_id, "unlocked": unlocked, "gates": gates,
            # OR-gating: the submodule counts as passed when ANY ONE gate passed
            "module_passed": any(gates[g]["status"] == "passed" for g in GATES)}


@app.get("/tree")
def tree(user: dict = Depends(security.current_user)):
    order = submodule_order()
    c = conn()
    out = []
    for sid in order:
        out.append({"submodule_id": sid,
                    "unlocked": is_unlocked(c, user["id"], sid),
                    "passed": any_passed(c, user["id"], sid),   # OR: any gate done
                    "gates": gate_view(c, user["id"], sid)})
    c.close()
    return {"tree": out}


# ---------------------------------------------------------------- internal

@app.get("/internal/unlocked")
def internal_unlocked(user_id: int, submodule_id: str,
                      _: None = Depends(security.require_internal)):
    c = conn()
    ok = is_unlocked(c, int(user_id), submodule_id)
    c.close()
    return {"unlocked": ok}


@app.get("/internal/gates")
def internal_gates(user_id: int, submodule_id: str,
                   _: None = Depends(security.require_internal)):
    """Full gate state for another service (assistant-svc order enforcement)."""
    c = conn()
    gates = gate_view(c, int(user_id), submodule_id)
    gates["_unlocked"] = is_unlocked(c, int(user_id), submodule_id)
    c.close()
    return {"gates": gates}


@app.post("/internal/gate-pass")
def internal_gate_pass(body: dict, _: None = Depends(security.require_internal)):
    """Called by assistant-svc after a passed assessment. Never client-reachable."""
    user_id = int(body.get("user_id", 0))
    sid = str(body.get("submodule_id", ""))
    evidence = body.get("evidence", {})
    if body.get("gate") != "bot" or not user_id or not sid:
        raise HTTPException(400, "bad request")
    c = conn()
    try:
        # OR-gating: the bot verdict stands on its own — no video/doc prerequisite
        st = get_gate(c, user_id, sid, "bot")
        if st["status"] != "passed":
            data = dict(st["data"])
            data.update(evidence=evidence, passed_at=time.time())
            put_gate(c, user_id, sid, "bot", "passed", data)
        c.commit()
        return {"ok": True}
    finally:
        c.close()


@app.get("/healthz")
def healthz():
    return {"ok": True, "service": "progress"}