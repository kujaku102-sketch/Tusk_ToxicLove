// 流れるコメント（キャラの発言の知らせ）・遊びのコマンド（/pat など）・コマンドパレット。
//
// 流れるコメント：チャットを見ていない時（最後に触ったのが右画面＝コードを読んでいる時）にキャラが話したら、
// 右画面の上を右から左へ流す。押すとそのルームへ飛ぶ。TTL が裏にいる・最小化の時は流さない（見えないので）。
// OS の通知（os_notify.py）はリマインダーだけ。TTL を閉じていても届く必要があるのはそっちなので、役目を分けている。
"use strict";

// ------------------------------------------------------------ 流れるコメント

const danmaku = { zone: "talk", lanes: [] };

function setupDanmaku() {
  const mark = (e) => {
    const t = e.target;
    if (!(t instanceof Element)) return;
    if (t.closest("#side")) danmaku.zone = "side";
    else if (t.closest(".talk, .roomlist, .rail")) danmaku.zone = "talk";
  };
  for (const ev of ["pointerdown", "focusin", "wheel"]) document.addEventListener(ev, mark, { capture: true, passive: true });
}

// チャットが前に出ているか。右画面を閉じていれば、いつでもチャットが前
function chatInFront() { return danmaku.zone !== "side" || $("app").classList.contains("no-side"); }

function oneLine(text, max) {
  const s = String(text || "").replace(/\s+/g, " ").trim();
  return s.length > max ? s.slice(0, max - 1) + "…" : s;
}

// turn.end で呼ぶ（main.js）。発言が1本にまとまってから流す
function flowSpeech(roomId, speaker, name, text) {
  if (skin.gui.danmaku === false || !text) return;
  if (document.visibilityState !== "visible" || !document.hasFocus()) return;
  if (chatInFront()) return;
  spawnComment({ roomId, speaker, name, text: oneLine(stripMentions(text), 60), region: $("side") });
}

function spawnComment({ roomId, speaker, name, text, color, size, region, deco }) {
  const box = $("danmaku");
  const rect = (region || document.body).getBoundingClientRect();
  if (rect.width < 40) return;
  const item = el(roomId ? "button" : "div", "dm-item" + (deco ? " deco" : ""));
  if (roomId) item.type = "button";
  if (speaker) item.append(avatar(speaker, name, "xs"));
  item.append(el("span", null, text));
  item.style.color = color || (speaker ? colorOf(speaker) : "#ede4f7");
  if (size) item.style.fontSize = size + "px";
  while (box.childElementCount > 16) box.firstElementChild.remove();
  box.append(item);

  // 段：上から 34px ずつ。いちばん早く空いた段に入れる
  const laneH = 34, top0 = rect.top + 56, n = Math.max(1, Math.floor((rect.height - 90) / laneH));
  const now = performance.now();
  let lane = 0;
  for (let i = 0; i < n; i++) if ((danmaku.lanes[i] || 0) <= now) { lane = i; break; } else if ((danmaku.lanes[i] || 0) < (danmaku.lanes[lane] || 0)) lane = i;
  const W = rect.width, w = item.offsetWidth, speed = deco ? 260 : 170;
  item.style.top = `${top0 + lane * laneH}px`;
  danmaku.lanes[lane] = now + ((w + 40) / speed) * 1000;

  if (reducedMotion.matches || !item.animate) {
    item.style.left = `${rect.right - w - 12}px`;
    item.classList.add("still");
    setTimeout(() => item.remove(), 5000);
  } else {
    item.style.left = `${rect.right}px`;
    const anim = item.animate([{ transform: "translateX(0)" }, { transform: `translateX(${-(W + w)}px)` }],
      { duration: ((W + w) / speed) * 1000, easing: "linear" });
    anim.onfinish = () => item.remove();
    if (roomId) {
      item.onmouseenter = () => anim.pause();
      item.onmouseleave = () => anim.play();
    }
  }
  if (roomId) {
    item.title = name || "";
    item.onclick = () => {
      item.remove();
      danmaku.zone = "talk";
      selectRoom(roomId).then(() => $("text").focus());
    };
  }
}

