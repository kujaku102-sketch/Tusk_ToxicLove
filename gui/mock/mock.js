// TTL 仮GUI（PR #4 のモックGUIを土台に、右のアーティファクト画面などを足したもの）。
// ビルドなし・TypeScript なし・外部ライブラリは Monaco だけ。見た目は momotalk-kai から流用。
// ttl serve の /ws にコマンドを投げて、返ってくるイベントを描くだけの殻。
// 誰が答えるか・割り込み・整形・感情は全部カーネルが決める（CUI が本体、GUI は殻）。
"use strict";

const $ = (id) => document.getElementById(id);
const state = {
  ws: null,
  host: null,
  nextId: 1,
  pending: new Map(),        // id -> {resolve, reject}
  rooms: [],
  chars: [],
  current: null,             // room_id
  live: new Map(),           // turn_id -> {room_id, el, col, name}
  unread: new Map(),         // room_id -> 件数
  busy: new Set(),           // 生成中の room_id
  files: [],
  attachments: [],           // 入力欄に付いている選択範囲メンション
  approvals: [],             // まだ答えていない approval.request
  approvalShown: null,
  approvalCmds: new Map(),   // request_id -> command（キャンセルの印に使う）
  marks: new Map(),          // room_id -> [{ts, node}] 画面だけの印（履歴から描き直しても消えないよう時刻で差し込む）
  wsRoot: "",
};
const editor = new ArtifactEditor($("editor"), $("editor-note"));

// ------------------------------------------------------------ 接続

function candidateHosts() {
  const q = new URLSearchParams(location.search).get("port");
  if (q) return [`127.0.0.1:${Number(q)}`];
  if (location.protocol.startsWith("http")) return [location.host];  // ttl serve から配られている
  const out = [];
  for (let p = 8765; p < 8775; p++) out.push(`127.0.0.1:${p}`);  // ファイルを直接開いた時は探す
  return out;
}

// ttl-core が配った画面には <meta name="ttl-token"> が入る（server.require_token、既定ON）。?token= でも渡せる
function ttlToken() {
  const q = new URLSearchParams(location.search).get("token");
  if (q) return q.trim();
  const meta = document.querySelector('meta[name="ttl-token"]');
  return meta && meta.content ? meta.content.trim() : "";
}

function withToken(path) {
  const t = ttlToken();
  return t ? path + (path.includes("?") ? "&" : "?") + "token=" + encodeURIComponent(t) : path;
}

function tryConnect(hosts) {
  if (!hosts.length) {
    setConn(false, "未接続");
    setTimeout(() => tryConnect(candidateHosts()), 3000);
    return;
  }
  const host = hosts[0];
  const ws = new WebSocket(`ws://${host}${withToken("/ws")}`);
  let opened = false;
  ws.onopen = () => { opened = true; state.ws = ws; state.host = host; setConn(true); boot(); };
  ws.onmessage = (ev) => onMessage(JSON.parse(ev.data));
  ws.onerror = () => {};
  ws.onclose = () => {
    if (!opened) { tryConnect(hosts.slice(1)); return; }
    state.ws = null;
    for (const p of state.pending.values()) p.reject(new Error("closed"));
    state.pending.clear();
    setConn(false, "再接続中");
    setTimeout(() => tryConnect(candidateHosts()), 1500);
  };
}

function setConn(ok, why) {
  $("conn").classList.toggle("ok", ok);
  $("conn").title = ok ? state.host : why || "未接続";
  $("app").classList.toggle("offline", !ok);
}

function call(cmd, args = {}) {
  return new Promise((resolve, reject) => {
    if (!state.ws) return reject(new Error("つながってない"));
    const id = state.nextId++;
    state.pending.set(id, { resolve, reject });
    state.ws.send(JSON.stringify({ id, cmd, args }));
  });
}

