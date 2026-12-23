/* =========================================================
 * bot.js — the study buddy: RAG chat + Gate-3 assessment.
 *
 * STATE MANAGEMENT: everything here is scoped to the submodule
 * the user has open. On mount(sid) we reset conversation state,
 * reload that unit's chat history from the server, and drop any
 * stale assessment card. The server re-validates scope on every
 * call — the bot can only ever see the open unit's content.
 *
 * The avatar is the showpiece: a fully animated procedural Rick
 * Sanchez (three.js, zero downloads) — breathing, sway, eye
 * saccades, blinks, talk lip-sync with brow raises and head nods,
 * right-hand gestures while explaining, and a two-arm celebration
 * dance when a gate passes. If vendor/rick.glb (the real rigged
 * Sketchfab model) is present it animates by bone instead; the
 * Sketchfab embed is the last-resort fallback.
 * ========================================================= */

const Bot = (function () {
  "use strict";

  let sid = null, meta = null;
  let panelEl = null, dockEl = null, msgsEl = null;
  let assessmentId = null;
  let busy = false;
  let talking = false, talkTimer = null;

  /* ================= 3D avatar =================
   * Model: "Rick Sanchez - Ready for UE4 Rigged" by Exo404 (CC BY 4.0);
   * attribution is shown in the stage footer. Tiered renderer:
   *   1. vendor/rick.glb present -> three.js + procedural bone animation
   *      (idle breathing/sway, head look-around, talk gestures, wave)
   *   2. transparent Sketchfab embed (needs internet, turntable)
   *   3. procedural three.js head (offline fallback)
   */
  let avatarMode = null;   // "glb" | "embed" | "proc"
  let three = null;        // procedural-mode state
  let glb = null;          // GLB-mode state {renderer, scene, camera, bones, t}
  let celebrating = 0;     // frames left in the wave animation
  let avatarTickOn = false;

  function initAvatar() {
    const slot = document.getElementById("avatar-slot");
    const stage = document.getElementById("bot-stage");
    if (!slot || !stage || avatarMode || avatarTickOn) return;
    avatarTickOn = true;
    requestAnimationFrame(avatarTick);
    fetch("vendor/rick.glb", { method: "HEAD" })
      .then(r => {
        if (r.ok && window.THREE && window.THREE.GLTFLoader) initGlb(slot, stage);
        else initProc(slot, stage);
      })
      .catch(() => initProc(slot, stage));
  }

  /* ---------- tier 1: local GLB + procedural bone animation ---------- */

  function initGlb(slot, stage) {
    const canvas = document.createElement("canvas");
    canvas.id = "avatar-canvas";
    slot.appendChild(canvas);
    const renderer = new THREE.WebGLRenderer({ canvas, alpha: true, antialias: true });
    renderer.setPixelRatio(Math.min(2, window.devicePixelRatio || 1));
    renderer.setSize(170, 170, false);

    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(38, 1, 0.05, 60);
    camera.position.set(0, 1.15, 3.4);
    camera.lookAt(0, 1.0, 0);
    scene.add(new THREE.AmbientLight(0x99aacc, 1.15));
    const key = new THREE.PointLight(0x22d3ee, 1.5, 30); key.position.set(3, 3, 4); scene.add(key);
    const fill = new THREE.PointLight(0x8b5cf6, 1.0, 30); fill.position.set(-3, 1, 3); scene.add(fill);

    new THREE.GLTFLoader().load("vendor/rick.glb", (gltf) => {
      const root = gltf.scene;
      const box = new THREE.Box3().setFromObject(root);
      const size = box.getSize(new THREE.Vector3());
      const c = box.getCenter(new THREE.Vector3());
      const s = 2.1 / Math.max(size.y, 0.001);   // normalize to ~2.1 units tall
      root.scale.setScalar(s);
      root.position.set(-c.x * s, -box.min.y * s, -c.z * s);
      scene.add(root);
      const bones = {};
      root.traverse(o => { if (o.isBone) bones[o.name.toLowerCase()] = o; });
      glb = { renderer, scene, camera, bones, t: 0 };
      avatarMode = "glb";
      stage.classList.add("mode-glb");
    }, undefined, () => { canvas.remove(); glb = null; initEmbed(slot, stage); });
  }

  const bone = (...names) => {
    for (const n of names) if (glb && glb.bones[n]) return glb.bones[n];
    return null;
  };
  const rot = (o, axis, val) => { if (o) o.rotation[axis] = val; };

  function tickGlb() {
    if (!glb) return;
    const { renderer, scene, camera } = glb;
    glb.t += 0.016;
    const t = glb.t;
    const breathe = Math.sin(t * 1.5);

    // idle: breathing, sway, head look-around, arm drift
    rot(bone("spine_02", "spine2", "chest"), "x", 0.02 + breathe * 0.03);
    rot(bone("spine_01", "spine1"), "x", 0.01 + breathe * 0.02);
    rot(bone("neck_01", "neck"), "x", Math.sin(t * 1.1 + 1) * 0.06);
    rot(bone("head"), "y", Math.sin(t * 0.55) * 0.22);
    rot(bone("head"), "x", Math.sin(t * 0.9) * 0.05);
    rot(bone("upperarm_l", "upperarmleft"), "z", 0.1 + Math.sin(t * 0.8) * 0.04);
    rot(bone("upperarm_r", "upperarmright"), "z", -0.1 - Math.sin(t * 0.8 + 0.6) * 0.04);
    rot(bone("thigh_l", "thighleft"), "x", Math.sin(t * 0.7) * 0.02);

    if (celebrating > 0) {
      // wave hello (gate passed)
      celebrating--;
      rot(bone("upperarm_r", "upperarmright"), "z", -2.3 + Math.sin(t * 9) * 0.12);
      rot(bone("lowerarm_r", "lowerarmright"), "z", -0.5 + Math.sin(t * 9) * 0.45);
      rot(bone("hand_r", "handright"), "z", Math.sin(t * 9) * 0.3);
    } else if (talking) {
      // gesturing while the bot talks
      rot(bone("upperarm_r", "upperarmright"), "x", -0.45 + Math.sin(t * 6) * 0.22);
      rot(bone("upperarm_r", "upperarmright"), "z", -0.5);
      rot(bone("lowerarm_r", "lowerarmright"), "x", -0.8 + Math.sin(t * 6 + 0.7) * 0.3);
      rot(bone("hand_r", "handright"), "x", Math.sin(t * 8) * 0.35);
      rot(bone("spine_02", "spine2", "chest"), "y", Math.sin(t * 2.4) * 0.05);
    } else {
      // ease gestures back toward idle
      const ur = bone("upperarm_r", "upperarmright");
      if (ur) { ur.rotation.x *= 0.9; ur.rotation.z += (-0.1 - ur.rotation.z) * 0.1; }
      const lr = bone("lowerarm_r", "lowerarmright");
      if (lr) lr.rotation.x *= 0.9;
      const sp = bone("spine_02", "spine2", "chest");
      if (sp) sp.rotation.y *= 0.9;
    }
    renderer.render(scene, camera);
  }

  /* ---------- tier 2: transparent Sketchfab embed ---------- */

  const SKETCHFAB_UID = "d2f77b400ec74a35993704052c13512d";

  function initEmbed(slot, stage) {
    if (avatarMode) return;
    const iframe = document.createElement("iframe");
    iframe.className = "avatar-embed";
    iframe.allow = "autoplay; fullscreen; xr-spatial-tracking";
    iframe.src = "https://sketchfab.com/models/" + SKETCHFAB_UID + "/embed" +
      "?autostart=1&transparent=1&ui_theme=dark&ui_infos=0&ui_watermark=0" +
      "&ui_help=0&ui_settings=0&ui_vr=0&ui_stop=0&annotations=0&fullscreen=0";
    let settled = false;
    const fallback = () => { if (settled || avatarMode) return; settled = true; iframe.remove(); initProc(slot, stage); };
    iframe.addEventListener("load", () => {
      if (settled) return; settled = true;
      avatarMode = "embed";
      stage.classList.add("mode-embed");
    });
    iframe.addEventListener("error", fallback);
    setTimeout(fallback, 12000);
    slot.appendChild(iframe);
  }

  /* ---------- tier 2: animated procedural Rick Sanchez ---------- */
  /* Fully hand-built + fully animated (no downloads, offline-safe):
   * idle breathing/sway, eye saccades + blinks, talk lip-sync with
   * brow raises and head nods, right-hand gestures, celebration
   * jump-spin-wave when a gate passes.                              */

  function initProc(slot, stage) {
    if (avatarMode) return;
    const canvas = document.createElement("canvas");
    canvas.id = "avatar-canvas";
    slot.appendChild(canvas);
    let renderer;
    try {
      renderer = new THREE.WebGLRenderer({ canvas, alpha: true, antialias: true });
    } catch (e) { canvas.remove(); initEmbed(slot, stage); return; }
    renderer.setPixelRatio(Math.min(2, window.devicePixelRatio || 1));
    renderer.setSize(230, 230, false);

    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(30, 1, 0.1, 40);
    camera.position.set(0, 0.3, 4.2);
    camera.lookAt(0, 0.25, 0);

    scene.add(new THREE.AmbientLight(0xcdd8ff, 0.75));
    const key = new THREE.DirectionalLight(0xfff1dc, 1.6); key.position.set(2.5, 3, 4); scene.add(key);
    const rim = new THREE.DirectionalLight(0x22d3ee, 1.35); rim.position.set(-3, 2, -2.5); scene.add(rim);
    const fill = new THREE.PointLight(0x8b5cf6, 0.8, 25); fill.position.set(-2, -1, 3); scene.add(fill);

    const skin = new THREE.MeshStandardMaterial({ color: 0xd8c3a0, roughness: 0.6, metalness: 0.03 });
    const coat = new THREE.MeshStandardMaterial({ color: 0xf5f7fc, roughness: 0.45, metalness: 0.06 });
    const hairM = new THREE.MeshStandardMaterial({ color: 0xc6e6f2, roughness: 0.4, metalness: 0.1 });
    const dark = new THREE.MeshStandardMaterial({ color: 0x27304a, roughness: 0.55 });
    const white = new THREE.MeshBasicMaterial({ color: 0xffffff });
    const ink = new THREE.MeshBasicMaterial({ color: 0x141a2c });

    const root = new THREE.Group();
    // ---- torso: lab coat, collar, shirt ----
    const torso = new THREE.Mesh(new THREE.CylinderGeometry(0.5, 0.66, 1.15, 28), coat);
    torso.position.y = -0.85; root.add(torso);
    const collar = new THREE.Mesh(new THREE.CylinderGeometry(0.3, 0.46, 0.24, 24), coat);
    collar.position.y = -0.2; root.add(collar);
    const shirt = new THREE.Mesh(new THREE.ConeGeometry(0.2, 0.55, 4), dark);
    shirt.position.set(0, -0.5, 0.42); shirt.rotation.x = 0.18; shirt.rotation.y = Math.PI / 4; root.add(shirt);

    // ---- arms: shoulder -> elbow -> hand ----
    function makeArm(side) {
      const shoulder = new THREE.Group();
      shoulder.position.set(0.52 * side, -0.28, 0);
      const upper = new THREE.Mesh(new THREE.CylinderGeometry(0.11, 0.1, 0.55, 14), coat);
      upper.position.y = -0.28; shoulder.add(upper);
      const elbow = new THREE.Group(); elbow.position.y = -0.55; shoulder.add(elbow);
      const fore = new THREE.Mesh(new THREE.CylinderGeometry(0.09, 0.08, 0.5, 14), coat);
      fore.position.y = -0.25; elbow.add(fore);
      const hand = new THREE.Mesh(new THREE.SphereGeometry(0.11, 14, 14), skin);
      hand.position.y = -0.52; elbow.add(hand);
      shoulder.rotation.z = 0.16 * side;
      root.add(shoulder);
      return { shoulder, elbow };
    }
    const armL = makeArm(-1), armR = makeArm(1);

    // ---- head ----
    const neck = new THREE.Mesh(new THREE.CylinderGeometry(0.16, 0.19, 0.22, 16), skin);
    neck.position.y = -0.02; root.add(neck);
    const head = new THREE.Group(); head.position.y = 0.52; root.add(head);

    const skull = new THREE.Mesh(new THREE.SphereGeometry(0.52, 36, 36), skin);
    skull.scale.set(1, 0.96, 0.9); head.add(skull);
    const nose = new THREE.Mesh(new THREE.SphereGeometry(0.075, 12, 12), skin);
    nose.position.set(0, -0.06, 0.5); nose.scale.set(1, 0.8, 1.2); head.add(nose);

    // spiky hair: ring of cones around the crown + front fringe
    const spikes = [];
    for (let i = 0; i < 9; i++) {
      const a = (i / 9) * Math.PI * 2;
      const sp = new THREE.Mesh(new THREE.ConeGeometry(0.13, 0.42, 10), hairM);
      sp.position.set(Math.cos(a) * 0.34, 0.42, Math.sin(a) * 0.3 - 0.04);
      sp.rotation.z = -Math.cos(a) * 0.7;
      sp.rotation.x = Math.sin(a) * 0.55;
      head.add(sp); spikes.push(sp);
    }
    for (let i = 0; i < 3; i++) {
      const sp = new THREE.Mesh(new THREE.ConeGeometry(0.1, 0.3, 10), hairM);
      sp.position.set(-0.16 + i * 0.16, 0.44, 0.34);
      sp.rotation.x = 0.85;
      head.add(sp); spikes.push(sp);
    }

    // unibrow
    const brow = new THREE.Mesh(new THREE.BoxGeometry(0.6, 0.09, 0.1), dark);
    brow.position.set(0, 0.16, 0.44); brow.rotation.x = -0.15; head.add(brow);

    // eyes (sclera + pupil; blink = squash the group)
    const eyes = [];
    for (const x of [-0.19, 0.19]) {
      const g = new THREE.Group(); g.position.set(x, 0.02, 0.42);
      const sclera = new THREE.Mesh(new THREE.SphereGeometry(0.125, 18, 18), white);
      sclera.scale.set(1, 1.15, 0.7); g.add(sclera);
      const pupil = new THREE.Mesh(new THREE.SphereGeometry(0.05, 12, 12), ink);
      pupil.position.set(0, 0, 0.09); g.add(pupil);
      head.add(g); eyes.push({ g, pupil });
    }

    // mouth: soft dark lens that opens while talking
    const mouth = new THREE.Mesh(new THREE.SphereGeometry(0.13, 18, 12), ink);
    mouth.position.set(0, -0.26, 0.44); mouth.scale.set(1.15, 0.28, 0.4); head.add(mouth);

    scene.add(root);
    three = { renderer, scene, camera, root, torso, head, eyes, mouth, brow, spikes,
              armL, armR, t: 0, blink: 0, sac: 0, sacT: 0 };
    avatarMode = "proc";
    stage.classList.add("mode-proc");
  }

  function tickProc() {
    if (!three) return;
    const { renderer, scene, camera, root, torso, head, eyes, mouth, brow, spikes, armL, armR } = three;
    three.t += 0.016;
    const t = three.t;

    /* --- idle: breathing, sway, head saccades, blink --- */
    torso.scale.y = 1 + Math.sin(t * 1.7) * 0.015;
    root.position.y = Math.sin(t * 1.7) * 0.02;
    root.rotation.y = Math.sin(t * 0.5) * 0.1;
    root.rotation.z = Math.sin(t * 0.8) * 0.02;

    three.sacT -= 1;
    if (three.sacT < 0) { three.sacT = 90 + Math.random() * 140; three.sac = (Math.random() - 0.5) * 0.5; }
    head.rotation.y += (three.sac - head.rotation.y) * 0.06;
    head.rotation.x = Math.sin(t * 0.9) * 0.05;
    head.rotation.z = Math.sin(t * 0.7) * 0.03;

    three.blink -= 1;
    if (three.blink < -150 - Math.random() * 130) three.blink = 7;
    const lid = three.blink > 0 ? 0.12 : 1;
    eyes.forEach(e => { e.g.scale.y += (lid - e.g.scale.y) * 0.45; });
    spikes.forEach((sp, i) => { sp.rotation.z += Math.sin(t * 2.2 + i) * 0.0015; });

    /* --- pose state machine: celebrate > talking > idle --- */
    if (celebrating > 0) {
      // jump + spin + two-arm wave (gate passed)
      celebrating--;
      const k = Math.min(1, celebrating / 40);
      root.position.y += Math.abs(Math.sin(t * 7)) * 0.22 * k;
      root.rotation.y += 0.12;
      armR.shoulder.rotation.z = -2.35 + Math.sin(t * 10) * 0.2;
      armR.elbow.rotation.x = -0.5 + Math.sin(t * 10) * 0.4;
      armL.shoulder.rotation.z = 2.35 - Math.sin(t * 10 + 1) * 0.2;
      armL.elbow.rotation.x = -0.5 - Math.sin(t * 10 + 1) * 0.4;
      mouth.scale.set(1.15, 0.9, 0.4);
    } else if (talking) {
      // lip-sync + brow raise + nod + right-hand gesture
      mouth.scale.set(1.15, 0.28 + Math.abs(Math.sin(t * 13)) * 1.5, 0.4);
      brow.position.y = 0.16 + Math.abs(Math.sin(t * 6.5)) * 0.03;
      head.rotation.x += Math.sin(t * 6.5) * 0.03;
      armR.shoulder.rotation.x = -0.5 + Math.sin(t * 6) * 0.25;
      armR.shoulder.rotation.z = -0.45;
      armR.elbow.rotation.x = -0.9 + Math.sin(t * 6 + 0.7) * 0.35;
    } else {
      // ease everything back to the idle pose
      mouth.scale.y += (0.28 - mouth.scale.y) * 0.2;
      brow.position.y += (0.16 - brow.position.y) * 0.2;
      armR.shoulder.rotation.x += (0 - armR.shoulder.rotation.x) * 0.1;
      armR.shoulder.rotation.z += (0.16 - armR.shoulder.rotation.z) * 0.1;
      armR.elbow.rotation.x += (-0.12 - armR.elbow.rotation.x) * 0.1;
      armL.shoulder.rotation.x = Math.sin(t * 0.8) * 0.05;
      armL.shoulder.rotation.z += (-0.16 - armL.shoulder.rotation.z) * 0.1;
      armL.elbow.rotation.x += (-0.12 - armL.elbow.rotation.x) * 0.1;
    }

    renderer.render(scene, camera);
  }

  function avatarTick() {
    requestAnimationFrame(avatarTick);
    if (avatarMode === "glb") tickGlb();
    else if (avatarMode === "proc") tickProc();
  }

  function setTalking(on) {
    talking = on;
    const stage = document.getElementById("bot-stage");
    if (stage) stage.classList.toggle("talking", on);
    clearTimeout(talkTimer);
    if (on) talkTimer = setTimeout(() => setTalking(false), 2500);
  }

  function celebrate() {
    celebrating = 130;
    const stage = document.getElementById("bot-stage");
    if (stage) {
      stage.classList.add("celebrate");
      setTimeout(() => stage.classList.remove("celebrate"), 2100);
    }
  }

  /* ================= panel ================= */

  function buildPanel() {
    if (panelEl) return;
    panelEl = document.createElement("div");
    panelEl.className = "bot-panel";
    panelEl.id = "bot-panel";
    panelEl.innerHTML = `
      <div class="bot-stage" id="bot-stage">
        <div class="stage-glow"></div>
        <div class="stage-ring"></div>
        <div id="avatar-slot"></div>
        <div class="stage-confetti" aria-hidden="true"></div>
        <div class="stage-attrib">3D model: “Rick Sanchez — Rigged” by Exo404 · Sketchfab · CC&nbsp;BY&nbsp;4.0</div>
      </div>
      <div class="bot-head">
        <div class="bot-head-info">
          <h3 id="bh-title"></h3>
          <p id="bh-scope"></p>
        </div>
        <div class="bot-head-actions">
          <button class="mini-btn" id="bh-clear" title="">🗑</button>
          <button class="mini-btn" id="bh-close" title="">✕</button>
        </div>
      </div>
      <div class="bot-msgs" id="bot-msgs"></div>
      <div class="bot-quick" id="bot-quick">
        <button class="quick-btn" id="q-summary"></button>
        <button class="quick-btn" id="q-assess"></button>
      </div>
      <div class="bot-input-row">
        <input id="bot-input" autocomplete="off" />
        <button class="bot-send" id="bot-send">➤</button>
      </div>`;
    document.body.appendChild(panelEl);

    dockEl = document.createElement("button");
    dockEl.className = "bot-dock";
    dockEl.id = "bot-dock";
    dockEl.innerHTML = `<img class="dock-avatar" src="vendor/rick-thumb.jpg" alt="" />` +
      `<span class="dock-pulse"></span>`;
    dockEl.addEventListener("click", openPanel);
    document.body.appendChild(dockEl);

    panelEl.querySelector("#bh-close").addEventListener("click", () => panelEl.classList.remove("open"));
    panelEl.querySelector("#bh-clear").addEventListener("click", clearChat);
    document.getElementById("q-summary").addEventListener("click", doSummary);
    document.getElementById("q-assess").addEventListener("click", startAssessment);
    const input = document.getElementById("bot-input");
    document.getElementById("bot-send").addEventListener("click", sendChat);
    input.addEventListener("keydown", e => { if (e.key === "Enter") sendChat(); });

    initAvatar();
    relabel();
  }

  function relabel() {
    if (!panelEl) return;
    document.getElementById("bh-title").textContent = Lang.t("bot_title");
    document.getElementById("bh-scope").textContent =
      Lang.t("bot_scope") + (meta ? " — " + meta.name : "");
    document.getElementById("q-summary").textContent = "✦ " + Lang.t("bot_summarize");
    document.getElementById("q-assess").textContent = "🎯 " + Lang.t("bot_assessment");
    document.getElementById("bot-input").placeholder = Lang.t("bot_placeholder");
    panelEl.querySelector("#bh-clear").title = Lang.t("bot_clear");
    panelEl.querySelector("#bh-close").title = Lang.t("close");
  }

  function mount(submoduleId, submoduleMeta) {
    sid = String(submoduleId);
    meta = submoduleMeta;
    buildPanel();
    relabel();
    dockEl.style.display = "grid";
    // ---- scoped state reset: new unit => fresh context ----
    assessmentId = null;
    msgsEl = document.getElementById("bot-msgs");
    msgsEl.innerHTML = "";
    botSay(Lang.t("bot_hello"));
    loadHistory();
  }

  function unmount() {
    sid = null; meta = null; assessmentId = null;
    if (dockEl) dockEl.style.display = "none";
    if (panelEl) panelEl.classList.remove("open");
  }

  function openPanel() {
    if (!panelEl) return;
    panelEl.classList.add("open");
    document.getElementById("bot-input").focus();
  }

  /* ================= messages ================= */

  function botSay(text, opts = {}) {
    const el = document.createElement("div");
    el.className = "msg bot";
    el.textContent = text;
    if (opts.sources && opts.sources.length) {
      for (const s of opts.sources) {
        if (!s.ts) continue;
        const link = document.createElement("span");
        link.className = "src-link";
        link.textContent = `▶ ${Lang.t("rewatch_from")} ${Player.fmtTime(s.ts)}`;
        link.addEventListener("click", () => { Player.seekTo(s.ts); openPanel(); });
        el.appendChild(document.createElement("br"));
        el.appendChild(link);
      }
    }
    msgsEl.appendChild(el);
    msgsEl.scrollTop = msgsEl.scrollHeight;
    setTalking(true);
    return el;
  }

  function userSay(text) {
    const el = document.createElement("div");
    el.className = "msg user";
    el.textContent = text;
    msgsEl.appendChild(el);
    msgsEl.scrollTop = msgsEl.scrollHeight;
  }

  function typing(on) {
    let t = document.getElementById("bot-typing");
    if (on && !t) {
      t = document.createElement("div");
      t.className = "msg bot"; t.id = "bot-typing";
      t.innerHTML = `<span class="typing"><i></i><i></i><i></i></span>`;
      msgsEl.appendChild(t);
      msgsEl.scrollTop = msgsEl.scrollHeight;
      setTalking(true);
    } else if (!on && t) t.remove();
  }

  async function sendChat() {
    const input = document.getElementById("bot-input");
    const text = input.value.trim();
    if (!text || busy || !sid) return;
    input.value = "";
    userSay(text);
    busy = true; typing(true);
    try {
      const r = await API.post("/api/assistant/chat", {
        submodule_id: sid, message: text, lang: Lang.current(),
      });
      typing(false);
      botSay(r.answer, { sources: r.sources });
    } catch (e) {
      typing(false);
      botSay(Lang.t("error_generic"));
    } finally { busy = false; }
  }

  async function loadHistory() {
    try {
      const r = await API.get(`/api/assistant/history?submodule_id=${encodeURIComponent(sid)}`);
      const msgs = r.messages || [];
      if (msgs.length) {
        msgsEl.innerHTML = "";
        for (const m of msgs.slice(-14)) {
          (m.role === "user" ? userSay : botSay)(m.content);
        }
      }
    } catch (_) {}
  }

  async function clearChat() {
    try { await API.del(`/api/assistant/history?submodule_id=${encodeURIComponent(sid)}`); } catch (_) {}
    msgsEl.innerHTML = "";
    assessmentId = null;
    botSay(Lang.t("bot_hello"));
  }

  /* ================= summary ================= */

  async function doSummary() {
    if (busy || !sid) return;
    busy = true; typing(true);
    try {
      const r = await API.post("/api/assistant/summary", {
        submodule_id: sid, message: "summarize", lang: Lang.current(),
      });
      typing(false);
      botSay(r.summary);
    } catch (e) {
      typing(false);
      botSay(Lang.t("error_generic"));
    } finally { busy = false; }
  }

  /* ================= assessment (Gate 3) ================= */

  function gatesOk() {
    // OR-gating: the assessment is an independent path — available whenever
    // the submodule itself is unlocked (no video/doc prerequisite)
    return Store.unlockedOf(sid);
  }

  async function startAssessment() {
    if (busy || !sid) return;
    if (!gatesOk()) { toast(Lang.t("bot_assessment_locked"), "info"); return; }
    const g = Store.gateOf(sid);
    if (g.bot.status === "passed") { toast(Lang.t("bot_result_pass"), "ok"); return; }
    busy = true;
    openPanel();
    typing(true);
    try {
      const r = await API.post("/api/assistant/assessment/start", {
        submodule_id: sid, lang: Lang.current(),
      });
      typing(false);
      assessmentId = r.assessment_id;
      renderQuiz(r);
    } catch (e) {
      typing(false);
      if (e.status === 409) { toast(Lang.t("bot_result_pass"), "ok"); }
      else botSay(e.message || Lang.t("error_generic"));
      busy = false;
    }
  }

  function renderQuiz(r) {
    // remove old quiz cards
    msgsEl.querySelectorAll(".quiz-card").forEach(n => n.remove());
    const card = document.createElement("div");
    card.className = "quiz-card";
    const q = (r.questions && r.questions[0]) || null;
    if (!q) { busy = false; return; }
    card.innerHTML = `
      <div class="quiz-head">
        <span class="q-round">${esc(Lang.t("bot_round"))} ${r.round || 1} ${esc(Lang.t("bot_of"))} ${r.total_rounds || 3}</span>
        <span class="q-round" style="color:var(--text-faint)">🎯 ${esc(Lang.t("gate_bot"))}</span>
      </div>
      <div class="quiz-q"></div>
      <div class="quiz-opts"></div>
      <button class="btn-primary quiz-submit" disabled>${esc(Lang.t("bot_submit"))}</button>`;
    card.querySelector(".quiz-q").textContent = q.q;
    const optsEl = card.querySelector(".quiz-opts");
    const submit = card.querySelector(".quiz-submit");
    let selected = -1;
    q.options.forEach((opt, i) => {
      const b = document.createElement("button");
      b.className = "quiz-opt";
      b.textContent = String.fromCharCode(65 + i) + ". " + opt;
      b.addEventListener("click", () => {
        selected = i;
        optsEl.querySelectorAll(".quiz-opt").forEach((x, j) => x.classList.toggle("selected", j === i));
        submit.disabled = false;
      });
      optsEl.appendChild(b);
    });
    submit.addEventListener("click", async () => {
      if (selected < 0 || busy) return;
      busy = true; submit.disabled = true;
      try {
        const res = await API.post("/api/assistant/assessment/answer", {
          assessment_id: assessmentId, choice: selected,
        });
        busy = false;
        handleAssessmentResponse(res);
      } catch (e) {
        busy = false; submit.disabled = false;
        botSay(e.message || Lang.t("error_generic"));
      }
    });
    msgsEl.appendChild(card);
    msgsEl.scrollTop = msgsEl.scrollHeight;
  }

  function handleAssessmentResponse(res) {
    if (res.status === "passed" || res.status === "failed") {
      finishAssessment(res);
      return;
    }
    if (res.status === "error") { botSay(Lang.t("error_generic")); return; }
    if (res.questions && res.questions.length) {
      renderQuiz({ ...res, round: res.round });
    }
  }

  function finishAssessment(res) {
    const passed = res.status === "passed";
    const card = document.createElement("div");
    card.className = "quiz-card";
    card.innerHTML = `
      <div class="quiz-result">
        <div style="font-size:30px">${passed ? "🎉" : "📚"}</div>
        <div class="big" style="color:${passed ? "var(--ok)" : "var(--warn)"}">${Math.round((res.score || 0) * 100)}%</div>
        <div style="font-size:13.5px;color:var(--text-dim)">
          ${esc(passed ? Lang.t("bot_result_pass") : Lang.t("bot_result_fail"))}<br>
          ${esc(Lang.t("bot_score"))}: ${res.correct}/${res.total}
        </div>
        <div class="weak-wrap"></div>
      </div>`;
    const wrap = card.querySelector(".weak-wrap");
    if (!passed && res.weak_segments && res.weak_segments.length) {
      const h = document.createElement("div");
      h.style.cssText = "font-size:12px;font-weight:700;margin-top:12px;color:var(--text-dim)";
      h.textContent = Lang.t("bot_weak_spots");
      wrap.appendChild(h);
      for (const w of res.weak_segments) {
        const item = document.createElement("div");
        item.className = "weak-item";
        item.innerHTML = `<span class="wt">${w.ts ? Player.fmtTime(w.ts) : "—"}</span><span class="wq"></span>`;
        item.querySelector(".wq").textContent = w.quote;
        item.addEventListener("click", () => { if (w.ts) Player.seekTo(w.ts); });
        wrap.appendChild(item);
      }
      const again = document.createElement("button");
      again.className = "btn-ghost quiz-submit";
      again.style.marginTop = "12px";
      again.textContent = Lang.t("bot_try_again");
      again.addEventListener("click", startAssessment);
      wrap.appendChild(again);
    }
    if (passed) {
      msgsEl.querySelectorAll(".quiz-card").forEach(n => n.remove());
      toast(Lang.t("toast_bot_passed"), "ok", 5000);
      celebrate();  // avatar wave + stage effects
      // refresh global progress + gate tracker (bot card turns green)
      API.get("/api/progress/tree").then(t => {
        Store.tree = t.tree;
        App.refreshOverall();
      }).catch(() => {});
      if (window.__playerRefresh) window.__playerRefresh();
    }
    msgsEl.appendChild(card);
    msgsEl.scrollTop = msgsEl.scrollHeight;
    busy = false;
  }

  function esc(s) {
    return String(s ?? "").replace(/[&<>"']/g, c =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }

  return { mount, unmount, openPanel, relabel, startAssessment };
})();

// let the bot refresh the player's gate tracker after a pass
window.__playerRefresh = () => { if (window.PlayerRefresh) window.PlayerRefresh(); };