// ------------------------------------------------------------ 遊びの見た目（コマンドを打った時）

const CLAP_COLORS = ["#ff72b6", "#52f2ea", "#ffd859", "#d580ff", "#ede4f7", "#9dff9d"];

function playEffect(name) {
  const talk = document.querySelector(".talk");
  if (name === "clap") {
    for (let i = 0; i < 9; i++) {
      setTimeout(() => spawnComment({ text: "8".repeat(4 + Math.floor(Math.random() * 10)), deco: true,
        color: CLAP_COLORS[i % CLAP_COLORS.length], size: 18 + Math.floor(Math.random() * 8), region: talk }), i * 140);
    }
  } else if (name === "heart") {
    popHeart(talk);
  } else {
    floatHearts(talk, name === "hug" ? 7 : 4);
  }
  heart.spin();
}

// 真ん中にガビガビの♡がどーん
function popHeart(region) {
  const r = region.getBoundingClientRect();
  const c = el("canvas", "pop-heart");
  c.width = c.height = 48;
  c.style.left = `${r.left + r.width / 2 - 80}px`;
  c.style.top = `${r.top + r.height / 2 - 100}px`;
  $("danmaku").append(c);
  let a = 0;
  const t0 = performance.now();
  const step = (t) => {
    heart.draw(c, a);
    a += 0.18;
    if (t - t0 < 1600) requestAnimationFrame(step); else c.remove();
  };
  requestAnimationFrame(step);
}

// 入力欄の上から ♡ がふわっと上がる
function floatHearts(region, n) {
  const r = region.getBoundingClientRect();
  for (let i = 0; i < n; i++) {
    const h = el("i", "float-heart", "♡");
    h.style.left = `${r.left + r.width * (0.2 + Math.random() * 0.6)}px`;
    h.style.top = `${r.bottom - 90}px`;
    h.style.animationDelay = `${i * 90}ms`;
    h.style.color = CLAP_COLORS[i % 3];
    $("danmaku").append(h);
    setTimeout(() => h.remove(), 1600 + i * 90);
  }
}

// ------------------------------------------------------------ コマンド（スラッシュ・パレット共通）

// 遊びのしぐさ（/pat など）はカーネルの command.list。裏コード（/affection など）は一覧に無いので出ない
const commands = { actions: [], list: [] };

async function loadCommands() {
  try { commands.actions = await Core.call("command.list"); } catch (_) { commands.actions = []; }
}

function toggleFx(key) {
  const fx = skin.gui.fx || {};
  if (key === "all") {
    const on = !(fx.crt !== false || fx.tint !== false || fx.bubbles !== false);
    for (const k of ["crt", "tint", "bubbles"]) skin.gui.fx[k] = on;
    applyFx();
    return setKey("gui.fx", { ...skin.gui.fx });
  }
  return setGui(`fx.${key}`, fx[key] === false);
}

async function setTheme(name) {
  await setGui("theme", name || null);
  state.talkScreen = null;
  const r = roomOf(state.current);
  if (r) applyTalkScreen(effectiveScreen(r));
}

