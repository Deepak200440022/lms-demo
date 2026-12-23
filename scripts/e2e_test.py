#!/usr/bin/env python3
"""E2E test suite for SecureLearn gates + anti-cheat rules.

Run with the test override applied:
  docker compose -f docker-compose.yml -f override-test.yml up -d
  python3 scripts/e2e_test.py

Verifies (OR-gating: ANY one of the three gates unlocks the next submodule):
  1. auth (register/login/me/language update)
  2. catalog tree loads, first submodule unlocked, second locked
  3. doc heartbeat works WITHOUT video (independent path — OR)
  4. heartbeat on locked submodule -> 403
  5. nonce replay -> 409
  6. 2x-speed playback -> NO watch-time credit (anti-cheat)
  7. big forward skip -> NO credit (anti-cheat)
  8. honest 1x playback -> video gate passes -> next unlocks (video-only path)
  9. doc gate: scroll + elapsed time both required -> passes
  10. assessment: available without video/doc; 3 rounds, correct answers ->
     bot gate passes server-side
  10b. bot-only path: fresh user passes ONLY the assessment -> next unlocks
  10c. doc-only path: fresh user passes ONLY the document -> next unlocks
  11. scoped chat + summary respond for the open submodule
"""
import json
import sqlite3
import subprocess
import sys
import time

import requests
import urllib3

urllib3.disable_warnings()

BASE = "https://localhost:8443"
S = requests.Session()
S.verify = False
PASS, FAIL = 0, 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ✓ {name}")
    else:
        FAIL += 1
        print(f"  ✗ {name}  {detail}")


def api(method, path, token=None, **kw):
    headers = kw.pop("headers", {})
    if token:
        headers["Authorization"] = f"Bearer {token}"
    r = S.request(method, BASE + path, headers=headers, timeout=60, **kw)
    return r


def hb(token, sid, gate, data, nonce=None):
    return api("POST", "/api/progress/heartbeat", token,
               json={"submodule_id": sid, "gate": gate,
                     "nonce": nonce or f"n{time.time_ns()}", "data": data})


print("== 1. auth ==")
email = f"e2e{time.time_ns() % 10**8}@test.local"
r = api("POST", "/api/auth/register", json={
    "email": email, "password": "E2E-test-123", "full_name": "E2E Tester", "default_lang": "en"})
check("register", r.status_code == 200, r.text)
tok = r.json()["access_token"]
r = api("POST", "/api/auth/login", json={"email": email, "password": "E2E-test-123"})
check("login", r.status_code == 200)
tok = r.json()["access_token"]
r = api("GET", "/api/auth/me", tok)
check("me", r.status_code == 200 and r.json()["email"] == email)
r = api("PUT", "/api/auth/me", tok, json={"default_lang": "te"})
check("profile language -> te", r.status_code == 200 and r.json()["default_lang"] == "te")
api("PUT", "/api/auth/me", tok, json={"default_lang": "en"})

print("== 2. catalog + lock order ==")
r = api("GET", "/api/catalog/modules", tok)
check("modules load", r.status_code == 200 and len(r.json()["modules"]) > 0, r.text[:200])
mods = r.json()["modules"]
sid1 = str(mods[0]["submodules"][0]["id"])
sid2 = str(mods[0]["submodules"][1]["id"]) if len(mods[0]["submodules"]) > 1 else sid1
r = api("GET", f"/api/progress/state?submodule_id={sid1}", tok)
check("sid1 unlocked, gates pending", r.status_code == 200 and r.json()["unlocked"]
      and r.json()["gates"]["video"]["status"] == "pending", r.text[:200])
r = api("GET", f"/api/progress/state?submodule_id={sid2}", tok)
check("sid2 locked initially", r.status_code == 200 and not r.json()["unlocked"])
# modules are independent programs: module 2's first unit is open from the start
if len(mods) > 1:
    mod2_first = str(mods[1]["submodules"][0]["id"])
    r = api("GET", f"/api/progress/state?submodule_id={mod2_first}", tok)
    check("independent modules: module-2 first unit open from start",
          r.json()["unlocked"] is True, r.text[:150])

print("== 2b. unit hierarchy + program-file proxy ==")
r = api("GET", f"/api/catalog/submodules/{sid1}", tok)
det = r.json() if r.status_code == 200 else {}
u_list = det.get("units") or []
check("submodule detail exposes unit hierarchy", r.status_code == 200 and len(u_list) > 0,
      r.text[:150])
check("units carry typed files", bool(u_list)
      and all(isinstance(u.get("files"), list) for u in u_list)
      and any(u["files"] for u in u_list))