function onMessage(msg) {
  if ("id" in msg && msg.id != null) {
    const p = state.pending.get(msg.id);
    if (!p) return;
    state.pending.delete(msg.id);
    if (msg.ok) p.resolve(msg.result);
    else p.reject(new Error(`${msg.error}${msg.detail ? " " + msg.detail : ""}${msg.marker ? " " + msg.marker : ""}`));
    return;
  }
  if (msg.event) onEvent(msg.event, msg.data || {});
}

async function boot() {
  state.chars = await call("character.list");
  await refreshRooms();
  const keep = state.current && roomOf(state.current);
  selectRoom(keep ? state.current : (state.rooms[0] || {}).room_id);
  refreshFiles();
}

async function refreshRooms() {
  state.rooms = await call("room.list");
  state.busy = new Set(state.rooms.filter((r) => r.busy).map((r) => r.room_id));
  renderRooms();
  renderBusy();
}

// ------------------------------------------------------------ 小物

const COLORS = ["#fc96ab", "#4a8ac6", "#6cbf8f", "#f0a030", "#9b7fd1", "#e0707a", "#3fb6c8"];
function colorOf(key) {
  let h = 0;
  for (const c of String(key)) h = (h * 31 + c.codePointAt(0)) >>> 0;
  return COLORS[h % COLORS.length];
}
function avatar(key, label) {
  const e = el("div", "avatar", (label || key || "?").trim().slice(0, 1));
  e.style.background = key === "user" ? "#87929e" : colorOf(key);
  return e;
}
function charName(cid) {
  const c = state.chars.find((x) => x.character_id === cid);
  if (!c) return cid;
  const parts = c.display_name.split(/\s+/);
  return parts[parts.length - 1];  // 「虹牙 いろは」→「いろは」（@指名にも使う）
}
function roomOf(id) { return state.rooms.find((r) => r.room_id === id); }
function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
}
function scrollDown() { const l = $("talk-list"); l.scrollTop = l.scrollHeight; }
function store(key, value) { try { localStorage.setItem("ttl." + key, value); } catch (_) { /* 無くても動く */ } }
function load(key) { try { return localStorage.getItem("ttl." + key); } catch (_) { return null; } }

// ------------------------------------------------------------ ルーム一覧

function renderRooms() {
  for (const [kind, ul] of [["private", $("dm-list")], ["group", $("group-list")]]) {
    ul.replaceChildren();
    for (const r of state.rooms.filter((x) => x.kind === kind)) {
      const li = el("li", "room" + (r.room_id === state.current ? " active" : ""));
      const key = kind === "private" ? r.members[0] : r.room_id;
      li.append(avatar(key, kind === "private" ? charName(r.members[0]) : r.display_name));
      li.append(el("span", "name", r.display_name));
      if (state.busy.has(r.room_id)) li.append(el("span", "busy"));
      const n = state.unread.get(r.room_id);
      if (n) li.append(el("span", "badge", String(n)));
      li.onclick = () => selectRoom(r.room_id);
      ul.append(li);
    }
  }
}

// 部屋の種類はヘッダーの小さな札で見せる（個チャは出さない）
const PURPOSE = { chat: "💬 雑談", work: "🛠 作業" };
const MODEL = { chat: "対話", work: "作業", auto: "自動" };

async function selectRoom(roomId) {
  if (!roomId) return;
  state.current = roomId;
  state.unread.delete(roomId);
  const r = roomOf(roomId);
  $("room-title").textContent = r.display_name;
  const sub = $("room-sub");
  sub.replaceChildren();
  if (r.kind === "group") {
    const pill = el("span", "pill", PURPOSE[r.purpose] || `⚙ ${MODEL[r.model] || r.model || "対話"}`);
    pill.title = r.room_id;
    sub.append(pill);
  }
  $("btn-distill").hidden = r.kind !== "private";
  renderMembers(r);
  renderRooms();
  renderBusy();
  await renderHistory();
  renderSurface();
}

