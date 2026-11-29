// トーク画面の色見本・全体テーマ・CSS 変数エディタ（docs/spec/09）。
"use strict";

const screens = { list: [], vars: new Map() };  // name -> {var: value}

const TS_VARS = [
  ["--talk-bg", "color"], ["--talk-bg-image", "text"], ["--talk-text", "color"], ["--talk-accent", "color"],
  ["--talk-bubble-user-bg", "color"], ["--talk-bubble-user-text", "color"],
  ["--talk-bubble-char-bg", "color"], ["--talk-bubble-char-text", "color"],
  ["--talk-bubble-radius", "text"], ["--talk-bubble-shadow", "text"],
  ["--talk-font-body", "text"], ["--talk-font-name", "text"],
  ["--talk-name-color", "color"], ["--talk-time-color", "color"], ["--talk-chip-bg", "color"],
  ["--talk-head-bg", "color"], ["--talk-head-text", "color"], ["--talk-input-bar", "color"],
  ["--talk-input-bg", "color"], ["--talk-input-text", "color"], ["--talk-input-border", "color"],
  ["--talk-input-focus", "color"], ["--talk-send-bg", "color"],
  // 枠（左端のバー・ルーム一覧・右画面・ダイアログ）。書かなければ app.css の既定のまま
  ["--ui-rail", "color"], ["--ui-rail-icon", "color"],
  ["--ui-list", "color"], ["--ui-list-active", "color"], ["--ui-list-text", "color"],
  ["--ui-panel", "color"], ["--ui-sub", "color"], ["--ui-text", "color"], ["--ui-dim", "color"],
  ["--ui-line", "color"], ["--ui-focus", "color"], ["--ui-log-bg", "color"], ["--ui-log-text", "color"],
  // 形（skin）：toxic と書くと Win2000 風の立体枠と画面効果（src/css/toxic.css）。--fx-* はその色
  ["--ttl-skin", "text"], ["--ttl-dark", "text"],
  ["--fx-hi", "color"], ["--fx-lo", "color"], ["--fx-title", "text"], ["--fx-desk", "text"],
  ["--fx-editor-bg", "color"], ["--fx-purple", "color"], ["--fx-tint", "text"], ["--fx-vignette", "text"],
];

// 既定値（app.css の値）。トーク画面が読み込まれる前に覚えておき、書いていない項目の見本にする
const UI_DEFAULTS = {};
for (const [k] of TS_VARS) UI_DEFAULTS[k] = getComputedStyle(document.documentElement).getPropertyValue(k).trim();
const tse = { name: null, base: {}, vars: {}, creating: false };

