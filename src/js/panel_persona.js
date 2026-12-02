// ペルソナ編集・診断・バックアップ復元・ペルソナ同期モーダル（Persona Studio）。ビルドなし素JS。
"use strict";

const ps = {
  cid: null,
  files: [],
  curPath: null,
  cleanText: "",
  dirty: false,
  monacoEd: null,
  monacoModel: null,
  meta: null,
  tab: "form",
};

const PS_GROUP_LABEL = {
  "00_AGENT": "00_AGENT（ペルソナ本体）",
  "10_SOURCE": "10_SOURCE（一次資料・設定）",
  "20_INTERPRETATION": "20_INTERPRETATION（内面・価値観）",
  focus_cache: "focus_cache（地雷・ルール・辞書）",
  meta: "メタ定義（character.json）",
};

function psErr(msg) {
  const box = $("ps-err");
  box.textContent = msg || "";
  box.hidden = !msg;
}

function psEvalBadge(ev) {
  const b = $("ps-eval-badge");
  if (!ev) { b.textContent = ""; b.className = "ps-eval-badge"; b.title = ""; return; }
  const ctx = ev.context || {};
  const chars = ctx.layer_a_chars || 0;
  const toks = (ctx.tokens || {}).layer_a || 0;
  const warns = ev.warnings || [];
  b.textContent = `LayerA ${chars.toLocaleString("ja-JP")}字 (~${toks.toLocaleString("ja-JP")}tok)`
    + (warns.length ? ` · ⚠ ${warns.length}` : " · OK");
  b.className = "ps-eval-badge" + (warns.length ? " warn" : " ok");
  b.title = warns.length ? warns.join("\n") : "規約重複なし・整合性OK";
}

async function openPersonaStudio(cid) {
  if (!Core.ws || !cid) return;
  ps.cid = cid;
  ps.curPath = null;
  ps.cleanText = "";
  ps.dirty = false;
  psErr("");
  const c = state.chars.find((x) => x.character_id === cid);
  $("ps-avatar").replaceWith(Object.assign(avatar(cid, c ? c.display_name : cid), { id: "ps-avatar" }));
  $("ps-title").textContent = c ? c.display_name : cid;
  $("ps-id").textContent = cid;
  setPersonaTab("form");
  $("dlg-persona").showModal();
  await Promise.all([loadPersonaForm(), loadPersonaFiles(), loadPersonaEval()]);
}

function setPersonaTab(name) {
  ps.tab = name;
  for (const b of document.querySelectorAll("#dlg-persona [data-ptab]")) {
    b.classList.toggle("active", b.dataset.ptab === name);
  }
  for (const p of document.querySelectorAll("#dlg-persona [data-ppane]")) {
    p.hidden = p.dataset.ppane !== name;
  }
  if (name === "files" && ps.monacoEd) setTimeout(() => ps.monacoEd.layout(), 20);
  if (name === "sync") loadPersonaSyncTab();
}

async function loadPersonaEval() {
  try {
    const ev = await Core.call("persona.eval", { character_id: ps.cid });
    psEvalBadge(ev);
  } catch (_) {
    psEvalBadge(null);
  }
}

// ------------------------------------------------------------ タブ1：基本フォーム編集

async function loadPersonaForm() {
  psErr("");
  try {
    const m = await Core.call("persona.meta_get", { character_id: ps.cid });
    ps.meta = m;
    const f = $("form-ps-meta").elements;
    f.display_name.value = m.display_name || "";
    f.short_name.value = m.short_name || "";
    f.aliases.value = (m.aliases || []).join(", ");
    f.sleep_words.value = (m.sleep_words || []).join(", ");
    f.first_chat.value = (m.greetings || {}).first_chat || "";
    f.intro_full.value = (m.greetings || {}).intro_full || "";
    const tm = m.turn_meta || {};
    $("ps-tm-on").checked = !!tm.enabled;
    $("ps-tm-aff").checked = tm.affection_delta !== false;
    $("ps-tm-pub").value = tm.public_fallback_mode || "";
    const hb = m.heartbeat_directives || {};
    f.hb1.value = hb["1"] || "";
    f.hb2.value = hb["2"] || "";
    f.hb3.value = hb["3"] || "";
    renderAffectionLevels((m.affection || {}).levels || []);
  } catch (e) {
    psErr(e.message);
  }
}

function renderAffectionLevels(levels) {
  const box = $("ps-levels");
  box.replaceChildren();
  const rows = levels.length ? levels : [];
  for (const lv of rows) box.append(makeLevelRow(lv));
}

