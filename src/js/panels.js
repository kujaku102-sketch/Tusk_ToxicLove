// 設定まわりの画面：ルーム設定・キャラ・設定（キー／部屋の既定／コマンド実行／ワークスペース／記憶の保管庫／拡張／トーク画面）・リマインダー。
// 文字は少なく、アイコン・色・形で見せる（説明はマウスを乗せると出る）。中身の判断はカーネル。
"use strict";

// ------------------------------------------------------------ トーク画面の色見本

const screens = { list: [], vars: new Map() };  // name -> {var: value}

function parseVars(css) {
  const out = {};
  const re = /(--[\w-]+)\s*:\s*([^;]+);/g;
  let m;
  css = css.replace(/\/\*[\s\S]*?\*\//g, "");  // コメントの中の「--x: …」は拾わない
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

// ------------------------------------------------------------ ルーム設定

const rs = { room: null, screen: null, confirmDelete: false };

async function openRoomSettings() {
  const r = roomOf(state.current);
  if (!r || !Core.ws) return;
  rs.room = r;
  rs.confirmDelete = false;
  const f = $("form-rs");
  f.reset();
  $("rs-err").textContent = "";
  const group = r.kind === "group";
  for (const n of document.querySelectorAll("#dlg-rs .group-only")) n.hidden = !group;
  $("rs-avatar").replaceChildren(editAvatar(roomAvatar(r), { room_id: r.room_id }));
  const name = $("rs-name");
  name.value = r.display_name;
  name.readOnly = !group;
  name.tabIndex = group ? 0 : -1;
  // メンバー
  const box = $("rs-members");
  box.replaceChildren();
  box.hidden = !group;
  if (group) {
    for (const c of state.chars.filter((x) => x.enabled || r.members.includes(x.character_id))) {
      const b = el("button", "mtoggle" + (r.members.includes(c.character_id) ? " on" : ""));
      b.type = "button";
      b.dataset.id = c.character_id;
      b.title = c.display_name;
      b.append(avatar(c.character_id, charName(c.character_id)), el("span", null, charName(c.character_id)));
      b.onclick = () => b.classList.toggle("on");
      box.append(b);
    }
  }
  f.elements.purpose.value = r.purpose || "chat";
  f.elements.model.value = r.model || "chat";
  $("rs-model").hidden = f.elements.purpose.value !== "custom";
  f.elements.order.value = r.order || "";
  const a2a = r.a2a || {};
  let defaults = {};
  try { defaults = (await Core.call("settings.get", { key: "router.a2a" })) || {}; } catch (_) { /* 既定値で */ }
  f.elements.a2a.checked = a2a.enabled != null ? a2a.enabled : defaults.enabled !== false;
  f.elements.max_hops.value = a2a.max_hops != null ? a2a.max_hops : (defaults.max_hops != null ? defaults.max_hops : 4);
  f.elements.split_reply.value = r.split_reply == null ? "" : (r.split_reply ? "on" : "off");
  // トーク画面
  rs.screen = talkScreenName(r.talk_screen);
  const sw = $("rs-screens");
  sw.replaceChildren();
  try {
    await loadScreens(true);
    for (const t of screens.list) sw.append(swatch(t.name, t.name === rs.screen, (n, b) => { rs.screen = n; pickOne(sw, b); }));
  } catch (_) { /* 古いカーネル */ }
  // ワークスペース
  const sel = $("rs-ws");
  sel.replaceChildren();
  try {
    const roots = await Core.call("workspace.roots");
    for (const [n, p] of Object.entries(roots)) {
      const o = el("option", null, n === "default" ? `— ${p}` : `${n}  ${p}`);
      o.value = n;
      sel.append(o);
    }
  } catch (_) { /* 古いカーネル */ }
  sel.value = r.workspace || "default";
  if (group) mountSyncPicker($("rs-sync"), "group", r.room_id);
  else $("rs-sync").replaceChildren();
  syncDelete();
  $("dlg-rs").showModal();
}

function syncDelete() {
  const b = $("rs-delete");
  b.classList.toggle("armed", rs.confirmDelete);
  b.replaceChildren(icon(rs.confirmDelete ? "check" : "trash"));
  b.title = rs.confirmDelete ? "消す（もう一度）" : "消す";
}

async function saveRoomSettings(ev) {
  ev.preventDefault();
  const r = rs.room;
  const f = $("form-rs").elements;
  const changes = {
    purpose: f.purpose.value,
    talk_screen: rs.screen,
    workspace: f.workspace.value || "default",
    split_reply: f.split_reply.value === "" ? null : f.split_reply.value === "on",
  };
  if (changes.purpose === "custom") changes.model = f.model.value;
  if (r.kind === "group") {
    changes.display_name = f.display_name.value.trim();
    changes.members = [...$("rs-members").querySelectorAll(".mtoggle.on")].map((b) => b.dataset.id);
    changes.order = f.order.value || null;
    changes.a2a = { enabled: f.a2a.checked, max_hops: Number(f.max_hops.value) || 0 };
  } else if (talkScreenName(r.talk_screen) === rs.screen) {
    delete changes.talk_screen;
  }
  try {
    await Core.call("room.update", { room_id: r.room_id, ...changes });
    $("dlg-rs").close();
    state.talkScreen = null;  // 同じ名前でも中身が変わっているかもしれない
    await refreshRooms();
    await selectRoom(r.room_id);
  } catch (e) {
    $("rs-err").textContent = e.message;
  }
}

async function deleteRoom() {
  if (!rs.confirmDelete) { rs.confirmDelete = true; syncDelete(); return; }
  try {
    await Core.call("room.delete", { room_id: rs.room.room_id });
    $("dlg-rs").close();
    await refreshRooms();
    const first = state.rooms[0];
    if (first) selectRoom(first.room_id);
  } catch (e) { $("rs-err").textContent = e.message; }
}

// ------------------------------------------------------------ キャラ

async function openChars() {
  if (!Core.ws) return;
  showCharForm(null);
  await renderChars();
  $("dlg-chars").showModal();
}

async function renderChars() {
  state.chars = await Core.call("character.list");
  const ul = $("char-list");
  ul.replaceChildren(...state.chars.map((c) => {
    const li = el("li", "char" + (c.enabled ? " on" : ""));
    li.title = `${c.display_name} · ${c.character_id}`;
    // 名前のところを押すとキャラの設定（モデル・場所・履歴など）
    const info = el("button", "char-info");
    info.type = "button";
    info.onclick = () => openCharEdit(c.character_id);
    info.append(el("b", null, c.display_name));
    const meta = el("div", "char-meta");
    const slot = (kind) => {
      const a = c["adapter_" + kind] || c.adapter;
      const m = c["model_" + kind] || "";
      const s = el("span", "char-slot");
      s.title = `${kind === "work" ? "Work" : "Chat"}: ${m}`;
      s.append(brand(a), el("span", "mono", m));
      return s;
    };
    meta.append(icon("chat"), slot("chat"));
    if (c.model_work && (c.model_work !== c.model_chat || c.adapter_work !== c.adapter_chat)) meta.append(icon("work"), slot("work"));
    // ON のものだけ小さく出す（切り替えはキャラの設定で）
    const st = el("span", "char-st");
    if (c.workspace && c.workspace !== "default") { const i = icon("folder"); st.append(i); st.title = "場所:" + c.workspace; }
    if (c.memory_git) st.append(icon("branch", "st-ok"));
    if (c.heartbeat && c.heartbeat.enabled) st.append(icon("pulse", "st-focus"));
    if (c.affection) st.append(icon("heart", "st-danger"));
    meta.append(st);
    info.append(meta);
    const sw = el("label", "toggle");
    sw.title = c.enabled ? "外す" : "使う";
    const box = el("input");
    box.type = "checkbox";
    box.checked = c.enabled;
    box.onchange = async () => {
      sw.classList.add("busy");
      try {
        await Core.call(box.checked ? "character.enable" : "character.disable", { character_id: c.character_id });
        await renderChars();
        await refreshRooms();
        renderModelChip();
        if (!roomOf(state.current) && state.rooms[0]) selectRoom(state.rooms[0].room_id);
        else renderRooms();
      } catch (e) { box.checked = !box.checked; sw.title = e.message; }
      sw.classList.remove("busy");
    };
    sw.append(box, el("i"));
    li.append(editAvatar(avatar(c.character_id, charName(c.character_id)), { character_id: c.character_id }), info, sw);
    return li;
  }));
}

function brand(adapter) {
  const ad = { gemini: ["g", "G"], anthropic: ["c", "C"], openai_compat: ["o", "O"] }[adapter]
    || ["x", String(adapter || "?").slice(0, 1).toUpperCase()];
  const b = el("span", "brand-" + ad[0], ad[1]);
  b.title = adapter === "anthropic" ? "Claude" : adapter === "gemini" ? "Gemini"
    : adapter === "openai_compat" ? "OpenAI互換" : String(adapter || "");
  return b;
}

// ------------------------------------------------------------ キャラの設定（モデル・場所・履歴・話しかけ・好感度）

const ce = { id: null, models: null };
const HB_PRESETS = ["clingy", "normal", "shy", "quiet"];
const HB_WORDS = { clingy: "甘えん坊", normal: "普通", shy: "控えめ", quiet: "静か" };
const ADAPTER_NAMES = { gemini: "Gemini", anthropic: "Claude", openai_compat: "OpenAI互換 / ローカル" };

async function openCharEdit(cid) {
  ce.id = cid;
  showCharForm("edit");
  $("ce-err").textContent = "";
  await fillCharEdit();
}

function ceChar() { return state.chars.find((c) => c.character_id === ce.id); }

// value は "adapter|model"。一覧に無い今のモデルも残す。一覧が取れなくても「✎」で ID を打てる
const OTHER = "~other";
function fillModelSelect(sel, models, adapter, model, withSame) {
  sel.replaceChildren();
  if (withSame) sel.append(new Option("= Chat", ""));
  const groups = Object.entries(models || {});
  // 一覧そのものが取れなかった時だけ、知っている API を全部出して手打ちできるようにする（普段は使える API だけ）
  if (!groups.length) for (const a of Object.keys(ADAPTER_NAMES)) groups.push([a, { models: [], error: "none" }]);
  if (!groups.some(([a, r]) => a === adapter && r.models.includes(model)) && model) {
    groups.push([adapter, { models: [model], error: null }]);
  }
  for (const [a, r] of groups) {
    const og = document.createElement("optgroup");
    og.label = ADAPTER_NAMES[a] || a;
    const seen = new Set();
    for (const m of r.models) {
      if (seen.has(m)) continue;
      seen.add(m);
      og.append(new Option(m, `${a}|${m}`));
    }
    og.append(new Option("✎", `${a}|${OTHER}`));
    sel.append(og);
  }
  sel.value = model ? `${adapter}|${model}` : "";
  sel.dataset.prev = sel.value;
}

// 「✎」を選んだら、その場で ID を打つ欄に変える（Enter で確定、Esc で戻る）
function modelTyping(sel) {
  const [a, m] = [sel.value.slice(0, sel.value.indexOf("|")), sel.value.slice(sel.value.indexOf("|") + 1)];
  if (m !== OTHER) { sel.dataset.prev = sel.value; syncBrands(); return; }
  const inp = el("input", "ce-typed mono");
  inp.placeholder = a === "anthropic" ? "claude-…" : "gemini-…";
  inp.autocomplete = "off";
  let fin = false;
  const done = (ok) => {
    if (fin) return;
    fin = true;
    const v = inp.value.trim();
    if (ok && v) {
      const og = [...sel.querySelectorAll("optgroup")].find((g) => g.label === (ADAPTER_NAMES[a] || a));
      const o = new Option(v, `${a}|${v}`);
      og.insertBefore(o, og.lastChild);
      sel.value = o.value;
      sel.dataset.prev = o.value;
    } else sel.value = sel.dataset.prev || "";
    inp.replaceWith(sel);
    syncBrands();
  };
  inp.onkeydown = (e) => {
    if (e.key === "Enter") { e.preventDefault(); done(true); }
    if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); done(false); }
  };
  inp.onblur = () => done(true);
  sel.replaceWith(inp);
  inp.focus();
}