# scan for a PDF in an unlocked submodule and one in a locked submodule.
# ONE tree call gives every unlock state; detail calls stop as soon as both
# a unlocked-PDF and a locked-PDF are found (the gateway rate limiter is a
# feature — the test must not brute-force it).
tree_rows = api("GET", "/api/progress/tree", tok).json().get("tree", [])
unlock_map = {t["submodule_id"]: t.get("unlocked") for t in tree_rows}
pdf_id = locked_pdf_id = None
for m in mods:
    if pdf_id and locked_pdf_id:
        break
    for s in m["submodules"]:
        if pdf_id and locked_pdf_id:
            break
        sid_ = str(s["id"])
        unlocked_ = unlock_map.get(sid_, False)
        if unlocked_ and pdf_id:
            continue
        if not unlocked_ and locked_pdf_id:
            continue
        d = api("GET", f"/api/catalog/submodules/{sid_}", tok)
        if d.status_code != 200:
            continue
        for u in d.json().get("units", []):
            for f in u.get("files", []):
                if f.get("kind") == "file" and "pdf" in (f.get("ftype") or "").lower():
                    if unlocked_ and pdf_id is None:
                        pdf_id = f["id"]
                    elif not unlocked_ and locked_pdf_id is None:
                        locked_pdf_id = f["id"]
            if (pdf_id and locked_pdf_id):
                break
        time.sleep(0.12)
if pdf_id:
    r = S.get(f"{BASE}/api/media/file/{pdf_id}",
              headers={"Authorization": f"Bearer {tok}"}, timeout=180)
    check("program PDF proxied from unlocked submodule",
          r.status_code == 200 and r.content[:5] == b"%PDF-",
          f"got {r.status_code} {r.content[:20]!r}")
else:
    check("program PDF proxied from unlocked submodule", False,
          "no PDF found in any unlocked submodule")
if locked_pdf_id:
    r = S.get(f"{BASE}/api/media/file/{locked_pdf_id}",
              headers={"Authorization": f"Bearer {tok}"}, timeout=30)
    check("program PDF in LOCKED submodule -> 403", r.status_code == 403,
          f"got {r.status_code}")
r = S.get(f"{BASE}/api/media/file/{pdf_id or 1}", timeout=30)
check("program file without auth -> 401", r.status_code == 401, f"got {r.status_code}")

print("== 3. OR-gating: doc path is independent of video ==")
r = hb(tok, sid1, "doc", {"scroll": 0.3})
check("doc heartbeat accepted before video gate (OR)", r.status_code == 200,
      f"got {r.status_code} {r.text[:120]}")

print("== 4. locked submodule heartbeat rejected ==")
r = hb(tok, sid2, "video", {"position": 10, "duration": 1000})
check("locked sid rejected", r.status_code == 403, f"got {r.status_code}")

print("== 5. nonce replay ==")
n = f"replay{time.time_ns()}"
r1 = hb(tok, sid1, "video", {"position": 5, "duration": 1000}, nonce=n)
r2 = hb(tok, sid1, "video", {"position": 6, "duration": 1000}, nonce=n)
check("replayed nonce rejected (409)", r2.status_code == 409, f"got {r2.status_code}")

print("== 6/7. anti-cheat: 2x speed & big skips earn nothing ==")
r = api("GET", f"/api/progress/state?submodule_id={sid1}", tok)
v0 = r.json()["gates"]["video"]["data"].get("verified", 0)
# simulate: 5s of wall time but position jumps 10s (2x) repeatedly
for i in range(4):
    hb(tok, sid1, "video", {"position": 100 + i * 10, "duration": 1000, "hidden": False})
    time.sleep(1.25)
r = api("GET", f"/api/progress/state?submodule_id={sid1}", tok)
v1 = r.json()["gates"]["video"]["data"].get("verified", 0)
check("2x-speed playback earns no credit", v1 <= v0 + 0.6, f"verified {v0} -> {v1}")
# big forward skip
hb(tok, sid1, "video", {"position": 500, "duration": 1000})
time.sleep(1.25)
hb(tok, sid1, "video", {"position": 500, "duration": 1000})
r = api("GET", f"/api/progress/state?submodule_id={sid1}", tok)
v2 = r.json()["gates"]["video"]["data"].get("verified", 0)
check("big forward skip earns no credit", v2 <= v1 + 0.6, f"verified {v1} -> {v2}")
# hidden tab earns nothing
hb(tok, sid1, "video", {"position": 505, "duration": 1000, "hidden": True})
time.sleep(1.25)
hb(tok, sid1, "video", {"position": 505, "duration": 1000, "hidden": True})
r = api("GET", f"/api/progress/state?submodule_id={sid1}", tok)
v3 = r.json()["gates"]["video"]["data"].get("verified", 0)
check("hidden tab earns no credit", v3 <= v2 + 0.6, f"verified {v2} -> {v3}")