function makeLevelRow(lv) {
  const row = el("div", "ps-lvl-row");
  row._orig = lv && typeof lv === "object" ? { ...lv } : {};
  const minIn = el("input", "ps-lvl-min mono");
  minIn.type = "number";
  minIn.step = "0.05";
  minIn.min = "0";
  minIn.max = "1";
  minIn.value = lv.min != null ? String(lv.min) : "0.0";
  minIn.title = "開始好感度 (0.0〜1.0)";
  const lblIn = el("input", "ps-lvl-lbl");
  lblIn.placeholder = "段階名";
  lblIn.value = lv.label || "";
  const modeIn = el("input", "ps-lvl-mode mono");
  modeIn.placeholder = "mode名";
  modeIn.value = lv.mode || "";
  const del = el("button", "icon xs");
  del.type = "button";
  del.title = "この段階を削除";
  del.append(icon("x"));
  del.onclick = () => row.remove();
  const top = el("div", "ps-lvl-top");
  top.append(minIn, lblIn, modeIn, del);
  const toneIn = el("textarea", "ps-lvl-tone");
  toneIn.rows = 2;
  toneIn.placeholder = "この段階の口調・距離感の指示";
  toneIn.value = lv.tone || "";
  row.append(top, toneIn);
  return row;
}

async function savePersonaForm(ev) {
  ev.preventDefault();
  psErr("");
  const f = $("form-ps-meta").elements;
  const splitList = (v) => String(v || "").split(/[,、\n]+/).map((x) => x.trim()).filter(Boolean);
  const levels = [...$("ps-levels").querySelectorAll(".ps-lvl-row")].map((row) => ({
    ...(row._orig || {}),
    min: Number(row.querySelector(".ps-lvl-min").value) || 0,
    label: row.querySelector(".ps-lvl-lbl").value.trim(),
    mode: row.querySelector(".ps-lvl-mode").value.trim(),
    tone: row.querySelector(".ps-lvl-tone").value.trim(),
  }));
  const hb = {};
  if (f.hb1.value.trim()) hb["1"] = f.hb1.value.trim();
  if (f.hb2.value.trim()) hb["2"] = f.hb2.value.trim();
  if (f.hb3.value.trim()) hb["3"] = f.hb3.value.trim();
  const patch = {
    display_name: f.display_name.value.trim(),
    short_name: f.short_name.value.trim(),
    aliases: splitList(f.aliases.value),
    sleep_words: splitList(f.sleep_words.value),
    greetings: { first_chat: f.first_chat.value.trim(), intro_full: f.intro_full.value.trim() },
    turn_meta: {
      enabled: $("ps-tm-on").checked,
      affection_delta: $("ps-tm-aff").checked,
      public_fallback_mode: $("ps-tm-pub").value.trim(),
    },
    heartbeat_directives: hb,
    affection: { levels },
  };
  try {
    const res = await Core.call("persona.meta_patch", { character_id: ps.cid, patch });
    psEvalBadge(res.eval);
    await renderChars();
    await refreshRooms();
    $("ps-title").textContent = patch.display_name || ps.cid;
    if (ps.curPath === "character.json") await openPersonaFile("character.json");
    if (typeof showToast === "function") showToast("基本ペルソナを保存して即反映したよ");
  } catch (e) {
    psErr(e.message);
  }
}

// ------------------------------------------------------------ タブ2：ファイル直接編集（Markdown / JSON）

function psEditorValue() {
  return ps.monacoEd ? ps.monacoEd.getValue() : $("ps-textarea").value;
}

function psSetEditor(text, rel) {
  const ta = $("ps-textarea");
  const host = $("ps-editor-host");
  if (window.monaco && window.monaco.editor) {
    ta.hidden = true;
    if (!ps.monacoEd) {
      const box = el("div", "ps-monaco-box");
      host.prepend(box);
      ps.monacoEd = window.monaco.editor.create(box, {
        value: "", language: "markdown", automaticLayout: true,
        theme: document.documentElement.dataset.dark === "1" ? "vs-dark" : "vs",
        minimap: { enabled: false }, wordWrap: "on", fontSize: 13, scrollBeyondLastLine: false,
      });
      const K = window.monaco.KeyMod, C = window.monaco.KeyCode;
      ps.monacoEd.addCommand(K.CtrlCmd | C.KeyS, () => savePersonaFile());
      ps.monacoEd.onDidChangeModelContent(() => psMarkDirty());
    }
    const lang = rel && rel.endsWith(".json") ? "json" : "markdown";
    if (ps.monacoModel) ps.monacoModel.dispose();
    ps.monacoModel = window.monaco.editor.createModel(text, lang);
    ps.monacoEd.setModel(ps.monacoModel);
    setTimeout(() => ps.monacoEd && ps.monacoEd.layout(), 20);
  } else {
    ta.hidden = false;
    ta.value = text;
  }
  ps.cleanText = text;
  ps.dirty = false;
  $("ps-dirty").hidden = true;
  $("ps-save-file").disabled = !rel;
}

