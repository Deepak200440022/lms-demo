# SecureLearn — Secure Multilingual LMS (POC)

A production-grade proof-of-concept LMS rebuilt from scratch (original UI, no
client branding) on top of the live course catalog API. It demonstrates the
three things the contract hinges on: **anti-cheat progress gating**, a
**multilingual experience (en/te/kn/gu)**, and an **AI study buddy with a 3D
avatar** — all enforced server-side inside a microservices architecture.

```
┌────────────────────────────── browser ──────────────────────────────┐
│  vanilla JS SPA (original design) · YouTube IFrame player w/ shield │
│  language dropdown · 3D study-buddy avatar (three.js)               │
└──────────────────────────────────┬──────────────────────────────────┘
                                   │ HTTPS (TLS, self-signed for POC)
                     ┌─────────────▼─────────────┐
                     │  gateway (nginx)          │  TLS · CSP/HSTS · rate limits
                     │  static frontend + /api/* │  runtime DNS to services
                     └──┬────┬────┬────┬────┬────┘
                        │    │    │    │    │
                   auth  catalog progress media assistant
                   (8001)(8002) (8003) (8004) (8005)      ← no published ports
```

## The three gates (pass ANY one — logical OR)

| Gate | Rule | Enforcement |
|------|------|-------------|
| 🎬 **Video** | ≥ 40% of duration in *verified* watch time | 5s heartbeats; server computes time from **its own clock**. 2× speed, big forward skips (>15s) and hidden tabs earn **zero** credit. |
| 📄 **Document** | scrolled ≥ 98% **and** elapsed ≥ per-unit time limit (different from video, derived from `EstimatedTime`) | scroll-depth heartbeats; server-side elapsed clock pauses when tab hidden. Available from the start. |
| 🤖 **Bot** | assessment ≥ 80% across 3 rounds — the bot decides, no visible timer | questions generated per submodule from its own content; wrong answers map back to **re-watch timestamps**. Available as soon as the submodule unlocks. |

The gates are **alternative paths**: a learner completes a submodule by
watching, by reading, *or* by passing the AI assessment — whichever they do
first unlocks the next unit **within the same module**. Modules are
independent programs: the first unit of every module is open from the start
(learners may jump between programs); sequencing and the OR gates apply only
inside a module. All gate states stay tracked server-side, so the dashboard
can show which path (or paths) a learner used.

All state lives in SQLite on the server. The client is untrusted: nonces
prevent heartbeat replay, OR-gate completion is decided server-side, and
document serving checks unlock state before responding.

## Structure, ordering & the document view

- Hierarchy mirrored 1:1 from the source catalog: Module → SubModule →
  Unit → File.
- Ordering matches the original site exactly: modules by `ModuleID`,
  submodules by `SubModuleID` (**numeric** — verified against the original
  module page card order), units by `UnitID`, files inside a unit by
  `SortingOrder` then `FileID`.
- The main pane shows **one file at a time** (like the original): a video
  file opens the protected player; a document file opens a **dedicated
  full-width document view** (title card + the sheet), so documents are
  never stacked under the video.
- Documents are the program's **real PDFs**, proxied through media-svc
  (unlock-gated) and rendered with pdf.js inside our own scroll container,
  keeping the ≥98% scroll proof server-verifiable.
- Empty placeholder units (e.g. "hlelo" in submodule 9) exist only in the
  client's private DB (`api/dropdown/getUnitsWithFiles/{id}` needs their
  session token). Every unit that has real content is shown; if empty
  placeholders must be mirrored too, export that endpoint once and the
  catalog ingest will consume it.

## Avatar showpiece (animated Rick Sanchez)

The study-buddy avatar is the product's centerpiece:

1. **`frontend/vendor/rick.glb`** (optional) — the real rigged Sketchfab
   model ("Rick Sanchez — Ready for UE4 Rigged", Exo404, CC BY 4.0). Drop
   the free account download in place and the app animates it by bone
   (idle breathing/sway, head look-around, talk gestures, wave).
