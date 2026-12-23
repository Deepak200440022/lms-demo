"""assistant-svc — RAG study assistant + Gate-3 assessment bot.

STATE MANAGEMENT (strict):
  * every piece of state is keyed by (user_id, submodule_id) — the bot only
    ever knows about the submodule the user currently has open;
  * chat history, RAG chunk cache and assessment state persist in SQLite and
    survive restarts;
  * switching submodule => fresh scoped context, old context never leaks in.

LLM: OpenAI-compatible endpoint from server-side .env only. If unavailable,
the service degrades gracefully to deterministic extractive/template mode so
the POC always works.
"""
import json
import math
import os
import re
import sqlite3
import time
import uuid
from collections import Counter

import requests
from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field

from common import config, db, security, svc

DB_PATH = os.environ.get("DB_PATH", "/data/assistant.db")
app = FastAPI(title="securelearn-assistant", docs_url=None, redoc_url=None)
db.install_serialization_middleware(app)

ROUNDS = int(os.environ.get("BOT_ROUNDS", "3"))
Q_PER_ROUND = int(os.environ.get("BOT_QUESTIONS_PER_ROUND", "3"))
PASS_RATIO = float(os.environ.get("BOT_PASS_RATIO", "0.80"))

LANG_NAMES = {"en": "English", "te": "Telugu", "kn": "Kannada", "gu": "Gujarati"}


def conn() -> sqlite3.Connection:
    return db.connect(DB_PATH)


def init_db():
    c = conn()
    c.executescript("""
    CREATE TABLE IF NOT EXISTS chat_sessions (
      user_id INTEGER NOT NULL,
      submodule_id TEXT NOT NULL,
      lang TEXT DEFAULT 'en',
      messages TEXT NOT NULL DEFAULT '[]',
      updated_at REAL NOT NULL,
      PRIMARY KEY (user_id, submodule_id)
    );
    CREATE TABLE IF NOT EXISTS chunks (
      user_id INTEGER NOT NULL,
      submodule_id TEXT NOT NULL,
      idx INTEGER NOT NULL,
      text TEXT NOT NULL,
      ts REAL DEFAULT 0,
      PRIMARY KEY (user_id, submodule_id, idx)
    );
    CREATE TABLE IF NOT EXISTS assessments (
      id TEXT PRIMARY KEY,
      user_id INTEGER NOT NULL,
      submodule_id TEXT NOT NULL,
      lang TEXT DEFAULT 'en',
      status TEXT NOT NULL DEFAULT 'active',  -- active|completed|failed
      round INTEGER NOT NULL DEFAULT 1,
      questions TEXT NOT NULL DEFAULT '[]',
      q_index INTEGER NOT NULL DEFAULT 0,
      answers TEXT NOT NULL DEFAULT '[]',
      correct INTEGER NOT NULL DEFAULT 0,
      total_answered INTEGER NOT NULL DEFAULT 0,
      weak_segments TEXT NOT NULL DEFAULT '[]',
      updated_at REAL NOT NULL
    );
    """)
    c.commit()
    c.close()


init_db()


# ---------------------------------------------------------------- content scope