function syncBrands() {
  const f = $("form-char-edit").elements;
  for (const k of ["chat", "work"]) {
    const v = f[k].value || f.chat.value;
    $(`ce-${k}-brand`).replaceChildren(brand(v.split("|")[0]));
  }
}

async function fillCharEdit(refresh) {
  const c = ceChar();
  if (!c) return;
  $("ce-avatar").replaceWith(Object.assign(avatar(c.character_id, charName(c.character_id)), { id: "ce-avatar" }));
  $("ce-name").textContent = c.display_name;
  $("ce-id").textContent = c.character_id;
  const f = $("form-char-edit").elements;
  const [models, roots] = await Promise.all([
    (!ce.models || refresh) ? Core.call("models.list", { refresh: !!refresh }).catch(() => ({})) : ce.models,
    Core.call("workspace.roots").catch(() => ({ default: "" })),
  ]);
  ce.models = models;
  const sameWork = !c.model_work || (c.model_work === c.model_chat && c.adapter_work === c.adapter_chat);
  fillModelSelect(f.chat, models, c.adapter_chat || c.adapter, c.model_chat, false);
  fillModelSelect(f.work, models, c.adapter_work || c.adapter, sameWork ? "" : c.model_work, true);
  syncBrands();
  f.chat.onchange = () => modelTyping(f.chat);
  f.work.onchange = () => modelTyping(f.work);
  // 取れなかった、または0件だった API（どちらも ✎ で打てる）
  const bad = Object.entries(models).filter(([, r]) => r.error || !r.models.length).map(([a]) => ADAPTER_NAMES[a] || a);
  if (!Object.keys(models).length) bad.push("一覧");
  const note = $("ce-model-note");
  note.replaceChildren();
  if (bad.length) {
    // 一覧が取れない＝たいていキー。押すと設定のキーへ
    const k = el("button", "ce-keylink");
    k.type = "button";
    k.append(icon("key"), el("span", null, bad.join("・")));
    k.title = "キー";
    k.onclick = () => { $("dlg-chars").close(); openSettings("keys"); };
    note.append(k);
  }
  // 場所
  f.workspace.replaceChildren(...Object.keys(roots).map((n) => new Option(n === "default" ? "既定" : n, n)));
  if (!(c.workspace in roots)) f.workspace.append(new Option(c.workspace, c.workspace));
  f.workspace.value = c.workspace || "default";
  const syncPath = () => { $("ce-path").textContent = roots[f.workspace.value] || ""; };
  f.workspace.onchange = syncPath;
  syncPath();
  syncPills();
  mountSyncPicker($("ce-sync"), "character", c.character_id);
}