function renderMembers(r) {
  const box = $("members");
  box.replaceChildren();
  if (r.kind !== "group") return;
  for (const cid of r.members) {
    const b = el("button", "member");
    b.title = `@${charName(cid)}`;
    b.append(avatar(cid, charName(cid)), el("span", null, charName(cid)));
    b.onclick = () => { const t = $("text"); t.value = `@${charName(cid)} ` + t.value; t.focus(); };
    box.append(b);
  }
}

// ------------------------------------------------------------ トーク

// 履歴の本文には選択範囲メンションが「[📌 path:Ls-Le] + コード」の形で入っているので、見出しだけ取り出す
const ATT_RE = /\n*\[📌 ([^\]\n]+)\][^\n]*\n```[^\n]*\n[\s\S]*?\n```/g;
function splitAttachments(text) {
  const atts = [];
  const body = (text || "").replace(ATT_RE, (_, head) => { atts.push(head); return ""; }).trim();
  return { body, atts };
}

function attLink(head) {
  const a = el("div", "att", `📌 ${head}`);
  const m = /^(.*?)(?::L(\d+)-L(\d+))?$/.exec(head);
  a.onclick = () => openFile(m[1], m[2] ? { start_line: +m[2], end_line: +m[3] } : null);
  return a;
}

function msgRow(speaker, name, cls) {
  const row = el("div", "msg " + cls);
  row.append(avatar(speaker, name));
  const col = el("div", "col");
  if (!cls.startsWith("user")) col.append(el("div", "who", name));
  row.append(col);
  return { row, col };
}

function userRow(text, heads) {
  const { row, col } = msgRow("user", "あなた", "user");
  if (text) col.append(el("div", "bubble", text));
  for (const h of heads) col.append(attLink(h));
  return row;
}

function historyRow(m) {
  if (m.kind === "user") {
    const { body, atts } = splitAttachments(m.text);
    return userRow(body, atts);
  }
  if (m.kind === "char") {
    const { row, col } = msgRow(m.speaker, m.name || charName(m.speaker), "char" + (m.interrupted ? " cut" : ""));
    if (m.text) col.append(el("div", "bubble", m.text));
    if (m.interrupted) col.append(cutMark());
    return row;
  }
  return el("div", "sys", m.text);
}

async function renderHistory() {
  const roomId = state.current;
  const items = await call("room.history", { room_id: roomId, limit: 100 });
  if (roomId !== state.current) return;
  const list = $("talk-list");
  const rows = items.map((m) => ({ ts: m.ts || 0, node: historyRow(m) }));
  for (const mk of state.marks.get(roomId) || []) {
    const i = rows.findIndex((r) => r.ts > mk.ts);
    rows.splice(i < 0 ? rows.length : i, 0, mk);
  }
  list.replaceChildren(...rows.map((r) => r.node));
  // 生成中の発言は履歴にまだ無いので、生きている吹き出しを後ろに付け直す
  for (const t of state.live.values()) if (t.room_id === roomId) list.append(t.el);
  scrollDown();
}

function cutMark() { const c = el("div", "cut-mark", "✂"); c.title = "途中で止まった"; return c; }

function addSys(roomId, text) { addMark(roomId, el("div", "sys", text)); }

function addMark(roomId, node) {
  if (roomId) {
    if (!state.marks.has(roomId)) state.marks.set(roomId, []);
    state.marks.get(roomId).push({ ts: Date.now() / 1000, node });
    if (roomId !== state.current) return;
  }
  $("talk-list").append(node);
  scrollDown();
}

async function send() {
  const t = $("text");
  const text = t.value.trim();
  const attachments = state.attachments.slice();
  if ((!text && !attachments.length) || !state.current) return;
  const r = roomOf(state.current);
  t.value = "";
  state.attachments = [];
  renderChips();
  // ユーザー発言はイベントで来ないので先に置く（turn.end で履歴から描き直す）
  $("talk-list").append(userRow(text, attachments.map(chipLabel)));
  scrollDown();
  try {
    await call("room.post", { room_id: r.room_id, text, attachments });
    state.busy.add(r.room_id);
    renderBusy(); renderRooms();
  } catch (e) {
    addSys(r.room_id, `⚠ ${e.message}`);
  }
}

