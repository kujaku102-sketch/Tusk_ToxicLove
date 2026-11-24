// 右画面：アーティファクト（複数タブ・CRUD・Grep・Git状態）、表面ログ、コンソール出力。
// トーク画面の色は使わない（docs/spec/09）。
"use strict";

const editor = new ArtifactEditor($("editor"), $("editor-note"));
const gitStatusMap = new Map();
let grepMode = false;
let grepTimer = null;
let grepHits = [];
const consoleLog = [];

// ------------------------------------------------------------ ファイル・タブ・Grep・Git

let fstateTimer = null;
function setFileState(kind, detail) {
  const f = $("file-state");
  clearTimeout(fstateTimer);
  f.className = "fstate" + (kind ? " " + kind : "");
  f.replaceChildren();
  const ic = { saved: "check", reloaded: "refresh", error: "alert" }[kind];
  if (ic) f.append(icon(ic));
  f.title = detail || "";
  if (kind === "saved" || kind === "reloaded") fstateTimer = setTimeout(() => setFileState(editor.isDirty() ? "dirty" : ""), 1800);
}

function renderEditorTabs() {
  const bar = $("editor-tabs");
  if (!bar) return;
  const tabs = editor.tabList();
  bar.hidden = tabs.length === 0;
  if (!tabs.length) { bar.replaceChildren(); return; }
  bar.replaceChildren(...tabs.map((t) => {
    const item = el("div", "etab" + (t.active ? " active" : "") + (t.dirty ? " dirty" : ""));
    item.title = t.path;
    const base = t.path.split("/").pop() || t.path;
    const name = el("span", "ename", base);
    const x = el("button", "ex", "×");
    x.type = "button";
    x.title = "タブを閉じる";
    x.onclick = async (e) => {
      e.stopPropagation();
      if (editor.isDirty(t.key)) {
        editor.switchTab(t.key);
        state.fileWs = t.ws || state.wsName;
        const ans = await askUnsaved(t.path);
        if (ans === "cancel") return;
        if (ans === "save" && !(await save())) return;
      }
      editor.closeTab(t.key);
      if (editor.path == null) hideViewer();
    };
    item.onclick = () => {
      hideViewer();
      state.fileWs = t.ws || state.wsName;
      editor.switchTab(t.key);
      if (state.preview && isMarkdown(editor.path)) showMarkdown();
    };
    item.append(name, x);
    return item;
  }));
}

function onEditorChange() {
  const open = editor.path != null;
  if (open) state.fileWs = editor.ws || state.fileWs || state.wsName;
  $("btn-preview").hidden = !open || !isMarkdown(editor.path);
  if (state.preview && open && isMarkdown(editor.path)) renderMarkdownSoon();
  $("btn-save").disabled = !open;
  $("btn-mention").disabled = !open;
  $("file-name").textContent = open ? editor.path : "";
  $("file-name").title = open ? editor.path : "";
  const st = $("file-state").classList;
  if (open && editor.isDirty()) setFileState("dirty");
  else if (st.contains("dirty") || !open) setFileState("");
  renderEditorTabs();
  if (!grepMode) {
    for (const li of $("file-list").children) li.classList.toggle("active", li.dataset.path === editor.path);
  }
}

