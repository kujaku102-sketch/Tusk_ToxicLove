// 記憶のぶつかり（別の端末と両方で変わった記憶ファイル、docs/spec/04 §4.4）を見て直す画面。
// 合流は裏で済んでいる。ここでは 手元／向こう／合流のまま／手で直す を選んで、その中身で commit するだけ。
// 色で見分ける：手元＝青、向こう＝灰、合流＝ピンク（トーク画面に左右されない固定色）。
"use strict";

const mg = {
  list: [],          // [{character_id, path, at, how}]
  cur: null,         // 開いているぶつかり（memory.conflict の中身 + character_id）
  pick: "merged",    // 下の欄に入れた版
  diff: null,        // Monaco の差分エディタ（無ければ null）
  result: null,      // Monaco の結果エディタ（無ければ textarea）
  models: [],
  filling: false,
};

async function refreshMerge() {
  try { mg.list = await Core.call("memory.conflicts"); } catch (_) { mg.list = []; }
  $("btn-merge").hidden = !mg.list.length;
  $("merge-count").textContent = mg.list.length > 1 ? String(mg.list.length) : "";
  if ($("dlg-merge").open) {
    if (!mg.list.length) { $("dlg-merge").close(); return; }
    renderMergeList();
    if (!mg.cur || !mg.list.some((x) => sameConflict(x, mg.cur))) openConflict(mg.list[0]);
  }
}

function sameConflict(a, b) { return a.character_id === b.character_id && a.path === b.path; }

function baseName(p) { return String(p).split("/").pop(); }

async function openMerge() {
  if (!mg.list.length) return;
  $("dlg-merge").showModal();
  renderMergeList();
  await openConflict(mg.list[0]);
}

function renderMergeList() {
  $("mg-list").replaceChildren(...mg.list.map((x) => {
    const li = el("li", "mg-item" + (mg.cur && sameConflict(x, mg.cur) ? " on" : ""));
    li.title = `${charName(x.character_id)} · ${x.path}`;
    li.append(avatar(x.character_id, charName(x.character_id), "xs"), el("span", "mg-name", baseName(x.path)));
    li.onclick = () => openConflict(x);
    return li;
  }));
}

async function openConflict(x) {
  $("mg-err").textContent = "";
  let one;
  try { one = await Core.call("memory.conflict", { character_id: x.character_id, path: x.path }); }
  catch (e) { $("mg-err").textContent = e.message; return; }
  mg.cur = { ...one, character_id: x.character_id };
  renderMergeList();
  $("mg-path").textContent = x.path;
  $("mg-path").title = `${charName(x.character_id)} · ${x.path}`;
  // 合流のあとで手元がまた変わっていたら「今のファイル」も選べる（既定もそれ）
  $("dlg-merge").querySelector('[data-pick="current"]').hidden = !one.changed;
  for (const k of ["ours", "theirs"]) $("dlg-merge").querySelector(`[data-pick="${k}"]`).disabled = one[k] == null;
  showDiff(one.ours || "", one.theirs || "", x.path);
  setPick(one.changed ? "current" : "merged");
}

function versionText(pick) {
  const c = mg.cur;
  return (pick === "current" ? c.current : c[pick]) || "";
}

function setPick(pick) {
  mg.pick = pick;
  for (const b of document.querySelectorAll(".mg-pick")) b.classList.toggle("on", b.dataset.pick === pick);
  $("dlg-merge").dataset.pick = pick;
  setResult(versionText(pick));
  syncEdited();
}

function resultText() { return mg.result && mg.result.getValue ? mg.result.getValue() : mg.result.value; }

function syncEdited() {
  const edited = !!mg.cur && resultText() !== versionText(mg.pick);
  $("mg-edited").hidden = !edited;
  for (const b of document.querySelectorAll(".mg-pick")) b.classList.toggle("on", !edited && b.dataset.pick === mg.pick);
}

// ------------------------------------------------------------ 差分と結果の欄（Monaco が無ければ素の表示）