def get_scope_content(user_id: int, sid: str, lang: str) -> dict:
    """Fetch ONLY this submodule's content (transcript + document). Cached as chunks."""
    c = conn()
    rows = c.execute("SELECT idx, text, ts FROM chunks WHERE user_id=? AND submodule_id=? "
                     "ORDER BY idx", (user_id, sid)).fetchall()
    if rows:
        c.close()
        return {"chunks": [r["text"] for r in rows],
                "timestamps": [r["ts"] for r in rows], "cached": True}
    c.close()

    # submodule meta (video id)
    try:
        meta = svc.call("GET", svc.CATALOG_SVC, f"/internal/submodule/{sid}", timeout=15).json()
    except Exception as e:
        raise HTTPException(503, f"catalog unavailable: {e}")

    lines = []
    if meta.get("video_id"):
        try:
            t = svc.call("GET", svc.MEDIA_SVC,
                         f"/internal/transcript/{meta['video_id']}",
                         params={"lang": lang}, timeout=45).json()
            lines = t.get("lines") or []
        except Exception:
            lines = []

    try:
        doc = svc.call("GET", svc.CATALOG_SVC, f"/internal/document/{sid}",
                       params={"lang": lang}, timeout=15).json()
    except Exception:
        doc = {"sections": [], "title": meta.get("name", "")}

    chunks, timestamps = [], []
    # transcript chunks carry timestamps for deep-links
    if lines:
        buf, buf_ts = [], []
        for ln in lines:
            buf.append(ln["text"]); buf_ts.append(ln["start"])
            if len(buf) >= 10:
                chunks.append(" ".join(buf)); timestamps.append(buf_ts[0]); buf, buf_ts = [], []
        if buf:
            chunks.append(" ".join(buf)); timestamps.append(buf_ts[0])
    # document text chunks
    for sec in doc.get("sections", []):
        for p in sec.get("paragraphs", []):
            if len(p) > 40:
                chunks.append(p); timestamps.append(0.0)

    if not chunks:
        chunks = [f"{meta.get('name','Lesson')}: {meta.get('video_title','')}"]; timestamps = [0.0]

    c = conn()
    for i, (ch, ts) in enumerate(zip(chunks, timestamps)):
        c.execute("INSERT OR REPLACE INTO chunks (user_id, submodule_id, idx, text, ts) VALUES (?,?,?,?,?)",
                  (user_id, sid, i, ch, ts))
    c.commit()
    c.close()
    return {"chunks": chunks, "timestamps": timestamps, "cached": False, "meta": meta}


# ---------------------------------------------------------------- TF-IDF retrieval

_STOP = set("the a an and or of to in is are was were be been this that it its as at on for with "
            "would should can could we you they he she i not no yes do does did have has had".split())


def _tokens(text: str) -> list[str]:
    # Unicode word tokens — content may be in Hindi/Telugu/Kannada/Gujarati,
    # not just Latin script.
    return [w for w in re.findall(r"\w{2,}", text.lower(), re.UNICODE) if w not in _STOP]


def retrieve(query: str, chunks: list[str], timestamps: list[float], k: int = 4) -> list[dict]:
    if not chunks:
        return []
    q = Counter(_tokens(query))
    if not q:
        return []
    df = Counter()
    tfs = []
    for ch in chunks:
        tf = Counter(_tokens(ch))
        tfs.append(tf)
        df.update(tf.keys())
    N = len(chunks)
    scored = []
    for i, tf in enumerate(tfs):
        s = 0.0
        for term, qf in q.items():
            if term in tf:
                idf = math.log((N + 1) / (df[term] + 1)) + 1
                s += qf * tf[term] * idf * idf
        norm = math.sqrt(sum(v * v for v in tf.values())) or 1.0
        scored.append((s / norm, i))
    scored.sort(reverse=True)
    out = []
    for s, i in scored[:k]:
        if s <= 0:
            break
        out.append({"text": chunks[i], "ts": timestamps[i] if i < len(timestamps) else 0,
                    "score": round(s, 4)})
    return out


# ---------------------------------------------------------------- LLM client

def llm_available() -> bool:
    return bool(config.LLM_BASE_URL and config.LLM_API_KEY)


def llm_chat(messages: list[dict], timeout: int = 90, max_tokens: int = 1600) -> str | None:
    if not llm_available():
        return None
    try:
        r = requests.post(
            f"{config.LLM_BASE_URL.rstrip('/')}/chat/completions",
            headers={"Authorization": f"Bearer {config.LLM_API_KEY}"},
            json={"model": config.LLM_MODEL, "messages": messages,
                  "temperature": 0.4, "max_tokens": max_tokens},
            timeout=timeout)
        r.raise_for_status()
        # reasoning models may return content=None when the budget is eaten
        # by internal reasoning — treat that as "no answer" and fall back
        msg = r.json()["choices"][0].get("message") or {}
        content = msg.get("content")
        return content.strip() if isinstance(content, str) and content.strip() else None
    except Exception:
        return None


def _lang_instruction(lang: str) -> str:
    name = LANG_NAMES.get(lang, "English")
    if lang == "en":
        return "Reply in English."
    return f"Reply in {name} script. Keep technical terms in English when commonly used."


