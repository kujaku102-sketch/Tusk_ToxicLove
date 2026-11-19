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

function tryConnect(hosts) {
  if (!hosts.length) {
    setConn(false, "ttl serve が見つからない。3秒後にもう一度探す");
    setTimeout(() => tryConnect(candidateHosts()), 3000);
    return;
  }
  const host = hosts[0];
  const ws = new WebSocket(`ws://${host}/ws`);
  let opened = false;
  ws.onopen = () => { opened = true; state.ws = ws; state.host = host; setConn(true); boot(); };
  ws.onmessage = (ev) => onMessage(JSON.parse(ev.data));
  ws.onerror = () => {};
  ws.onclose = () => {
    if (!opened) { tryConnect(hosts.slice(1)); return; }
    state.ws = null;
    for (const p of state.pending.values()) p.reject(new Error("closed"));
    state.pending.clear();
    setConn(false, "切れた。つなぎ直す");
    setTimeout(() => tryConnect(candidateHosts()), 1500);
  };
}

function setConn(ok, why) {
  $("conn").classList.toggle("ok", ok);
  $("conn").title = ok ? `ttl serve ${state.host}` : why || "未接続";
  $("port").textContent = ok ? `:${state.host.split(":").pop()}` : "未接続";
  if (!ok) $("room-sub").textContent = why || "";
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
      li.append(el("span", "name", kind === "private" ? r.display_name : `${r.display_name}（${r.members.length}）`));
      if (state.busy.has(r.room_id)) li.append(el("span", "busy"));
      const n = state.unread.get(r.room_id);
      if (n) li.append(el("span", "badge", String(n)));
      li.onclick = () => selectRoom(r.room_id);
      ul.append(li);
    }
  }
}

const PURPOSE = { chat: "雑談部屋", work: "作業部屋" };

async function selectRoom(roomId) {
  if (!roomId) return;
  state.current = roomId;
  state.unread.delete(roomId);
  const r = roomOf(roomId);
  $("room-title").textContent = r.display_name;
  const purpose = PURPOSE[r.purpose] || `カスタム（${r.model || "chat"}）`;
  $("room-sub").textContent = `${r.kind === "private" ? "個チャ" : "グループ"} ・ ${purpose} ・ ${r.room_id}`;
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
    b.title = `@${charName(cid)} を入れる（指名）`;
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
  a.title = "右の画面で開く";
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
    if (m.interrupted) col.append(el("div", "cut-mark", "✂ 途中で止まった"));
    return row;
  }
  return el("div", "sys", m.text);
}

async function renderHistory() {
  const roomId = state.current;
  const items = await call("room.history", { room_id: roomId, limit: 100 });
  if (roomId !== state.current) return;
  const list = $("talk-list");
  list.replaceChildren(...items.map(historyRow));
  // 生成中の発言は履歴にまだ無いので、生きている吹き出しを後ろに付け直す
  for (const t of state.live.values()) if (t.room_id === roomId) list.append(t.el);
  scrollDown();
}

function addSys(roomId, text) {
  if (roomId && roomId !== state.current) return;
  $("talk-list").append(el("div", "sys", text));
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
  if (state.busy.has(r.room_id)) addSys(r.room_id, "（割り込み：返事を止めて先にこっちを処理する）");
  // ユーザー発言はイベントで来ないので先に置く（turn.end で履歴から描き直す）
  $("talk-list").append(userRow(text, attachments.map(chipLabel)));
  scrollDown();
  try {
    await call("room.post", { room_id: r.room_id, text, attachments });
    state.busy.add(r.room_id);
    renderBusy(); renderRooms();
  } catch (e) {
    addSys(r.room_id, `送れなかった: ${e.message}`);
  }
}

async function stop() {
  if (!state.current) return;
  try { await call("room.cancel", { room_id: state.current }); }
  catch (e) { addSys(state.current, `止められなかった: ${e.message}`); }
}

async function distill() {
  const r = roomOf(state.current);
  if (!r || r.kind !== "private") return;
  try {
    const res = await call("distill.run", { character_id: r.members[0], room_id: r.room_id });
    if (!res.distilled) addSys(r.room_id, "蒸留するものが無かった");
  } catch (e) { addSys(r.room_id, `蒸留できなかった: ${e.message}`); }
}

