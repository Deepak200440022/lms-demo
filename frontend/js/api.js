/* =========================================================
 * api.js — authenticated fetch wrapper.
 * - attaches Bearer token, auto-refreshes on 401 (once)
 * - never stores anything but tokens; all gating state lives
 *   on the server (this client is untrusted by design)
 * ========================================================= */

const API = {
  get access() { return localStorage.getItem("sl_access") || ""; },
  get refresh() { return localStorage.getItem("sl_refresh") || ""; },

  setTokens(access, refresh) {
    if (access) localStorage.setItem("sl_access", access);
    if (refresh) localStorage.setItem("sl_refresh", refresh);
  },
  clearTokens() {
    localStorage.removeItem("sl_access");
    localStorage.removeItem("sl_refresh");
  },

  async _refresh() {
    if (!this.refresh) return false;
    try {
      const r = await fetch("/api/auth/refresh", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ refresh_token: this.refresh }),
      });
      if (!r.ok) return false;
      const data = await r.json();
      this.setTokens(data.access_token, data.refresh_token);
      return true;
    } catch (_) { return false; }
  },

  async req(method, path, body, opts = {}) {
    const headers = { ...(opts.headers || {}) };
    if (body !== undefined && !(body instanceof FormData)) {
      headers["Content-Type"] = "application/json";
    }
    if (this.access && !opts.noAuth) headers["Authorization"] = `Bearer ${this.access}`;

    let res = await fetch(path, { method, headers, body: body === undefined ? undefined :
      (body instanceof FormData ? body : JSON.stringify(body)), signal: opts.signal });

    if (res.status === 401 && !opts.noAuth && !opts._retried) {
      const ok = await this._refresh();
      if (ok) return this.req(method, path, body, { ...opts, _retried: true });
      // session dead -> back to login
      this.clearTokens();
      if (!location.pathname.endsWith("/index.html") && location.pathname !== "/") {
        location.href = "/index.html?expired=1";
      }
      throw Object.assign(new Error("unauthorized"), { status: 401 });
    }
    if (!res.ok) {
      let detail = "";
      try { detail = (await res.json()).detail || ""; } catch (_) {}
      throw Object.assign(new Error(detail || `HTTP ${res.status}`), { status: res.status });
    }
    if (res.status === 204) return null;
    return res.json();
  },

  get(path, opts) { return this.req("GET", path, undefined, opts); },
  post(path, body, opts) { return this.req("POST", path, body, opts); },
  put(path, body, opts) { return this.req("PUT", path, body, opts); },
  del(path, opts) { return this.req("DELETE", path, undefined, opts); },

  /* binary fetch (program files: PDFs, images ...) with the same auth+refresh */
  async blob(path) {
    let res = await fetch(path, { headers: { Authorization: `Bearer ${this.access}` } });
    if (res.status === 401) {
      if (await this._refresh()) {
        res = await fetch(path, { headers: { Authorization: `Bearer ${this.access}` } });
      } else {
        this.clearTokens();
        throw Object.assign(new Error("unauthorized"), { status: 401 });
      }
    }
    if (!res.ok) throw Object.assign(new Error(`HTTP ${res.status}`), { status: res.status });
    return res.arrayBuffer();
  },

  /* fire-and-forget heartbeat (keepalive survives tab close) */
  beat(path, body) {
    try {
      fetch(path, {
        method: "POST",
        headers: { "Content-Type": "application/json", "Authorization": `Bearer ${this.access}` },
        body: JSON.stringify(body),
        keepalive: true,
      }).catch(() => {});
    } catch (_) {}
  },
};

function nonce() {
  if (window.crypto && crypto.randomUUID) return crypto.randomUUID().replace(/-/g, "");
  return Array.from(crypto.getRandomValues(new Uint8Array(16)))
    .map(b => b.toString(16).padStart(2, "0")).join("");
}