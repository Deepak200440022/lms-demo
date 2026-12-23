/* =========================================================
 * auth.js — landing page: language picker, login/register.
 * ========================================================= */

(function () {
  "use strict";

  const $ = (id) => document.getElementById(id);

  /* language */
  const langSelect = $("lang-select");
  function applyLang() {
    Lang.set(langSelect.value);
    Lang.apply(document);
  }
  langSelect.value = Lang.current();
  langSelect.addEventListener("change", applyLang);
  Lang.apply(document);

  if (new URLSearchParams(location.search).get("expired") === "1") {
    showErr(Lang.t("err_generic"));
  }

  /* tabs */
  const tabLogin = $("tab-login"), tabReg = $("tab-register");
  const formLogin = $("form-login"), formReg = $("form-register");
  tabLogin.addEventListener("click", () => {
    tabLogin.classList.add("active"); tabReg.classList.remove("active");
    formLogin.hidden = false; formReg.hidden = true; hideErr();
  });
  tabReg.addEventListener("click", () => {
    tabReg.classList.add("active"); tabLogin.classList.remove("active");
    formReg.hidden = false; formLogin.hidden = true; hideErr();
  });

  function showErr(msg) { const e = $("auth-error"); e.textContent = msg; e.hidden = false; }
  function hideErr() { $("auth-error").hidden = true; }

  function go() { location.href = "/app.html"; }

  formLogin.addEventListener("submit", async (e) => {
    e.preventDefault(); hideErr();
    const btn = formLogin.querySelector("button"); btn.disabled = true;
    try {
      const data = await API.post("/api/auth/login", {
        email: $("login-email").value.trim(),
        password: $("login-password").value,
      }, { noAuth: true });
      API.setTokens(data.access_token, data.refresh_token);
      Store_save(data.user);
      go();
    } catch (err) {
      showErr(err.status === 401 ? Lang.t("err_invalid") : Lang.t("err_generic"));
    } finally { btn.disabled = false; }
  });

  formReg.addEventListener("submit", async (e) => {
    e.preventDefault(); hideErr();
    const btn = formReg.querySelector("button"); btn.disabled = true;
    try {
      const data = await API.post("/api/auth/register", {
        full_name: $("reg-name").value.trim(),
        email: $("reg-email").value.trim(),
        password: $("reg-password").value,
        default_lang: $("reg-lang").value,
      }, { noAuth: true });
      API.setTokens(data.access_token, data.refresh_token);
      Store_save(data.user);
      Lang.set(data.user.default_lang);
      langSelect.value = data.user.default_lang;
      Lang.apply(document);
      go();
    } catch (err) {
      showErr(Lang.t("err_generic"));
    } finally { btn.disabled = false; }
  });

  function Store_save(user) {
    localStorage.setItem("sl_user", JSON.stringify(user));
  }

  /* already signed in? skip the landing */
  if (API.access) {
    API.get("/api/auth/me", { noAuth: true })
      .then(u => { Store_save(u); go(); })
      .catch(() => {});
  }
})();