# ---------------------------------------------------------------- chat

class ChatIn(BaseModel):
    submodule_id: str
    message: str = Field(min_length=1, max_length=2000)
    lang: str = "en"


def _load_session(user_id: int, sid: str) -> list:
    c = conn()
    row = c.execute("SELECT messages FROM chat_sessions WHERE user_id=? AND submodule_id=?",
                    (user_id, sid)).fetchone()
    c.close()
    return json.loads(row["messages"]) if row else []


def _save_session(user_id: int, sid: str, lang: str, messages: list):
    c = conn()
    c.execute("""INSERT INTO chat_sessions (user_id, submodule_id, lang, messages, updated_at)
                 VALUES (?,?,?,?,?)
                 ON CONFLICT(user_id, submodule_id)
                 DO UPDATE SET lang=excluded.lang, messages=excluded.messages, updated_at=excluded.updated_at""",
              (user_id, sid, lang, json.dumps(messages, ensure_ascii=False), time.time()))
    c.commit()
    c.close()


@app.post("/chat")
def chat(body: ChatIn, user: dict = Depends(security.current_user)):
    lang = body.lang if body.lang in config.LANGS else user.get("lang", "en")
    scope = get_scope_content(user["id"], body.submodule_id, lang)   # <-- scoped to THIS submodule
    hits = retrieve(body.message, scope["chunks"], scope["timestamps"])
    if hits:
        context = "\n---\n".join(f"[{h['text'][:600]}]" for h in hits[:3])
    else:
        # cross-language fallback: lexical retrieval can miss when the
        # question language differs from the content language — hand the
        # (small) unit content to the LLM directly, it handles cross-lingual.
        context = "\n---\n".join(f"[{c[:600]}]" for c in scope["chunks"][:10]) \
            or "(no relevant content found)"

    history = _load_session(user["id"], body.submodule_id)[-12:]      # <-- scoped history
    system = ("You are the SecureLearn study assistant. You ONLY answer about the submodule the "
              "user has open, using ONLY the provided context. If the answer is not in the context, "
              "say so briefly and suggest what to re-watch. " + _lang_instruction(lang))
    messages = [{"role": "system", "content": system},
                {"role": "system", "content": f"CONTEXT:\n{context}"}]
    for m in history:
        messages.append({"role": m["role"], "content": m["content"]})
    messages.append({"role": "user", "content": body.message})

    answer = llm_chat(messages)
    if answer is None:
        # deterministic fallback: best-matching passages
        if hits:
            top = hits[0]["text"]
            answer = (top[:700] + ("…" if len(top) > 700 else ""))
        else:
            answer = "I could not find that in this submodule's material. Try rephrasing, or ask me to summarize the lesson."

    history.append({"role": "user", "content": body.message})
    history.append({"role": "assistant", "content": answer})
    _save_session(user["id"], body.submodule_id, lang, history[-40:])

    return {"answer": answer, "scoped_to": body.submodule_id,
            "sources": [{"ts": h["ts"], "snippet": h["text"][:160]} for h in hits[:3]],
            "llm": answer is not None and llm_available()}


@app.get("/history")
def history(submodule_id: str, user: dict = Depends(security.current_user)):
    return {"scoped_to": submodule_id, "messages": _load_session(user["id"], submodule_id)}


@app.delete("/history")
def clear_history(submodule_id: str, user: dict = Depends(security.current_user)):
    _save_session(user["id"], submodule_id, "en", [])
    return {"ok": True}


# ---------------------------------------------------------------- summary

@app.post("/summary")
def summary(body: ChatIn, user: dict = Depends(security.current_user)):
    lang = body.lang if body.lang in config.LANGS else user.get("lang", "en")
    scope = get_scope_content(user["id"], body.submodule_id, lang)
    text = "\n\n".join(scope["chunks"][:24])

    out = llm_chat([
        {"role": "system", "content": "You are a concise study assistant. " + _lang_instruction(lang)},
        {"role": "user", "content": "Summarize the following lesson material in 5-8 bullet points, "
                                    "covering the key ideas a learner must remember:\n\n" + text[:9000]},
    ])
    if out is None:
        # extractive fallback: first sentence of every other chunk
        bullets = []
        for i, ch in enumerate(scope["chunks"][:12]):
            sent = re.split(r"(?<=[.!?])\s+", ch.strip())
            if sent and sent[0]:
                bullets.append("• " + sent[0][:220])
        out = "\n".join(bullets[:8]) or "Summary unavailable — no content indexed yet."
    return {"summary": out, "scoped_to": body.submodule_id, "lang": lang}