function psMarkDirty() {
  if (!ps.curPath) return;
  ps.dirty = psEditorValue() !== ps.cleanText;
  $("ps-dirty").hidden = !ps.dirty;
}

async function loadPersonaFiles() {
  try {
    const res = await Core.call("persona.files", { character_id: ps.cid });
    ps.files = res.files || [];
    const ul = $("ps-file-list");
    ul.replaceChildren();
    let lastGroup = null;
    for (const f of ps.files) {
      if (f.group !== lastGroup) {
        lastGroup = f.group;
        ul.append(el("li", "ps-fgroup", PS_GROUP_LABEL[f.group] || f.group));
      }
      const li = el("li", "ps-fitem" + (f.path === ps.curPath ? " on" : ""));
      const btn = el("button", "ps-fbtn");
      btn.type = "button";
      btn.title = f.path;
      btn.append(el("span", "ps-fname", f.name), el("small", "mono", `${Math.max(1, Math.round(f.size / 1024))}K`));
      btn.onclick = () => openPersonaFile(f.path);
      li.append(btn);
      ul.append(li);
    }
    if (!ps.curPath && ps.files.length) {
      await openPersonaFile(ps.files[0].path);
    }
  } catch (e) {
    psErr(e.message);
  }
}

async function openPersonaFile(rel) {
  if (ps.dirty && ps.curPath && ps.curPath !== rel) {
    if (!confirm(`未保存の変更があるよ（${ps.curPath}）。捨てて開く？`)) return;
  }
  psErr("");
  try {
    const res = await Core.call("persona.read", { character_id: ps.cid, path: rel });
    ps.curPath = res.path;
    $("ps-cur-path").textContent = res.path;
    $("ps-del-file").hidden = !res.deletable;
    psSetEditor(res.text || "", res.path);
    for (const li of $("ps-file-list").querySelectorAll(".ps-fitem")) {
      const b = li.querySelector(".ps-fbtn");
      li.classList.toggle("on", b && b.title === res.path);
    }
  } catch (e) {
    psErr(e.message);
  }
}

async function savePersonaFile() {
  if (!ps.curPath) return;
  psErr("");
  const text = psEditorValue();
  try {
    const res = await Core.call("persona.write", { character_id: ps.cid, path: ps.curPath, text });
    ps.cleanText = text;
    ps.dirty = false;
    $("ps-dirty").hidden = true;
    psEvalBadge(res.eval);
    if (ps.curPath === "character.json") {
      await loadPersonaForm();
      await renderChars();
      await refreshRooms();
    }
    await loadPersonaFiles();
    if (typeof showToast === "function") showToast(`保存して即反映したよ: ${ps.curPath}`);
  } catch (e) {
    psErr(e.message);
  }
}

async function newPersonaFile() {
  const rel = prompt("新しく作るパス（例: 00_AGENT/02_EXTRA.md / 10_SOURCE/notes.md / 20_INTERPRETATION/core.md）", "10_SOURCE/");
  if (!rel || !rel.trim()) return;
  psErr("");
  try {
    const res = await Core.call("persona.write", { character_id: ps.cid, path: rel.trim(), text: `# ${rel.trim().split("/").pop()}\n\n` });
    psEvalBadge(res.eval);
    await loadPersonaFiles();
    await openPersonaFile(res.path);
    if (typeof showToast === "function") showToast(`作成したよ: ${res.path}`);
  } catch (e) {
    psErr(e.message);
  }
}

async function deletePersonaFile() {
  if (!ps.curPath) return;
  if (!confirm(`このファイルを消す？（自動バックアップは残るよ）\n${ps.curPath}`)) return;
  psErr("");
  try {
    const res = await Core.call("persona.delete", { character_id: ps.cid, path: ps.curPath });
    ps.curPath = null;
    ps.dirty = false;
    psEvalBadge(res.eval);
    await loadPersonaFiles();
    if (typeof showToast === "function") showToast("削除したよ（バックアップから戻せる）");
  } catch (e) {
    psErr(e.message);
  }
}

