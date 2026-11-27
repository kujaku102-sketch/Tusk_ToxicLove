// 右画面のファイルの木。フォルダの開け閉め、その場で作る・改名・消す（消したものは ↶ で戻せる）、
// 全文検索（Aa）、git の印（押すと最後のコミットとの差分）、作った会話窓のアイコン（押すとその会話へ）。
"use strict";

const gitStatusMap = new Map();
let gitBranch = "";
let grepMode = false;
let grepTimer = null;
let grepHits = [];
let grepSeq = 0;  // 打ち直したら前の答えは捨てる（サーバー側も前の検索をやめる）
const tree = { closed: new Set(), editing: null };

// ------------------------------------------------------------ 読み込み

async function refreshGitStatus() {
  const badge = $("git-badge");
  if (!badge) return;
  try {
    const res = await Core.call("workspace.git_status", { workspace: state.wsName });
    gitStatusMap.clear();
    if (!res.is_repo) { badge.hidden = true; gitBranch = ""; return; }
    for (const e of res.entries || []) gitStatusMap.set(e.path, e.status);
    const n = (res.entries || []).length;
    gitBranch = (res.branch || "").split("...")[0];
    badge.replaceChildren(icon("branch"), el("span", null, gitBranch || "git"));
    if (n) badge.append(el("b", null, String(n)));
    badge.title = res.branch || "";
    badge.classList.toggle("dirty", n > 0);
    badge.hidden = false;
  } catch (_) {
    badge.hidden = true;
  }
}

async function refreshFiles() {
  try {
    const [res] = await Promise.all([
      Core.call("workspace.list", { workspace: state.wsName }),
      refreshGitStatus(),
    ]);
    state.files = res.files;
    state.dirs = res.dirs || [];
    state.origins = res.origins || {};
    state.wsRoot = res.root;
    loadClosed();
    $("ws-root").textContent = res.root.split(/[\\/]/).filter(Boolean).pop() || res.root;
    $("ws-root").title = res.root;
    if (!grepMode) renderFiles();
  } catch (e) {
    const li = el("li", "empty");
    li.append(icon("alert"));
    li.title = e.message;
    $("file-list").replaceChildren(li);
  }
}

let filesTimer = null;
function refreshFilesSoon() { clearTimeout(filesTimer); filesTimer = setTimeout(refreshFiles, 300); }

function closedKey() { return "treeClosed:" + (state.wsName || ""); }
function loadClosed() {
  try { tree.closed = new Set(JSON.parse(load(closedKey()) || "[]")); } catch (_) { tree.closed = new Set(); }
}
function saveClosed() { store(closedKey(), JSON.stringify([...tree.closed])); }

function markActiveFile() {
  if (grepMode) return;
  for (const li of $("file-list").querySelectorAll("li[data-path]")) {
    li.classList.toggle("active", li.dataset.kind === "file" && li.dataset.path === editor.path);
  }
}

// ------------------------------------------------------------ 木

function buildTree() {
  const root = { path: "", dirs: new Map(), files: [] };
  const dirOf = (p) => {
    let node = root;
    if (!p) return node;
    let acc = "";
    for (const part of p.split("/")) {
      acc = acc ? `${acc}/${part}` : part;
      if (!node.dirs.has(part)) node.dirs.set(part, { path: acc, name: part, dirs: new Map(), files: [] });
      node = node.dirs.get(part);
    }
    return node;
  };
  for (const d of state.dirs || []) dirOf(d);
  for (const f of state.files || []) {
    const cut = f.path.lastIndexOf("/");
    dirOf(cut >= 0 ? f.path.slice(0, cut) : "").files.push(f);
  }
  return root;
}

function renderFiles() {
  if (grepMode) { runGrep(); return; }
  const q = $("file-filter").value.trim().toLowerCase();
  const list = $("file-list");
  const rows = [];
  if (q) {
    // 絞り込み中は平らに並べる（どのフォルダかは薄い字で）
    for (const f of state.files.filter((x) => x.path.toLowerCase().includes(q))) rows.push(fileRow(f, 0, true));
  } else {
    const walk = (node, depth) => {
      if (tree.editing && tree.editing.parent === node.path) rows.push(inputRow(depth));
      for (const d of [...node.dirs.values()].sort((a, b) => a.name.localeCompare(b.name))) {
        rows.push(dirRow(d, depth));
        if (!tree.closed.has(d.path)) walk(d, depth + 1);
      }
      for (const f of node.files) rows.push(fileRow(f, depth, false));
    };
    walk(buildTree(), 0);
  }
  if (!rows.length) rows.push(el("li", "empty", "—"));
  list.replaceChildren(...rows);
  const inp = list.querySelector("input.tree-input");
  if (inp) { inp.focus(); inp.select(); }
}

function indent(li, depth, extra) { li.style.paddingLeft = `${8 + depth * 12 + (extra || 0)}px`; }

function actBtn(ic, title, fn, cls) {
  const b = document.createElement("button");
  b.type = "button";
  b.title = title;
  if (cls) b.className = cls;
  b.append(icon(ic));
  b.onclick = (e) => { e.stopPropagation(); fn(); };
  return b;
}

