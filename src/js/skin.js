// 画面の形（skin）・全体のトーク画面・画面効果・感情バー。
// 形はトーク画面の CSS 変数 --ttl-skin で決まる（poison・swamp・dream は toxic）。トーク画面は CSS 変数だけなので
// 形の中身（立体枠など）は src/css/toxic.css にある。設定は settings.json の gui（全体のテーマ・流れるコメント・効果）。
"use strict";

const skin = {
  name: "",
  gui: { theme: null, danmaku: true, portrait: true, fx: { crt: true, tint: true, bubbles: true } },
  emo: new Map(),  // room_id -> {joy, anger, sorrow, fun}（個チャ）／ "room_id|キャラID" -> 同（グループはメンバーごと）
};

const reducedMotion = window.matchMedia ? window.matchMedia("(prefers-reduced-motion: reduce)") : { matches: false };

async function loadGui() {
  try {
    const g = (await Core.call("settings.get", { key: "gui" })) || {};
    skin.gui = { ...skin.gui, ...g, fx: { ...skin.gui.fx, ...(g.fx || {}) } };
  } catch (_) { /* 古いカーネル：既定のまま */ }
  synLoad(skin.gui);
  applyFx();
  applySyntax();
}

async function setGui(key, value, node) {
  const parts = key.split(".");
  let o = skin.gui;
  for (const p of parts.slice(0, -1)) o = o[p] = o[p] || {};
  o[parts[parts.length - 1]] = value;
  applyFx();
  await setKey("gui." + key, value, node);
}

// 全体のテーマ（gui.theme）は「部屋の既定」の代わりに使う。部屋で別のトーク画面を選んでいたら、そっちが勝つ。
// 部屋の既定 = グループは vanilla、個チャはそのキャラのトーク画面
function effectiveScreen(r) {
  const own = talkScreenName(r && r.talk_screen);
  const g = skin.gui.theme;
  if (!g || !r) return own;
  let def = "vanilla";
  if (r.kind === "private") def = talkScreenName((state.chars.find((c) => c.character_id === r.members[0]) || {}).talk_screen);
  return own === def || own === "vanilla" ? g : own;
}

function cssVar(name) { return getComputedStyle(document.documentElement).getPropertyValue(name).trim(); }