function syncPills() {
  const c = ceChar();
  if (!c) return;
  const hb = c.heartbeat || { enabled: false, preset: "normal" };
  const on = { memory_git: !!c.memory_git, heartbeat: !!hb.enabled, affection: !!c.affection,
               split_reply: c.split_reply !== false };
  for (const p of document.querySelectorAll("#form-char-edit .ce-pill")) {
    p.classList.toggle("on", on[p.dataset.k]);
    p.classList.remove("busy");
    if (p.dataset.k === "heartbeat") {
      p.lastChild.textContent = hb.enabled ? `話しかけ・${HB_WORDS[hb.preset] || hb.preset}` : "話しかけ";
      p.title = "放っておかれたら話しかける（右クリックで性格）";
    }
  }
}

async function togglePill(p, ev) {
  const c = ceChar();
  if (!c) return;
  const k = p.dataset.k;
  p.classList.add("busy");
  try {
    if (k === "memory_git") await Core.call("character.memory_git", { character_id: c.character_id, on: !c.memory_git });
    if (k === "affection") await Core.call("character.affection", { character_id: c.character_id, on: !c.affection });
    if (k === "split_reply") await Core.call("character.split_reply", { character_id: c.character_id, on: c.split_reply === false });
    if (k === "heartbeat") {
      const hb = c.heartbeat || { enabled: false, preset: "normal" };
      const args = ev && ev.type === "contextmenu"
        ? { preset: HB_PRESETS[(HB_PRESETS.indexOf(hb.preset) + 1) % HB_PRESETS.length] }
        : { enabled: !hb.enabled };
      await Core.call("character.heartbeat", { character_id: c.character_id, ...args });
    }
    await renderChars();
    syncPills();
  } catch (e) { $("ce-err").textContent = e.message; p.classList.remove("busy"); }
}

async function saveCharEdit(ev) {
  ev.preventDefault();
  const c = ceChar();
  const f = $("form-char-edit").elements;
  $("ce-err").textContent = "";
  const split = (v) => { const i = v.indexOf("|"); return { adapter: v.slice(0, i), model: v.slice(i + 1) }; };
  try {
    if (!f.chat.value) throw new Error("Chat のモデルを選んで");
    await Core.call("character.models", { character_id: c.character_id, chat: split(f.chat.value),
                                          work: f.work.value ? split(f.work.value) : null });
    if ((c.workspace || "default") !== f.workspace.value) {
      await Core.call("character.workspace", { character_id: c.character_id, workspace: f.workspace.value });
      await refreshRooms();
    }
    await renderChars();
    renderModelChip();
    showCharForm(null);
  } catch (e) { $("ce-err").textContent = e.message; }
}

// ------------------------------------------------------------ トークの上のモデル札（押すとそのキャラの設定）

function shortModel(m) { return String(m || "").replace(/^(models\/)?(gemini-|claude-)/, ""); }

function renderModelChip() {
  const b = $("btn-model");
  const r = roomOf(state.current);
  if (!b || !r) return;
  const cids = r.kind === "private" ? [r.members[0]] : r.members;
  const cs = cids.map((id) => state.chars.find((c) => c.character_id === id)).filter(Boolean);
  b.hidden = !cs.length;
  if (!cs.length) return;
  b.replaceChildren();
  // 部屋が作業寄りなら Work、それ以外は Chat の方を出す
  const kind = r.model === "work" || r.purpose === "work" ? "work" : "chat";
  const pick = (c) => ({ a: c["adapter_" + kind] || c.adapter_chat || c.adapter, m: c["model_" + kind] || c.model_chat || "" });
  if (cs.length === 1) {
    const { a, m } = pick(cs[0]);
    b.append(brand(a), el("span", "mono", shortModel(m)));
    b.title = `Chat: ${cs[0].model_chat || ""}\nWork: ${cs[0].model_work || cs[0].model_chat || ""}`;
  } else {
    for (const c of cs) b.append(brand(pick(c).a));
    b.title = cs.map((c) => `${c.display_name}: ${pick(c).m}`).join("\n");
  }
  b.onclick = async () => {
    await openChars();
    if (cs.length === 1) openCharEdit(cs[0].character_id);
  };
}

function showCharForm(which) {
  $("form-char").hidden = which !== "new";
  $("form-import").hidden = which !== "import";
  $("form-char-edit").hidden = which !== "edit";
  $("char-list").hidden = !!which;
  $("chars-btns").hidden = !!which;
  if (which === "new") {
    $("form-char").reset();
    $("nc-err").textContent = "";
    syncNewAvatar();
    $("form-char").elements.display_name.focus();
  }
  if (which === "import") {
    $("form-import").reset();
    $("ni-err").textContent = "";
    $("ni-check").hidden = true;
    renderKits(false);
    $("form-import").elements.path.focus();
  }
}

function syncNewAvatar() {
  const f = $("form-char").elements;
  const id = f.character_id.value.trim() || "new";
  $("nc-avatar").replaceWith(avatar(id, f.display_name.value.trim() || "?"));
  const a = document.querySelector("#form-char .row .avatar");
  a.id = "nc-avatar";
}

async function createChar(ev) {
  ev.preventDefault();
  const f = new FormData($("form-char"));
  const args = {
    character_id: f.get("character_id").trim(),
    display_name: f.get("display_name").trim(),
    adapter: f.get("adapter"),
    aliases: f.get("aliases").split(/[,、\s]+/).map((x) => x.trim()).filter(Boolean),
    first_person: f.get("first_person").trim() || null,
    call_user: f.get("call_user").trim() || null,
    enable: true,
  };
  if (state.chars.some((c) => c.character_id === args.character_id)) { $("nc-err").textContent = "ID 重複"; return; }
  try {
    const res = await Core.call("character.create", args);
    showCharForm(null);
    await renderChars();
    await refreshRooms();
    selectRoom(`dm:${res.character_id}`);
  } catch (e) { $("nc-err").textContent = e.message.includes(args.character_id) ? "ID 重複" : e.message; }
}

async function importChar(ev) {
  ev.preventDefault();
  const path = new FormData($("form-import")).get("path").trim();
  $("ni-err").textContent = "";
  const added = await importPath(path, $("ni-err"));
  if (added.length) showCharForm(null);
}

// ------------------------------------------------------------ 設定

async function openSettings(tab) {
  if (!Core.ws) return;
  setTab(tab || load("setTab") || "keys");
  if (!$("dlg-settings").open) $("dlg-settings").showModal();
}

function setTab(name) {
  for (const b of document.querySelectorAll(".set-tabs [data-set]")) b.classList.toggle("active", b.dataset.set === name);
  for (const p of document.querySelectorAll(".set-body [data-pane]")) p.hidden = p.dataset.pane !== name;
  store("setTab", name);
  const load = { keys: loadKeys, general: loadGeneral, cmd: loadCmd, ws: loadWs, memory: loadMemory, ext: loadExt, screens: loadScreenEditor, icons: loadUiIcons }[name];
  if (load) load().catch((e) => console.warn("[TTL]", e));
}

function setErr(msg) {
  const box = $("set-err");
  if (!box) return;
  box.textContent = msg || "";
  box.hidden = !msg;
}