function dirRow(d, depth) {
  const open = !tree.closed.has(d.path);
  const li = el("li", "dir-row" + (open ? " open" : ""));
  li.dataset.path = d.path;
  li.dataset.kind = "dir";
  indent(li, depth);
  li.title = d.path;
  li.append(el("i", "caret"), icon("folder", "fic"), nameSpan(d.name, d.path));
  const acts = el("span", "f-acts");
  acts.append(
    actBtn("plus", "", () => startCreate(d.path, "file")),
    actBtn("folder", "", () => startCreate(d.path, "dir")),
    actBtn("pen", "", () => startRename(d.path)),
    actBtn("trash", "", () => removePath(d.path), "del"),
  );
  li.append(acts);
  li.onclick = () => {
    if (open) tree.closed.add(d.path); else tree.closed.delete(d.path);
    saveClosed();
    renderFiles();
  };
  return li;
}

function nameSpan(name, path) {
  if (tree.editing && tree.editing.rename === path) {
    const inp = treeInput(path, (v) => commitRename(path, v));
    return inp;
  }
  return el("span", "fname", name);
}

function fileRow(f, depth, flat) {
  const li = el("li", "file-row" + (f.path === editor.path ? " active" : ""));
  li.dataset.path = f.path;
  li.dataset.kind = "file";
  indent(li, flat ? 0 : depth, flat ? 0 : 14);
  li.title = `${f.path} · ${fmtSize(f.size)}`;
  const cut = f.path.lastIndexOf("/");
  if (tree.editing && tree.editing.rename === f.path) {
    li.append(nameSpan("", f.path));
  } else {
    const span = el("span", "fpath");
    if (flat && cut >= 0) span.append(el("span", "dir", f.path.slice(0, cut + 1)));
    span.append(document.createTextNode(f.path.slice(cut + 1)));
    li.append(span);
  }
  const gst = gitStatusMap.get(f.path);
  if (gst) {
    const g = el("button", "git-st" + (gst.includes("?") ? " untracked" : ""), gst);
    g.type = "button";
    g.onclick = (e) => { e.stopPropagation(); openGitChanges(f.path); };
    li.append(g);
  }
  const om = originMark(state.origins && state.origins[f.path]);
  if (om) li.append(om);
  const acts = el("span", "f-acts");
  acts.append(actBtn("pen", "", () => startRename(f.path)), actBtn("trash", "", () => removePath(f.path), "del"));
  li.append(acts);
  li.onclick = () => openFile(f.path);
  li.draggable = true;
  li.ondragstart = (e) => {
    e.dataTransfer.setData("application/x-ttl-file", JSON.stringify({ path: f.path, workspace: state.wsName }));
    e.dataTransfer.effectAllowed = "copy";
  };
  return li;
}

// 作った会話窓：そのルームのアイコン。押すとその会話を開く
function originMark(o) {
  if (!o || !o.room_id) return null;
  const r = roomOf(o.room_id);
  const name = r ? (r.kind === "private" ? charName(r.members[0]) : r.display_name) : o.room_id;
  const av = r ? roomAvatar(r, "xs") : avatar(o.speaker, charName(o.speaker), "xs");
  const b = el("button", "origin" + (r ? "" : " gone"));
  b.type = "button";
  b.title = name;
  b.append(av);
  b.onclick = (e) => { e.stopPropagation(); if (r) selectRoom(r.room_id); };
  return b;
}

// ------------------------------------------------------------ その場で作る・改名

function treeInput(initial, onCommit) {
  const inp = el("input", "tree-input");
  inp.value = initial;
  inp.spellcheck = false;
  let done = false;
  const finish = (ok) => {
    if (done || !inp.isConnected) return;  // 描き直しで外れた古い入力欄は何もしない
    done = true;
    tree.editing = null;
    const v = inp.value.trim();
    if (ok && v && v !== initial) onCommit(v);
    else renderFiles();
  };
  inp.onclick = (e) => e.stopPropagation();
  inp.onkeydown = (e) => {
    if (e.isComposing) return;
    if (e.key === "Enter") { e.preventDefault(); finish(true); }
    else if (e.key === "Escape") { e.preventDefault(); finish(false); }
  };
  inp.onblur = () => finish(true);
  // 拡張子の前までを選んでおく
  setTimeout(() => {
    const base = initial.lastIndexOf("/") + 1;
    const dot = initial.lastIndexOf(".");
    inp.setSelectionRange(base, dot > base ? dot : initial.length);
  }, 0);
  return inp;
}

function inputRow(depth) {
  const ed = tree.editing;
  const li = el("li", "file-row new");
  indent(li, depth, 14);
  li.append(icon(ed.kind === "dir" ? "folder" : "plus", "fic"), treeInput("", (v) => commitCreate(ed, v)));
  return li;
}

function startCreate(parent, kind) {
  if (grepMode) $("btn-grep").click();
  $("file-filter").value = "";
  if (parent) { tree.closed.delete(parent); saveClosed(); }
  tree.editing = { parent: parent || "", kind };
  renderFiles();
}