async function stop() {
  if (!state.current) return;
  try { await call("room.cancel", { room_id: state.current }); }
  catch (e) { addSys(state.current, `⚠ ${e.message}`); }
}

async function distill() {
  const r = roomOf(state.current);
  if (!r || r.kind !== "private") return;
  try {
    const res = await call("distill.run", { character_id: r.members[0], room_id: r.room_id });
    if (!res.distilled) addSys(r.room_id, "🌙 —");
  } catch (e) { addSys(r.room_id, `🌙 ⚠ ${e.message}`); }
}

function renderBusy() {
  const busy = state.current && state.busy.has(state.current);
  $("btn-stop").hidden = !busy;
  const speaking = [...state.live.values()].filter((t) => t.room_id === state.current).map((t) => t.name);
  $("typing").hidden = !busy;
  $("typing").textContent = speaking.join("・");  // 後ろの「…」は CSS で動かす
}

// ------------------------------------------------------------ 選択範囲メンション（docs/spec/07）

function chipLabel(a) { return `${a.path}:L${a.start_line}-L${a.end_line}`; }

function renderChips() {
  const box = $("chips");
  box.replaceChildren();
  state.attachments.forEach((a, i) => {
    const c = el("span", "mchip", `📌 ${chipLabel(a)}`);
    c.title = a.text.length > 300 ? a.text.slice(0, 300) + "…" : a.text;
    const x = el("button", null, "×");
    x.onclick = () => { state.attachments.splice(i, 1); renderChips(); };
    c.append(x);
    box.append(c);
  });
}

function mention() {
  const sel = editor.selection();
  if (!sel) return;
  state.attachments.push({
    kind: "selection", path: editor.path, start_line: sel.start_line, end_line: sel.end_line,
    language: languageOf(editor.path), text: sel.text,
  });
  renderChips();
  $("text").focus();
}

// ------------------------------------------------------------ アーティファクト画面

let fstateTimer = null;
function setFileState(kind, detail) {
  const f = $("file-state");
  clearTimeout(fstateTimer);
  f.className = "fstate" + (kind ? " " + kind : "");
  f.textContent = { dirty: "●", saved: "✓", reloaded: "↻", error: "⚠" }[kind] || "";
  f.title = detail || "";
  if (kind === "saved" || kind === "reloaded") fstateTimer = setTimeout(() => setFileState(editor.isDirty() ? "dirty" : ""), 1800);
}

function onEditorChange() {
  const open = editor.path != null;
  $("btn-save").disabled = !open;
  $("btn-mention").disabled = !open;
  $("file-name").textContent = open ? editor.path : "";
  const st = $("file-state").classList;
  if (open && editor.isDirty()) setFileState("dirty");
  else if (st.contains("dirty") || !open) setFileState("");
  for (const li of $("file-list").children) li.classList.toggle("active", li.dataset.path === editor.path);
}

async function refreshFiles() {
  try {
    const res = await call("workspace.list");
    state.files = res.files;
    state.wsRoot = res.root;
    $("ws-root").textContent = `📁 ${res.root.split(/[\\/]/).filter(Boolean).pop() || res.root}`;
    $("ws-root").title = res.root;
    renderFiles();
  } catch (e) {
    const li = el("li", "empty", "⚠");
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
    return li;
  }));
}

function fmtSize(n) {
  return n < 1024 ? `${n} B` : n < 1048576 ? `${(n / 1024).toFixed(1)} KB` : `${(n / 1048576).toFixed(1)} MB`;
}

function showRight(tab) {
  $("app").classList.remove("no-right");
  store("right", "1");
  if (tab) switchTab(tab);
}

async function openFile(path, range) {
  showRight("artifact");
  if (editor.path !== path) {
    if (editor.isDirty() && !confirm("保存せずに開く？")) return;
    let res;
    try { res = await call("workspace.read", { path }); }
    catch (e) { setFileState("error", e.message); return; }
    if (res.text == null) {
      editor.close(res.reason === "binary" ? "バイナリ" : "大きすぎる");
      $("file-name").textContent = path;
      return;
    }
    editor.open(res.path, res.text);
    setFileState("");
  }
  if (range && range.start_line) editor.reveal(range.start_line, range.end_line);
  else editor.focus();
}