// 設定をすぐ書く（保存ボタンは置かない）。書けたら一瞬だけ印を出す。失敗時は見えるエラーを出す
async function setKey(key, value, node) {
  setErr("");
  try {
    await Core.call("settings.set", { key, value });
    if (node) flash(node, "ok");
  } catch (e) {
    if (node) { flash(node, "bad"); node.title = e.message; }
    setErr(`設定を保存できなかった（${key}）: ${e.message}`);
    if (typeof showToast === "function") showToast(`保存失敗: ${e.message}`, "err");
  }
}

function flash(node, cls) {
  node.classList.remove("ok", "bad");
  void node.offsetWidth;
  node.classList.add(cls);
  setTimeout(() => node.classList.remove(cls), 1200);
}

// --- 初回オンボーディング＆部屋ごとのキー未設定案内

async function checkOnboardingKeys() {
  try {
    state.keysStatus = await Core.call("keys.status");
    state.openaiCompat = (await Core.call("settings.get", { key: "adapters.openai_compat" })) || {};
  } catch (_) {
    return;
  }
  renderRoomKeyBanner();
}

function isLocalOpenaiCompat() {
  const cfg = state.openaiCompat || {};
  const u = String(cfg.base_url || "").toLowerCase();
  return u.startsWith("http://127.0.0.1") || u.startsWith("http://localhost");
}

function renderRoomKeyBanner() {
  const box = $("setup-banner");
  if (!box) return;
  const rows = state.keysStatus || [];
  if (!rows.length) { box.hidden = true; return; }
  const setNames = new Set(rows.filter((k) => k.set).map((k) => k.name));
  const mkBtn = (label, onClick) => {
    const b = el("button", "sb-act", label);
    b.type = "button";
    b.onclick = onClick;
    return b;
  };
  if (setNames.size === 0 && !isLocalOpenaiCompat()) {
    box.replaceChildren(
      icon("key"),
      el("span", "grow", "APIキーが未設定だよ。Gemini / Claude / OpenAI のキーを入れるか、Ollama 等のローカル LLM を設定してね。"),
      mkBtn("キー・LLM設定", () => openSettings("keys"))
    );
    box.hidden = false;
    return;
  }
  const r = roomOf(state.current);
  if (r && r.kind === "private" && r.members && r.members[0]) {
    const c = state.chars.find((x) => x.character_id === r.members[0]);
    const ad = c ? (c.adapter_chat || c.adapter) : "";
    const oaiEnv = String((state.openaiCompat || {}).api_key_env || "OPENAI_API_KEY");
    const needKey = ad === "gemini" ? "GEMINI_API_KEY"
      : ad === "anthropic" ? "ANTHROPIC_API_KEY"
      : (ad === "openai_compat" && !isLocalOpenaiCompat() ? oaiEnv : "");
    if (needKey && !setNames.has(needKey)) {
      const label = ADAPTER_NAMES[ad] || ad;
      box.replaceChildren(
        icon("alert"),
        el("span", "grow", `${c.display_name} は ${label} を使う設定だけど、${needKey} が未設定だよ。`),
        mkBtn("キー設定", () => openSettings("keys")),
        mkBtn("モデル変更", () => { openChars().then(() => openCharEdit(c.character_id)); })
      );
      box.hidden = false;
      return;
    }
  }
  box.hidden = true;
}

// --- キー（環境変数。値は画面に返ってこない）＋使用量ダッシュボード

async function loadKeys() {
  setErr("");
  const rows = await Core.call("keys.status");
  state.keysStatus = rows;
  renderRoomKeyBanner();
  $("set-keys").replaceChildren(...rows.map((k) => {
    const row = el("form", "key-row" + (k.set ? " set" : ""));
    row.title = k.name;
    const dot = el("i", "dot");
    dot.title = k.hint;
    const name = el("b", null, k.label.replace(/（.*?）/, ""));
    const input = el("input");
    input.type = "password";
    input.autocomplete = "off";
    input.placeholder = k.set ? "••••" + (k.hint.match(/…(.{4})/) || ["", ""])[1] : k.name;
    const ok = el("button", "icon");
    ok.title = "保存";
    ok.append(icon("check"));
    const del = el("button", "icon");
    del.type = "button";
    del.title = "消す";
    del.append(icon("trash"));
    del.hidden = !k.set;
    row.onsubmit = async (e) => {
      e.preventDefault();
      if (!input.value.trim()) return;
      try { await Core.call("keys.set", { name: k.name, value: input.value.trim() }); input.value = ""; await loadKeys(); if (typeof showToast === "function") showToast(`${k.name} を保存したよ`); }
      catch (err) { flash(row, "bad"); setErr(err.message); }
    };
    del.onclick = async () => {
      try { await Core.call("keys.set", { name: k.name, value: "" }); await loadKeys(); }
      catch (err) { flash(row, "bad"); setErr(err.message); }
    };
    row.append(dot, name, input, ok, del);
    return row;
  }));
  await loadOpenaiCompatPanel();
  await loadUsagePanel();
}

const OAI_PRESETS = [
  ["openai", "OpenAI", "https://api.openai.com/v1", "OPENAI_API_KEY"],
  ["openrouter", "OpenRouter", "https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"],
  ["ollama", "Ollama", "http://127.0.0.1:11434/v1", ""],
  ["lmstudio", "LM Studio", "http://127.0.0.1:1234/v1", ""],
];

async function loadOpenaiCompatPanel() {
  const box = $("set-openai");
  if (!box) return;
  const cur = (await Core.call("settings.get", { key: "adapters.openai_compat" }).catch(() => null))
    || { preset: "openai", base_url: "https://api.openai.com/v1", api_key_env: "OPENAI_API_KEY" };
  state.openaiCompat = cur;
  const head = el("div", "usage-head");
  head.append(el("b", null, "OpenAI互換 / ローカル LLM 接続先"), el("small", null, "Ollama や LM Studio は API キー空欄で使えるよ"));
  const presets = el("div", "oai-presets");
  const urlIn = el("input");
  urlIn.type = "text";
  urlIn.value = cur.base_url || "";
  urlIn.placeholder = "http://127.0.0.1:11434/v1";
  const envIn = el("input");
  envIn.type = "text";
  envIn.value = cur.api_key_env != null ? cur.api_key_env : "";
  envIn.placeholder = "キー環境変数名（ローカルは空）";
  const saveCfg = async (presetName) => {
    const next = { preset: presetName || cur.preset || "custom", base_url: urlIn.value.trim(), api_key_env: envIn.value.trim() };
    state.openaiCompat = next;
    await setKey("adapters.openai_compat", next, box);
    renderRoomKeyBanner();
  };
  for (const [id, lbl, base, keyEnv] of OAI_PRESETS) {
    const b = el("button", "oai-pre" + (cur.preset === id ? " on" : ""), lbl);
    b.type = "button";
    b.onclick = async () => {
      urlIn.value = base;
      envIn.value = keyEnv;
      for (const x of presets.querySelectorAll(".oai-pre")) x.classList.toggle("on", x === b);
      await saveCfg(id);
    };
    presets.append(b);
  }
  urlIn.onchange = () => saveCfg("custom");
  envIn.onchange = () => saveCfg("custom");
  const row = el("div", "oai-fields");
  row.append(urlIn, envIn);
  box.replaceChildren(head, presets, row);
}