# ---------------------------------------------------------------- assessment (Gate 3)

class AssessStartIn(BaseModel):
    submodule_id: str
    lang: str = "en"


class AssessAnswerIn(BaseModel):
    assessment_id: str
    choice: int


def _gen_questions_llm(scope_text: str, lang: str, n: int, weak_hints: list[str]) -> list[dict] | None:
    hint = ""
    if weak_hints:
        hint = ("Focus some questions on these weak areas the learner struggled with: "
                + " | ".join(weak_hints[:3]))
    out = llm_chat([
        {"role": "system", "content": "You create quiz questions. Respond with ONLY a JSON array."},
        {"role": "user", "content":
            f"From the material below, write {n} multiple-choice questions in {LANG_NAMES.get(lang,'English')}. "
            "Each item: {\"q\": str, \"options\": [4 strs], \"answer\": 0-3 index, \"source\": short quote "
            "from the material that contains the answer}. Vary difficulty. " + hint +
            "\n\nMATERIAL:\n" + scope_text[:9000]},
    ], max_tokens=3000, timeout=120)
    if not out:
        return None
    m = re.search(r"\[.*\]", out, re.S)
    if not m:
        return None
    try:
        items = json.loads(m.group(0))
    except Exception:
        return None
    qs = []
    for it in items[:n]:
        try:
            q, opts, ans = str(it["q"]), [str(o) for o in it["options"]], int(it["answer"])
            if len(opts) == 4 and 0 <= ans < 4:
                qs.append({"q": q, "options": opts, "answer": ans, "source": str(it.get("source", ""))})
        except Exception:
            continue
    return qs or None


def _gen_questions_fallback(chunks: list[str], timestamps: list[float], lang: str, n: int) -> list[dict]:
    """Deterministic fill-in-the-blank MCQs from salient sentences."""
    sents = []
    for i, ch in enumerate(chunks):
        for s in re.split(r"(?<=[.!?])\s+", ch):
            s = s.strip()
            if 40 <= len(s) <= 220:
                sents.append((s, timestamps[i] if i < len(timestamps) else 0))
    qs = []
    used = set()
    for s, ts in sents:
        if len(qs) >= n:
            break
        words = re.findall(r"[A-Za-z]{5,}", s)
        if not words:
            continue
        target = max(words, key=len)
        if target in used:
            continue
        used.add(target)
        blanked = s.replace(target, "______", 1)
        distractors = [w for w in re.findall(r"[A-Za-z]{5,}", " ".join(
            x[0] for x in sents if x[0] != s)) if w != target]
        # stable pseudo-random distractors
        distractors = sorted(set(distractors), key=lambda w: hash(w + s))[:3]
        while len(distractors) < 3:
            distractors.append(f"option{len(distractors)+1}")
        opts = [target] + distractors
        # deterministic shuffle
        seed = sum(ord(ch) for ch in s) % (len(opts) * 7 + 1)
        opts = opts[seed % 4:] + opts[:(seed % 4)]
        ans = opts.index(target)
        qs.append({"q": blanked, "options": opts, "answer": ans, "source": s[:160], "ts": ts})
    return qs


def _find_ts_for_quote(sid: str, quote: str) -> float:
    """Locate a source quote among the submodule's chunks -> transcript timestamp."""
    if not quote:
        return 0
    probe = quote[:60].lower()
    try:
        c = conn()
        rows = c.execute("SELECT ts, text FROM chunks WHERE submodule_id=? ORDER BY idx", (sid,)).fetchall()
        c.close()
        for r in rows:
            if probe and probe in (r["text"] or "").lower():
                return float(r["ts"] or 0)
    except Exception:
        pass
    return 0


def _assessment_row(c, aid) -> dict | None:
    row = c.execute("SELECT * FROM assessments WHERE id=?", (aid,)).fetchone()
    return dict(row) if row else None


