/* =========================================================
 * store.js — client-side session/UI state only.
 * IMPORTANT: this is a *view* of server truth. Every gate
 * decision is re-validated server-side; nothing here can
 * unlock anything.
 * ========================================================= */

const Store = {
  user: null,
  modules: [],        // catalog tree
  tree: [],           // progress tree (ordered submodule gate states)
  lang: "en",

  saveUser(u) { this.user = u; localStorage.setItem("sl_user", JSON.stringify(u)); },
  loadUser() {
    try { this.user = JSON.parse(localStorage.getItem("sl_user") || "null"); }
    catch (_) { this.user = null; }
  },

  gateOf(sid) {
    const row = this.tree.find(t => t.submodule_id === String(sid));
    return row ? row.gates : null;
  },
  unlockedOf(sid) {
    const row = this.tree.find(t => t.submodule_id === String(sid));
    return row ? row.unlocked : false;
  },
  modulePassed(sid) {
    // OR-gating: ANY one passed gate completes the submodule
    const g = this.gateOf(sid);
    return !!g && ["video", "doc", "bot"].some(k => g[k] && g[k].status === "passed");
  },
  overallPercent() {
    if (!this.tree.length) return 0;
    // OR-gating: progress = share of submodules completed (any gate)
    let done = 0;
    for (const row of this.tree) {
      const g = row.gates;
      if (g && ["video", "doc", "bot"].some(k => g[k] && g[k].status === "passed")) done++;
    }
    return Math.round((done / this.tree.length) * 100);
  },
  prevSid(sid) {
    const i = this.tree.findIndex(t => t.submodule_id === String(sid));
    return i > 0 ? this.tree[i - 1].submodule_id : null;
  },
  nextSid(sid) {
    const i = this.tree.findIndex(t => t.submodule_id === String(sid));
    return i >= 0 && i < this.tree.length - 1 ? this.tree[i + 1].submodule_id : null;
  },
  submoduleMeta(sid) {
    for (const m of this.modules) {
      for (const s of m.submodules) if (String(s.id) === String(sid)) return { ...s, module: m };
    }
    return null;
  },
  // YouTube thumbnail for a unit's video (same source the original site uses)
  thumb(videoId, size = "mqdefault") {
    if (!videoId) return "";
    const ok = ["default", "mqdefault", "hqdefault", "maxresdefault"];
    return `https://i.ytimg.com/vi/${encodeURIComponent(videoId)}/${ok.includes(size) ? size : "mqdefault"}.jpg`;
  },
};

/* ---------- toasts ---------- */
function toast(msg, kind = "info", ms = 3800) {
  let wrap = document.getElementById("toasts");
  if (!wrap) {
    wrap = document.createElement("div");
    wrap.id = "toasts";
    document.body.appendChild(wrap);
  }
  const el = document.createElement("div");
  el.className = `toast toast-${kind}`;
  el.textContent = msg;
  wrap.appendChild(el);
  requestAnimationFrame(() => el.classList.add("show"));
  setTimeout(() => {
    el.classList.remove("show");
    setTimeout(() => el.remove(), 400);
  }, ms);
}

/* ---------- generated module banner art (original, no client branding) ---------- */
function bannerSVG(seed, name) {
  const h1 = (seed * 47) % 360;
  const h2 = (h1 + 60 + (seed % 40)) % 360;
  const initial = (name || "?").trim()[0] || "?";
  let shapes = "";
  let s = seed || 1;
  const rnd = () => { s = (s * 9301 + 49297) % 233280; return s / 233280; };
  for (let i = 0; i < 7; i++) {
    const cx = rnd() * 400, cy = rnd() * 160, r = 12 + rnd() * 55;
    const o = 0.05 + rnd() * 0.12;
    shapes += `<circle cx="${cx.toFixed(0)}" cy="${cy.toFixed(0)}" r="${r.toFixed(0)}" fill="#fff" opacity="${o.toFixed(2)}"/>`;
  }
  for (let i = 0; i < 4; i++) {
    const x = rnd() * 400, y = rnd() * 160, len = 40 + rnd() * 120;
    shapes += `<line x1="${x.toFixed(0)}" y1="${y.toFixed(0)}" x2="${(x + len).toFixed(0)}" y2="${(y - len * 0.4).toFixed(0)}" stroke="#fff" stroke-width="1.5" opacity="0.10"/>`;
  }
  const svg =
    `<svg xmlns="http://www.w3.org/2000/svg" width="400" height="160" viewBox="0 0 400 160">` +
    `<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">` +
    `<stop offset="0" stop-color="hsl(${h1},70%,42%)"/>` +
    `<stop offset="1" stop-color="hsl(${h2},75%,30%)"/>` +
    `</linearGradient></defs>` +
    `<rect width="400" height="160" fill="url(#g)"/>${shapes}` +
    `<text x="24" y="118" font-family="system-ui,sans-serif" font-size="84" font-weight="800" fill="#ffffff" opacity="0.16">${initial}</text>` +
    `</svg>`;
  return "data:image/svg+xml;utf8," + encodeURIComponent(svg);
}