async function loadUsagePanel() {
  const box = $("set-usage");
  if (!box) return;
  try {
    const u = await Core.call("usage.summary", { days: 7 });
    const fmtN = (n) => Number(n || 0).toLocaleString("ja-JP");
    const fmtUsd = (v) => `$${Number(v || 0).toFixed(3)}`;
    const head = el("div", "usage-head");
    head.append(el("b", null, "トークン使用量・コスト目安"), el("small", null, u.est_note || ""));
    const cards = el("div", "usage-cards");
    const mkCard = (title, b) => {
      const c = el("div", "usage-card");
      c.append(
        el("div", "uc-lbl", title),
        el("div", "uc-val", `${fmtN(b.total)} tok`),
        el("div", "uc-sub", `${fmtUsd(b.est_usd)} · キャッシュ ${b.cache_pct}% · ${b.calls}回`)
      );
      return c;
    };
    cards.append(mkCard(`今日（${u.date}）`, u.today), mkCard(`直近 ${u.days} 日`, u.period));

    const limRow = el("div", "usage-limits");
    const mkLim = (lbl, key, val) => {
      const wrap = el("label", "ul-field");
      wrap.append(el("span", null, lbl));
      const inp = el("input");
      inp.type = "number";
      inp.min = "0";
      inp.step = "100000";
      inp.value = String(val || 0);
      inp.title = "0 で上限なし";
      inp.onchange = () => setKey(`limits.${key}`, Math.max(0, Number(inp.value) || 0), wrap);
      wrap.append(inp, el("small", null, "tok/日 (0=無制限)"));
      return wrap;
    };
    limRow.append(
      mkLim("自律動作上限", "auto_daily_tokens", u.limits.auto_daily_tokens),
      mkLim("全体上限", "daily_tokens", u.limits.daily_tokens)
    );

    const list = el("ul", "usage-list");
    for (const r of (u.by_char || []).slice(0, 6)) {
      const li = el("li");
      li.append(
        el("span", "ul-who", `${r.who} · ${r.model}`),
        el("span", "ul-num", `${fmtN(r.total)} tok (${r.cache_pct}% cache / ${fmtUsd(r.est_usd)})`)
      );
      list.append(li);
    }
    box.replaceChildren(head, cards, limRow, ...(list.childElementCount ? [list] : []));
  } catch (e) {
    box.replaceChildren(el("div", "ce-note", `使用量を読み込めなかった: ${e.message}`));
  }
}

// --- 部屋の既定（ルームで上書きしていない時に使う）