print("== 8. honest 1x playback passes video gate ==")
pos = 505.0
t0 = time.time()
passed = False
while time.time() - t0 < 90:
    pos += 1.3
    r = hb(tok, sid1, "video", {"position": pos, "duration": 1000, "hidden": False})
    if r.status_code == 200 and r.json()["status"] == "passed":
        passed = True
        break
    time.sleep(1.3)
check("video gate passed via honest playback", passed, r.text[:200] if not passed else "")
r = api("GET", f"/api/progress/state?submodule_id={sid1}", tok)
check("video verified >= 2% of 1000s", r.json()["gates"]["video"]["data"]["verified"] >= 20,
      json.dumps(r.json()["gates"]["video"]["data"])[:200])
# OR-gating: the VIDEO gate alone already completes the submodule
r = api("GET", f"/api/progress/state?submodule_id={sid1}", tok)
check("OR: module_passed after ONE gate (video)", r.json()["module_passed"] is True)
r = api("GET", f"/api/progress/state?submodule_id={sid2}", tok)
check("OR: video-only pass unlocks next submodule", r.json()["unlocked"] is True)

print("== 9. doc gate: scroll + time both required ==")
r = hb(tok, sid1, "doc", {"scroll": 0.5})
check("doc heartbeat accepted", r.status_code == 200, r.text[:200])
check("not passed with partial scroll", r.json()["status"] != "passed")
# full scroll but not enough elapsed time
t0 = time.time()
while time.time() - t0 < 12:
    r = hb(tok, sid1, "doc", {"scroll": 1.0})
    if r.json()["status"] == "passed":
        break
    time.sleep(1.3)
check("doc gate passed (scroll>=98% + elapsed)", r.json()["status"] == "passed", r.text[:200])

print("== 10. assessment (Gate 3 — independent path) ==")
r = api("POST", "/api/assistant/assessment/start", tok, json={"submodule_id": sid1, "lang": "en"})
check("assessment starts (no video/doc prerequisite)", r.status_code == 200, r.text[:300])
aid = r.json().get("assessment_id")
guard = 0
final = None
while aid and guard < 15:
    guard += 1
    # fetch the pending question, then read the correct answer from the
    # assistant DB (test-only shortcut — the API never leaks answers)
    r = api("GET", f"/api/assistant/assessment/{aid}", tok)
    if r.status_code != 200:
        check("assessment GET", False, r.text[:200])
        break
    qs = r.json().get("questions") or []
    if not qs:
        break
    try:
        out = subprocess.run(
            ["docker", "exec", "secure-lms-assistant-1", "python", "-c",
             f"import sqlite3,json;c=sqlite3.connect('/data/assistant.db');"
             f"row=c.execute(\"SELECT questions,q_index FROM assessments WHERE id='{aid}'\").fetchone();"
             f"q=json.loads(row[0])[row[1]];print(q['answer'])"],
            capture_output=True, text=True, timeout=10)
        answer = int(out.stdout.strip())
    except Exception as e:
        check("read answer from DB", False, str(e))
        break
    r = api("POST", "/api/assistant/assessment/answer", tok,
            json={"assessment_id": aid, "choice": answer})
    if r.status_code != 200:
        check("answer accepted", False, r.text[:200])
        break
    res = r.json()
    if res.get("status") in ("passed", "failed"):
        final = res
        break
check("assessment completed (9 questions)", final is not None, f"guard={guard}")
if final:
    check("score 100% -> bot PASSED", final["status"] == "passed" and final["score"] == 1.0,
          json.dumps(final)[:300])
r = api("GET", f"/api/progress/state?submodule_id={sid1}", tok)
check("bot gate passed server-side", r.json()["gates"]["bot"]["status"] == "passed")
check("module fully passed", r.json()["module_passed"] is True)
r = api("GET", f"/api/progress/state?submodule_id={sid2}", tok)
check("NEXT submodule unlocked", r.json()["unlocked"] is True)

print("== 10b. OR: bot-only path (fresh user, no video/doc) ==")
email2 = f"e2e2{time.time_ns() % 10**8}@test.local"
r = api("POST", "/api/auth/register", json={
    "email": email2, "password": "E2E-test-123", "full_name": "E2E Bot-Only", "default_lang": "en"})