async function refreshGitStatus() {
  const badge = $("git-badge");
  if (!badge) return;
  try {
    const res = await Core.call("workspace.git_status", { workspace: state.wsName });
    gitStatusMap.clear();
    if (!res.is_repo) { badge.hidden = true; return; }
    for (const e of res.entries || []) gitStatusMap.set(e.path, e.status);
    const n = (res.entries || []).length;
    const br = (res.branch || "").split("...")[0];
    badge.textContent = n ? `${br || "git"} *${n}` : (br || "git");
    badge.title = n ? `未コミット ${n} 件（${res.branch}）` : `クリーン（${res.branch}）`;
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
    state.wsRoot = res.root;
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

async function runGrep() {
  const q = $("file-filter").value.trim();
  const list = $("file-list");
  if (!q) {
    grepHits = [];
    list.replaceChildren(el("li", "empty", "検索語を入力"));
    return;
  }
  try {
    const res = await Core.call("workspace.search", { workspace: state.wsName, query: q, limit: 120 });
    grepHits = res.hits || [];
    if (!grepHits.length) {
      list.replaceChildren(el("li", "empty", "該当なし"));
      return;
    }
    list.replaceChildren(...grepHits.map((h) => {
      const li = el("li", "grep-hit");
      li.title = `${h.path}:${h.line}\n${h.text}`;
      li.append(el("span", "grep-meta", `${h.path}:${h.line}`), el("span", "grep-line", h.text));
      li.onclick = () => openFile(h.path, { start_line: h.line, end_line: h.line });
      return li;
    }));
  } catch (e) {
    list.replaceChildren(el("li", "empty", e.message));
  }
}

function renderFiles() {
  if (grepMode) { runGrep(); return; }
  const q = $("file-filter").value.trim().toLowerCase();
  const list = $("file-list");
  const hits = state.files.filter((f) => !q || f.path.toLowerCase().includes(q));
  if (!hits.length) {
    list.replaceChildren(el("li", "empty", "—"));
    return;
  }
  list.replaceChildren(...hits.map((f) => {
    const li = el("li", f.path === editor.path ? "active" : "");
    li.dataset.path = f.path;
    li.title = `${f.path} · ${fmtSize(f.size)}`;
    const span = el("span", "fpath");
    const cut = f.path.lastIndexOf("/");
    if (cut >= 0) span.append(el("span", "dir", f.path.slice(0, cut + 1)));
    span.append(document.createTextNode(f.path.slice(cut + 1)));
    li.append(span);

    const gst = gitStatusMap.get(f.path);
    if (gst) {
      const badge = el("span", "git-st" + (gst.includes("?") ? " untracked" : ""), gst);
      li.append(badge);
    }

    const acts = el("span", "f-acts");
    const btnRen = document.createElement("button");
    btnRen.type = "button";
    btnRen.title = "名前変更 / 移動";
    btnRen.append(icon("pen"));
    btnRen.onclick = async (e) => {
      e.stopPropagation();
      const next = window.prompt("新しいパス（ワークスペース相対）:", f.path);
      if (!next || next.trim() === f.path) return;
      try {
        const res = await Core.call("workspace.rename", {
          workspace: state.wsName, old_path: f.path, new_path: next.trim(),
        });
        editor.renameTab(f.path, res.new_path, state.wsName);
        await refreshFiles();
      } catch (err) { setFileState("error", err.message); }
    };
    const btnDel = document.createElement("button");
    btnDel.type = "button";
    btnDel.className = "del";
    btnDel.title = "削除";
    btnDel.append(icon("trash"));
    btnDel.onclick = async (e) => {
      e.stopPropagation();
      if (!window.confirm(`「${f.path}」を削除しますか？`)) return;
      try {
        await Core.call("workspace.delete", { workspace: state.wsName, path: f.path });
        if (editor.hasTab(f.path, state.wsName)) editor.closeTab(`${state.wsName || ""}::${f.path}`);
        await refreshFiles();
      } catch (err) { setFileState("error", err.message); }
    };
    acts.append(btnRen, btnDel);
    li.append(acts);

    li.onclick = () => openFile(f.path);
    li.draggable = true;
    li.ondragstart = (e) => {
      e.dataTransfer.setData("application/x-ttl-file", JSON.stringify({ path: f.path, workspace: state.wsName }));
      e.dataTransfer.effectAllowed = "copy";
    };
    return li;
  }));
}

function showSide(tab) {
  $("app").classList.remove("no-side");
  store("side", "1");
  if (typeof ensureSideReady === "function") ensureSideReady();
  if (tab) switchTab(tab);
}

async function openFile(path, range, ws) {
  showSide("artifact");
  ws = ws || state.wsName;
  // 既にタブで開いていれば未保存でもそのまま瞬時に切替（docs/IDE_BACKLOG_AND_PERF.md §2.3）
  if (editor.hasTab(path, ws)) {
    hideViewer();
    state.fileWs = ws;
    editor.switchTab(`${ws || ""}::${path}`);
    if (state.preview && isMarkdown(path)) showMarkdown();
  } else {
    let res;
    try { res = await Core.call("workspace.read", { path, workspace: ws }); }
    catch (e) { setFileState("error", e.message); return; }
    state.fileWs = ws;
    if (res.reason === "image") {
      showImage(res.path, res.data_url);
      $("file-name").textContent = res.path;
      $("file-name").title = `${res.path} · ${fmtSize(res.size)}`;
      return;
    }
    if (res.text == null) {
      hideViewer();
      editor.close(res.reason === "binary" ? "バイナリ" : "大きすぎる");
      $("file-name").textContent = path;
      return;
    }
    hideViewer();
    editor.open(res.path, res.text, ws);
    setFileState("");
    if (state.preview && isMarkdown(res.path)) showMarkdown();
  }
  if (range && range.start_line) editor.reveal(range.start_line, range.end_line);
  else editor.focus();
}

async function save() {
  if (editor.path == null) return false;
  try {
    const res = await Core.call("workspace.write", {
      path: editor.path, text: editor.value(), workspace: editor.ws || state.fileWs || state.wsName,
    });
    editor.markClean();
    setFileState("saved");
    if (res.created) refreshFiles();
    else refreshGitStatus();
    return true;
  } catch (e) {
    setFileState("error", e.message);
    return false;
  }
}

async function reloadOpenFile() {
  if (editor.path == null || editor.isDirty()) return;
  try {
    const res = await Core.call("workspace.read", { path: editor.path, workspace: editor.ws || state.fileWs || state.wsName });
    if (res.text != null && res.text !== editor.value()) { editor.replace(res.text); setFileState("reloaded"); }
  } catch (_) {}
}

function switchTab(name) {
  for (const b of document.querySelectorAll(".tab")) b.classList.toggle("active", b.dataset.tab === name);
  for (const t of document.querySelectorAll(".side-tools")) t.hidden = t.dataset.for !== name;
  $("pane-artifact").hidden = name !== "artifact";
  $("pane-surface").hidden = name !== "surface";
  const pc = $("pane-console");
  if (pc) pc.hidden = name !== "console";
  store("tab", name);
  if (name === "surface") renderSurface();
  if (name === "console") renderConsole();
}

// ------------------------------------------------------------ 表面ログ（docs/spec/05）

const surfaceLog = [];

function onlyRoom() { return $("only-room").classList.contains("on"); }
function surfaceVisible(d) { return !onlyRoom() || !d.room_id || d.room_id === state.current; }

function pushSurface(ev, d) {
  surfaceLog.push({ ev, d });
  if (surfaceLog.length > 500) surfaceLog.shift();
  if ($("pane-surface").hidden || !surfaceVisible(d)) return;
  const list = $("surface-list");
  const stick = list.scrollHeight - list.scrollTop - list.clientHeight < 40;
  list.append(surfaceRow(ev, d));
  if (stick) list.scrollTop = list.scrollHeight;
}

function surfaceRow(ev, d) {
  const kind = ev === "speech.chunk" ? "speech" : ev.startsWith("turn.") ? "turn"
    : ev === "surface.cancel" ? "cancel" : "other";
  const row = el("div", "rec " + kind);
  const meta = el("div", "meta");
  const ts = d.ts ? new Date(d.ts * 1000).toLocaleTimeString() : new Date().toLocaleTimeString();
  meta.append(el("span", null, `${d.seq != null ? "#" + d.seq + " " : ""}${ts} `), el("span", "type", ev));
  if (d.speaker) meta.append(el("span", null, ` ${d.speaker_name || charName(d.speaker)}`));
  if (d.room_id) meta.append(el("span", null, ` @${d.room_id}`));
  if (ev === "turn.end") meta.append(el("span", null, ` reason=${d.reason}`));
  row.append(meta);
  if (ev === "speech.chunk") {
    row.append(el("div", "line", d.text + (d.breath_after ? "  ⏎" : "")));
    row.append(el("div", "meta", `mode=${d.mode}${d.emotion_tag ? " tag=" + d.emotion_tag : ""}${d.is_final ? " final" : ""}`));
    const emo = el("div", "emo");
    for (const k of ["joy", "anger", "sorrow", "fun"]) {
      const v = (d.voice_emotion || {})[k] || 0;
      const bar = el("div", "bar k-" + k);
      const fill = document.createElement("i");
      fill.style.width = `${Math.round(v * 100)}%`;
      bar.append(fill);
      emo.append(el("span", null, k), bar, el("span", null, v.toFixed(2)));
    }
    row.append(emo);
  } else if (ev === "notice") {
    row.append(el("div", "line", d.line));
  } else if (!ev.startsWith("turn.") && ev !== "surface.cancel") {
    row.append(el("div", "line", JSON.stringify(d)));
  }
  return row;
}

function renderSurface() {
  if ($("pane-surface").hidden) return;
  const list = $("surface-list");
  list.replaceChildren(...surfaceLog.filter((x) => surfaceVisible(x.d)).map((x) => surfaceRow(x.ev, x.d)));
  list.scrollTop = list.scrollHeight;
}

// ------------------------------------------------------------ コンソール出力（docs/IDE_BACKLOG_AND_PERF.md §2.4）

function consoleRow(d) {
  const box = el("div", "console-entry");
  const head = el("div", "console-head");
  const ts = d.ts ? new Date(d.ts * 1000).toLocaleTimeString() : new Date().toLocaleTimeString();
  const who = d.source === "agent" ? (d.speaker_name || d.speaker || "agent") : "you";
  const rc = el("span", "rc" + (d.exit_code ? " err" : ""), `exit=${d.exit_code}`);
  head.append(el("span", null, ts), el("span", "who", who), el("span", null, `$ ${d.command}`), rc);
  box.append(head);
  if (d.stdout) box.append(el("pre", "console-out", d.stdout));
  if (d.stderr) box.append(el("pre", "console-err", d.stderr));
  return box;
}

function pushConsole(d) {
  consoleLog.push(d);
  if (consoleLog.length > 100) consoleLog.shift();
  const pane = $("pane-console");
  if (!pane || pane.hidden) return;
  const list = $("console-list");
  list.append(consoleRow(d));
  list.scrollTop = list.scrollHeight;
}

function renderConsole() {
  const pane = $("pane-console");
  if (!pane || pane.hidden) return;
  const list = $("console-list");
  list.replaceChildren(...consoleLog.map(consoleRow));
  list.scrollTop = list.scrollHeight;
}

// ------------------------------------------------------------ 幅・開け閉め（覚えておく）

function setupSide() {
  const sp = $("splitter");
  const saved = Number(load("sideW"));
  if (saved) document.documentElement.style.setProperty("--side-w", `${saved}px`);
  sp.addEventListener("pointerdown", (e) => {
    sp.setPointerCapture(e.pointerId);
    sp.classList.add("drag");
    const move = (ev) => {
      const w = Math.min(Math.max(window.innerWidth - ev.clientX, 300), window.innerWidth - 520);
      document.documentElement.style.setProperty("--side-w", `${w}px`);
      store("sideW", String(Math.round(w)));
    };
    const up = () => { sp.classList.remove("drag"); sp.removeEventListener("pointermove", move); sp.removeEventListener("pointerup", up); };
    sp.addEventListener("pointermove", move);
    sp.addEventListener("pointerup", up);
  });
  if (load("side") === "0") $("app").classList.add("no-side");
  if (load("tree") === "0") $("side").classList.add("no-tree");
  const savedTab = load("tab");
  switchTab(["artifact", "surface", "console"].includes(savedTab) ? savedTab : "artifact");

  $("btn-side").onclick = () => {
    const hide = !$("app").classList.contains("no-side");
    $("app").classList.toggle("no-side", hide);
    store("side", hide ? "0" : "1");
    if (!hide && typeof ensureSideReady === "function") ensureSideReady();
  };
  $("btn-tree").onclick = () => {
    const hide = !$("side").classList.contains("no-tree");
    $("side").classList.toggle("no-tree", hide);
    store("tree", hide ? "0" : "1");
  };
  for (const b of document.querySelectorAll(".tab")) b.onclick = () => switchTab(b.dataset.tab);
  $("btn-mention").onclick = mention;
  $("btn-save").onclick = save;
  $("btn-files").onclick = refreshFiles;
  $("btn-new-file").onclick = async () => {
    const p = window.prompt("新規ファイルのパス（例: notes/memo.md）:");
    if (!p || !p.trim()) return;
    try {
      const res = await Core.call("workspace.create", { workspace: state.wsName, path: p.trim(), text: "" });
      await refreshFiles();
      await openFile(res.path);
    } catch (e) { setFileState("error", e.message); }
  };
  $("btn-new-dir").onclick = async () => {
    const p = window.prompt("新規フォルダのパス（例: docs/drafts）:");
    if (!p || !p.trim()) return;
    try {
      await Core.call("workspace.mkdir", { workspace: state.wsName, path: p.trim() });
      await refreshFiles();
    } catch (e) { setFileState("error", e.message); }
  };
  $("btn-grep").onclick = () => {
    grepMode = !grepMode;
    $("btn-grep").classList.toggle("on", grepMode);
    $("file-filter").placeholder = grepMode ? "全文検索（Grep）…" : "ファイル名";
    if (grepMode) runGrep();
    else renderFiles();
  };
  $("file-filter").oninput = () => {
    if (grepMode) {
      clearTimeout(grepTimer);
      grepTimer = setTimeout(runGrep, 250);
    } else {
      renderFiles();
    }
  };
  $("only-room").onclick = () => { $("only-room").classList.toggle("on"); renderSurface(); };
  $("btn-clear").onclick = () => { surfaceLog.length = 0; renderSurface(); };
  if ($("btn-console-clear")) {
    $("btn-console-clear").onclick = () => { consoleLog.length = 0; renderConsole(); };
  }
  if ($("console-form")) {
    $("console-form").onsubmit = async (e) => {
      e.preventDefault();
      const inp = $("console-cmd");
      const cmd = (inp.value || "").trim();
      if (!cmd) return;
      inp.disabled = true;
      try {
        await Core.call("workspace.exec", { workspace: state.wsName, room_id: state.current, command: cmd });
        inp.value = "";
      } catch (err) {
        pushConsole({ source: "user", command: cmd, exit_code: 1, stdout: "", stderr: err.message, ts: Date.now() / 1000 });
      } finally {
        inp.disabled = false;
        inp.focus();
      }
    };
  }

  editor.onChange = onEditorChange;
  editor.onMention = mention;
  editor.onSave = save;
  const pin = $("float-pin");
  editor.onSelect = (a) => {
    pin.hidden = !a;
    if (a) { pin.style.left = `${a.x}px`; pin.style.top = `${a.y}px`; }
  };
  pin.onmousedown = (e) => e.preventDefault();
  pin.onclick = () => { mention(); pin.hidden = true; };
  $("btn-preview").onclick = () => {
    state.preview = !state.preview;
    store("preview", state.preview ? "1" : "0");
    if (state.preview) showMarkdown(); else hideViewer();
  };
  state.preview = load("preview") === "1";
}

// ------------------------------------------------------------ プレビュー（画像・Markdown）

function isMarkdown(path) { return /\.(md|markdown)$/i.test(path || ""); }

function hideViewer() {
  $("viewer").hidden = true;
  $("viewer").replaceChildren();
  $("btn-preview").classList.remove("on");
}

function showImage(path, dataUrl) {
  const v = $("viewer");
  const img = document.createElement("img");
  img.src = dataUrl;
  img.alt = path;
  img.onclick = () => v.classList.toggle("actual");
  v.className = "viewer image";
  v.replaceChildren(img);
  v.hidden = false;
  $("btn-preview").hidden = true;
}

function showMarkdown() {
  if (!isMarkdown(editor.path)) return;
  const v = $("viewer");
  v.className = "viewer md";
  const dir = editor.path.includes("/") ? editor.path.slice(0, editor.path.lastIndexOf("/") + 1) : "";
  v.replaceChildren(renderMarkdown(editor.value(), (href) => openFile(joinPath(dir, href), null, editor.ws || state.fileWs)));
  v.hidden = false;
  $("btn-preview").classList.add("on");
}

let mdTimer = null;
function renderMarkdownSoon() {
  clearTimeout(mdTimer);
  mdTimer = setTimeout(() => { if (state.preview && isMarkdown(editor.path)) showMarkdown(); }, 180);
}
