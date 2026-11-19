// 右画面：アーティファクト（ワークスペースのファイル＋Monaco）と表面ログ。トーク画面の色は使わない（docs/spec/09）。
"use strict";

const editor = new ArtifactEditor($("editor"), $("editor-note"));

// ------------------------------------------------------------ ファイル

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

function onEditorChange() {
  const open = editor.path != null;
  $("btn-preview").hidden = !open || !isMarkdown(editor.path);
  if (state.preview && open && isMarkdown(editor.path)) renderMarkdownSoon();
  $("btn-save").disabled = !open;
  $("btn-mention").disabled = !open;
  $("file-name").textContent = open ? editor.path : "";
  $("file-name").title = open ? editor.path : "";
  const st = $("file-state").classList;
  if (open && editor.isDirty()) setFileState("dirty");
  else if (st.contains("dirty") || !open) setFileState("");
  for (const li of $("file-list").children) li.classList.toggle("active", li.dataset.path === editor.path);
}

async function refreshFiles() {
  try {
    const res = await Core.call("workspace.list", { workspace: state.wsName });
    state.files = res.files;
    state.wsRoot = res.root;
    $("ws-root").textContent = res.root.split(/[\\/]/).filter(Boolean).pop() || res.root;
    $("ws-root").title = res.root;
    renderFiles();
  } catch (e) {
    const li = el("li", "empty");
    li.append(icon("alert"));
    li.title = e.message;
    $("file-list").replaceChildren(li);
  }
}

let filesTimer = null;
function refreshFilesSoon() { clearTimeout(filesTimer); filesTimer = setTimeout(refreshFiles, 300); }

function renderFiles() {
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
    const cut = f.path.lastIndexOf("/");
    if (cut >= 0) li.append(el("span", "dir", f.path.slice(0, cut + 1)));
    li.append(document.createTextNode(f.path.slice(cut + 1)));
    li.onclick = () => openFile(f.path);
    // 入力欄へ落とすとファイルとして添付（中身はキャラが read_artifact で読む）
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
  if (tab) switchTab(tab);
}

async function openFile(path, range, ws) {
  showSide("artifact");
  ws = ws || state.wsName;
  if (editor.path !== path || state.fileWs !== ws) {
    if (editor.isDirty()) {
      const answer = await askUnsaved(editor.path);
      if (answer === "cancel") return;
      if (answer === "save" && !(await save())) return;
    }
    let res;
    try { res = await Core.call("workspace.read", { path, workspace: ws }); }
    catch (e) { setFileState("error", e.message); return; }
    state.fileWs = ws;
    if (res.reason === "image") {
      editor.close("");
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
    editor.open(res.path, res.text);
    setFileState("");
    if (state.preview && isMarkdown(res.path)) showMarkdown();
  }
  if (range && range.start_line) editor.reveal(range.start_line, range.end_line);
  else editor.focus();
}

async function save() {
  if (editor.path == null) return false;
  try {
    const res = await Core.call("workspace.write", { path: editor.path, text: editor.value(), workspace: state.fileWs || state.wsName });
    editor.markClean();
    setFileState("saved");
    if (res.created) refreshFiles();
    return true;
  } catch (e) {
    setFileState("error", e.message);
    return false;
  }
}

// キャラが書き換えたかもしれないので、開いているファイルを読み直す（未保存の手直しがある時はそのまま）
async function reloadOpenFile() {
  if (editor.path == null || editor.isDirty()) return;
  try {
    const res = await Core.call("workspace.read", { path: editor.path, workspace: state.fileWs || state.wsName });
    if (res.text != null && res.text !== editor.value()) { editor.replace(res.text); setFileState("reloaded"); }
  } catch (_) { /* 消された時などは何もしない */ }
}

function switchTab(name) {
  for (const b of document.querySelectorAll(".tab")) b.classList.toggle("active", b.dataset.tab === name);
  for (const t of document.querySelectorAll(".side-tools")) t.hidden = t.dataset.for !== name;
  $("pane-artifact").hidden = name !== "artifact";
  $("pane-surface").hidden = name !== "surface";
  store("tab", name);
  if (name === "surface") renderSurface();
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
  switchTab(load("tab") === "surface" ? "surface" : "artifact");

  $("btn-side").onclick = () => {
    const hide = !$("app").classList.contains("no-side");
    $("app").classList.toggle("no-side", hide);
    store("side", hide ? "0" : "1");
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
  $("file-filter").oninput = renderFiles;
  $("only-room").onclick = () => { $("only-room").classList.toggle("on"); renderSurface(); };
  $("btn-clear").onclick = () => { surfaceLog.length = 0; renderSurface(); };

  editor.onChange = onEditorChange;
  editor.onMention = mention;
  editor.onSave = save;
  // 選択範囲の横に浮かぶピン（Ctrl+L と同じ）
  const pin = $("float-pin");
  editor.onSelect = (a) => {
    pin.hidden = !a;
    if (a) { pin.style.left = `${a.x}px`; pin.style.top = `${a.y}px`; }
  };
  pin.onmousedown = (e) => e.preventDefault();  // エディタの選択を消さない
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
  img.onclick = () => v.classList.toggle("actual");  // 押すと等倍 ⇔ 合わせる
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
  v.replaceChildren(renderMarkdown(editor.value(), (href) => openFile(joinPath(dir, href), null, state.fileWs)));
  v.hidden = false;
  $("btn-preview").classList.add("on");
}

let mdTimer = null;
function renderMarkdownSoon() {
  clearTimeout(mdTimer);
  mdTimer = setTimeout(() => { if (state.preview && !$("viewer").hidden) showMarkdown(); }, 200);
}

// "a/b/" + "../c.md" → "a/c.md"（ワークスペースの外へは出ない。出ようとしたらカーネルが断る）
function joinPath(dir, rel) {
  const out = [];
  for (const part of (rel.startsWith("/") ? rel.slice(1) : dir + rel).split("/")) {
    if (part === "..") out.pop();
    else if (part && part !== ".") out.push(part);
  }
  return out.join("/");
}
