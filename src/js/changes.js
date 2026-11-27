// AI が書き換えたファイル（発言ごと）。吹き出しの下の小札から差分を開いて、その発言の分を戻す。
// 差分は記憶のぶつかり画面（merge.js）と同じ Monaco の差分エディタ。前＝赤、後＝緑。
"use strict";

const chg = {
  byTurn: new Map(),  // turn_id -> changes.list の1件
  cur: null,          // 開いている発言
  path: null,         // 開いているファイル
  conflicts: [],      // 戻そうとしたら、あとで変わっていたファイル
  diff: null,
  models: [],
};

// ------------------------------------------------------------ 吹き出しの下の小札

async function decorateChanges(roomId, list, only) {
  const rows = only || [...list.querySelectorAll(".msg[data-turn]")];
  if (!rows.length) return;
  let items = [];
  try { items = await Core.call("changes.list", { room_id: roomId, turn_ids: rows.map((r) => r.dataset.turn) }); }
  catch (_) { return; }
  if (roomId !== state.current) return;
  for (const it of items) chg.byTurn.set(it.turn_id, it);
  for (const row of rows) {
    const it = chg.byTurn.get(row.dataset.turn);
    const col = row.querySelector(".col");
    const old = col.querySelector(".ch-chip");
    if (old) old.remove();
    if (!it || !it.files.length) continue;
    const time = col.querySelector(".time");
    const chip = changeChip(it);
    if (time) time.before(chip); else col.append(chip);
  }
}

function sumLines(it) {
  return it.files.reduce((a, f) => [a[0] + (f.plus || 0), a[1] + (f.minus || 0)], [0, 0]);
}

function changeChip(it) {
  const [plus, minus] = sumLines(it);
  const b = el("button", "ch-chip" + (it.reverted ? " reverted" : ""));
  b.title = it.files.map((f) => f.path).join("\n");
  b.append(icon(it.reverted ? "undo" : "diff"), el("span", "n", String(it.files.length)));
  if (plus) b.append(el("span", "plus", `+${plus}`));
  if (minus) b.append(el("span", "minus", `−${minus}`));
  if (it.files.some((f) => f.state === "changed")) b.append(icon("alert", "warn"));
  b.onclick = () => openChanges(it.turn_id);
  return b;
}

// ------------------------------------------------------------ 画面

async function openChanges(turnId) {
  chg.git = false;
  chg.conflicts = [];
  $("ch-err").textContent = "";
  if (!(await reloadTurn(turnId))) return;
  $("dlg-changes").showModal();
  const first = chg.cur.files.find((f) => f.state !== "skipped") || chg.cur.files[0];
  await showChange(first.path);
}

async function reloadTurn(turnId) {
  try {
    const [it] = await Core.call("changes.list", { turn_ids: [turnId] });
    if (!it) return false;
    chg.cur = it;
    chg.byTurn.set(turnId, it);
  } catch (e) { $("ch-err").textContent = e.message; return false; }
  renderChangeHead();
  renderChangeList();
  return true;
}

// git：最後のコミット（HEAD）と今。ファイルの木の git の印・枝のバッジから開く。戻すボタンは出さない
async function openGitChanges(path) {
  chg.git = true;
  chg.conflicts = [];
  $("ch-err").textContent = "";
  let res;
  try { res = await Core.call("workspace.git_status", { workspace: state.wsName }); }
  catch (e) { setFileState("error", e.message); return; }
  const files = (res.entries || []).map((e) => ({
    path: e.path, state: "git", status: e.status,
    created: /\?|A/.test(e.status), deleted: /D/.test(e.status),
  }));
  if (!files.length) return;
  chg.cur = { git: true, branch: (res.branch || "").split("...")[0], files };
  renderChangeHead();
  renderChangeList();
  $("dlg-changes").showModal();
  await showChange((files.find((f) => f.path === path) || files[0]).path);
}

function renderChangeHead() {
  const it = chg.cur;
  $("ch-revert").hidden = !!it.git;
  if (it.git) {
    $("ch-who").replaceChildren(icon("branch"), el("span", null, it.branch || "HEAD"));
    return;
  }
  $("ch-who").replaceChildren(avatar(it.speaker, charName(it.speaker), "xs"), el("span", null, fmtTime(it.ts)));
  const btn = $("ch-revert");
  const force = chg.conflicts.length > 0;
  btn.replaceChildren(icon(it.reverted ? "redo" : "undo"), el("span", null, it.reverted ? "やり直し" : force ? "上書きして戻す" : "戻す"));
  btn.classList.toggle("force", force);
  btn.classList.toggle("redo", !!it.reverted);
  btn.disabled = !it.reverted && !it.files.some((f) => f.state === "applied" || f.state === "changed");
}

const STATE_ICON = { changed: ["alert", "あとで変わってる"], skipped: ["ban", "大きすぎて控えなし"], reverted: ["undo", "戻した"] };

