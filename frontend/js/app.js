/* =========================================================
 * app.js — boot, topbar, hash router, modules & unit views.
 * Player view is delegated to Player (player.js), chatbot to
 * Bot (bot.js). Server is the source of truth for all gates.
 * ========================================================= */

(function () {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const root = () => $("view-root");

  /* ---------------- boot ---------------- */
  async function boot() {
    if (!API.access) { location.href = "/index.html"; return; }
    try {
      const me = await API.get("/api/auth/me");
      Store.saveUser(me);
      Store.lang = Lang.current();
    } catch (_) { return; } // api.js redirects on 401

    // topbar
    $("user-initial").textContent = (Store.user.full_name || Store.user.email || "?")[0].toUpperCase();
    $("user-name").textContent = Store.user.full_name || Store.user.email;
    // theme toggle (persisted in localStorage; dark is the default)
    const themeBtn = $("btn-theme");
    const applyTheme = (th) => {
      document.documentElement.dataset.theme = th;
      if (themeBtn) themeBtn.textContent = th === "light" ? "☀️" : "🌙";
      try { localStorage.setItem("sl_theme", th); } catch (_) {}
    };
    applyTheme(document.documentElement.dataset.theme === "light" ? "light" : "dark");
    if (themeBtn) themeBtn.addEventListener("click", () => {
      applyTheme(document.documentElement.dataset.theme === "light" ? "dark" : "light");
    });

    const langSel = $("lang-select");
    langSel.value = Lang.current();
    langSel.addEventListener("change", async () => {
      Lang.set(langSel.value);
      Lang.apply(document);
      toast(Lang.t("toast_lang"), "info", 1800);
      try {
        await API.put("/api/auth/me", { default_lang: Lang.current() });
        const me = await API.get("/api/auth/me");
        Store.saveUser(me);
      } catch (_) {}
      Bot.relabel();
      route(true);
    });
    $("btn-logout").addEventListener("click", () => {
      API.clearTokens();
      localStorage.removeItem("sl_user");
      location.href = "/index.html";
    });

    Lang.apply(document);
    await loadData();
    window.addEventListener("hashchange", () => route());
    route();
  }

  async function loadData() {
    root().innerHTML = '<div class="spinner"></div>';
    try {
      const [cat, prog] = await Promise.all([
        API.get("/api/catalog/modules"),
        API.get("/api/progress/tree"),
      ]);
      Store.modules = cat.modules;
      Store.tree = prog.tree;
    } catch (e) {
      root().innerHTML = `<div class="pane-empty">${Lang.t("error_generic")}
        <div style="margin-top:14px"><button class="btn-ghost" onclick="location.reload()">${Lang.t("retry")}</button></div>`;
      return;
    }
    refreshOverall();
  }

  function refreshOverall() {
    const pct = Store.overallPercent();
    $("overall-text").textContent = pct + "%";
    const C = 2 * Math.PI * 15.5; // 97.4
    $("overall-ring").style.strokeDashoffset = String(C * (1 - pct / 100));
  }

  /* ---------------- router ---------------- */
  function route(keepPlayer) {
    const h = location.hash || "#/modules";
    Bot.unmount();
    if (!keepPlayer) Player.unmount();

    let m;
    if ((m = h.match(/^#\/play\/(\d+)/))) {
      renderPlay(m[1]);
    } else if ((m = h.match(/^#\/module\/(\d+)/))) {
      renderModule(m[1]);
    } else {
      renderModules();
    }
  }

  /* ---------------- modules grid ---------------- */
  function modulePassedCount(mod) {
    // OR-gating: a submodule counts as done when ANY ONE of its gates passed
    let done = 0;
    for (const s of mod.submodules) if (Store.modulePassed(s.id)) done++;
    return { done, total: mod.submodules.length };
  }

  function renderModules() {
    const mods = Store.modules;
    root().innerHTML = `
      <div class="page-head">
        <h1 data-i18n="my_courses">${Lang.t("my_courses")}</h1>
        <p>${mods.length} ${Lang.t("modules").toLowerCase()} · ${Store.tree.length} ${Lang.t("submodules").toLowerCase()}</p>
      </div>
      <div class="module-grid" id="mod-grid"></div>`;
    const grid = $("mod-grid");
    mods.forEach((mod, i) => {
      const { done, total } = modulePassedCount(mod);
      const pct = total ? Math.round((done / total) * 100) : 0;
      const first = mod.submodules[0] || {};
      const mUnlocked = Store.unlockedOf(first.id);
      const mPassed = total > 0 && done === total;
      const thumb = Store.thumb(first.video_id, "hqdefault");
      const card = document.createElement("div");
      card.className = "module-card" + (mUnlocked ? "" : " mod-locked") + (mPassed ? " mod-done" : "");
      card.style.animationDelay = (i * 60) + "ms";
      card.innerHTML = `
        <div class="mod-banner-wrap">
          <img class="module-banner" alt="" loading="lazy" src="${thumb || bannerSVG(mod.banner_seed, mod.name)}" />
          ${mUnlocked ? "" : `<span class="mod-badge locked-badge">🔒 ${Lang.t("locked")}</span>`}
          ${mPassed ? `<span class="mod-badge done-badge">✓ ${Lang.t("passed")}</span>` : ""}
        </div>
        <div class="module-body">
          <h3></h3>
          <div class="module-meta">
            <span>📚 ${mod.submodule_count} ${Lang.t("submodules")}</span>
            <span>🏁 ${pct}%</span>
          </div>
          <div class="module-progress"><div style="width:${pct}%"></div></div>
          <div class="module-progress-label">${Lang.t("overall_progress")}</div>
        </div>`;
      card.querySelector("h3").textContent = mod.name;
      card.addEventListener("click", () => { location.hash = "#/module/" + mod.id; });
      grid.appendChild(card);
    });
  }

  /* ---------------- module detail ---------------- */
  function renderModule(mid) {
    const mod = Store.modules.find(m => String(m.id) === String(mid));
    if (!mod) { location.hash = "#/modules"; return; }

    root().innerHTML = `
      <div class="crumbs">
        <button id="crumb-back">← ${Lang.t("back_to_modules")}</button>
        <span>/</span><span></span>
      </div>
      <div class="page-head"><h1 id="mod-title"></h1>
        <p>${mod.submodule_count} ${Lang.t("submodules")}</p></div>
      ${!Store.unlockedOf((mod.submodules[0] || {}).id)
        ? `<div class="mod-lock-banner">🔒 ${Lang.t("module_locked")}</div>` : ""}
      <div class="sub-list" id="sub-list"></div>`;
    root().querySelector(".crumbs span:last-child").textContent = mod.name;
    $("mod-title").textContent = mod.name;
    $("crumb-back").addEventListener("click", () => { location.hash = "#/modules"; });

    const list = $("sub-list");
    mod.submodules.forEach((s, i) => {
      const unlocked = Store.unlockedOf(s.id);
      const gates = Store.gateOf(s.id);
      const passed = Store.modulePassed(s.id);
      const row = document.createElement("div");
      row.className = "sub-row" + (unlocked ? "" : " locked") + (passed ? " done" : "");
      row.style.animationDelay = (i * 50) + "ms";

      const chips = ["video", "doc", "bot"].map(g => {
        const st = gates ? gates[g].status : "locked";
        const icon = g === "video" ? "🎬" : g === "doc" ? "📄" : "🤖";
        const label = Lang.t("gate_" + g);
        const cls = st === "passed" ? "passed" : (st === "in_progress" ? "progress" : (unlocked ? "" : "locked"));
        const mark = st === "passed" ? "✓" : (st === "in_progress" ? "◐" : (unlocked ? "○" : "🔒"));
        return `<span class="chip ${cls}" title="${label}: ${st}">${icon} ${mark}</span>`;
      }).join("");

      row.innerHTML = `
        <div class="sub-num">${passed ? "✓" : i + 1}</div>
        ${Store.thumb(s.video_id, "default")
          ? `<img class="sub-thumb" loading="lazy" src="${Store.thumb(s.video_id, "default")}" alt="" />` : ""}
        <div class="sub-info">
          <h4></h4>
          <div class="sub-sub">
            <span>⏱ ${Lang.t("est_time")} ${Math.round(s.est_min || 0)} ${Lang.t("min")}</span>
            ${s.unit_count ? `<span>📚 ${s.unit_count} ${Lang.t("units")}</span>` : ""}
            ${s.video_source === "demo" ? `<span class="badge-demo">${Lang.t("demo_content")}</span>` : ""}
            ${!unlocked ? `<span>🔒 ${Lang.t("gate_locked_hint")}</span>` : ""}
          </div>
        </div>
        <div class="gate-chips">${chips}</div>`;
      row.querySelector("h4").textContent = s.name;
      if (unlocked) row.addEventListener("click", () => { location.hash = "#/play/" + s.id; });
      list.appendChild(row);
    });
  }

  /* ---------------- play view ---------------- */
  async function renderPlay(sid) {
    const flat = Store.submoduleMeta(sid);
    if (!flat) { location.hash = "#/modules"; return; }
    if (!Store.unlockedOf(sid)) {
      toast(Lang.t("gate_locked_hint"), "err");
      location.hash = "#/module/" + flat.module.id;
      return;
    }
    root().innerHTML = '<div class="spinner"></div>';
    // detailed meta carries the unit -> file hierarchy (exact site structure)
    let detail = null;
    try {
      detail = await API.get("/api/catalog/submodules/" + encodeURIComponent(sid) + "?lang=" + Lang.current());
    } catch (_) { /* fall back to the flat list entry */ }
    if ((location.hash || "") !== "#/play/" + sid) return; // navigated away meanwhile
    const meta = detail ? { ...flat, ...detail } : flat;
    root().innerHTML = "";
    Player.mount(root(), sid, meta);
    Bot.mount(sid, meta);
  }

  window.App = { refreshOverall, route, loadData };
  boot();
})();