function renderBusy() {
  const busy = state.current && state.busy.has(state.current);
  $("btn-stop").hidden = !busy;
  const speaking = [...state.live.values()].filter((t) => t.room_id === state.current).map((t) => t.name);
  $("typing").hidden = !busy;
  $("typing").textContent = speaking.length ? `${speaking.join("・")} が入力中…` : "考え中…";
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
    x.title = "外す";
    x.onclick = () => { state.attachments.splice(i, 1); renderChips(); };
    c.append(x);
    box.append(c);
  });
}

function mention() {
  const sel = editor.selection();
  if (!sel) { setFileState("先にファイルを開いて範囲を選んで"); return; }
  state.attachments.push({
    kind: "selection", path: editor.path, start_line: sel.start_line, end_line: sel.end_line,
    language: languageOf(editor.path), text: sel.text,
  });
  renderChips();
  $("text").focus();
}

// ------------------------------------------------------------ アーティファクト画面

function setFileState(text) { $("file-state").textContent = text || ""; }

function onEditorChange() {
  const open = editor.path != null;
  $("btn-save").disabled = !open;
  $("btn-mention").disabled = !open;
  $("file-name").textContent = open ? editor.path : "ファイル未選択";
  setFileState(open && editor.isDirty() ? "● 未保存" : "");
  for (const li of $("file-list").children) li.classList.toggle("active", li.dataset.path === editor.path);
}

async function refreshFiles() {
  try {
    const res = await call("workspace.list");
    state.files = res.files;
    $("ws-root").textContent = `ワークスペース: ${res.root}`;
    renderFiles();
  } catch (e) {
    $("file-list").replaceChildren(el("li", "empty", `一覧を読めなかった: ${e.message}`));
  }
}

let filesTimer = null;
function refreshFilesSoon() { clearTimeout(filesTimer); filesTimer = setTimeout(refreshFiles, 300); }

function renderFiles() {
  const q = $("file-filter").value.trim().toLowerCase();
  const list = $("file-list");
  const hits = state.files.filter((f) => !q || f.path.toLowerCase().includes(q));
  if (!hits.length) {
    list.replaceChildren(el("li", "empty", state.files.length ? "該当なし" : "ワークスペースは空っぽ。キャラに作ってもらうと出てくる"));
    return;
  }
  list.replaceChildren(...hits.map((f) => {
    const li = el("li", f.path === editor.path ? "active" : "");
    li.dataset.path = f.path;
    li.title = `${f.path}（${f.size} バイト）`;
    const cut = f.path.lastIndexOf("/");
    if (cut >= 0) li.append(el("span", "dir", f.path.slice(0, cut + 1)));
    li.append(document.createTextNode(f.path.slice(cut + 1)));
    li.onclick = () => openFile(f.path);
    return li;
  }));
}

function showRight(tab) {
  $("app").classList.remove("no-right");
  store("right", "1");
  if (tab) switchTab(tab);
}

async function openFile(path, range) {
  showRight("artifact");
  if (editor.path !== path) {
    if (editor.isDirty() && !confirm(`${editor.path} を保存してないけど、${path} を開く？`)) return;
    let res;
    try { res = await call("workspace.read", { path }); }
    catch (e) { setFileState(`開けなかった: ${e.message}`); return; }
    if (res.text == null) {
      editor.close(res.reason === "binary" ? `${path} はテキストじゃないので開けない` : `${path} は大きすぎるので開かない`);
      return;
    }
    editor.open(res.path, res.text);
  }
  if (range && range.start_line) editor.reveal(range.start_line, range.end_line);
  else editor.focus();
}

async function save() {
  if (editor.path == null) return;
  try {
    const res = await call("workspace.write", { path: editor.path, text: editor.value() });
    editor.markClean();
    setFileState(res.created ? "作って保存した" : "保存した");
    if (res.created) refreshFiles();
  } catch (e) { setFileState(`保存できなかった: ${e.message}`); }
}