// トーク画面を読み込んだ後・プレビューの後に呼ぶ。--ttl-skin を見て <html data-skin> を付け替える
function syncSkin() {
  const name = (cssVar("--ttl-skin").replace(/["']/g, "").match(/^[a-z0-9_-]+$/i) || [""])[0];
  const root = document.documentElement;
  if (name) root.dataset.skin = name; else delete root.dataset.skin;
  skin.name = name;
  const toxic = name === "toxic";
  if (typeof editor !== "undefined") {
    editor.setSkin(toxic ? {
      dark: cssVar("--ttl-dark") === "1", bg: cssVar("--fx-editor-bg"), text: cssVar("--ui-text"),
      dim: cssVar("--ui-dim"), accent: cssVar("--talk-accent"), focus: cssVar("--ui-focus"),
    } : null);
  }
  applySyntax();  // 文字の配色（— の時は形に合わせる）
  heart.run(toxic);
  bubbles.run(toxic && skin.gui.fx.bubbles !== false);
  renderEmo();
}

function applyFx() {
  const fx = skin.gui.fx || {};
  const root = document.documentElement;
  root.classList.toggle("no-crt", fx.crt === false);
  root.classList.toggle("no-tint", fx.tint === false);
  root.classList.toggle("no-bubbles", fx.bubbles === false);
  bubbles.run(skin.name === "toxic" && fx.bubbles !== false);
}

// ------------------------------------------------------------ ロゴのガビガビ♡（初代PS風のローポリ。わざと粗く）

const heart = (() => {
  let canvas = null, ctx = null, angle = 0, on = false, raf = 0, speed = 0.04;
  const steps = 10, ring = [];
  for (let i = 0; i < steps; i++) {
    const t = (i / steps) * Math.PI * 2;
    ring.push([16 * Math.sin(t) ** 3 / 17, -(13 * Math.cos(t) - 5 * Math.cos(2 * t) - 2 * Math.cos(3 * t) - Math.cos(4 * t)) / 17, 0]);
  }
  const front = [0, 0.12, 0.52], back = [0, 0.12, -0.52];

  function draw(c, a) {
    const g = c.getContext("2d"), w = c.width, h = c.height;
    g.clearRect(0, 0, w, h);
    const proj = ([x, y, z]) => {
      const rx = x * Math.cos(a) - z * Math.sin(a), rz = x * Math.sin(a) + z * Math.cos(a), s = 2.6 / (3.1 - rz);
      return { x: Math.round(w / 2 + rx * w * 0.42 * s), y: Math.round(h / 2 + y * h * 0.42 * s), z: rz };
    };
    const faces = [];
    for (let i = 0; i < steps; i++) {
      const p1 = ring[i], p2 = ring[(i + 1) % steps];
      for (const pts of [[front, p1, p2], [back, p2, p1]]) {
        const pp = pts.map(proj);
        faces.push({ pp, z: (pp[0].z + pp[1].z + pp[2].z) / 3, i });
      }
    }
    faces.sort((p, q) => p.z - q.z);
    for (const f of faces) {
      const sh = Math.max(0, Math.min(1, (f.z + 0.8) / 1.4));
      g.beginPath();
      g.moveTo(f.pp[0].x, f.pp[0].y); g.lineTo(f.pp[1].x, f.pp[1].y); g.lineTo(f.pp[2].x, f.pp[2].y);
      g.closePath();
      g.fillStyle = `rgb(${Math.round(180 + sh * 70)},${Math.round(32 + sh * 75 + (f.i % 2) * 18)},${Math.round(125 + sh * 85)})`;
      g.fill();
      g.strokeStyle = f.z > 0.15 ? "#72f5ef" : "#2d0b3d";
      g.lineWidth = 1;
      g.stroke();
    }
  }

  function tick() {
    if (!on) return;
    draw(canvas, angle);
    angle += speed;
    raf = requestAnimationFrame(tick);
  }

  return {
    draw,
    run(want) {
      if (!canvas) {
        canvas = document.createElement("canvas");
        canvas.width = canvas.height = 24;
        $("conn").append(canvas);
      }
      if (want === on) return;
      on = want;
      cancelAnimationFrame(raf);
      if (on && reducedMotion.matches) { draw(canvas, 0.5); on = false; return; }
      if (on) tick();
    },
    // 撫でた時など：少しのあいだ速く回す
    spin() { speed = 0.25; setTimeout(() => { speed = 0.04; }, 900); },
  };
})();

// ------------------------------------------------------------ 紫のドット泡（毒沼ぷくぷく）

const bubbles = (() => {
  const S = 3;  // 3px 単位のドット
  let canvas, ctx, gw = 1, gh = 1, on = false, raf = 0, pal = [];
  const list = [], pops = [];

  function resize() {
    gw = Math.max(1, Math.floor(innerWidth / S));
    gh = Math.max(1, Math.floor(innerHeight / S));
    canvas.width = gw;
    canvas.height = gh;
  }

  function spawn(anyY) {
    const r = 2 + Math.floor(Math.random() * 4);
    list.push({
      x: Math.random() * gw, y: anyY ? Math.random() * gh : gh + r + 2, r,
      vy: 0.14 + Math.random() * 0.22, ph: Math.random() * 6.3, ws: 0.025 + Math.random() * 0.03,
      popY: gh * (0.08 + Math.random() * 0.55), c: Math.random() < 0.68 ? 0 : Math.random() < 0.65 ? 1 : 2,
    });
  }

  function circle(cx, cy, r, color) {
    const ix = Math.round(cx), iy = Math.round(cy);
    ctx.fillStyle = color;
    ctx.globalAlpha = 0.24;
    for (let dy = -r + 1; dy <= r - 1; dy++) for (let dx = -r + 1; dx <= r - 1; dx++)
      if (dx * dx + dy * dy <= (r - 0.5) ** 2) ctx.fillRect(ix + dx, iy + dy, 1, 1);
    ctx.globalAlpha = 0.7;
    for (let dy = -r; dy <= r; dy++) for (let dx = -r; dx <= r; dx++) {
      const d = dx * dx + dy * dy;
      if (d >= (r - 0.6) ** 2 && d <= (r + 0.45) ** 2) ctx.fillRect(ix + dx, iy + dy, 1, 1);
    }
    ctx.globalAlpha = 0.85;
    ctx.fillStyle = "#f4e0ff";
    const k = Math.max(1, Math.floor(r * 0.5));
    ctx.fillRect(ix - k, iy - k, 1, 1);
    ctx.globalAlpha = 1;
  }

  function tick() {
    if (!on) return;
    ctx.clearRect(0, 0, gw, gh);
    for (let i = list.length - 1; i >= 0; i--) {
      const b = list[i];
      b.y -= b.vy;
      b.ph += b.ws;
      const x = b.x + Math.sin(b.ph) * 2.2;
      circle(x, b.y, b.r, pal[b.c]);
      if (b.y <= b.popY) {
        for (let k = 0; k < 6; k++) {
          const a = (k / 6) * Math.PI * 2 + Math.random() * 0.4, v = 0.45 + Math.random() * 0.4;
          pops.push({ x, y: b.y, vx: Math.cos(a) * v, vy: Math.sin(a) * v, life: 14, c: pal[b.c] });
        }
        list.splice(i, 1);
        spawn(false);
      }
    }
    ctx.globalAlpha = 0.7;
    for (let i = pops.length - 1; i >= 0; i--) {
      const p = pops[i];
      p.x += p.vx; p.y += p.vy; p.life--;
      ctx.fillStyle = p.c;
      ctx.fillRect(Math.round(p.x), Math.round(p.y), 1, 1);
      if (p.life <= 0) pops.splice(i, 1);
    }
    ctx.globalAlpha = 1;
    raf = requestAnimationFrame(tick);
  }

  return {
    run(want) {
      if (want && reducedMotion.matches) want = false;
      if (!canvas) {
        canvas = $("fx-bubbles");
        ctx = canvas.getContext("2d");
        addEventListener("resize", () => { if (on) resize(); });
      }
      pal = [cssVar("--fx-purple") || "#9e6be8", cssVar("--talk-accent") || "#df4890", cssVar("--ui-focus") || "#52d9d2"];
      if (want === on) return;
      on = want;
      cancelAnimationFrame(raf);
      if (on) {
        resize();
        if (!list.length) for (let i = 0; i < 22; i++) spawn(true);
        tick();
      } else if (ctx) ctx.clearRect(0, 0, gw, gh);
    },
  };
})();

// ------------------------------------------------------------ 感情バー（ヘッダー。toxic の時だけ見える）

const EMO_KEYS = [["joy", "#f2c94c"], ["anger", "#e04868"], ["fun", "#c26df2"]];

function setupEmo() {
  const box = $("emo");
  box.replaceChildren(...EMO_KEYS.map(([k, c]) => { const i = el("i"); i.dataset.k = k; i.style.setProperty("--c", c); return i; }));
}

function noteEmo(roomId, v, speaker) {
  if (!v) return;
  skin.emo.set(isGroup(roomId) && speaker ? `${roomId}|${speaker}` : roomId, v);
  if (roomId === state.current) renderEmo();
}

const emoTitle = (v) => EMO_KEYS.map(([k]) => `${k} ${(v[k] || 0).toFixed(2)}`).join("  ");
function fillEmo(box, v) {
  for (const i of box.children) i.style.setProperty("--v", `${Math.round((v[i.dataset.k] || 0) * 100)}%`);
}

// 個チャはヘッダーに1本。グループは1本を出さず、メンバーの名札ごとに小さく出す
function renderEmo() {
  const box = $("emo");
  const group = isGroup();
  const v = group ? null : skin.emo.get(state.current);
  box.classList.toggle("on", !!v);
  if (v) { box.title = emoTitle(v); fillEmo(box, v); }
  if (!group) return;
  for (const b of $("members").querySelectorAll(".member[data-cid]")) {
    const mv = skin.emo.get(`${state.current}|${b.dataset.cid}`);
    const m = b.querySelector(".memo");
    m.classList.toggle("on", !!mv);
    b.title = `@${charName(b.dataset.cid)}` + (mv ? "  " + emoTitle(mv) : "");
    if (mv) fillEmo(m, mv);
  }
}