// ------------------------------------------------------------ タブ3：ペルソナ同期・テンプレート更新・バックアップ復元

async function loadPersonaSyncTab() {
  psErr("");
  $("ps-sync-res").textContent = "";
  // 1) ペルソナ同期設定
  try {
    const cfg = await Core.call("persona.sync_config", { character_id: ps.cid });
    for (const r of document.querySelectorAll('input[name="ps-sync-mode"]')) {
      r.checked = r.value === (cfg.mode || "off");
    }
    $("ps-sync-prov").value = cfg.provider || "";
    $("ps-sync-where").value = cfg.provider === "github" ? (cfg.repo || "") : (cfg.path || "");
    $("ps-sync-branch").value = cfg.branch || "main";
    $("ps-sync-dir").value = cfg.dir || "";
    $("ps-sync-meta").checked = cfg.include_character_json !== false;
    syncPersonaSourceInputs();
    $("ps-sync-save").disabled = false;
    $("ps-sync-run").disabled = false;
  } catch (e) {
    $("ps-sync-res").textContent = String(e.message || "").includes("module_disabled")
      ? "記憶同期モジュール（memory_sync）が OFF のため外部同期は使えないよ"
      : e.message;
    $("ps-sync-save").disabled = true;
    $("ps-sync-run").disabled = true;
  }
  // 2) 同梱テンプレート差分
  try {
    const td = await Core.call("persona.template_diff", { character_id: ps.cid });
    if (!td.has_template) {
      $("ps-tmpl-info").textContent = "このキャラには同梱テンプレートがないよ（独自キャラ）";
      $("ps-tmpl-refresh").hidden = true;
    } else if (!(td.changed || []).length) {
      $("ps-tmpl-info").textContent = "同梱テンプレートと一致しているよ（最新）";
      $("ps-tmpl-refresh").hidden = true;
    } else {
      $("ps-tmpl-info").textContent = `更新あり（${td.changed.length}件）: ${td.changed.join(", ")}`;
      $("ps-tmpl-refresh").hidden = false;
    }
  } catch (e) {
    $("ps-tmpl-info").textContent = e.message;
  }
  // 3) バックアップ一覧
  await loadPersonaBackups();
}

function syncPersonaSourceInputs() {
  const prov = $("ps-sync-prov").value;
  $("ps-sync-where").hidden = !prov;
  $("ps-sync-branch").hidden = prov !== "github";
  $("ps-sync-dir").hidden = !prov;
  $("ps-sync-where").placeholder = prov === "github"
    ? "owner/repo（例: kujaku102-sketch/Tusk_ToxicLove）"
    : "フォルダの絶対パス";
}

function collectPersonaSyncConfig() {
  const mode = (document.querySelector('input[name="ps-sync-mode"]:checked') || {}).value || "off";
  const prov = $("ps-sync-prov").value;
  const where = $("ps-sync-where").value.trim();
  const cfg = {
    mode,
    include_character_json: $("ps-sync-meta").checked,
    provider: prov || null,
  };
  if (prov === "github") {
    cfg.repo = where;
    cfg.branch = $("ps-sync-branch").value.trim() || "main";
    if ($("ps-sync-dir").value.trim()) cfg.dir = $("ps-sync-dir").value.trim();
  } else if (prov === "drive") {
    cfg.path = where;
    if ($("ps-sync-dir").value.trim()) cfg.dir = $("ps-sync-dir").value.trim();
  }
  return cfg;
}

async function savePersonaSyncConfig() {
  psErr("");
  try {
    await Core.call("persona.sync_config", { character_id: ps.cid, config: collectPersonaSyncConfig() });
    $("ps-sync-res").textContent = "同期設定を保存したよ";
    if (typeof showToast === "function") showToast("ペルソナ同期設定を保存したよ");
  } catch (e) {
    psErr(e.message);
  }
}