function ensureMergeEditors() {
  if (mg.result) return;
  const M = editor.kind === "monaco" ? editor.monaco : null;
  if (M) {
    mg.diff = M.editor.createDiffEditor($("mg-diff"), {
      readOnly: true, originalEditable: false, automaticLayout: true, renderSideBySide: true,
      useInlineViewWhenSpaceIsLimited: false, hideUnchangedRegions: { enabled: true },
      minimap: { enabled: false }, wordWrap: "on", fontSize: 12, scrollBeyondLastLine: false,
      renderOverviewRuler: false, unicodeHighlight: { ambiguousCharacters: false },
    });
    mg.result = M.editor.create($("mg-result"), {
      value: "", language: "plaintext", automaticLayout: true, minimap: { enabled: false }, wordWrap: "on",
      fontSize: 12, scrollBeyondLastLine: false, unicodeHighlight: { ambiguousCharacters: false },
    });
    mg.result.onDidChangeModelContent(() => { if (!mg.filling) syncEdited(); });
    // 開いたら最初の違うところへ
    mg.diff.onDidUpdateDiff(() => {
      if (!mg.reveal) return;
      mg.reveal = false;
      const ch = mg.diff.getLineChanges() || [];
      if (!ch.length) return;
      const ln = Math.max(1, ch[0].originalStartLineNumber || ch[0].modifiedStartLineNumber);
      mg.diff.getOriginalEditor().revealLineInCenter(ln);
      mg.result.revealLineInCenter(Math.max(1, ch[0].modifiedStartLineNumber || ln));
    });
  } else {
    mg.result = el("textarea", "mg-text");
    mg.result.spellcheck = false;
    mg.result.addEventListener("input", syncEdited);
    $("mg-result").replaceChildren(mg.result);
  }
}

function showDiff(ours, theirs, path) {
  ensureMergeEditors();
  if (mg.diff) {
    const M = editor.monaco;
    const lang = languageOf(path);
    const old = mg.models;
    mg.models = [M.editor.createModel(ours, lang), M.editor.createModel(theirs, lang)];
    mg.reveal = true;
    mg.diff.setModel({ original: mg.models[0], modified: mg.models[1] });
    for (const m of old) m.dispose();  // 新しい方を付けてから捨てる（先に捨てると Monaco が怒る）
    M.editor.setModelLanguage(mg.result.getModel(), lang);
    return;
  }
  $("mg-diff").replaceChildren(lineDiff(ours, theirs));
}

function setResult(text) {
  mg.filling = true;
  if (mg.result.setValue) mg.result.setValue(text); else mg.result.value = text;
  mg.filling = false;
}

// Monaco が無い時の行の差分：共通の行は薄く、手元だけ＝青、向こうだけ＝灰
function lineDiff(a, b) {
  const A = a.split("\n"), B = b.split("\n");
  const n = A.length, m = B.length;
  const box = el("div", "mg-lines");
  if (n * m > 4e6) { box.append(el("div", "ln", "…")); return box; }
  const L = Array.from({ length: n + 1 }, () => new Uint32Array(m + 1));
  for (let i = n - 1; i >= 0; i--) for (let j = m - 1; j >= 0; j--) L[i][j] = A[i] === B[j] ? L[i + 1][j + 1] + 1 : Math.max(L[i + 1][j], L[i][j + 1]);
  let i = 0, j = 0;
  const row = (cls, t) => box.append(el("div", "ln " + cls, t || " "));
  while (i < n || j < m) {
    if (i < n && j < m && A[i] === B[j]) { row("same", A[i]); i++; j++; }
    else if (j >= m || (i < n && L[i + 1][j] >= L[i][j + 1])) { row("ours", A[i]); i++; }
    else { row("theirs", B[j]); j++; }
  }
  return box;
}

// ------------------------------------------------------------ 決める

async function applyMerge() {
  const c = mg.cur;
  if (!c) return;
  const text = resultText();
  const args = { character_id: c.character_id, path: c.path };
  if (text === versionText(mg.pick)) args.pick = mg.pick; else args.text = text;
  const ok = $("mg-ok");
  ok.disabled = true;
  ok.classList.add("spin");
  try {
    await Core.call("memory.resolve", args);
    mg.cur = null;
    await refreshMerge();
  } catch (e) { $("mg-err").textContent = e.message; }
  ok.disabled = false;
  ok.classList.remove("spin");
}

async function acceptAllMerged() {
  const b = $("mg-all");
  b.classList.add("spin");
  try {
    for (const x of [...mg.list]) await Core.call("memory.resolve", { character_id: x.character_id, path: x.path, pick: "current" });
  } catch (e) { $("mg-err").textContent = e.message; }
  b.classList.remove("spin");
  mg.cur = null;
  await refreshMerge();
}

function setupMerge() {
  $("btn-merge").onclick = openMerge;
  $("mg-close").onclick = () => $("dlg-merge").close();
  $("mg-ok").onclick = applyMerge;
  $("mg-all").onclick = acceptAllMerged;
  for (const b of document.querySelectorAll(".mg-pick")) b.onclick = () => setPick(b.dataset.pick);
}

setupMerge();