function renderChangeList() {
  const it = chg.cur;
  $("ch-list").replaceChildren(...it.files.map((f) => {
    const li = el("li", "mg-item ch-item " + f.state + (f.path === chg.path ? " on" : "") + (chg.conflicts.includes(f.path) ? " conflict" : ""));
    li.title = f.path;
    const mark = el("i", "ch-kind" + (f.created ? " add" : f.deleted ? " del" : ""));
    li.append(mark, el("span", "mg-name", baseName(f.path)));
    if (f.status) li.append(el("span", "git-st" + (f.status.includes("?") ? " untracked" : ""), f.status));
    const st = STATE_ICON[f.state];
    if (st) { const s = icon(st[0], "st"); li.title = `${f.path}\n${st[1]}`; li.append(s); }
    // 1つだけ戻す（戻せる時だけ、上に乗せた時に出る）
    if (f.state === "applied" || f.state === "changed") {
      const one = el("button", "ch-one");
      one.title = "これだけ戻す";
      one.append(icon("undo"));
      one.onclick = (e) => { e.stopPropagation(); revertChanges([f.path]); };
      li.append(one);
    }
    li.onclick = () => showChange(f.path);
    return li;
  }));
}

async function showChange(path) {
  chg.path = path;
  renderChangeList();
  $("ch-path").textContent = path;
  let d;
  try {
    d = chg.cur.git
      ? await Core.call("workspace.git_diff", { workspace: state.wsName, path })
      : await Core.call("changes.show", { turn_id: chg.cur.turn_id, path });
  }
  catch (e) { $("ch-err").textContent = e.message; return; }
  if (chg.path !== path) return;
  const box = $("ch-diff");
  box.classList.toggle("empty", !!(d.binary || d.skipped));
  if (d.binary || d.skipped) {
    if (chg.host) chg.host.hidden = true;
    for (const x of box.querySelectorAll(".ch-none")) x.remove();
    const none = el("div", "ch-none");
    none.append(icon(d.skipped ? "ban" : "image"));
    box.append(none);
    return;
  }
  for (const x of box.querySelectorAll(".ch-none")) x.remove();
  const M = editor.kind === "monaco" ? editor.monaco : null;
  if (!M) { box.replaceChildren(lineDiff(d.before || "", d.after || "")); return; }
  if (!chg.diff) {
    chg.host = el("div", "ch-monaco");
    box.replaceChildren(chg.host);
    chg.diff = M.editor.createDiffEditor(chg.host, {
      readOnly: true, originalEditable: false, automaticLayout: true, renderSideBySide: true,
      useInlineViewWhenSpaceIsLimited: true, hideUnchangedRegions: { enabled: true },
      minimap: { enabled: false }, wordWrap: "on", fontSize: 12, scrollBeyondLastLine: false,
      renderOverviewRuler: false, unicodeHighlight: { ambiguousCharacters: false },
    });
    chg.diff.onDidUpdateDiff(() => {
      if (!chg.reveal) return;
      chg.reveal = false;
      const ch = chg.diff.getLineChanges() || [];
      if (ch.length) chg.diff.getModifiedEditor().revealLineInCenter(Math.max(1, ch[0].modifiedStartLineNumber || 1));
    });
  }
  chg.host.hidden = false;
  const lang = languageOf(path);
  const old = chg.models;
  chg.models = [M.editor.createModel(d.before || "", lang), M.editor.createModel(d.after || "", lang)];
  chg.reveal = true;
  chg.diff.setModel({ original: chg.models[0], modified: chg.models[1] });
  for (const m of old) m.dispose();
}

// ------------------------------------------------------------ 戻す・やり直し

async function revertChanges(paths) {
  const it = chg.cur;
  if (!it) return;
  const undo = !paths && it.reverted;
  const force = !undo && chg.conflicts.length > 0 && (!paths || paths.every((p) => chg.conflicts.includes(p)));
  const btn = $("ch-revert");
  btn.disabled = true;
  btn.classList.add("spin");
  $("ch-err").textContent = "";
  try {
    const res = await Core.call("changes.revert", { turn_id: it.turn_id, paths: paths || null, force, undo });
    chg.conflicts = force ? [] : res.conflicts || [];  // 上書きした分はもう印を外す
  } catch (e) { $("ch-err").textContent = e.message; }
  btn.classList.remove("spin");
  await reloadTurn(it.turn_id);
  if (chg.path) showChange(chg.path);
  afterRevert();
}

function afterRevert() {
  refreshFilesSoon();
  reloadOpenFile();
  if (state.current) decorateChanges(state.current, $("talk-list"));
}

function setupChanges() {
  $("ch-close").onclick = () => $("dlg-changes").close();
  $("ch-revert").onclick = () => revertChanges(null);
  $("dlg-changes").addEventListener("close", () => { chg.conflicts = []; chg.git = false; $("ch-revert").hidden = false; });
}

setupChanges();