def _public_question(q: dict) -> dict:
    return {"q": q["q"], "options": q["options"]}


@app.post("/assessment/start")
def assessment_start(body: AssessStartIn, user: dict = Depends(security.current_user)):
    lang = body.lang if body.lang in config.LANGS else user.get("lang", "en")
    sid = body.submodule_id

    # OR-gating: the assessment is one of THREE alternative paths — it is
    # available as soon as the submodule itself is unlocked (no video/doc
    # prerequisite). Unlock state is still verified server-side.
    try:
        g = svc.call("GET", svc.PROGRESS_SVC, "/internal/gates",
                     params={"user_id": user["id"], "submodule_id": sid}, timeout=10).json()
    except Exception as e:
        raise HTTPException(503, f"progress service unavailable: {e}")
    gates = g.get("gates", {})
    if not gates.get("_unlocked"):
        raise HTTPException(403, "this submodule is locked")
    if gates.get("bot", {}).get("status") == "passed":
        raise HTTPException(409, "assessment already passed for this submodule")

    scope = get_scope_content(user["id"], sid, lang)
    scope_text = "\n\n".join(scope["chunks"][:24])
    questions = _gen_questions_llm(scope_text, lang, Q_PER_ROUND, []) or \
                _gen_questions_fallback(scope["chunks"], scope["timestamps"], lang, Q_PER_ROUND)
    if not questions:
        raise HTTPException(503, "could not generate questions — content unavailable")

    aid = uuid.uuid4().hex[:16]
    c = conn()
    c.execute("""INSERT INTO assessments
                 (id, user_id, submodule_id, lang, status, round, questions, q_index,
                  answers, correct, total_answered, weak_segments, updated_at)
                 VALUES (?,?,?,?,?,1,?,0,'[]',0,0,'[]',?)""",
              (aid, user["id"], sid, lang, "active", json.dumps(questions, ensure_ascii=False), time.time()))
    c.commit()
    c.close()
    return {"assessment_id": aid, "round": 1, "total_rounds": ROUNDS,
            "questions": [_public_question(q) for q in questions],
            "scoped_to": sid}