function parseVars(css) {
  const out = {};
  const re = /(--[\w-]+)\s*:\s*([^;]+);/g;
  let m;
  css = css.replace(/\/\*[\s\S]*?\*\//g, "");
  while ((m = re.exec(css))) out[m[1]] = m[2].trim();
  return out;
}

async function loadScreens(force) {
  if (screens.list.length && !force) return screens.list;
  screens.list = await Core.call("talk_screen.list");
  await Promise.all(screens.list.map(async (t) => {
    try { screens.vars.set(t.name, parseVars((await Core.call("talk_screen.read", { name: t.name })).css)); }
    catch (_) { screens.vars.set(t.name, {}); }
  }));
  return screens.list;
}

function swatch(name, active, onPick) {
  const v = { ...(screens.vars.get("vanilla") || {}), ...(screens.vars.get(name) || {}) };
  const b = el("button", "swatch" + (active ? " on" : ""));
  b.type = "button";
  b.title = name;
  b.style.setProperty("--sw-bg", v["--talk-bg"] || "#f5f6f8");
  b.style.setProperty("--sw-accent", v["--talk-accent"] || "#4a7bd0");
  b.style.setProperty("--sw-bubble", v["--talk-bubble-char-bg"] || "#fff");
  b.style.setProperty("--sw-rail", v["--ui-rail"] || UI_DEFAULTS["--ui-rail"] || "#4b5a6f");
  b.append(el("i"), el("span", null, name));
  b.onclick = () => onPick(name, b);
  return b;
}

function pickOne(box, btn) {
  for (const x of box.querySelectorAll(".swatch")) x.classList.toggle("on", x === btn);
}

async function loadScreenEditor() {
  await loadScreens(true);
  renderGlobalTheme();
  const box = $("ts-list");
  const want = tse.name && screens.vars.has(tse.name) ? tse.name : effectiveScreen(roomOf(state.current));
  box.replaceChildren(...screens.list.map((t) => swatch(t.name, t.name === want, (n, b) => { pickOne(box, b); editScreen(n); })));
  editScreen(screens.vars.has(want) ? want : "vanilla");
}

function renderGlobalTheme() {
  const box = $("ts-global");
  const none = swatch("vanilla", !skin.gui.theme, (n, b) => { pickOne(box, b); setTheme(null); });
  none.classList.add("none");
  none.title = "—";
  none.querySelector("span").textContent = "—";
  box.replaceChildren(none, ...screens.list.map((t) => swatch(t.name, skin.gui.theme === t.name, (n, b) => { pickOne(box, b); setTheme(n); })));
  const fx = skin.gui.fx || {};
  for (const k of ["crt", "tint", "bubbles"]) {
    const c = $("fxsw-" + k);
    c.checked = fx[k] !== false;
    c.onchange = () => setGui("fx." + k, c.checked, c.parentNode);
  }
  renderSyntaxPanel();
}

function editScreen(name, creating) {
  tse.name = name;
  tse.creating = !!creating;
  tse.base = { ...(screens.vars.get(name) || {}) };
  tse.vars = { ...(screens.vars.get("vanilla") || {}), ...tse.base };
  document.querySelector(".ts-name").hidden = !creating;
  $("ts-err").textContent = "";
  const box = $("ts-vars");
  const rows = [];
  for (const [key, kind] of TS_VARS) {
    if (key === "--ui-rail" || key === "--ttl-skin") {
      const sep = el("div", "ts-sep");
      sep.append(icon(key === "--ui-rail" ? "side" : "sparkle"));
      sep.title = key === "--ui-rail" ? "枠" : "形";
      rows.push(sep);
    }
    const row = el("label", "ts-var" + (!tse.vars[key] ? " inherit" : ""));
    row.title = key;
    const short = key.replace(/^--(talk|ui|ttl|fx)-/, "");
    row.append(el("span", "mono", short));
    const val = tse.vars[key] || "";
    const shown = val || UI_DEFAULTS[key] || "";
    if (kind === "color") {
      const c = el("input");
      c.type = "color";
      c.value = toHex(shown);
      const t = el("input", "mono");
      t.value = val;
      t.placeholder = shown;
      c.oninput = () => { t.value = c.value; row.classList.remove("inherit"); setVar(key, c.value); };
      t.onchange = () => { c.value = toHex(t.value || shown); row.classList.toggle("inherit", !t.value.trim()); setVar(key, t.value.trim()); };
      row.append(c, t);
    } else {
      const t = el("input", "mono wide");
      t.value = val;
      t.onchange = () => setVar(key, t.value.trim());
      row.append(t);
    }
    rows.push(row);
  }
  box.replaceChildren(...rows);
  preview();
}

function toHex(v) {
  const s = String(v || "").trim();
  if (/^#[0-9a-f]{6}$/i.test(s)) return s;
  if (/^#[0-9a-f]{3}$/i.test(s)) return "#" + [...s.slice(1)].map((x) => x + x).join("");
  const m = /rgba?\(\s*(\d+)[\s,]+(\d+)[\s,]+(\d+)/i.exec(s);
  if (m) return "#" + [m[1], m[2], m[3]].map((n) => Number(n).toString(16).padStart(2, "0")).join("");
  return "#000000";
}

function setVar(key, value) {
  if (value) tse.vars[key] = value; else delete tse.vars[key];
  preview();
}

function preview() {
  let st = document.getElementById("ts-preview");
  if (!st) { st = el("style"); st.id = "ts-preview"; document.head.append(st); }
  st.textContent = ":root{" + Object.entries(tse.vars).map(([k, v]) => `${k}:${v.replace(/[;{}<]/g, "")};`).join("") + "}";
  syncSkin();
}

function endPreview() {
  const st = document.getElementById("ts-preview");
  if (st) st.remove();
  syncSkin();
}

function screenCss() {
  const lines = TS_VARS.map(([k]) => k).filter((k) => tse.vars[k]).map((k) => `  ${k}: ${tse.vars[k]};`);
  return `/* talk_screens/${tse.name}.css（設定 → トーク画面 で編集） */\n:root {\n${lines.join("\n")}\n}\n`;
}

async function saveScreen() {
  let name = tse.name;
  if (tse.creating) {
    name = $("ts-newname").value.trim();
    if (!/^[A-Za-z0-9_-]{1,40}$/.test(name)) { $("ts-newname").classList.add("bad"); return; }
    $("ts-newname").classList.remove("bad");
  }
  tse.name = name;
  try {
    await Core.call("talk_screen.save", { name, css: screenCss() });
    flash($("ts-save"), "ok");
    tse.creating = false;
    state.talkScreen = null;
    const r = roomOf(state.current);
    if (r) applyTalkScreen(effectiveScreen(r));
    await loadScreenEditor();
  } catch (e) { $("ts-err").textContent = e.message; }
}

function setupScreenPanel() {
  $("dlg-settings").addEventListener("close", endPreview);
  $("ts-save").onclick = saveScreen;
  $("ts-reset").onclick = () => editScreen(tse.name, tse.creating);
  $("ts-dup").onclick = () => { editScreen(tse.name || "vanilla", true); $("ts-newname").value = ""; $("ts-newname").focus(); };
}
setupScreenPanel();