async function save() {
  if (editor.path == null) return;
  try {
    const res = await call("workspace.write", { path: editor.path, text: editor.value() });
    editor.markClean();
    setFileState("saved");
    if (res.created) refreshFiles();
  } catch (e) { setFileState("error", e.message); }
}

// キャラが書き換えたかもしれないので、開いているファイルを読み直す（未保存の手直しがある時はそのまま）
async function reloadOpenFile() {
  if (editor.path == null || editor.isDirty()) return;
  try {
    const res = await call("workspace.read", { path: editor.path });
    if (res.text != null && res.text !== editor.value()) { editor.replace(res.text); setFileState("reloaded"); }
  } catch (_) { /* 消された時などは何もしない */ }
}

function switchTab(name) {
  for (const b of document.querySelectorAll(".tab")) b.classList.toggle("active", b.dataset.tab === name);
  $("pane-artifact").hidden = name !== "artifact";
  $("pane-surface").hidden = name !== "surface";
  if (name === "surface") renderSurface();
}

// ------------------------------------------------------------ run_cmd の実行前確認

function cwdPath(cwd) {
  const root = state.wsRoot;
  const rel = cwd && cwd !== "." ? cwd : "";
  if (!root) return rel || ".";
  const sep = root.includes("\\") ? "\\" : "/";
  return rel ? root.replace(/[\\/]$/, "") + sep + rel.replace(/\//g, sep) : root;
}

function showNextApproval() {
  const dlg = $("dlg-approval");
  if (state.approvalShown || !state.approvals.length) return;
  const req = state.approvals[0];
  state.approvalShown = req;
  const name = charName(req.character_id);
  $("ap-who").replaceChildren(avatar(req.character_id, name), el("span", null, `${name}のリクエスト`));
  $("ap-cmd").textContent = req.command;
  $("ap-cwd").textContent = `場所: ${cwdPath(req.cwd)}`;
  // 残り時間は文字と逆進行バーで。0 になったら閉じる（カーネルも同じ時間で断った扱いにする）
  const total = (req.timeout_sec || 300) * 1000;
  const until = Date.now() + total;
  const bar = $("ap-bar");
  bar.style.transition = "none";
  bar.style.transform = "scaleX(1)";
  const tick = () => {
    const ms = until - Date.now();
    $("ap-timer").textContent = `あと${Math.max(0, Math.ceil(ms / 1000))}秒で自動キャンセル`;
    if (ms <= 0) closeApproval(req.request_id);
  };
  tick();
  req.timer = setInterval(tick, 250);
  dlg.showModal();
  requestAnimationFrame(() => requestAnimationFrame(() => {
    bar.style.transition = `transform ${total}ms linear`;
    bar.style.transform = "scaleX(0)";
  }));
}

function closeApproval(requestId) {
  state.approvals = state.approvals.filter((a) => a.request_id !== requestId);
  const shown = state.approvalShown;
  if (shown && shown.request_id === requestId) {
    clearInterval(shown.timer);
    state.approvalShown = null;
    if ($("dlg-approval").open) $("dlg-approval").close();
  }
  showNextApproval();
}

async function answerApproval(approved) {
  const req = state.approvalShown;
  if (!req) return;
  try { await call("approval.respond", { request_id: req.request_id, approved }); }
  catch (e) { addSys(req.room_id, `⚠ ${e.message}`); }
  closeApproval(req.request_id);
}

// ------------------------------------------------------------ グループを作る

function openRoomDialog() {
  const box = $("room-members");
  box.replaceChildren();
  $("form-room").reset();
  for (const c of state.chars.filter((x) => x.enabled)) {
    const b = el("button", "mtoggle on");
    b.type = "button";
    b.dataset.id = c.character_id;
    b.append(avatar(c.character_id, charName(c.character_id)), el("span", null, charName(c.character_id)));
    b.onclick = () => { b.classList.toggle("on"); syncRoomOk(); };
    box.append(b);
  }
  $("room-model").hidden = true;
  $("room-err").textContent = "";
  $("form-room").elements.room_id.classList.remove("bad");
  syncRoomOk();
  $("dlg-room").showModal();
}

function pickedMembers() { return [...$("room-members").querySelectorAll(".mtoggle.on")].map((b) => b.dataset.id); }
function syncRoomOk() { $("room-ok").disabled = !pickedMembers().length; }

async function createRoom(ev) {
  ev.preventDefault();
  const f = new FormData($("form-room"));
  const members = pickedMembers();
  if (!members.length) return;
  const purpose = f.get("purpose");
  const args = {
    room_id: (f.get("room_id") || "").trim() || `room-${Date.now().toString(36)}`,
    display_name: f.get("display_name").trim(),
    members, purpose,
    model: purpose === "custom" ? f.get("model") : purpose,
  };
  try {
    const room = await call("room.create", args);
    $("dlg-room").close();
    await refreshRooms();
    selectRoom(room.room_id);
  } catch (e) {
    if (/FileExists/.test(e.message)) { $("form-room").elements.room_id.classList.add("bad"); $("room-err").textContent = "ID 重複"; }
    else $("room-err").textContent = `⚠ ${e.message}`;
  }
}

// ------------------------------------------------------------ イベント（表面ログ）

const surfaceLog = [];

function onEvent(ev, d) {
  surfaceLog.push({ ev, d });
  if (surfaceLog.length > 500) surfaceLog.shift();
  appendSurface(ev, d);

  const rid = d.room_id;
  if (ev === "turn.start") {
    state.busy.add(rid);
    const { row, col } = msgRow(d.speaker, charName(d.speaker), "char live");
    state.live.set(d.turn_id, { room_id: rid, el: row, col, name: charName(d.speaker) });
    if (rid === state.current) { $("talk-list").append(row); scrollDown(); }
  } else if (ev === "speech.chunk") {
    const t = state.live.get(d.turn_id);
    if (t && d.text) {
      // 表面ログのチャンクごとに吹き出しを足す（終わったら履歴から1つにまとめて描き直す）
      t.col.append(el("div", "bubble", d.text));
      if (rid === state.current) scrollDown();
    }
    if (rid !== state.current && d.text) state.unread.set(rid, (state.unread.get(rid) || 0) + 1);
  } else if (ev === "surface.cancel") {
    const t = state.live.get(d.turn_id);
    if (t) { t.el.classList.add("cut"); t.col.append(cutMark()); }
  } else if (ev === "surface.attachment") {
    const t = state.live.get(d.turn_id);
    if (t) t.col.append(el("div", "chip", `📎 ${d.kind}: ${d.preview}`));
  } else if (ev === "turn.end") {
    state.live.delete(d.turn_id);
    // 履歴が正。終わった発言は履歴から描き直し、ルームがまだ動いているかも聞き直す
    if (rid === state.current) renderHistory();
    refreshRooms();
    refreshFilesSoon();
    reloadOpenFile();
  } else if (ev === "distill.start") {
    addSys(rid, `🌙 ${charName(d.character_id)} …`);
  } else if (ev === "distill.end") {
    addSys(rid, `🌙 ${charName(d.character_id)} ${d.ok ? "✓" : "⚠"}`);
  } else if (ev === "notice") {
    addSys(null, d.line);
  } else if (ev === "artifact.open") {
    refreshFiles().then(() => openFile(d.path, d.range));
  } else if (ev === "approval.request") {
    state.approvals.push(d);
    state.approvalCmds.set(d.request_id, d.command);
    showNextApproval();
  } else if (ev === "approval.done") {
    const cmd = state.approvalCmds.get(d.request_id);
    state.approvalCmds.delete(d.request_id);
    if (!d.approved && cmd) {
      // 断ったコマンドは取り消し線で残す
      const line = el("div", "sys cancelled");
      line.append(el("span", null, "⛔ "), el("s", null, cmd));
      addMark(d.room_id, line);
    }
    closeApproval(d.request_id);
  } else if (ev === "reminder.fired") {
    addSys(rid, `⏰ ${d.text}`);
  }
  renderBusy();
  renderRooms();
}

function surfaceVisible(d) {
  return !$("only-room").checked || !d.room_id || d.room_id === state.current;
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

function appendSurface(ev, d) {
  if ($("pane-surface").hidden || !surfaceVisible(d)) return;
  const list = $("surface-list");
  const stick = list.scrollHeight - list.scrollTop - list.clientHeight < 40;
  list.append(surfaceRow(ev, d));
  if (stick) list.scrollTop = list.scrollHeight;
}

function renderSurface() {
  if ($("pane-surface").hidden) return;
  const list = $("surface-list");
  list.replaceChildren(...surfaceLog.filter((x) => surfaceVisible(x.d)).map((x) => surfaceRow(x.ev, x.d)));
  list.scrollTop = list.scrollHeight;
}

// ------------------------------------------------------------ 入力・レイアウト

$("btn-send").onclick = send;
$("btn-stop").onclick = stop;
$("btn-distill").onclick = distill;
$("btn-mention").onclick = mention;
$("btn-save").onclick = save;
$("btn-files").onclick = refreshFiles;
$("file-filter").oninput = renderFiles;
$("only-room").onchange = renderSurface;
$("btn-clear").onclick = () => { surfaceLog.length = 0; renderSurface(); };
$("btn-new-room").onclick = openRoomDialog;
$("room-cancel").onclick = () => $("dlg-room").close();
$("form-room").onsubmit = createRoom;
for (const r of document.querySelectorAll('input[name="purpose"]')) {
  r.onchange = () => { $("room-model").hidden = r.value !== "custom" || !r.checked; };
}
$("ap-yes").onclick = () => answerApproval(true);
$("ap-no").onclick = () => answerApproval(false);
$("dlg-approval").addEventListener("cancel", (e) => { e.preventDefault(); answerApproval(false); });
for (const b of document.querySelectorAll(".tab")) b.onclick = () => switchTab(b.dataset.tab);
$("btn-right").onclick = () => {
  const hide = !$("app").classList.contains("no-right");
  $("app").classList.toggle("no-right", hide);
  store("right", hide ? "0" : "1");
};
$("text").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); }
});
window.addEventListener("beforeunload", (e) => { if (editor.isDirty()) { e.preventDefault(); e.returnValue = ""; } });