function buildCommands() {
  const fx = skin.gui.fx || {};
  const on = (v) => v !== false;
  const list = commands.actions.map((a) => ({
    slash: a.name, aliases: a.aliases || [], label: a.label, icon: a.icon, action: a,
    run: () => sendAction(a),
  }));
  list.push(
    { slash: "fx", aliases: ["エフェクト"], label: "画面エフェクト", icon: "sparkle", state: on(fx.crt) || on(fx.tint) || on(fx.bubbles), run: () => toggleFx("all") },
    { slash: "crt", aliases: [], label: "CRT", icon: "tv", state: on(fx.crt), run: () => toggleFx("crt") },
    { slash: "tint", aliases: ["霧"], label: "霧", icon: "fog", state: on(fx.tint), run: () => toggleFx("tint") },
    { slash: "bubbles", aliases: ["泡"], label: "泡", icon: "bubbles", state: on(fx.bubbles), run: () => toggleFx("bubbles") },
    { slash: "danmaku", aliases: ["コメント", "弾幕"], label: "流れるコメント", icon: "danmaku", state: on(skin.gui.danmaku), run: () => setGui("danmaku", !on(skin.gui.danmaku)) },
  );
  for (const t of screens.list) {
    list.push({ slash: `theme ${t.name}`, aliases: ["テーマ"], label: t.name, icon: "palette", state: skin.gui.theme === t.name, run: () => setTheme(t.name) });
  }
  list.push({ slash: "theme off", aliases: ["テーマ"], label: "—", icon: "palette", state: !skin.gui.theme, run: () => setTheme(null) });
  list.push({ slash: "side", aliases: ["右画面"], label: "右画面", icon: "side", run: () => $("btn-side").click() });
  const r = roomOf(state.current);
  if (r && r.kind === "private") list.push({ slash: "distill", aliases: ["蒸留"], label: "蒸留", icon: "moon", run: distill });
  commands.list = list;
  return list;
}

function matchCommands(q) {
  const s = q.trim().replace(/^\//, "").toLowerCase();
  const all = buildCommands();
  if (!s) return all;
  return all.filter((c) => c.slash.toLowerCase().startsWith(s) || c.label.toLowerCase().includes(s)
    || c.aliases.some((a) => a.toLowerCase().startsWith(s)));
}

// 送る前に見る（talk.js の send）。画面だけのコマンドはここで済ませて true を返す。
// しぐさ（/pat）はカーネルへ送る（見た目だけここで出す）。どれでもなければそのまま送る
function interceptSlash(text) {
  if (!text.startsWith("/")) return null;
  const body = text.slice(1).trim();
  const head = body.split(/\s+/)[0].toLowerCase();
  const all = buildCommands();
  const local = all.find((c) => !c.action && (c.slash.toLowerCase() === body.toLowerCase()
    || (body.toLowerCase() === head && !c.slash.includes(" ") && c.aliases.some((a) => a.toLowerCase() === head))));
  if (local) { local.run(); return { done: true }; }
  const act = commands.actions.find((a) => a.name === head || (a.aliases || []).some((x) => x.toLowerCase() === head));
  if (act) { playEffect(act.name); return { action: act }; }
  if (head === "theme") {
    const name = body.split(/\s+/)[1];
    if (name) { setTheme(name === "off" ? null : name); return { done: true }; }
  }
  return null;
}

function sendAction(a) {
  const t = $("text");
  t.value = "/" + a.name;
  send();
}

// ------------------------------------------------------------ スラッシュの候補（入力欄の上）とパレット

const slash = { items: [], at: 0, box: null };

function renderCmdList(ul, items, at, onPick) {
  ul.replaceChildren(...items.map((c, i) => {
    const li = el("li", "cmd-item" + (i === at ? " at" : "") + (c.state === true ? " on" : c.state === false ? " off" : ""));
    li.append(icon(c.icon || "dot"), el("span", "cl", c.label), el("span", "cs", c.hint != null ? c.hint : "/" + c.slash));
    li.onmousedown = (e) => { e.preventDefault(); onPick(c); };
    return li;
  }));
  const cur = ul.children[at];
  if (cur) cur.scrollIntoView({ block: "nearest" });
}

function setupSlash() {
  const t = $("text");
  const box = $("slash-pop");
  const close = () => { box.hidden = true; slash.items = []; };
  const pick = (c) => {
    close();
    t.value = "";
    autoGrow();
    c.run();
  };
  const update = () => {
    const v = t.value;
    if (!v.startsWith("/") || v.includes("\n") || state.attachments.length) return close();
    slash.items = matchCommands(v).slice(0, 12);
    if (!slash.items.length) return close();
    slash.at = Math.min(slash.at, slash.items.length - 1);
    box.hidden = false;
    renderCmdList(box, slash.items, slash.at, pick);
  };
  t.addEventListener("input", () => { slash.at = 0; update(); });
  t.addEventListener("blur", () => setTimeout(close, 100));
  t.addEventListener("keydown", (e) => {
    if (box.hidden || e.isComposing) return;
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      e.stopImmediatePropagation();
      const n = slash.items.length;
      slash.at = (slash.at + (e.key === "ArrowDown" ? 1 : n - 1)) % n;
      renderCmdList(box, slash.items, slash.at, pick);
    } else if (e.key === "Tab" || (e.key === "Enter" && !e.shiftKey)) {
      // 打ち切っていない時だけ候補で決める（/pat いろは のように後ろに何か付けていたらそのまま送る）
      const c = slash.items[slash.at];
      if (!c || t.value.trim().includes(" ")) return;
      e.preventDefault();
      e.stopImmediatePropagation();
      pick(c);
    } else if (e.key === "Escape") {
      close();
    }
  }, true);
}