async function loadGeneral() {
  const s = await Core.call("settings.get");
  const router = s.router || {};
  for (const r of document.querySelectorAll('input[name="g-order"]')) {
    r.checked = r.value === (router.order || "member_order");
    r.onchange = () => setKey("router.order", r.value, r.closest(".seg"));
  }
  const a2a = router.a2a || {};
  $("g-a2a").checked = a2a.enabled !== false;
  $("g-a2a").onchange = () => setKey("router.a2a.enabled", $("g-a2a").checked, $("g-a2a").parentNode);
  $("g-hops").value = a2a.max_hops != null ? a2a.max_hops : 4;
  $("g-hops").onchange = () => setKey("router.a2a.max_hops", Number($("g-hops").value) || 0, $("g-hops").parentNode);
  $("g-idle").value = (s.distill || {}).idle_hours || 24;
  $("g-idle").onchange = () => setKey("distill.idle_hours", Number($("g-idle").value) || 24, $("g-idle").parentNode);
  $("g-web").checked = ((s.tools || {}).web || {}).enabled !== false;
  $("g-web").onchange = () => setKey("tools.web.enabled", $("g-web").checked, $("g-web").parentNode);
  $("g-rem").checked = (s.reminders || {}).enabled !== false;
  $("g-rem").onchange = () => setKey("reminders.enabled", $("g-rem").checked, $("g-rem").parentNode);
  $("g-danmaku").checked = skin.gui.danmaku !== false;
  $("g-danmaku").onchange = () => setGui("danmaku", $("g-danmaku").checked, $("g-danmaku").parentNode);
  // Heartbeat：全体の ON/OFF と、全キャラ共通の上限・最短の間隔（空は性格のまま。キャラごとは ttl heartbeat <キャラ> set）
  const hb = s.heartbeat || {};
  const lim = hb.limits || {};
  $("g-hb").checked = hb.enabled !== false;
  $("g-hb").onchange = () => setKey("heartbeat.enabled", $("g-hb").checked, $("g-hb").parentNode);
  if ($("g-hb-notify")) {
    $("g-hb-notify").checked = hb.os_notify !== false;
    $("g-hb-notify").onchange = () => setKey("heartbeat.os_notify", $("g-hb-notify").checked, $("g-hb-notify").parentNode);
  }
  for (const [id, key] of [["g-hb-max", "max_pings"], ["g-hb-gap", "min_gap_min"]]) {
    $(id).value = lim[key] != null ? lim[key] : "";
    $(id).onchange = () => {
      const v = $(id).value.trim();
      setKey(`heartbeat.limits.${key}`, v === "" ? null : Math.max(0, Number(v) || 0), $(id).parentNode);
    };
  }
  // サバスちゃん（中立ハブ）：ON/OFF・見回る間隔・RSS
  const hub = s.neutral_hub || {};
  $("g-hub").checked = hub.enabled !== false;
  $("g-hub").onchange = async () => {
    await setKey("neutral_hub.enabled", $("g-hub").checked, $("g-hub").parentNode);
    refreshSabbath(true);
  };
  $("g-hub-min").value = hub.interval_min || 60;
  $("g-hub-min").onchange = () => setKey("neutral_hub.interval_min", Math.max(5, Number($("g-hub-min").value) || 60), $("g-hub-min").parentNode);
  $("g-hub-feeds").value = (hub.feeds || []).join("\n");
  $("g-hub-feeds").onchange = () => {
    const feeds = $("g-hub-feeds").value.split(/\s+/).map((u) => u.trim()).filter((u) => /^https?:\/\//.test(u));
    setKey("neutral_hub.feeds", feeds, $("g-hub-feeds"));
  };
  if ($("g-hub-urls")) {
    $("g-hub-urls").value = (hub.browser_urls || []).map((x) => {
      if (typeof x === "string") return x;
      if (x && x.url) return (x.private ? "private " : "") + x.url;
      return "";
    }).filter(Boolean).join("\n");
    $("g-hub-urls").onchange = () => {
      const urls = $("g-hub-urls").value.split("\n").map((line) => line.trim()).filter(Boolean).map((line) => {
        const m = /^(?:private|ログイン)\s+(https?:\/\/\S+)/i.exec(line);
        if (m) return { url: m[1], private: true };
        return /^https?:\/\/\S+/.test(line) ? line.split(/\s+/)[0] : null;
      }).filter(Boolean);
      setKey("neutral_hub.browser_urls", urls, $("g-hub-urls"));
    };
  }
  if ($("g-hub-repos")) {
    $("g-hub-repos").value = (hub.github_repos || []).join("\n");
    $("g-hub-repos").onchange = () => {
      const repos = $("g-hub-repos").value.split(/\s+/).map((x) => x.trim()).filter(Boolean);
      setKey("neutral_hub.github_repos", repos, $("g-hub-repos"));
    };
  }
}

// --- コマンド実行（run_cmd）

async function loadCmd() {
  const tools = (await Core.call("settings.get", { key: "tools" })) || {};
  const rc = tools.run_cmd || {};
  const syncAllow = () => { $("c-allow").hidden = (document.querySelector('input[name="c-policy"]:checked') || {}).value === "allow_all"; };
  for (const r of document.querySelectorAll('input[name="c-policy"]')) {
    r.checked = r.value === (rc.policy || "ask");
    r.onchange = () => { setKey("tools.run_cmd.policy", r.value, r.closest(".seg")); syncAllow(); };
  }
  syncAllow();
  $("c-allow").value = (rc.allowlist || []).join("\n");
  $("c-allow").onchange = () => setKey("tools.run_cmd.allowlist",
    $("c-allow").value.split("\n").map((x) => x.trim()).filter(Boolean), $("c-allow"));
  // 白リスト（承認画面の「〜を常に許可」で足されたもの）。サイト・フォルダは × で消す
  const s = await Core.call("settings.get");
  $("c-dev").checked = !!(s.permissions || {}).developer_mode;
  $("c-dev").onchange = async () => {
    await setKey("permissions.developer_mode", $("c-dev").checked, $("c-dev").parentNode);
    syncDevMark();
  };
  allowList($("c-sites"), "browser.allow_sites", (s.browser || {}).allow_sites || [], "globe");
  allowList($("c-dirs"), "tools.files.allow_dirs", ((s.tools || {}).files || {}).allow_dirs || [], "folder");
  $("c-timeout").value = rc.timeout_sec || 120;
  $("c-timeout").onchange = () => setKey("tools.run_cmd.timeout_sec", Number($("c-timeout").value) || 120, $("c-timeout").parentNode);
  $("c-ask").value = rc.ask_timeout_sec || 300;
  $("c-ask").onchange = () => setKey("tools.run_cmd.ask_timeout_sec", Number($("c-ask").value) || 300, $("c-ask").parentNode);
  if ($("c-write-ask")) {
    $("c-write-ask").checked = ((tools.write || {}).policy || "auto") === "ask";
    $("c-write-ask").onchange = () => setKey("tools.write.policy", $("c-write-ask").checked ? "ask" : "auto", $("c-write-ask").parentNode);
  }
}

function allowList(ul, key, items, ic) {
  ul.replaceChildren(...items.map((v, i) => {
    const li = el("li");
    const x = el("button", "icon xs");
    x.title = "消す";
    x.append(icon("x"));
    x.onclick = async () => {
      const next = items.filter((_, j) => j !== i);
      await setKey(key, next, null);
      allowList(ul, key, next, ic);
    };
    li.append(icon(ic), el("span", "mono", v), x);
    return li;
  }));
  ul.hidden = !items.length;
}

// 開発者モードの印（設定の歯車に DEV）
async function syncDevMark() {
  try {
    const p = (await Core.call("settings.get", { key: "permissions" })) || {};
    document.documentElement.toggleAttribute("data-dev", !!p.developer_mode);
  } catch (_) { /* つながっていない */ }
}

// --- ワークスペース

async function loadWs() {
  const pickBtn = $("btn-ws-pick");
  if (pickBtn) pickBtn.hidden = !Core.inTauri();
  const roots = await Core.call("workspace.roots");
  $("ws-list").replaceChildren(...Object.entries(roots).map(([n, p]) => {
    const li = el("li");
    li.append(icon("folder"), el("b", null, n === "default" ? "—" : n), el("span", "mono", p));
    if (n !== "default") {
      const x = el("button", "icon xs");
      x.title = "外す（フォルダは消さない）";
      x.append(icon("x"));
      x.onclick = async () => { await Core.call("workspace.remove", { name: n }); loadWs(); };
      li.append(x);
    }
    return li;
  }));
}

async function addWs(ev) {
  ev.preventDefault();
  const f = new FormData($("form-ws"));
  try {
    await Core.call("workspace.add", { name: f.get("name").trim(), path: f.get("path").trim() });
    $("form-ws").reset();
    loadWs();
  } catch (e) { flash($("form-ws"), "bad"); $("form-ws").title = e.message; }
}

// --- 記憶の同期先（キャラごと・グループごと、docs/spec/04 §4）

const SYNC_KINDS = [["", "ban", "—"], ["github", "github", "GitHub"], ["drive", "drive", "Drive"]];
const SYNC_PH = { github: "owner/リポ", drive: "G:\\マイドライブ\\TTL" };

function syncShort(t) {
  if (!t) return "";
  if (t.provider === "github") return String(t.repo || "").split("/").pop() + (t.branch && t.branch !== "main" ? `@${t.branch}` : "");
  if (t.provider === "drive") return String(t.path || "").split(/[\\/]/).filter(Boolean).pop() || t.path;
  return t.provider;
}

// 同期先の札。押すとその場で 種類＋場所 を打てる。onDone は決めた後（画面を読み直す）
function syncPicker(scope, id, row, known, onDone) {
  const box = el("div", "sync-pick");
  const t = row && row.target;
  const last = (row && row.last) || {};
  const chip = el("button", "sync-chip" + (t ? " on" : "") + (last.error ? " err" : ""));
  chip.type = "button";
  chip.append(icon(t ? (t.provider === "github" ? "github" : t.provider === "drive" ? "drive" : "cloud") : "ban"));
  chip.append(el("span", "mono", t ? syncShort(t) : "—"));
  chip.title = last.error ? memErr(last.error) : (row && row.label) || "手元だけ";
  box.append(chip);
  chip.onclick = () => {
    const ed = el("div", "sync-edit");
    const seg = el("div", "seg");
    const name = `sk-${scope}-${id}`;
    for (const [k, ic, title] of SYNC_KINDS) {
      const l = el("label");
      l.title = title;
      const r = el("input");
      r.type = "radio";
      r.name = name;
      r.value = k;
      r.checked = (t ? t.provider : "") === k;
      const sp = el("span");
      sp.append(icon(ic));
      l.append(r, sp);
      seg.append(l);
    }
    const inp = el("input", "mono");
    inp.autocomplete = "off";
    inp.spellcheck = false;
    const dl = el("datalist");
    dl.id = `dl-${name}`;
    inp.setAttribute("list", dl.id);
    const ok = el("button", "icon");
    ok.type = "button";
    ok.title = "決める";
    ok.append(icon("check"));
    const kind = () => (seg.querySelector("input:checked") || {}).value || "";
    const fill = () => {
      const k = kind();
      inp.hidden = !k;
      inp.placeholder = SYNC_PH[k] || "";
      inp.value = t && t.provider === k ? (k === "github" ? t.repo : t.path) : "";
      dl.replaceChildren(...(known || []).filter((x) => x.provider === k).map((x) => new Option(k === "github" ? x.repo : x.path)));
      if (k) inp.focus();
    };
    for (const r of seg.querySelectorAll("input")) r.onchange = fill;
    const close = () => ed.replaceWith(chip);
    const go = async () => {
      const k = kind();
      const v = inp.value.trim();
      if (k && !v) { inp.focus(); return; }
      ok.classList.add("spin");
      try {
        const res = await Core.call("memory.target", { scope, id, target: k ? { provider: k, repo: v, path: v } : null });
        if (res.error) throw new Error(res.error);
        if (onDone) await onDone();
        else close();
      } catch (e) {
        ok.classList.remove("spin");
        flash(ed, "bad");
        ed.title = memErr(e.message);
        if (onDone) await onDone(memErr(e.message));
      }
    };
    ok.onclick = go;
    inp.onkeydown = (e) => {
      if (e.key === "Enter") { e.preventDefault(); go(); }
      if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); close(); }
    };
    ed.append(seg, inp, dl, ok);
    chip.replaceWith(ed);
    fill();
  };
  if (t) {
    const sync = el("button", "icon xs");
    sync.type = "button";
    sync.title = "今すぐ";
    sync.append(icon("sync"));
    sync.onclick = async () => {
      sync.classList.add("spin");
      try { await Core.call("memory.sync", { scope, id }); flash(box, "ok"); }
      catch (e) { flash(box, "bad"); box.title = memErr(e.message); }
      sync.classList.remove("spin");
      if (onDone) onDone();
      refreshSyncBtn();
    };
    box.append(sync);
  }
  return box;
}