// 右画面の幅（左端をドラッグ）
(() => {
  const sp = $("splitter");
  const saved = Number(load("rightW"));
  if (saved) document.documentElement.style.setProperty("--right-w", `${saved}px`);
  sp.addEventListener("pointerdown", (e) => {
    sp.setPointerCapture(e.pointerId);
    sp.classList.add("drag");
    const move = (ev) => {
      const w = Math.min(Math.max(window.innerWidth - ev.clientX, 280), window.innerWidth - 560);
      document.documentElement.style.setProperty("--right-w", `${w}px`);
      store("rightW", String(Math.round(w)));
    };
    const up = () => { sp.classList.remove("drag"); sp.removeEventListener("pointermove", move); sp.removeEventListener("pointerup", up); };
    sp.addEventListener("pointermove", move);
    sp.addEventListener("pointerup", up);
  });
})();
if (load("right") === "0") $("app").classList.add("no-right");

editor.onChange = onEditorChange;
editor.onMention = mention;
editor.onSave = save;

(async () => {
  let localBase = null;
  if (location.protocol.startsWith("http")) {
    try { localBase = (await (await fetch(withToken("/api/gui/config"))).json()).monaco_base; } catch (_) { /* CDN で読む */ }
  }
  tryConnect(candidateHosts());
  await editor.init(localBase);
  onEditorChange();
})();
