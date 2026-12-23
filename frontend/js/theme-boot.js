/* pre-paint theme boot — external so the strict CSP (no inline scripts) holds */
try { document.documentElement.dataset.theme = localStorage.getItem("sl_theme") || "dark"; } catch (e) {}