2. **Procedural animated Rick** (default, zero downloads) — a fully
   hand-built three.js character: breathing, sway, eye saccades + blinks,
   talk lip-sync with brow raises and head nods, right-hand gestures
   while explaining, and a two-arm jump-spin-wave celebration dance when
   a gate passes.
3. **Sketchfab embed** — last-resort fallback when WebGL is unavailable.

CC BY attribution is always displayed in the stage footer.

## Themes

Light and dark themes with a one-click topbar toggle (🌙/☀️), persisted per
browser (`sl_theme` in localStorage) and applied before first paint on both
the login page and the app. The design system is CSS-variable driven, so
the light theme is a single override block — no duplicated stylesheets.

## Microservices

| Service | Port (internal) | Role |
|---------|-----------------|------|
| gateway | 8443 (public) | nginx TLS termination, security headers, rate limiting, static frontend |
| auth | 8001 | register/login, bcrypt hashing, JWT access+refresh with rotation, profile default language |
| catalog | 8002 | ingests `getAllActiveFiles`, normalizes modules→submodules→lessons, assigns real/demo videos, builds per-language documents |
| progress | 8003 | the gating brain: verified watch time, doc time+scroll, unlock ordering, nonce replay protection |
| media | 8004 | server-side YouTube transcript proxy with language-priority track selection (no API keys in the browser) |
| assistant | 8005 | RAG chat (TF-IDF retrieval over the **open submodule's** content), summaries, 3-round assessment, weakness→timestamp mapping, LLM bridge (OpenAI-compatible, server-side .env only) |

**State management:** every service persists to SQLite (WAL, autocommit,
serialized via a single shared connection + lock). Chat history, RAG chunk
cache and assessment state are keyed by `(user_id, submodule_id)` — the bot
only ever sees the unit the user has open, and switching units switches
context cleanly. All of it survives container restarts.

**Deadlock-free service graph:** the progress service keeps its submodule
order + per-unit doc-time requirements in a persisted `order_cache` table,
refreshed by a *background* thread — request paths never make blocking
inter-service calls that could form a cycle (catalog → progress → catalog).

## Languages

English, Telugu (తెలుగు), Kannada (ಕನ್ನಡ), Gujarati (ગુજરાતી):

- full UI translation (draft translations — a native reviewer should polish
  them before production),
- subtitle preference: player loads with `cc_lang_pref`/`hl` = user language,
- generated content (documents, summaries, assessment questions) in the
  selected language; the profile **default language** auto-applies at login.

> Third-party YouTube videos cannot be re-dubbed; where a translated audio
> track doesn't exist the original audio plays with the preferred subtitle
> track. Stand-in documents/summaries/quizzes are fully localized.

## Content policy

- The catalog API (`getAllActiveFiles`, 540 records → 15 modules) is the
  source of truth for structure.
- Module 1 (*AI Awareness For All*) uses its **real YouTube videos**; their
  transcripts become the reading material (RAG source).
- Submodules without videos get **clearly-labeled demo videos** (rotating
  from the real pool) and templated stand-in documents — noticeable changes,
  zero client branding, no client logo used anywhere.
- Module banners are generated original SVG art (deterministic per module).
- Nothing is downloaded from YouTube — videos stream; storage stays far
  below 5 GB (images ~400 MB, data < 50 MB).

## Security

- TLS at the gateway (self-signed for POC — browsers will warn, expected).
- Frontend and API are separate apps; services publish **no ports**.
- JWT access (30 min) + rotating refresh tokens; bcrypt password hashing.
- Per-request HMAC nonce on heartbeats (replay → 409); plausible-range
  validation; server-clock time accounting (see gates).
- Internal service-to-service calls require a shared secret header; the bot
  gate can only be closed by the assistant service.
- CSP, `X-Frame-Options`, `nosniff`, rate limits (auth: 30 req/min/IP).
- Secrets (JWT/HMAC/internal tokens, LLM URL+key) live **only** in the
  server-side `.env` (chmod 600) — never in frontend code, never in images.
  The original site's leaked YouTube API key pattern is not repeated: all
  third-party calls happen server-side.
- Player protection carried over from the source site: iframe shield,
  key interception, no right-click/drag on the player, YouTube chrome off.

## Video protection (what is and isn't possible)

YouTube embedding inherently exposes the video ID in the iframe `src` — the
browser needs it. Layers we control:

- server-side verified watch time (a copied URL earns **zero** gate progress —
  heartbeats, transcript, doc gate, RAG bot and assessment are all behind
  authenticated APIs)
- click shield, disabled native controls, keyboard intercept, right-click and
  drag blocked, iframe `title` stripped to `"video"` on ready

Owner-side one-time settings (required for real protection):

1. set course videos to **Unlisted** (no search/suggestion discovery)
2. enable **domain-restricted embedding** in YouTube Studio (embed refuses to
   play off-domain)

For DRM-grade protection the videos must move off YouTube to signed-token HLS
(e.g. Cloudflare Stream / Mux) — out of POC scope, documented as the upgrade
path.

## Run it

One command does everything — secrets, TLS cert, image build, start, and a
health-wait (idempotent; safe to re-run):

```bash
./scripts/install.sh             # first time on any machine (needs Docker)
./scripts/install.sh --rebuild   # after pulling new code
```

Then open **https://localhost:8443** (accept the self-signed warning;
http://localhost:8090 redirects to HTTPS). Demo login:
`demo@securelearn.local` / `Demo@12345`. Light/dark theme toggle sits in the
topbar next to the language selector.

Day-to-day:

```bash
docker compose up -d     # start the stack
docker compose down      # stop it
docker compose logs -f   # tail logs
```

The content catalog source is **not** part of the repo (deliberately): on
first run the installer prompts for `CATALOG_URL` (and writes
`CATALOG_FILE_BASE`) into `.env` — server-side only, never committed. Until
it is set, the app serves a clear configuration error instead of guessing.

### Tests

```bash
docker compose -f docker-compose.yml -f override-test.yml up -d   # tiny thresholds
python3 scripts/e2e_test.py                                        # full gate suite
docker compose -f docker-compose.yml up -d                         # back to real thresholds
```

The E2E suite verifies: auth, **OR-gating (a fresh user passing ONLY the
assessment, ONLY the document, or ONLY the video each unlocks the next
submodule)**, replay rejection, 2×-speed / skip / hidden-tab anti-cheat (zero
credit), honest-playback video pass, doc scroll+time pass, 3-round assessment,
scoped chat/summary/history, and document access control.

## Layout

```
secure-lms/
├── docker-compose.yml        # 6 services, one shared base image
├── override-test.yml         # test-only threshold overrides
├── .env                      # secrets (generated, chmod 600, never shipped)
├── nginx/                    # gateway config + certs
├── services/
│   ├── Dockerfile            # shared python image
│   ├── common/               # config, security (JWT/bcrypt), db, svc client
│   ├── auth/ catalog/ progress/ media/ assistant/
├── frontend/                 # original vanilla-JS SPA (no client assets)
│   ├── index.html app.html
│   ├── css/style.css         # design system
│   ├── js/ i18n.js api.js store.js auth.js app.js player.js bot.js
│   └── vendor/three.min.js   # avatar engine (r128, MIT)
├── scripts/                  # gen_env.sh, gen_certs.sh, e2e_test.py
└── data/                     # SQLite DBs + transcript cache (bind mount)
```

## Known POC limits (be transparent with the client)

- Self-signed certificate (use a real one / Let's Encrypt in production).
- te/kn/gu translations are drafts pending native review.
- Units without an upstream PDF fall back to generated reading material;
  videos are the course's own YouTube links (see "Video protection").
- Empty placeholder units in the source DB are not mirrored (see
  "Structure, ordering & the document view").
- SQLite is fine for a POC; swap to Postgres when scaling.
- Browser-level anti-tamper is best-effort: a determined user with devtools
  can simulate heartbeats, but the server-clock accounting + nonce + order
  enforcement make casual cheating pointless and audit trails clear.