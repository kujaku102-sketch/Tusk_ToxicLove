// キャラ一覧・新規作成・取り込み・個別設定（モデル・場所・同期・各種ピル・配布ZIP書き出し）・モデル札。
"use strict";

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
  const ad = { gemini: ["g", "G"], anthropic: ["c", "C"], deepseek: ["d", "D"], openai_compat: ["o", "O"] }[adapter]
    || ["x", String(adapter || "?").slice(0, 1).toUpperCase()];
  const b = el("span", "brand-" + ad[0], ad[1]);
  b.title = adapter === "anthropic" ? "Claude" : adapter === "gemini" ? "Gemini"
    : adapter === "deepseek" ? "DeepSeek"
    : adapter === "openai_compat" ? "OpenAI互換" : String(adapter || "");
  return b;
}

const ce = { id: null, models: null };
const HB_PRESETS = ["clingy", "normal", "shy", "quiet"];
const HB_WORDS = { clingy: "甘えん坊", normal: "普通", shy: "控えめ", quiet: "静か" };
const ADAPTER_NAMES = { gemini: "Gemini", anthropic: "Claude", deepseek: "DeepSeek", openai_compat: "OpenAI互換 / ローカル" };

async function openCharEdit(cid) {
  ce.id = cid;
  showCharForm("edit");
  $("ce-err").textContent = "";
  await fillCharEdit();
}

function ceChar() { return state.chars.find((c) => c.character_id === ce.id); }

const OTHER = "~other";
function fillModelSelect(sel, models, adapter, model, withSame) {
  sel.replaceChildren();
  if (withSame) sel.append(new Option("= Chat", ""));
  const groups = Object.entries(models || {});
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
  const bad = Object.entries(models).filter(([, r]) => r.error || !r.models.length).map(([a]) => ADAPTER_NAMES[a] || a);
  if (!Object.keys(models).length) bad.push("一覧");
  const note = $("ce-model-note");
  note.replaceChildren();
  if (bad.length) {
    const k = el("button", "ce-keylink");
    k.type = "button";
    k.append(icon("key"), el("span", null, bad.join("・")));
    k.title = "キー";
    k.onclick = () => { $("dlg-chars").close(); openSettings("keys"); };
    note.append(k);
  }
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
  const on = { memory_git: !!c.memory_git, heartbeat: !!hb.enabled, affection: !!c.affection, split_reply: c.split_reply !== false };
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
    await Core.call("character.models", {
      character_id: c.character_id,
      chat: split(f.chat.value),
      work: f.work.value ? split(f.work.value) : null,
    });
    if ((c.workspace || "default") !== f.workspace.value) {
      await Core.call("character.workspace", { character_id: c.character_id, workspace: f.workspace.value });
      await refreshRooms();
    }
    await renderChars();
    renderModelChip();
    showCharForm(null);
  } catch (e) { $("ce-err").textContent = e.message; }
}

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

function setupCharPanel() {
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
}
setupCharPanel();