function startRename(path) {
  tree.editing = { rename: path };
  renderFiles();
}

async function commitCreate(ed, name) {
  const path = ed.parent ? `${ed.parent}/${name}` : name;
  try {
    if (ed.kind === "dir") {
      await Core.call("workspace.mkdir", { workspace: state.wsName, path });
      await refreshFiles();
    } else {
      const res = await Core.call("workspace.create", { workspace: state.wsName, room_id: state.current, path, text: "" });
      await refreshFiles();
      await openFile(res.path);
    }
  } catch (e) { setFileState("error", e.message); renderFiles(); }
}

async function commitRename(oldPath, newPath) {
  try {
    const res = await Core.call("workspace.rename", { workspace: state.wsName, old_path: oldPath, new_path: newPath });
    for (const t of editor.tabList()) {
      if ((t.ws || null) !== (state.wsName || null)) continue;
      if (t.path === res.old_path) editor.renameTab(t.path, res.new_path, t.ws);
      else if (t.path.startsWith(res.old_path + "/")) editor.renameTab(t.path, res.new_path + t.path.slice(res.old_path.length), t.ws);
    }
    await refreshFiles();
  } catch (e) { setFileState("error", e.message); renderFiles(); }
}

// ------------------------------------------------------------ 消す（ゴミ箱へ。↶ で戻す）

let undoTimer = null;
async function removePath(path) {
  try {
    const res = await Core.call("workspace.delete", { workspace: state.wsName, path });
    for (const t of editor.tabList()) {
      if ((t.ws || null) !== (state.wsName || null) || editor.isDirty(t.key)) continue;  // 書きかけは残す（保存すれば作り直せる）
      if (t.path === path || t.path.startsWith(path + "/")) editor.closeTab(t.key);
    }
    if (editor.path == null) hideViewer();
    await refreshFiles();
    showUndo(res);
  } catch (e) { setFileState("error", e.message); }
}

function showUndo(res) {
  const b = $("files-undo");
  clearTimeout(undoTimer);
  b.replaceChildren(icon("undo"), el("span", null, res.path.split("/").pop()));
  b.title = res.path;
  b.hidden = false;
  b.onclick = async () => {
    b.hidden = true;
    try {
      await Core.call("workspace.restore", { trash_id: res.trash_id, workspace: state.wsName });
      await refreshFiles();
    } catch (e) { setFileState("error", e.message); }
  };
  undoTimer = setTimeout(() => { b.hidden = true; }, 10000);
}

// ------------------------------------------------------------ 全文検索

async function runGrep() {
  const q = grepMode ? $("file-filter").value.trim() : "";
  const list = $("file-list");
  const seq = ++grepSeq;
  const btn = $("btn-grep");
  if (!q) {
    grepHits = [];
    btn.classList.remove("spin");
    if (grepMode) list.replaceChildren(el("li", "empty", "—"));
    Core.call("workspace.search", { workspace: state.wsName, query: "" }).catch(() => {});  // 走っている検索をやめさせる
    return;
  }
  btn.classList.add("spin");
  try {
    const res = await Core.call("workspace.search", { workspace: state.wsName, query: q, limit: 120 });
    if (seq !== grepSeq) return;
    btn.classList.remove("spin");
    if (res.cancelled) return;
    if (!grepMode || $("file-filter").value.trim() !== q) return;
    grepHits = res.hits || [];
    if (!grepHits.length) {
      list.replaceChildren(el("li", "empty", "0"));
      return;
    }
    const head = el("li", "grep-head");
    head.append(el("span", "grow", `${grepHits.length}${res.truncated ? "+" : ""}`),
      actBtn("pin", "", () => attachGrep(q, grepHits, res.truncated)));
    list.replaceChildren(head, ...grepHits.map((h) => {
      const li = el("li", "grep-hit");
      li.title = `${h.path}:${h.line}\n${h.text}`;
      li.append(el("span", "grep-meta", `${h.path}:${h.line}`), el("span", "grep-line", h.text));
      li.onclick = () => openFile(h.path, { start_line: h.line, end_line: h.line });
      return li;
    }));
  } catch (e) {
    if (seq !== grepSeq) return;
    btn.classList.remove("spin");
    list.replaceChildren(el("li", "empty", e.message));
  }
}

function setGrep(on, query) {
  grepMode = on;
  $("btn-grep").classList.toggle("on", grepMode);
  if (query != null) $("file-filter").value = query;
  if (grepMode) runGrep();
  else { clearTimeout(grepTimer); if (grepSeq) runGrep(); renderFiles(); }
}

// ------------------------------------------------------------ つなぐ

function setupFiles() {
  $("btn-files").onclick = refreshFiles;
  $("btn-new-file").onclick = () => startCreate("", "file");
  $("btn-new-dir").onclick = () => startCreate("", "dir");
  $("git-badge").onclick = () => openGitChanges(null);
  $("btn-grep").onclick = () => setGrep(!grepMode);
  $("file-filter").oninput = () => {
    if (grepMode) {
      clearTimeout(grepTimer);
      grepTimer = setTimeout(runGrep, 250);
    } else {
      renderFiles();
    }
  };
}