// Ctrl+P：ファイルを名前で開く（パスの一部でも当たる）
function matchFiles(q) {
  const s = q.trim().toLowerCase();
  const files = state.files || [];
  const scored = [];
  for (const f of files) {
    const p = f.path.toLowerCase();
    const base = p.slice(p.lastIndexOf("/") + 1);
    const at = s ? base.indexOf(s) : 0;
    const score = !s ? 2 : at === 0 ? 0 : at > 0 ? 1 : p.includes(s) ? 2 : -1;
    if (score >= 0) scored.push([score, f.path]);
    if (!s && scored.length >= 60) break;
  }
  scored.sort((a, b) => a[0] - b[0] || a[1].length - b[1].length);
  return scored.slice(0, 60).map(([, path]) => {
    const cut = path.lastIndexOf("/");
    return { slash: path, aliases: [], label: path.slice(cut + 1), hint: cut >= 0 ? path.slice(0, cut) : "",
             icon: "code", run: () => openFile(path) };
  });
}

function setupPalette() {
  const dlg = $("dlg-palette");
  const q = $("pal-q");
  const ul = $("pal-list");
  let items = [], at = 0, mode = "cmd";
  const pick = (c) => { dlg.close(); c.run(); };
  const update = () => {
    items = mode === "file" ? matchFiles(q.value) : matchCommands(q.value);
    at = Math.min(at, Math.max(0, items.length - 1));
    renderCmdList(ul, items, at, pick);
  };
  q.addEventListener("input", () => { at = 0; update(); });
  q.addEventListener("keydown", (e) => {
    if (e.isComposing) return;
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      at = (at + (e.key === "ArrowDown" ? 1 : items.length - 1)) % Math.max(1, items.length);
      renderCmdList(ul, items, at, pick);
    } else if (e.key === "Enter") {
      e.preventDefault();
      if (items[at]) pick(items[at]);
    }
  });
  dlg.addEventListener("click", (e) => { if (e.target === dlg) dlg.close(); });
  const open = async (m) => {
    if (dlg.open && mode === m) return dlg.close();
    mode = m;
    dlg.classList.toggle("files", m === "file");
    $("pal-ic").setAttribute("href", m === "file" ? "#i-search" : "#i-command");
    q.placeholder = m === "file" ? "" : "/";
    q.value = "";
    at = 0;
    if (m === "file" && !(state.files || []).length) {
      try { const res = await Core.call("workspace.list", { workspace: state.wsName }); state.files = res.files; }
      catch (_) {}
    }
    update();
    if (!dlg.open) dlg.showModal();
    q.focus();
  };
  $("btn-palette").onclick = () => open("cmd");
  // Ctrl+Shift+P はコマンド、Ctrl+P はファイル（Monaco の中でも先に取る）
  window.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && !e.altKey && e.key.toLowerCase() === "p") {
      e.preventDefault();
      e.stopPropagation();
      open(e.shiftKey ? "cmd" : "file");
    }
  }, true);
}