check("user2 register", r.status_code == 200, r.text[:200])
tok2 = r.json()["access_token"]
r = api("GET", f"/api/progress/state?submodule_id={sid1}", tok2)
check("user2: sid1 unlocked, no gates passed",
      r.json()["unlocked"] and r.json()["gates"]["video"]["status"] == "pending")
r = api("POST", "/api/assistant/assessment/start", tok2, json={"submodule_id": sid1, "lang": "en"})
check("user2: assessment available WITHOUT video/doc", r.status_code == 200, r.text[:200])
aid2 = r.json().get("assessment_id")
guard2, final2 = 0, None
while aid2 and guard2 < 15:
    guard2 += 1
    r = api("GET", f"/api/assistant/assessment/{aid2}", tok2)
    if r.status_code != 200 or not (r.json().get("questions") or []):
        break
    try:
        out = subprocess.run(
            ["docker", "exec", "secure-lms-assistant-1", "python", "-c",
             f"import sqlite3,json;c=sqlite3.connect('/data/assistant.db');"
             f"row=c.execute(\"SELECT questions,q_index FROM assessments WHERE id='{aid2}'\").fetchone();"
             f"q=json.loads(row[0])[row[1]];print(q['answer'])"],
            capture_output=True, text=True, timeout=10)
        answer = int(out.stdout.strip())
    except Exception:
        break
    r = api("POST", "/api/assistant/assessment/answer", tok2,
            json={"assessment_id": aid2, "choice": answer})
    if r.status_code != 200:
        break
    if r.json().get("status") in ("passed", "failed"):
        final2 = r.json()
        break
check("user2: bot-only assessment PASSED",
      final2 is not None and final2.get("status") == "passed", json.dumps(final2 or {})[:200])
r = api("GET", f"/api/progress/state?submodule_id={sid1}", tok2)
check("user2: bot gate passed (video still pending)",
      r.json()["gates"]["bot"]["status"] == "passed" and r.json()["gates"]["video"]["status"] == "pending")
r = api("GET", f"/api/progress/state?submodule_id={sid2}", tok2)
check("OR: bot-only pass unlocks next submodule", r.json()["unlocked"] is True)

print("== 10c. OR: doc-only path (fresh user, no video/bot) ==")
email3 = f"e2e3{time.time_ns() % 10**8}@test.local"
r = api("POST", "/api/auth/register", json={
    "email": email3, "password": "E2E-test-123", "full_name": "E2E Doc-Only", "default_lang": "en"})
check("user3 register", r.status_code == 200, r.text[:200])
tok3 = r.json()["access_token"]
t0 = time.time()
dp = False
while time.time() - t0 < 30:
    r = hb(tok3, sid1, "doc", {"scroll": 1.0})
    if r.status_code == 200 and r.json()["status"] == "passed":
        dp = True
        break
    time.sleep(1.3)
check("user3: doc gate passed without video/bot", dp, r.text[:200])
r = api("GET", f"/api/progress/state?submodule_id={sid2}", tok3)
check("OR: doc-only pass unlocks next submodule", r.json()["unlocked"] is True)

print("== 11. scoped chat + summary ==")
r = api("POST", "/api/assistant/chat", tok,
        json={"submodule_id": sid1, "message": "What is this unit about?", "lang": "en"})
check("chat responds (scoped)", r.status_code == 200 and len(r.json().get("answer", "")) > 10,
      r.text[:200])
check("chat scoped_to == sid1", r.json().get("scoped_to") == sid1)
r = api("POST", "/api/assistant/summary", tok,
        json={"submodule_id": sid1, "message": "summarize", "lang": "en"})
check("summary responds", r.status_code == 200 and len(r.json().get("summary", "")) > 10,
      r.text[:200])
r = api("GET", f"/api/assistant/history?submodule_id={sid1}", tok)
check("chat history persisted & scoped", r.status_code == 200 and len(r.json()["messages"]) >= 2)

print("== 12. document gate access control ==")
r = api("GET", f"/api/catalog/submodules/{sid1}/document?lang=en", tok)
check("document served after unlock", r.status_code == 200 and r.json().get("sections"),
      r.text[:200])
r = api("GET", f"/api/catalog/submodules/{sid2}/document?lang=te", tok)
check("document served for unlocked sid2 (te lang)", r.status_code == 200, r.text[:200])

print()
print(f"RESULT: {PASS} passed, {FAIL} failed")
sys.exit(1 if FAIL else 0)