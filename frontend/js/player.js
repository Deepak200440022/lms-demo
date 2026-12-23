/* =========================================================
 * player.js — protected player view + gate manager.
 *
 * Structure mirrors the original course site exactly:
 *   LEFT  "Content" sidebar — unit cards that expand into
 *         their files (video / document / link) with Done
 *         marks, plus an "Assessments" group (the AI quiz).
 *   MAIN  file nav bar (Unit: … · file · status · Prev ·
 *         i/N · ⬅ BACK TO SUBMODULES · Next), the protected
 *         player, the OR-gate tracker, and transcript /
 *         document panes.
 *
 * Gates (server-decided, OR — pass ANY one):
 * - VIDEO: heartbeat every 5s; the SERVER computes verified
 *   watch time from its own clock — 2x speed, big skips and
 *   hidden tabs simply do not accumulate.
 * - DOC: heartbeat while the reader is open; scroll depth
 *   (>=98%) + server-side elapsed time must both satisfy.
 *   Real program PDFs are rendered with pdf.js inside our
 *   own scroll container, so the scroll proof stays honest.
 * - BOT: driven by the study buddy (bot.js).
 * ========================================================= */

const Player = (function () {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const HB_MS = 5000;

  let sid = null, meta = null, rootEl = null;
  let units = [];                 // [{id, name, files:[{id,name,kind,video_id?,url?,ftype?}]}]
  let curUnit = 0;                // index into units
  let curFile = null;             // {u, j} of the file currently open
  let curVideoId = null;          // video loaded in the YouTube player
  let expanded = new Set();       // expanded unit indices
  let player = null, ytReady = false;
  let hbTimer = null, uiTimer = null;
  let maxScroll = 0, docOpen = false;
  let lastState = null;           // latest /progress/state payload
  let transcriptData = null, trReqId = 0;
  let pdfReqId = 0;
  let destroyed = false;

  /* ---------------- mount ---------------- */

  function mount(root, submoduleId, submoduleMeta) {
    destroyed = false;
    sid = String(submoduleId);
    meta = submoduleMeta;
    rootEl = root;
    maxScroll = 0; docOpen = false; lastState = null;
    transcriptData = null; trReqId++; pdfReqId++;

    // unit hierarchy from the catalog (fallback: one synthetic unit)
    units = (meta.units && meta.units.length)
      ? meta.units
      : [{ id: sid + ":0", name: meta.name, files: [] }];
    curUnit = 0;
    expanded = new Set([0]);
    curVideoId = meta.video_id || null;
    // open the first video file of unit 1 by default
    curFile = null;
    for (let j = 0; j < (units[0].files || []).length; j++) {
      if (units[0].files[j].kind === "video") { curFile = { u: 0, j }; break; }
    }
    if (!curFile && (units[0].files || []).length) curFile = { u: 0, j: 0 };

    const mod = submoduleMeta.module;

    root.innerHTML = `
      <div class="crumbs">
        <button id="p-back">← ${esc(Lang.t("back_to_modules"))}</button>
        <span>/</span><button id="p-mod">${esc(mod.name)}</button>
        <span>/</span><span>${esc(meta.name)}</span>
      </div>

      <div class="play-layout">
        <aside class="side" id="side">
          <div class="side-head">
            <div>
              <h3 data-i18n="content">${esc(Lang.t("content"))}</h3>
              <p id="side-sub"></p>
            </div>
            <button class="side-toggle" id="side-toggle" title="${esc(Lang.t("toggle_units"))}">⇄</button>
          </div>
          <div class="side-list" id="side-list"></div>
        </aside>

        <div class="play-main">
          <div class="view-tabs" id="view-tabs" role="tablist">
            <button class="vtab" id="vtab-video" role="tab">▶&nbsp;<span>${esc(Lang.t("tab_video"))}</span></button>
            <button class="vtab" id="vtab-doc" role="tab">📄&nbsp;<span>${esc(Lang.t("tab_doc"))}</span></button>
            <button class="vtab" id="vtab-bot" role="tab">🤖&nbsp;<span>${esc(Lang.t("tab_bot"))}</span></button>
          </div>

          <div class="file-nav">
            <div class="fn-info">
              <span class="fn-unit"><span data-i18n="unit">${esc(Lang.t("unit"))}</span>: <b id="fn-unit"></b></span>
              <span class="fn-file" id="fn-file"></span>
              <span class="fn-status" id="fn-status"></span>
            </div>
            <div class="fn-controls">
              <button class="fn-btn" id="fn-prev" title="${esc(Lang.t("prev"))}">‹ ${esc(Lang.t("prev"))}</button>
              <span class="fn-count" id="fn-count">1 / 1</span>
              <button class="fn-btn fn-back" id="fn-back">⬅ ${esc(Lang.t("back_to_submodules"))}</button>
              <button class="fn-btn" id="fn-next" title="${esc(Lang.t("next"))}">${esc(Lang.t("next"))} ›</button>
            </div>
          </div>

          <div class="player-card" id="player-card">
            <div class="video-wrap" id="video-wrap">
              <div id="yt-player"></div>
              <div class="player-shield" id="player-shield" title="Click to play / pause"></div>
            </div>
            <div class="controls" id="controls">
              <button class="ctl" id="btn-prev" title="${esc(Lang.t("prev"))}">
                <svg viewBox="0 0 24 24"><path d="M6 6h2v12H6zm3.5 6 8.5 6V6z"/></svg></button>
              <button class="ctl ctl-main" id="btn-play" title="Play / Pause (Space)">
                <svg viewBox="0 0 24 24" id="icon-play"><path d="M8 5v14l11-7z"/></svg>
                <svg viewBox="0 0 24 24" id="icon-pause" hidden><path d="M6 5h4v14H6zm8 0h4v14h-4z"/></svg></button>
              <button class="ctl" id="btn-next" title="${esc(Lang.t("next"))}">
                <svg viewBox="0 0 24 24"><path d="M16 6h2v12h-2zM6 18l8.5-6L6 6z"/></svg></button>
              <div class="seek-row">
                <span class="time-label" id="time-current">0:00</span>
                <input type="range" class="seek" id="seek" min="0" max="1000" value="0" />
                <span class="time-label" id="time-duration">0:00</span>
              </div>
              <button class="ctl" id="btn-mute" title="Mute (M)">
                <svg viewBox="0 0 24 24" id="icon-vol"><path d="M3 9v6h4l5 5V4L7 9H3zm13.5 3a4.5 4.5 0 0 0-2.5-4v8a4.5 4.5 0 0 0 2.5-4z"/></svg>
                <svg viewBox="0 0 24 24" id="icon-mute" hidden><path d="M16.5 12A4.5 4.5 0 0 0 14 8v2.18l2.45 2.45c.03-.2.05-.41.05-.63zm2.5 0c0 .94-.2 1.82-.54 2.64l1.51 1.51A8.8 8.8 0 0 0 21 12c0-4.28-2.99-7.86-7-8.77v2.06c2.89.86 5 3.54 5 6.71zM4.27 3 3 4.27 7.73 9H3v6h4l5 5v-6.73l4.25 4.25c-.67.52-1.42.93-2.25 1.18v2.06a8.9 8.9 0 0 0 3.69-1.81L19.73 21 21 19.73l-8.24-8.24L4.27 3zM12 4 9.91 6.09 12 8.18V4z"/></svg></button>
              <input type="range" class="vol" id="volume" min="0" max="100" value="80" title="Volume" />
              <button class="ctl cc-on" id="btn-cc" title="Subtitles (C)">CC</button>
              <button class="ctl" id="btn-fs" title="Fullscreen (F)">
                <svg viewBox="0 0 24 24"><path d="M7 14H5v5h5v-2H7v-3zm-2-4h2V7h3V5H5v5zm12 7h-3v2h5v-5h-2v3zM14 5v2h3v3h2V5h-5z"/></svg></button>
            </div>
          </div>

          <div class="gate-tracker" id="gate-tracker"></div>

          <div class="pane" id="pane-transcript">
            <div class="pane-head">
              <h3 data-i18n="transcript">${esc(Lang.t("transcript"))}</h3>
              <input class="tr-search" id="tr-search" placeholder="Search…" />
            </div>
            <div class="tr-lines" id="tr-body"><div class="pane-empty">${esc(Lang.t("loading"))}</div></div>
          </div>

          <!-- doc mode: the document is its OWN full-width view — title
               card + the sheet itself, exactly like the original site's
               per-file document page (no video stacked above it) -->
          <div class="doc-view" id="doc-view" hidden>
            <div class="doc-head-card">
              <div class="doc-head-info">
                <h3 id="doc-title">…</h3>
                <div class="doc-meta" id="doc-meta"></div>
              </div>
              <span class="done-chip" id="doc-chip" hidden>✓ ${esc(Lang.t("done"))}</span>
            </div>
            <div class="doc-progress"><div id="doc-bar"></div></div>
            <div class="doc-body" id="doc-body"></div>
          </div>
        </div>
      </div>`;

    $("p-back").addEventListener("click", () => { location.hash = "#/module/" + mod.id; });
    $("p-mod").addEventListener("click", () => { location.hash = "#/module/" + mod.id; });
    $("fn-back").addEventListener("click", () => { location.hash = "#/module/" + mod.id; });
    $("fn-prev").addEventListener("click", goPrevUnit);
    $("fn-next").addEventListener("click", goNextUnit);

    wireControls();
    wireProtection();
    wireTrSearch();

    const sideToggle = $("side-toggle");
    if (sideToggle) sideToggle.addEventListener("click", () => {
      const side = $("side");
      if (side) side.classList.toggle("collapsed");
    });

    // one scroll listener for the (persistent) doc container
    const docBody = $("doc-body");
    if (docBody) docBody.addEventListener("scroll", onDocScroll, { passive: true });

    // minimal view tabs — one thing on screen at a time
    $("vtab-video")?.addEventListener("click", () => setMainMode("video"));
    $("vtab-doc")?.addEventListener("click", () => setMainMode("doc"));
    $("vtab-bot")?.addEventListener("click", () => Bot.openPanel());
    const hasDoc = units.some(u => (u.files || []).some(isPdf));
    const vdocTab = $("vtab-doc");
    if (vdocTab) {
      vdocTab.disabled = !hasDoc;
      vdocTab.title = hasDoc ? Lang.t("tab_doc") : Lang.t("tab_doc_none");
    }
    syncTabs();

    renderUnits();
    updateFileNav();
    loadTranscript();
    const cf0 = curFile ? ((units[curFile.u] || {}).files || [])[curFile.j] : null;
    setMainMode(cf0 && isPdf(cf0) ? "doc" : "video");
    if (docOpen) loadDoc();
    ensureYtApi(() => createPlayer());
    refreshState();

    clearInterval(hbTimer); clearInterval(uiTimer);
    hbTimer = setInterval(heartbeatTick, HB_MS);
    uiTimer = setInterval(uiTick, 500);
  }

  function unmount() {
    destroyed = true;
    clearInterval(hbTimer); clearInterval(uiTimer);
    hbTimer = uiTimer = null;
    document.removeEventListener("keydown", keyHandler);
    if (player && player.destroy) { try { player.destroy(); } catch (_) {} }
    player = null; ytReady = false;
    Bot.unmount();
  }

  /* ---------------- YouTube ---------------- */

  let ytApiLoading = null;
  function ensureYtApi(cb) {
    if (window.YT && YT.Player) { cb(); return; }
    if (!ytApiLoading) {
      ytApiLoading = new Promise(res => {
        const s = document.createElement("script");
        s.src = "https://www.youtube.com/iframe_api";
        document.head.appendChild(s);
        window.onYouTubeIframeAPIReady = res;
      });
    }
    ytApiLoading.then(cb);
  }

  const resumeKey = (vid) => "sl_resume_" + sid + "_" + (vid || "main");

  function createPlayer() {
    if (destroyed) return;
    const vid = curVideoId || meta.video_id;
    const resume = +(localStorage.getItem(resumeKey(vid)) || 0);
    player = new YT.Player("yt-player", {
      videoId: vid,
      playerVars: {
        controls: 0, modestbranding: 1, rel: 0, iv_load_policy: 3,
        disablekb: 1, fs: 0, playsinline: 1,
        cc_load_policy: 1,
        cc_lang_pref: Lang.current(),   // subtitle preference = user language
        hl: Lang.current(),
        origin: location.origin,
        start: resume > 5 ? Math.floor(resume) : 0,
      },
      events: {
        onReady: () => {
          ytReady = true; setPlayIcon(false);
          // hardening: strip the video title from the iframe element so
          // casual "view source" / copy-HTML doesn't reveal what's playing.
          // (The ID itself is inherently visible with YouTube embedding —
          //  see README "Video protection" for the domain-lock + unlisted
          //  steps and the signed-host upgrade path.)
          const fr = document.getElementById("yt-player");
          if (fr) { fr.setAttribute("title", "video"); fr.setAttribute("tabindex", "-1"); }
        },
        onStateChange: (e) => {
          const S = YT.PlayerState;
          if (e.data === S.PLAYING) setPlayIcon(true);
          else if (e.data === S.PAUSED || e.data === S.CUED || e.data === S.UNSTARTED) setPlayIcon(false);
        },
        onError: () => {
          toast(Lang.t("no_transcript"), "err");
        },
      },
    });
  }

  function loadVideo(vid) {
    if (!vid || vid === curVideoId) return;
    curVideoId = vid;
    if (ytReady && player && player.cueVideoById) {
      const resume = +(localStorage.getItem(resumeKey(vid)) || 0);
      try {
        player.cueVideoById({ videoId: vid, startSeconds: resume > 5 ? Math.floor(resume) : 0 });
      } catch (_) { player.cueVideoById(vid); }
    }
    loadTranscript();
  }

  function setPlayIcon(playing) {
    const a = $("icon-play"), b = $("icon-pause");
    if (a && b) { a.hidden = playing; b.hidden = !playing; }
  }

  function togglePlay() {
    if (!ytReady || !player) return;
    const st = player.getPlayerState();
    if (st === YT.PlayerState.PLAYING) player.pauseVideo();
    else player.playVideo();
  }

  function seekTo(sec) {
    if (!ytReady || !player) return;
    player.seekTo(Math.max(0, sec), true);
    player.playVideo();
    const wrap = $("video-wrap");
    if (wrap) wrap.scrollIntoView({ behavior: "smooth", block: "center" });
  }

  /* ---------------- controls ---------------- */

  function wireControls() {
    $("btn-play").addEventListener("click", togglePlay);
    $("player-shield").addEventListener("click", togglePlay);
    $("btn-prev").addEventListener("click", goPrevUnit);
    $("btn-next").addEventListener("click", goNextUnit);

    $("btn-mute").addEventListener("click", () => {
      if (!ytReady) return;
      const m = player.isMuted();
      if (m) player.unMute(); else player.mute();
      $("icon-vol").hidden = !m; $("icon-mute").hidden = m;
    });
    $("volume").addEventListener("input", (e) => { if (ytReady) player.setVolume(+e.target.value); });

    $("seek").addEventListener("input", (e) => {
      if (!ytReady) return;
      const dur = player.getDuration() || 0;
      if (dur > 0) {
        const t = (e.target.value / 1000) * dur;
        player.seekTo(t, true);
        $("time-current").textContent = fmtTime(t);
      }
    });

    $("btn-fs").addEventListener("click", () => {
      const shell = $("player-card");
      if (document.fullscreenElement) document.exitFullscreen();
      else if (shell) shell.requestFullscreen().catch(() => {});
    });

    let ccOn = true;
    $("btn-cc").addEventListener("click", () => {
      ccOn = !ccOn;
      $("btn-cc").classList.toggle("cc-on", ccOn);
      try {
        if (!player._ccLoaded) { player.loadModule("captions"); player._ccLoaded = true; }
        player.setOption("captions", "track", ccOn ? { languageCode: Lang.current() } : {});
        player.setOption("captions", "reload", true);
      } catch (_) {}
    });

    document.addEventListener("keydown", keyHandler);
  }

  function keyHandler(e) {
    if (destroyed) return;
    if (["INPUT", "TEXTAREA", "SELECT"].includes(e.target.tagName)) return;
    const key = e.key.toLowerCase();
    const INTERCEPT = new Set([" ", "k", "j", "l", "m", "f", "c", "n", "p",
      "arrowup", "arrowdown", "arrowleft", "arrowright", "home", "end", "b", "o",
      "0","1","2","3","4","5","6","7","8","9",",",".","<",">"]);
    if (!INTERCEPT.has(key)) return;
    e.preventDefault(); e.stopPropagation();
    if (key === " " || key === "k") togglePlay();
    else if (key === "arrowright" || key === "l") nudge(5);
    else if (key === "arrowleft" || key === "j") nudge(-5);
    else if (key === "arrowup") vol(5);
    else if (key === "arrowdown") vol(-5);
    else if (key === "m") $("btn-mute").click();
    else if (key === "f") $("btn-fs").click();
    else if (key === "c") $("btn-cc").click();
    else if (key === "n") goNextUnit();
    else if (key === "p") goPrevUnit();
    else if (/^[0-9]$/.test(key) && ytReady) {
      const dur = player.getDuration() || 0;
      if (dur) player.seekTo(dur * (+key / 10), true);
    }
  }

  function nudge(d) {
    if (!ytReady) return;
    const cur = player.getCurrentTime() || 0;
    const dur = player.getDuration() || 0;
    player.seekTo(Math.min(Math.max(0, cur + d), dur || 0), true);
  }
  function vol(d) {
    const v = $("volume");
    v.value = Math.min(100, Math.max(0, +v.value + d));
    if (ytReady) player.setVolume(+v.value);
  }

  function wireProtection() {
    const wrap = $("video-wrap");
    wrap.addEventListener("contextmenu", e => e.preventDefault());
    wrap.addEventListener("dragstart", e => e.preventDefault());
  }

  /* ---------------- navigation (units inside this submodule) ---------------- */

  function selectUnit(i) {
    if (i < 0 || i >= units.length) return;
    curUnit = i;
    expanded.add(i);
    // open the first video file of the unit (keep any open file otherwise)
    const files = units[i].files || [];
    let vf = null;
    for (let j = 0; j < files.length; j++) {
      if (files[j].kind === "video") { vf = { u: i, j }; break; }
    }
    if (vf) {
      curFile = vf;
      setMainMode("video");
      loadVideo(files[vf.j].video_id);
    } else if (files.length) {
      curFile = { u: i, j: 0 };
      const first = files[0];
      setMainMode(isPdf(first) ? "doc" : "video");
    }
    // units without their own video keep playing the submodule's
    // (language-matched) video instead of showing a stale one
    if (!(units[i].files || []).some(f => f.kind === "video")) {
      loadVideo(meta.video_id || curVideoId);
    }
    renderUnits();
    updateFileNav();
    if (docOpen) loadDoc();
  }

  function openFile(i, j) {
    const u = units[i];
    const f = (u.files || [])[j];
    if (!f) return;
    curUnit = i;
    expanded.add(i);
    curFile = { u: i, j };
    if (f.kind === "video" && f.video_id) {
      loadVideo(f.video_id);
    } else if (f.kind === "file") {
      if (isPdf(f)) {
        setMainMode("doc");
        loadDoc();
      } else {
        toast(Lang.t("program_file"), "info");
      }
    } else if (f.kind === "link" && f.url) {
      window.open(f.url, "_blank", "noopener");
    }
    renderUnits();
    updateFileNav();
  }

  function goPrevUnit() {
    if (curUnit > 0) selectUnit(curUnit - 1);
  }

  function goNextUnit() {
    if (curUnit < units.length - 1) { selectUnit(curUnit + 1); return; }
    // last unit: leave the submodule only when a gate passed (OR)
    if (!Store.modulePassed(sid)) { toast(Lang.t("gate_locked_hint"), "info"); return; }
    const n = Store.nextSid(sid);
    if (n) location.hash = "#/play/" + n;
    else location.hash = "#/modules";
  }

  /* ---------------- gate heartbeats ---------------- */

  function gatePassed(g) { return lastState && lastState.gates[g] && lastState.gates[g].status === "passed"; }

  async function heartbeatTick() {
    if (destroyed) return;
    // --- video gate ---
    if (ytReady && player && player.getCurrentTime && !gatePassed("video")) {
      try {
        const pos = player.getCurrentTime() || 0;
        const dur = player.getDuration() || 0;
        if (dur > 30) {
          localStorage.setItem(resumeKey(curVideoId), String(Math.floor(pos)));
          const r = await API.req("POST", "/api/progress/heartbeat", {
            submodule_id: sid, gate: "video", nonce: nonce(),
            data: { position: Math.round(pos * 10) / 10, duration: Math.round(dur),
                    hidden: document.hidden },
          });
          applyGateUpdate("video", r);
        }
      } catch (e) { if (e.status !== 401) console.warn("video hb", e.message); }
    }
    // --- doc gate ---
    if (docOpen && !gatePassed("doc")) {
      try {
        const r = await API.req("POST", "/api/progress/heartbeat", {
          submodule_id: sid, gate: "doc", nonce: nonce(),
          data: { scroll: Math.round(maxScroll * 1000) / 1000, hidden: document.hidden },
        });
        applyGateUpdate("doc", r);
      } catch (e) { if (e.status !== 401) console.warn("doc hb", e.message); }
    }
  }

  function applyGateUpdate(gate, r) {
    if (!lastState) return;
    const prev = lastState.gates[gate].status;
    lastState.gates[gate] = { status: r.status, data: r };
    renderGateTracker();
    if (prev !== "passed" && r.status === "passed") {
      const card = document.querySelector(`.gate-card[data-gate="${gate}"]`);
      if (card) { card.classList.add("just-passed"); setTimeout(() => card.classList.remove("just-passed"), 800); }
      if (gate === "video") toast(Lang.t("toast_video_passed"), "ok");
      if (gate === "doc") toast(Lang.t("toast_doc_passed"), "ok");
      // keep global tree fresh (unlocks next unit) without re-rendering the view
      API.get("/api/progress/tree").then(t => {
        Store.tree = t.tree;
        App.refreshOverall();
        renderUnits();
        updateFileNav();
      }).catch(() => {});
    }
  }

  async function refreshState() {
    try {
      lastState = await API.get("/api/progress/state?submodule_id=" + encodeURIComponent(sid));
      renderGateTracker();
      updateFileNav();
    } catch (_) {}
  }

  /* ---------------- gate tracker UI ---------------- */

  const GATE_ICON = { video: "🎬", doc: "📄", bot: "🤖" };
  const RING_C = 2 * Math.PI * 22; // r=22

  function renderGateTracker() {
    const el = $("gate-tracker");
    if (!el || !lastState) return;
    const g = lastState.gates;
    const vd = g.video.data || {}, dd = g.doc.data || {};

    const vPct = vd.required ? (vd.verified || 0) / vd.required : 0;
    const dPct = Math.max(dd.time_progress || 0, dd.scroll_progress || 0);

    const cards = [
      {
        gate: "video", status: g.video.status,
        desc: Lang.t("gate_video_desc"),
        pct: vPct,
        extra: vd.required ? `${Math.floor(vd.verified || 0)}s / ${Math.ceil(vd.required)}s` : "",
      },
      {
        gate: "doc", status: g.doc.status,
        desc: Lang.t("gate_doc_desc"),
        pct: dPct,
        extra: dd.required ? `${Math.round((dd.max_scroll || 0) * 100)}% · ${Math.floor(dd.elapsed || 0)}s / ${dd.required}s` : "",
      },
      {
        gate: "bot", status: g.bot.status,
        desc: Lang.t("gate_bot_desc"),
        pct: g.bot.status === "passed" ? 1 : 0,
        extra: "",
      },
    ];

    el.innerHTML =
      `<div class="gate-any-hint">⚡ ${esc(Lang.t("gate_any_hint"))}</div>` +
      cards.map(c => {
      const st = c.status;
      const cls = st === "passed" ? "passed" : (st === "in_progress" ? "active-gate" : (st === "locked" ? "locked-gate" : ""));
      const stLabel = st === "passed" ? Lang.t("passed") : st === "in_progress" ? Lang.t("in_progress")
        : st === "locked" ? Lang.t("locked") : Lang.t("available");
      const stCls = st === "passed" ? "s-passed" : st === "in_progress" ? "s-progress" : "s-locked";
      const off = RING_C * (1 - Math.min(1, c.pct));
      return `
        <div class="gate-card ${cls}" data-gate="${c.gate}">
          <svg class="gate-ring" viewBox="0 0 52 52">
            <circle class="gr-bg" cx="26" cy="26" r="22"></circle>
            <circle class="gr-fg" cx="26" cy="26" r="22" stroke-dasharray="${RING_C.toFixed(1)}"
                    stroke-dashoffset="${off.toFixed(1)}"></circle>
            <text x="26" y="33" text-anchor="middle" font-size="17">${st === "passed" ? "✓" : GATE_ICON[c.gate]}</text>
          </svg>
          <div class="gate-meta">
            <h4>${esc(Lang.t("gate_" + c.gate))}${c.extra ? ` <b class="gp-extra">${esc(c.extra)}</b>` : ""}</h4>
            <p class="gp-desc">${esc(c.desc)}</p>
            <div class="gate-status ${stCls}">${esc(stLabel)}</div>
          </div>
        </div>`;
    }).join("");

    // bot card click -> open study buddy assessment
    const botCard = el.querySelector('.gate-card[data-gate="bot"]');
    if (botCard) botCard.style.cursor = "pointer",
      botCard.addEventListener("click", () => { Bot.openPanel(); Bot.startAssessment(); });
  }

  /* ---------------- tabs & panes ---------------- */

  const isPdf = (f) => !!f && f.kind === "file" &&
    (/pdf/i.test(f.ftype || "") || /\.pdf$/i.test(f.name || ""));

  /* The main pane shows ONE file at a time, like the original:
   * "video" = player + transcript, "doc" = the document sheet itself. */
  function setMainMode(mode) {
    const isDoc = mode === "doc";
    docOpen = isDoc;
    const pv = $("player-card"), tr = $("pane-transcript"), dv = $("doc-view");
    if (pv) pv.hidden = isDoc;
    if (tr) tr.hidden = isDoc;
    if (dv) dv.hidden = !isDoc;
    if (isDoc) {
      // pause playback so the video gate never accrues time while reading
      if (ytReady && player && player.pauseVideo) { try { player.pauseVideo(); } catch (_) {} }
      maxScroll = 0;
      const bar = $("doc-bar"); if (bar) bar.style.width = "0%";
      updateDocMeta();
    }
    syncTabs();
  }

  /* keep the view tabs in sync: exactly one of video / doc / buddy lit */
  function syncTabs() {
    const focus = document.body.classList.contains("bot-focus");
    const vt = $("vtab-video"), vd = $("vtab-doc"), vb = $("vtab-bot");
    if (vt) vt.classList.toggle("active", !focus && !docOpen);
    if (vd) vd.classList.toggle("active", !focus && docOpen);
    if (vb) vb.classList.toggle("active", focus);
  }

  /* ---------------- transcript ---------------- */

  async function loadTranscript() {
    const reqId = ++trReqId;
    transcriptData = null;
    const body = $("tr-body");
    if (!curVideoId) {
      if (body) body.innerHTML = `<div class="pane-empty">—</div>`;
      return;
    }
    try {
      const data = await API.get(`/api/media/transcript/${encodeURIComponent(curVideoId)}?lang=${Lang.current()}`);
      if (reqId !== trReqId || destroyed) return;
      transcriptData = data;
      drawTranscript(data.lines, "");
    } catch (_) {
      if (reqId === trReqId && !destroyed && body) {
        body.innerHTML = `<div class="pane-empty">${esc(Lang.t("no_transcript"))}</div>`;
      }
    }
  }

  function drawTranscript(lines, filter) {
    const body = $("tr-body");
    if (!body) return;
    body.innerHTML = "";
    const q = (filter || "").trim().toLowerCase();
    let shown = 0;
    for (const line of lines) {
      if (q && !line.text.toLowerCase().includes(q)) continue;
      shown++;
      const row = document.createElement("div");
      row.className = "tr-line";
      row.title = Lang.t("rewatch_from") + " " + fmtTime(line.start);
      row.addEventListener("click", () => {
        if (window.getSelection && String(window.getSelection()).trim()) return;
        seekTo(line.start);
      });
      const stamp = document.createElement("button");
      stamp.className = "tr-stamp"; stamp.textContent = fmtTime(line.start); stamp.tabIndex = -1;
      const text = document.createElement("span");
      text.className = "tr-text";
      if (q) {
        const idx = line.text.toLowerCase().indexOf(q);
        if (idx >= 0) {
          text.append(line.text.slice(0, idx),
            Object.assign(document.createElement("mark"), { textContent: line.text.slice(idx, idx + q.length) }),
            line.text.slice(idx + q.length));
        } else text.textContent = line.text;
      } else text.textContent = line.text;
      row.append(stamp, text);
      body.appendChild(row);
    }
    if (!shown) body.innerHTML = `<div class="pane-empty">—</div>`;
  }

  document.addEventListener("DOMContentLoaded", () => {
    wireTrSearch();
  });
  function wireTrSearch() {
    const s = $("tr-search");
    if (!s || s._wired) return;
    s._wired = true;
    let t = null;
    s.addEventListener("input", () => {
      clearTimeout(t);
      t = setTimeout(() => { if (transcriptData) drawTranscript(transcriptData.lines, s.value); }, 200);
    });
  }

  /* ---------------- document pane ----------------
   * Prefers the REAL program PDF of the current unit (rendered
   * with pdf.js inside our scroll container so the >=98% scroll
   * proof stays server-verifiable). Falls back to the generated
   * reading material when the unit has no PDF.
   */

  function pdfFileOfUnit(i) {
    const files = (units[i] && units[i].files) || [];
    return files.find(f => f.kind === "file" &&
      (/pdf/i.test(f.ftype || "") || /\.pdf$/i.test(f.name || ""))) || null;
  }

  function loadDoc() {
    const f = pdfFileOfUnit(curUnit);
    if (f && window.pdfjsLib) return renderPdf(f);
    return loadGenDoc();
  }

  async function renderPdf(f) {
    const reqId = ++pdfReqId;
    const body = $("doc-body");
    $("doc-title").textContent = f.name;
    body.innerHTML = `<div class="pane-empty">${esc(Lang.t("loading"))}</div>`;
    try {
      window.pdfjsLib.GlobalWorkerOptions.workerSrc = "/vendor/pdf.worker.min.js";
      const data = await API.blob(`/api/media/file/${encodeURIComponent(f.id)}`);
      if (reqId !== pdfReqId || destroyed) return;
      const doc = await window.pdfjsLib.getDocument({ data }).promise;
      if (reqId !== pdfReqId || destroyed) return;
      body.innerHTML = "";
      const cssW = Math.max(320, (body.clientWidth || 640) - 8);
      for (let p = 1; p <= doc.numPages; p++) {
        if (reqId !== pdfReqId || destroyed) return;
        const page = await doc.getPage(p);
        if (reqId !== pdfReqId || destroyed) return;
        const base = page.getViewport({ scale: 1 });
        const dpr = Math.min(2, window.devicePixelRatio || 1);
        const vp = page.getViewport({ scale: (cssW / base.width) * dpr });
        const wrap = document.createElement("div");
        wrap.className = "pdf-page";
        const canvas = document.createElement("canvas");
        canvas.width = Math.floor(vp.width);
        canvas.height = Math.floor(vp.height);
        canvas.style.width = "100%";
        canvas.style.height = "auto";
        wrap.appendChild(canvas);
        body.appendChild(wrap);
        await page.render({ canvasContext: canvas.getContext("2d"), viewport: vp }).promise;
      }
      body.scrollTop = 0;
      maxScroll = 0;
      requestAnimationFrame(() => { updateDocMeta(); });
    } catch (e) {
      if (reqId === pdfReqId && !destroyed) {
        // upstream file missing/unreachable -> honest fallback
        return loadGenDoc();
      }
    }
  }

  async function loadGenDoc() {
    pdfReqId++;
    try {
      const doc = await API.get(`/api/catalog/submodules/${encodeURIComponent(sid)}/document?lang=${Lang.current()}`);
      if (destroyed) return;
      $("doc-title").textContent = doc.title;
      const body = $("doc-body");
      body.innerHTML = "";
      const note = document.createElement("div");
      note.className = "doc-note";
      note.textContent = doc.note;
      body.appendChild(note);
      for (const sec of doc.sections) {
        const h = document.createElement("h4");
        h.textContent = sec.heading;
        body.appendChild(h);
        for (const p of sec.paragraphs) {
          const el = document.createElement("p");
          el.textContent = p;
          body.appendChild(el);
        }
      }
      body.scrollTop = 0;
      maxScroll = 0;
      requestAnimationFrame(() => {
        const r = scrollRatio();
        maxScroll = Math.max(maxScroll, r);
        updateDocMeta();
      });
    } catch (e) {
      if (!destroyed) $("doc-body").innerHTML = `<div class="pane-empty">${esc(e.message || Lang.t("error_generic"))}</div>`;
    }
  }

  function scrollRatio() {
    const b = $("doc-body");
    if (!b) return 0;
    const max = b.scrollHeight - b.clientHeight;
    return max <= 4 ? 1 : b.scrollTop / max;
  }

  function onDocScroll() {
    const r = scrollRatio();
    if (r > maxScroll) maxScroll = r;
    const bar = $("doc-bar");
    if (bar) bar.style.width = Math.round(maxScroll * 100) + "%";
    updateDocMeta();
  }

  function updateDocMeta() {
    const el = $("doc-meta");
    if (!el || !lastState) return;
    const dd = lastState.gates.doc.data || {};
    const scrollPct = Math.round((dd.max_scroll || maxScroll) * 100);
    const elapsed = Math.floor(dd.elapsed || 0);
    const required = dd.required || meta.doc_required_seconds || 45;
    el.innerHTML =
      `<span>${esc(Lang.t("doc_scroll"))}: <b>${scrollPct}%</b> / ${esc(Lang.t("passed").toLowerCase())} ≥98%</span>` +
      `<span>${esc(Lang.t("doc_time"))}: <b>${elapsed}s</b> / ${required}s</span>` +
      `<span style="color:var(--text-faint)">${esc(Lang.t("doc_hint"))}</span>`;
    const chip = $("doc-chip");
    if (chip) chip.hidden = lastState.gates.doc.status !== "passed";
  }

  /* ---------------- content sidebar (units -> files, like the original) ---------------- */

  function renderUnits() {
    const list = $("side-list");
    if (!list) return;
    const done = Store.modulePassed(sid);
    const sub = $("side-sub");
    if (sub) sub.textContent = `${units.length} ${Lang.t("units")} • 1 ${Lang.t("quiz")}`;

    list.innerHTML = "";
    units.forEach((u, i) => {
      const isCur = i === curUnit;
      const card = document.createElement("div");
      card.className = "unit-card" + (done ? " done" : "") + (isCur ? " active" : "") +
        (expanded.has(i) ? " open" : "");

      const head = document.createElement("div");
      head.className = "unit-head";
      head.innerHTML = `
        <div class="unit-ico">${done ? "✓" : "▤"}</div>
        <div class="unit-title">
          <h4></h4>
          ${done ? `<span class="done-chip">${esc(Lang.t("done"))}</span>` : ""}
        </div>
        <span class="unit-chev">▾</span>`;
      head.querySelector("h4").textContent = u.name;
      head.title = u.name;
      head.addEventListener("click", () => selectUnit(i));
      card.appendChild(head);

      const files = document.createElement("div");
      files.className = "unit-files";
      (u.files || []).forEach((f, j) => {
        const isActive = curFile && curFile.u === i && curFile.j === j;
        const row = document.createElement("div");
        row.className = "file-row" + (isActive ? " active" : "");
        const ico = f.kind === "video" ? "🎬" : f.kind === "link" ? "🔗" : "📄";
        row.innerHTML = `<span class="fr-ico">${ico}</span><span class="fr-name"></span>` +
          (done ? `<span class="done-chip sm">${esc(Lang.t("done"))}</span>` : "");
        row.querySelector(".fr-name").textContent = f.name || "—";
        row.title = f.name || "";
        row.addEventListener("click", (e) => { e.stopPropagation(); openFile(i, j); });
        files.appendChild(row);
      });
      card.appendChild(files);
      list.appendChild(card);
    });

    // ---- Assessments group (the AI quiz = gate 3) ----
    const grp = document.createElement("div");
    grp.className = "assess-group";
    const mins = Math.max(1, Math.round(meta.est_min || 5));
    grp.innerHTML = `
      <div class="assess-head">
        <span class="ah-ico">🎖</span>
        <h3 data-i18n="assessments">${esc(Lang.t("assessments"))}</h3>
      </div>
      <div class="quiz-card" id="quiz-card" role="button" tabindex="0">
        <div class="qc-ico">📊</div>
        <div class="qc-info">
          <h4></h4>
          <div class="qc-meta">
            <span class="qc-chip">≈ ${mins} ${esc(Lang.t("min"))}</span>
            <span>80% ${esc(Lang.t("to_pass"))}</span>
          </div>
        </div>
        <span class="qc-play">▶</span>
      </div>`;
    grp.querySelector("h4").textContent = Lang.t("ai_assessment");
    const qc = grp.querySelector("#quiz-card");
    qc.addEventListener("click", () => { Bot.openPanel(); Bot.startAssessment(); });
    qc.addEventListener("keydown", (e) => { if (e.key === "Enter") { Bot.openPanel(); Bot.startAssessment(); } });
    list.appendChild(grp);
  }

  function updateFileNav() {
    const u = units[curUnit] || {};
    const fnUnit = $("fn-unit"), fnFile = $("fn-file"), fnCount = $("fn-count"), fnStatus = $("fn-status");
    if (fnUnit) fnUnit.textContent = u.name || "";
    const f = curFile ? ((units[curFile.u] || {}).files || [])[curFile.j] : null;
    if (fnFile) fnFile.textContent = f ? f.name : "";
    if (fnCount) fnCount.textContent = `${curUnit + 1} / ${units.length}`;
    if (fnStatus) {
      const done = Store.modulePassed(sid);
      fnStatus.textContent = done ? "✓ " + Lang.t("done") : "";
      fnStatus.className = "fn-status" + (done ? " done" : "");
    }
  }

  /* ---------------- ui tick ---------------- */

  function uiTick() {
    if (destroyed || !ytReady || !player || !player.getCurrentTime) return;
    try {
      const cur = player.getCurrentTime() || 0;
      const dur = player.getDuration() || 0;
      $("time-current").textContent = fmtTime(cur);
      $("time-duration").textContent = fmtTime(dur);
      const seek = $("seek");
      if (seek && !seek.matches(":active") && dur > 0) seek.value = Math.round((cur / dur) * 1000);
    } catch (_) {}
  }

  /* ---------------- helpers ---------------- */

  function fmtTime(sec) {
    sec = Math.max(0, Math.floor(sec || 0));
    const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
    const mm = h ? String(m).padStart(2, "0") : String(m);
    return h ? `${h}:${mm}:${String(s).padStart(2, "0")}` : `${mm}:${String(s).padStart(2, "0")}`;
  }
  function esc(s) {
    return String(s ?? "").replace(/[&<>"']/g, c =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }

  // save position when leaving / hiding
  window.addEventListener("beforeunload", () => {
    try {
      if (ytReady && player && player.getCurrentTime) {
        localStorage.setItem(resumeKey(curVideoId), String(Math.floor(player.getCurrentTime() || 0)));
      }
    } catch (_) {}
  });

  return { mount, unmount, seekTo, fmtTime, refreshState, syncTabs, get sid() { return sid; } };
})();

// bot.js calls this to refresh the gate tracker after an assessment pass
window.PlayerRefresh = () => { try { Player.refreshState(); } catch (_) {} };