@app.post("/assessment/answer")
def assessment_answer(body: AssessAnswerIn, user: dict = Depends(security.current_user)):
    c = conn()
    row = _assessment_row(c, body.assessment_id)
    if not row or row["user_id"] != user["id"]:
        c.close()
        raise HTTPException(404, "assessment not found")
    if row["status"] != "active":
        out = {k: row[k] for k in ("id", "status", "round", "correct", "total_answered")}
        out["weak_segments"] = json.loads(row["weak_segments"])
        out["questions_left"] = 0
        c.close()
        return out

    questions = json.loads(row["questions"])
    answers = json.loads(row["answers"])
    qi = row["q_index"]
    if qi >= len(questions):
        c.close()
        raise HTTPException(409, "no pending question")
    q = questions[qi]
    correct = (body.choice == q["answer"])
    answers.append({"q": q["q"], "choice": body.choice, "correct": correct})
    row_correct = row["correct"] + (1 if correct else 0)
    row_total = row["total_answered"] + 1

    weak = json.loads(row["weak_segments"])
    if not correct and q.get("source"):
        # map the wrong answer back to a re-watch timestamp: use the question's
        # own ts if present, else locate the source quote among this submodule's chunks
        ts = q.get("ts") or _find_ts_for_quote(row["submodule_id"], q["source"])
        weak.append({"quote": q["source"][:160], "ts": ts})

    rnd = row["round"]
    round_complete = (qi + 1) >= len(questions)
    next_round_questions = None
    status = "active"

    if round_complete:
        if rnd >= ROUNDS:
            # ---- final verdict ----
            score = row_correct / max(1, row_total)
            status = "passed" if score >= PASS_RATIO else "failed"
            if status == "passed":
                try:
                    svc.call("POST", svc.PROGRESS_SVC, "/internal/gate-pass", json={
                        "user_id": user["id"], "submodule_id": row["submodule_id"],
                        "gate": "bot",
                        "evidence": {"score": round(score, 3), "correct": row_correct,
                                     "total": row_total, "rounds": rnd},
                    }, timeout=10)
                except Exception:
                    status = "error"
            c.execute("UPDATE assessments SET status=?, correct=?, total_answered=?, "
                      "answers=?, weak_segments=?, updated_at=? WHERE id=?",
                      (status, row_correct, row_total, json.dumps(answers, ensure_ascii=False),
                       json.dumps(weak, ensure_ascii=False), time.time(), row["id"]))
            c.commit()
            row = _assessment_row(c, row["id"])
            c.close()
            total = row["total_answered"]
            score = row["correct"] / max(1, total)
            return {"assessment_id": row["id"], "status": status, "round": rnd,
                    "score": round(score, 3), "correct": row["correct"], "total": total,
                    "pass_ratio": PASS_RATIO, "weak_segments": weak,
                    "message": ("Great work — the bot verdict PASSED. Next submodule unlocked!"
                                if status == "passed" else
                                "Not quite — you need " + str(int(PASS_RATIO*100)) +
                                "% to pass. Review the weak spots below and try again.")}
        else:
            # next round, leaning on weak areas
            scope = get_scope_content(user["id"], row["submodule_id"], row["lang"])
            scope_text = "\n\n".join(scope["chunks"][:24])
            hints = [w["quote"] for w in weak]
            nq = _gen_questions_llm(scope_text, row["lang"], Q_PER_ROUND, hints) or \
                 _gen_questions_fallback(scope["chunks"], scope["timestamps"], row["lang"], Q_PER_ROUND)
            if not nq:
                status = "error"
                nq = []
            else:
                rnd += 1
                next_round_questions = nq
    c.execute("UPDATE assessments SET round=?, questions=?, q_index=?, answers=?, correct=?, "
              "total_answered=?, weak_segments=?, status=?, updated_at=? WHERE id=?",
              (rnd,
               json.dumps(next_round_questions if next_round_questions else questions, ensure_ascii=False),
               0 if next_round_questions else qi + 1,
               json.dumps(answers, ensure_ascii=False), row_correct, row_total,
               json.dumps(weak, ensure_ascii=False), status, time.time(), row["id"]))
    c.commit()
    row = _assessment_row(c, row["id"])
    c.close()

    out = {"assessment_id": row["id"], "status": status, "round": row["round"],
           "round_complete": round_complete,
           "correct_so_far": row_correct, "answered_so_far": row_total,
           "last_correct": correct}
    if next_round_questions:
        out["questions"] = [_public_question(q) for q in next_round_questions]
    elif status == "active" and row["q_index"] < len(json.loads(row["questions"])):
        out["questions"] = [_public_question(json.loads(row["questions"])[row["q_index"]])]
    return out


@app.get("/assessment/{aid}")
def assessment_get(aid: str, user: dict = Depends(security.current_user)):
    c = conn()
    row = _assessment_row(c, aid)
    c.close()
    if not row or row["user_id"] != user["id"]:
        raise HTTPException(404, "assessment not found")
    questions = json.loads(row["questions"])
    qi = row["q_index"]
    out = {"assessment_id": row["id"], "status": row["status"], "round": row["round"],
           "total_rounds": ROUNDS, "scoped_to": row["submodule_id"],
           "correct": row["correct"], "total_answered": row["total_answered"],
           "weak_segments": json.loads(row["weak_segments"])}
    if row["status"] == "active" and qi < len(questions):
        out["questions"] = [_public_question(questions[qi])]
    if row["status"] in ("passed", "failed"):
        total = max(1, row["total_answered"])
        out["score"] = round(row["correct"] / total, 3)
    return out


# ---------------------------------------------------------------- internal

@app.post("/internal/translate")
def internal_translate(body: dict, _: None = Depends(security.require_internal)):
    lang = body.get("lang", "en")
    text = body.get("text", "")[:8000]
    out = llm_chat([
        {"role": "system", "content": "Translate faithfully. " + _lang_instruction(lang)},
        {"role": "user", "content": text}])
    return {"text": out if out else text, "translated": bool(out)}


@app.get("/healthz")
def healthz():
    return {"ok": True, "service": "assistant", "llm": llm_available()}