async function loadMemory(err) {
  const st = await Core.call("memory.status");
  const box = $("mem-status");
  box.replaceChildren();
  const rows = [
    ...(st.chars || []).map((c) => ({ scope: "character", id: c.character_id, row: c,
                                      av: avatar(c.character_id, charName(c.character_id), "xs"), name: charName(c.character_id) })),
    ...(st.groups || []).map((g) => ({ scope: "group", id: g.room_id, row: g,
                                       av: roomOf(g.room_id) ? roomAvatar(roomOf(g.room_id), "xs") : avatar(g.room_id, g.display_name, "group xs"),
                                       name: g.display_name })),
  ];
  const on = rows.filter((r) => r.row.target).length;
  const head = el("div", "mem-head" + (on ? " on" : ""));
  head.append(icon(on ? "cloud" : "folder"), el("span", "grow", on ? `${on}` : "—"));
  if (on) {
    const all = el("button", "icon");
    all.type = "button";
    all.title = "全部いま";
    all.append(icon("sync"));
    all.onclick = async () => {
      all.classList.add("spin");
      try { await Core.call("memory.sync"); flash(head, "ok"); } catch (e) { $("mem-err").textContent = memErr(e.message); }
      all.classList.remove("spin");
      loadMemory();
      refreshSyncBtn();
    };
    head.append(all);
  }
  box.append(head);
  const list = el("ul", "mem-chars");
  for (const r of rows) {
    const li = el("li", "mem-char" + (r.row.target ? " on" : ""));
    li.append(r.av, el("span", "grow", r.name));
    li.append(syncPicker(r.scope, r.id, r.row, st.known, async (e) => { await loadMemory(e); refreshSyncBtn(); }));
    list.append(li);
  }
  box.append(list);
  $("mem-err").textContent = err || (!st.gh && rows.some((r) => r.row.target && r.row.target.provider === "github") ? "gh が無い" : "");
}

// キャラの設定・グループの設定の中に置く札
async function mountSyncPicker(holder, scope, id) {
  if (!holder) return;
  let st;
  try { st = await Core.call("memory.status"); } catch (_) { holder.replaceChildren(); return; }
  const row = (scope === "character" ? st.chars.find((c) => c.character_id === id) : st.groups.find((g) => g.room_id === id)) || {};
  holder.replaceChildren(syncPicker(scope, id, row, st.known, async (e) => {
    await mountSyncPicker(holder, scope, id);
    if (e) holder.title = e;
    refreshSyncBtn();
  }));
}

// 長い理由を短く（中身は title に残す）
const MEM_ERR = [
  ["gh_not_installed", "gh が無い"],
  ["github_auth", "GitHub にログインできてない（gh auth login）"],
  ["git_not_installed", "git が無い"],
  ["remote_is_public", "公開リポはだめ"],
  ["distribution_repo", "TTL 本体のリポはだめ"],
  ["bad_repo", "owner/リポ の形で"],
  ["repo_not_found", "リポが見つからない"],
  ["folder_missing", "フォルダが無い"],
  ["inside_user_data", "TTL の中はだめ"],
  ["remote_moved", "向こうが動いた。もう一回"],
  [/Authentication failed|could not read Username|Permission denied|403/i, "GitHub にログインできてない"],
  [/Could not resolve host|unable to access/i, "つながらない"],
  [/Repository not found|not found/i, "リポが見つからない"],
];
function memErr(msg) {
  const hit = MEM_ERR.find(([k]) => (k instanceof RegExp ? k.test(msg) : String(msg).includes(k)));
  return hit ? hit[1] : msg;
}

// --- 左バーの同期ボタン。同期先が1つも無ければ設定へ、あれば押すと全部いま

let memRail = null;
function railTargets() {
  if (!memRail) return [];
  return [...(memRail.chars || []), ...(memRail.groups || [])].filter((r) => r.target);
}
async function refreshSyncBtn() {
  const b = $("btn-sync");
  try { memRail = await Core.call("memory.status"); } catch (_) { return; }
  const ts = railTargets();
  const bad = ts.filter((r) => r.last && r.last.error);
  b.classList.toggle("on", ts.length > 0);
  b.classList.toggle("err", bad.length > 0);
  b.querySelector("use").setAttribute("href", ts.length ? "#i-sync" : "#i-cloud");
  $("sync-count").textContent = bad.length ? String(bad.length) : "";
  b.title = bad.length ? memErr(bad[0].last.error) : (ts.length ? `同期 · ${ts.length}` : "同期先");
}

async function railSync() {
  const b = $("btn-sync");
  if (!railTargets().length) { openSettings("memory"); return; }
  if (b.classList.contains("spin")) return;
  b.classList.add("spin");
  try {
    await Core.call("memory.sync");
    flash(b, "ok");
  } catch (e) {
    flash(b, "bad");
  }
  b.classList.remove("spin");
  refreshSyncBtn();
}

// --- 拡張機能

async function loadExt() {
  const rows = await Core.call("extension.list");
  const ul = $("ext-list");
  if (!rows.length) {
    ul.replaceChildren(el("li", "empty", "—"));
  } else {
    ul.replaceChildren(...rows.map((x) => {
      const li = el("li");
      li.append(icon(x.kind === "module" ? "puzzle" : "pulse"), el("b", null, x.extension_id));
      if (x.problems.length) {
        const a = el("span", "warn");
        a.append(icon("alert"));
        a.title = x.problems.join("\n");
        li.append(a);
      }
      const sw = el("label", "toggle");
      const box = el("input");
      box.type = "checkbox";
      box.checked = x.enabled;
      box.onchange = async () => { await Core.call("extension.set", { extension_id: x.extension_id, enabled: box.checked }); loadExt(); };
      sw.append(box, el("i"));
      li.append(el("span", "grow"), sw);
      return li;
    }));
  }
  await loadMcpPanel();
}

async function loadMcpPanel() {
  const box = $("mcp-panel");
  if (!box) return;
  try {
    const st = await Core.call("mcp.status");
    const head = el("div", "mcp-head");
    const rel = el("button", "icon xs");
    rel.type = "button";
    rel.title = "mcp.json を再読込";
    rel.append(icon("refresh"));
    rel.onclick = async () => {
      rel.disabled = true;
      try { await Core.call("mcp.reload"); await loadMcpPanel(); if (typeof showToast === "function") showToast("MCP を再読込したよ"); }
      catch (e) { setErr(e.message); }
      rel.disabled = false;
    };
    head.append(el("b", null, "MCP サーバー"), el("span", "grow"), rel);
    const note = el("div", "ce-note mono", `設定ファイル: ${st.config_path}`);
    const list = el("ul", "kv-list");
    if (st.config_error) {
      list.append(el("li", "err", st.config_error));
    } else if (!(st.servers || []).length) {
      list.append(el("li", "empty", st.config_exists ? "有効なサーバーなし" : "mcp.json 未作成（Claude Desktop 等と同じ mcpServers 形式を置くと自動接続）"));
    } else {
      for (const s of st.servers) {
        const li = el("li");
        const dot = el("i", "mcp-dot" + (s.connected ? " ok" : " err"));
        const info = s.connected ? `${(s.tools || []).length} ツール` : (s.error || "未接続");
        li.append(dot, el("b", null, s.name), el("span", "grow mono", info));
        list.append(li);
      }
    }
    box.replaceChildren(head, note, list);
  } catch (e) {
    box.replaceChildren(el("div", "ce-note", `MCP 状態を取れなかった: ${e.message}`));
  }
}