// キャラが書き換えたかもしれないので、開いているファイルを読み直す（未保存の手直しがある時はそのまま）
async function reloadOpenFile() {
  if (editor.path == null || editor.isDirty()) return;
  try {
    const res = await call("workspace.read", { path: editor.path });
    if (res.text != null && res.text !== editor.value()) { editor.replace(res.text); setFileState("キャラが書き換えた"); }
  } catch (_) { /* 消された時などは何もしない */ }
}

function switchTab(name) {
  for (const b of document.querySelectorAll(".tab")) b.classList.toggle("active", b.dataset.tab === name);
  $("pane-artifact").hidden = name !== "artifact";
  $("pane-surface").hidden = name !== "surface";
  if (name === "surface") renderSurface();
}

// ------------------------------------------------------------ run_cmd の実行前確認

function showNextApproval() {
  const dlg = $("dlg-approval");
  if (state.approvalShown || !state.approvals.length) return;
  const req = state.approvals[0];
  state.approvalShown = req;
  const r = roomOf(req.room_id);
  $("ap-who").textContent = `${charName(req.character_id)}${r ? `（${r.display_name}）` : ""} が実行したがってる`;
  $("ap-cmd").textContent = req.command;
  const cwd = req.cwd && req.cwd !== "." ? `ワークスペース/${req.cwd}` : "ワークスペース直下";
  $("ap-cwd").textContent = `場所: ${cwd}`;
  const until = Date.now() + (req.timeout_sec || 300) * 1000;
  const tick = () => {
    const left = Math.max(0, Math.round((until - Date.now()) / 1000));
    $("ap-timer").textContent = `あと ${left} 秒で「やめる」扱いになる`;
  };
  tick();
  req.timer = setInterval(tick, 1000);
  dlg.showModal();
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
  catch (e) { addSys(req.room_id, `答えを送れなかった: ${e.message}`); }
  closeApproval(req.request_id);
}

// ------------------------------------------------------------ グループを作る

function openRoomDialog() {
  const box = $("room-members");
  box.replaceChildren();
  for (const c of state.chars.filter((x) => x.enabled)) {
    const label = el("label");
    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.value = c.character_id;
    cb.checked = true;
    label.append(cb, document.createTextNode(` ${charName(c.character_id)}`));
    box.append(label);
  }
  $("form-room").reset();
  for (const cb of box.querySelectorAll("input")) cb.checked = true;
  $("room-model").hidden = true;
  $("room-err").textContent = "";
  $("dlg-room").showModal();
}

async function createRoom(ev) {
  ev.preventDefault();
  const f = new FormData($("form-room"));
  const members = [...$("room-members").querySelectorAll("input:checked")].map((x) => x.value);
  if (!members.length) { $("room-err").textContent = "メンバーを1人以上選んで"; return; }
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
    $("room-err").textContent = /FileExists/.test(e.message) ? "その ID はもうある" : `作れなかった: ${e.message}`;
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
    if (t) { t.el.classList.add("cut"); t.col.append(el("div", "cut-mark", "✂ 途中で止まった")); }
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
    addSys(rid, `🌙 ${charName(d.character_id)} を蒸留中…（${d.reason}）`);
  } else if (ev === "distill.end") {
    addSys(rid, d.ok ? `🌙 ${charName(d.character_id)} の蒸留おわり` : `蒸留に失敗した（${charName(d.character_id)}）`);
  } else if (ev === "notice") {
    addSys(null, d.line);
  } else if (ev === "artifact.open") {
    addSys(null, `📄 ${d.path} を開いた`);
    refreshFiles().then(() => openFile(d.path, d.range));
  } else if (ev === "approval.request") {
    state.approvals.push(d);
    showNextApproval();
  } else if (ev === "approval.done") {
    if (state.approvalShown && state.approvalShown.request_id === d.request_id && !d.approved) {
      addSys(d.room_id, "（コマンドは実行しなかった）");
    }
    closeApproval(d.request_id);
  } else if (ev === "reminder.fired") {
    addSys(rid, `⏰ ${charName(d.character_id)} のリマインダー: ${d.text}`);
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
    try { localBase = (await (await fetch("/api/gui/config")).json()).monaco_base; } catch (_) { /* CDN で読む */ }
  }
  tryConnect(candidateHosts());
  await editor.init(localBase);
  onEditorChange();
})();