async function runPersonaSyncNow() {
  psErr("");
  $("ps-sync-run").disabled = true;
  $("ps-sync-res").textContent = "同期中…";
  try {
    const cfg = collectPersonaSyncConfig();
    await Core.call("persona.sync_config", { character_id: ps.cid, config: cfg });
    if (cfg.mode === "off") {
      $("ps-sync-res").textContent = "モードが OFF だよ（pull または双方向を選んでね）";
      $("ps-sync-run").disabled = false;
      return;
    }
    const res = await Core.call("persona.sync", { character_id: ps.cid });
    const parts = [
      `結果: ${res.result}`,
      `↓取込 ${(res.pulled || []).length}`,
      `↑送信 ${(res.pushed || []).length}`,
    ];
    if ((res.conflicts || []).length) parts.push(`⚠ぶつかり ${res.conflicts.length}（ぶつかり画面で確認）`);
    $("ps-sync-res").textContent = parts.join(" · ");
    if (res.eval) psEvalBadge(res.eval);
    if ((res.pulled || []).length) {
      await loadPersonaForm();
      await loadPersonaFiles();
      if (ps.curPath) await openPersonaFile(ps.curPath);
      await renderChars();
    }
    await loadPersonaBackups();
  } catch (e) {
    psErr(e.message);
    $("ps-sync-res").textContent = "";
  }
  $("ps-sync-run").disabled = false;
}

async function refreshFromTemplateNow() {
  if (!confirm("同梱テンプレートでペルソナを更新する？（記憶やモデル設定は消えず、旧版はバックアップされるよ）")) return;
  psErr("");
  try {
    const res = await Core.call("persona.refresh", { character_id: ps.cid });
    if (res.eval) psEvalBadge(res.eval);
    await loadPersonaForm();
    await loadPersonaFiles();
    await loadPersonaSyncTab();
    await renderChars();
    if (typeof showToast === "function") showToast(`テンプレートから ${(res.changed || []).length} 件更新したよ`);
  } catch (e) {
    psErr(e.message);
  }
}

async function loadPersonaBackups() {
  const ul = $("ps-backup-list");
  try {
    const rows = await Core.call("persona.backups", { character_id: ps.cid });
    if (!rows.length) {
      ul.replaceChildren(el("li", "empty", "まだバックアップはないよ（編集・同期すると自動で残る）"));
      return;
    }
    ul.replaceChildren(...rows.slice(0, 12).map((b) => {
      const li = el("li");
      const when = b.ts ? new Date(b.ts * 1000).toLocaleString("ja-JP", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" }) : "";
      const info = el("span", "grow");
      info.append(el("b", "mono", when), el("small", null, `  [${b.reason}] ${(b.files || []).join(", ")}`));
      const btn = el("button", "plain sm", "戻す");
      btn.type = "button";
      btn.onclick = async () => {
        if (!confirm(`この時点（${when}）へ戻す？`)) return;
        try {
          const res = await Core.call("persona.restore", { character_id: ps.cid, backup_id: b.id });
          if (res.eval) psEvalBadge(res.eval);
          await loadPersonaForm();
          await loadPersonaFiles();
          if (ps.curPath) await openPersonaFile(ps.curPath);
          await loadPersonaBackups();
          await renderChars();
          if (typeof showToast === "function") showToast("バックアップから復元して即反映したよ");
        } catch (e) { psErr(e.message); }
      };
      li.append(info, btn);
      return li;
    }));
  } catch (e) {
    ul.replaceChildren(el("li", "empty", e.message));
  }
}

function setupPersonaPanel() {
  if ($("ce-persona")) {
    $("ce-persona").onclick = () => {
      if (!ce.id) return;
      const cid = ce.id;
      $("dlg-chars").close();
      openPersonaStudio(cid);
    };
  }
  $("ps-close").onclick = () => {
    if (ps.dirty && !confirm("未保存の変更があるよ。閉じる？")) return;
    ps.dirty = false;
    $("dlg-persona").close();
  };
  for (const b of document.querySelectorAll("#dlg-persona [data-ptab]")) {
    b.onclick = () => setPersonaTab(b.dataset.ptab);
  }
  $("form-ps-meta").onsubmit = savePersonaForm;
  $("ps-level-add").onclick = () => $("ps-levels").append(makeLevelRow({ min: 0.5, label: "", mode: "", tone: "" }));
  $("ps-new-file").onclick = newPersonaFile;
  $("ps-reload-files").onclick = loadPersonaFiles;
  $("ps-save-file").onclick = savePersonaFile;
  $("ps-del-file").onclick = deletePersonaFile;
  $("ps-textarea").addEventListener("input", psMarkDirty);
  $("ps-textarea").addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") { e.preventDefault(); savePersonaFile(); }
  });
  $("ps-sync-prov").onchange = syncPersonaSourceInputs;
  $("ps-sync-save").onclick = savePersonaSyncConfig;
  $("ps-sync-run").onclick = runPersonaSyncNow;
  $("ps-tmpl-refresh").onclick = refreshFromTemplateNow;
}
setupPersonaPanel();