// --- トーク画面の編集（docs/spec/09）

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

async function loadScreenEditor() {
  await loadScreens(true);
  renderGlobalTheme();
  const box = $("ts-list");
  const want = tse.name && screens.vars.has(tse.name) ? tse.name : effectiveScreen(roomOf(state.current));
  box.replaceChildren(...screens.list.map((t) => swatch(t.name, t.name === want, (n, b) => { pickOne(box, b); editScreen(n); })));
  editScreen(screens.vars.has(want) ? want : "vanilla");
}

// 全体のテーマ（gui.theme）と画面効果。— は「部屋ごとのまま」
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
    if (key === "--ui-rail" || key === "--ttl-skin") {  // ここから下は枠／形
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

// 編集中は画面全体にそのまま当てて見せる（閉じたら元のトーク画面に戻す）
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

// ------------------------------------------------------------ リマインダー（ヘッダーのベル）

const reminders = { list: [] };

async function refreshReminders() {
  try { reminders.list = await Core.call("reminder.list"); } catch (_) { reminders.list = []; }
  renderReminderBell();
}

function renderReminderBell() {
  const mine = reminders.list.filter((x) => x.room_id === state.current);
  $("btn-reminders").hidden = !mine.length;
  $("reminder-count").textContent = mine.length > 1 ? String(mine.length) : "";
  if (!$("reminder-pop").hidden) renderReminderPop();
}

function renderReminderPop() {
  const pop = $("reminder-pop");
  const mine = reminders.list.filter((x) => x.room_id === state.current).sort((a, b) => a.at - b.at);
  if (!mine.length) { pop.hidden = true; return; }
  pop.replaceChildren(...mine.map((r) => {
    const row = el("div", "rem");
    const d = new Date(r.at * 1000);
    const today = new Date().toDateString() === d.toDateString();
    row.append(avatar(r.character_id, charName(r.character_id), "xs"),
      el("span", "when", (today ? "" : `${d.getMonth() + 1}/${d.getDate()} `) + fmtTime(r.at)),
      el("span", "what", r.text));
    const x = el("button", "icon xs");
    x.title = "取り消す";
    x.append(icon("x"));
    x.onclick = async () => { await Core.call("reminder.cancel", { reminder_id: r.reminder_id }); refreshReminders(); };
    row.append(x);
    return row;
  }));
}

function toggleReminderPop() {
  const pop = $("reminder-pop");
  pop.hidden = !pop.hidden;
  if (!pop.hidden) renderReminderPop();
}

// ------------------------------------------------------------ つなぐ

function setupPanels() {
  $("btn-room-settings").onclick = openRoomSettings;
  $("form-rs").onsubmit = saveRoomSettings;
  $("rs-cancel").onclick = () => $("dlg-rs").close();
  $("rs-delete").onclick = deleteRoom;
  for (const r of $("form-rs").elements.purpose) r.onchange = () => { $("rs-model").hidden = $("form-rs").elements.purpose.value !== "custom"; };

  $("btn-chars").onclick = openChars;
  $("chars-close").onclick = () => $("dlg-chars").close();
  $("btn-char-new").onclick = () => showCharForm("new");
  $("btn-char-import").onclick = () => showCharForm("import");
  $("nc-cancel").onclick = () => showCharForm(null);
  $("ni-cancel").onclick = () => showCharForm(null);
  $("form-char").onsubmit = createChar;
  $("form-char-edit").onsubmit = saveCharEdit;
  if ($("ce-export")) {
    $("ce-export").onclick = async () => {
      if (!ce.id) return;
      $("ce-err").textContent = "";
      try {
        const res = await Core.call("character.export", { character_id: ce.id, include_memory: false });
        const bin = atob(res.data);
        const bytes = new Uint8Array(bin.length);
        for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
        const a = document.createElement("a");
        a.href = URL.createObjectURL(new Blob([bytes], { type: "application/zip" }));
        a.download = res.name || `${ce.id}-share.zip`;
        a.click();
        setTimeout(() => URL.revokeObjectURL(a.href), 5000);
        if (typeof showToast === "function") showToast(`記憶抜き配布ZIPを書き出したよ: ${a.download}`);
      } catch (e) { $("ce-err").textContent = e.message; }
    };
  }
  $("ce-cancel").onclick = () => showCharForm(null);
  $("ce-refresh").onclick = () => fillCharEdit(true);
  $("form-char-edit").elements.chat.onchange = syncBrands;
  $("form-char-edit").elements.work.onchange = syncBrands;
  for (const p of document.querySelectorAll("#form-char-edit .ce-pill")) {
    p.onclick = (ev) => togglePill(p, ev);
    p.oncontextmenu = (ev) => { ev.preventDefault(); if (p.dataset.k === "heartbeat") togglePill(p, ev); };
  }
  $("form-import").onsubmit = importChar;
  $("form-char").elements.display_name.addEventListener("input", syncNewAvatar);
  $("form-char").elements.character_id.addEventListener("input", syncNewAvatar);

  $("btn-settings").onclick = () => openSettings();
  $("btn-sync").onclick = railSync;
  $("btn-sync").oncontextmenu = (e) => { e.preventDefault(); openSettings("memory"); };
  $("dlg-settings").addEventListener("close", () => refreshSyncBtn());
  setInterval(() => { if (Core.ws) refreshSyncBtn(); }, 120000);
  $("set-close").onclick = () => $("dlg-settings").close();
  $("dlg-settings").addEventListener("close", endPreview);
  for (const b of document.querySelectorAll(".set-tabs [data-set]")) b.onclick = () => setTab(b.dataset.set);
  $("form-ws").onsubmit = addWs;
  if ($("btn-ws-pick")) {
    $("btn-ws-pick").onclick = async () => {
      try {
        const picked = await window.__TAURI__.core.invoke("pick_folder");
        if (!picked) return;
        const f = $("form-ws").elements;
        f.path.value = picked;
        if (!f.name.value.trim()) {
          const base = picked.split(/[\\/]/).filter(Boolean).pop() || "proj";
          f.name.value = base.replace(/[^A-Za-z0-9_-]/g, "_").slice(0, 24) || "proj";
        }
      } catch (e) { setErr(String(e)); }
    };
  }
  $("ts-save").onclick = saveScreen;
  $("ts-reset").onclick = () => editScreen(tse.creating ? tse.name : tse.name, tse.creating);
  $("ts-dup").onclick = () => { editScreen(tse.name || "vanilla", true); $("ts-newname").value = ""; $("ts-newname").focus(); };

  $("btn-reminders").onclick = toggleReminderPop;
  document.addEventListener("click", (e) => {
    if (!$("reminder-pop").hidden && !e.target.closest("#reminder-pop, #btn-reminders")) $("reminder-pop").hidden = true;
  });
}

setupPanels();
