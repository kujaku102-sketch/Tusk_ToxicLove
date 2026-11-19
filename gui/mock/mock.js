// TTL モックGUI（使い捨て・ビルドなし・TypeScript なし）。
// ttl serve の /ws にコマンドを投げて、返ってくるイベントを描くだけの殻。
// 判断（誰が答えるか、割り込み、整形、感情）は全部カーネル側でやっている。
"use strict";

const $ = (id) => document.getElementById(id);
const state = {
  ws: null,
  port: null,
  nextId: 1,
  pending: new Map(),        // id -> {resolve, reject}
  rooms: [],
  chars: [],
  current: null,             // room_id
  live: new Map(),           // turn_id -> {room_id, el, bubbles}
  unread: new Map(),         // room_id -> 件数
  busy: new Set(),           // 生成中の room_id
};

// ------------------------------------------------------------ 接続

function candidatePorts() {
  const q = new URLSearchParams(location.search).get("port");
  if (q) return [Number(q)];
  const out = [];
  for (let p = 8765; p < 8775; p++) out.push(p);  // ttl serve は使用中なら次の番号を使う
  return out;
}

function tryConnect(ports) {
  if (!ports.length) {
    setConn(false, "ttl serve が見つからない。3秒後にもう一度探す");
    setTimeout(() => tryConnect(candidatePorts()), 3000);
    return;
  }
  const port = ports[0];
  const ws = new WebSocket(`ws://127.0.0.1:${port}/ws`);
  let opened = false;
  ws.onopen = () => { opened = true; state.ws = ws; state.port = port; setConn(true); boot(); };
  ws.onmessage = (ev) => onMessage(JSON.parse(ev.data));
  ws.onerror = () => {};
  ws.onclose = () => {
    if (!opened) { tryConnect(ports.slice(1)); return; }
    state.ws = null;
    for (const p of state.pending.values()) p.reject(new Error("closed"));
    state.pending.clear();
    setConn(false, "切れた。つなぎ直す");
    setTimeout(() => tryConnect(candidatePorts()), 1500);
  };
}

function setConn(ok, why) {
  $("conn").classList.toggle("ok", ok);
  $("conn").title = ok ? `ttl serve 127.0.0.1:${state.port}` : why || "";
  $("port").textContent = ok ? `:${state.port}` : "未接続";
  if (!ok) $("room-sub").textContent = why || "";
}

function call(cmd, args = {}) {
  return new Promise((resolve, reject) => {
    if (!state.ws) return reject(new Error("not connected"));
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
  const keep = state.current && state.rooms.find((r) => r.room_id === state.current);
  selectRoom(keep ? state.current : (state.rooms[0] || {}).room_id);
}

async function refreshRooms() {
  state.rooms = await call("room.list");
  state.busy = new Set(state.rooms.filter((r) => r.busy).map((r) => r.room_id));
  renderRooms();
  renderBusy();
}

// ------------------------------------------------------------ 見た目の小物

const COLORS = ["#fc96ab", "#4a8ac6", "#6cbf8f", "#f0a030", "#9b7fd1", "#e0707a", "#3fb6c8"];
function colorOf(key) {
  let h = 0;
  for (const c of String(key)) h = (h * 31 + c.codePointAt(0)) >>> 0;
  return COLORS[h % COLORS.length];
}
function avatar(key, label) {
  const el = document.createElement("div");
  el.className = "avatar";
  el.style.background = key === "user" ? "#87929e" : colorOf(key);
  el.textContent = (label || key || "?").trim().slice(0, 1);
  return el;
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

async function selectRoom(roomId) {
  if (!roomId) return;
  state.current = roomId;
  state.unread.delete(roomId);
  const r = roomOf(roomId);
  $("room-title").textContent = r.display_name;
  const purpose = { chat: "雑談部屋", work: "作業部屋", custom: `カスタム（${r.model || "chat"}）` }[r.purpose] || r.purpose;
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

function msgRow(speaker, name, cls) {
  const row = el("div", "msg " + cls);
  row.append(avatar(speaker, name));
  const col = el("div", "col");
  if (cls !== "user") col.append(el("div", "who", name));
  row.append(col);
  return { row, col };
}

function historyRow(m) {
  if (m.kind === "user") {
    const { row, col } = msgRow("user", m.name || "あなた", "user");
    col.append(el("div", "bubble", m.text));
    return row;
  }
  if (m.kind === "char") {
    const { row, col } = msgRow(m.speaker, m.name, "char" + (m.interrupted ? " cut" : ""));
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
  if (!text || !state.current) return;
  t.value = "";
  const r = roomOf(state.current);
  if (state.busy.has(state.current)) addSys(state.current, "（割り込み：返事を止めて先にこっちを処理する）");
  // ユーザー発言はカーネルからイベントで来ないので、先に置いておく（turn.end で履歴から描き直す）
  const { row, col } = msgRow("user", "あなた", "user");
  col.append(el("div", "bubble", text));
  $("talk-list").append(row);
  scrollDown();
  try {
    await call("room.post", { room_id: r.room_id, text });
    state.busy.add(r.room_id);
    renderBusy(); renderRooms();
  } catch (e) {
    addSys(r.room_id, `送れなかった: ${e.message}`);
  }
}

async function stop() {
  if (!state.current) return;
  try { await call("room.cancel", { room_id: state.current }); } catch (e) { addSys(state.current, `止められなかった: ${e.message}`); }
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
    if (t && d.text) { t.col.append(el("div", "bubble", d.text)); if (rid === state.current) scrollDown(); }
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
  } else if (ev === "distill.start") {
    addSys(rid, `🌙 ${charName(d.character_id)} を蒸留中…（${d.reason}）`);
  } else if (ev === "distill.end") {
    addSys(rid, d.ok ? `🌙 ${charName(d.character_id)} の蒸留おわり` : `蒸留に失敗した（${charName(d.character_id)}）`);
  } else if (ev === "notice") {
    addSys(null, d.line);
  } else if (ev === "artifact.open") {
    addSys(null, `📄 開く: ${d.path}${d.range ? " " + JSON.stringify(d.range) : ""}`);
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
  } else if (ev === "surface.attachment") {
    row.append(el("div", "line", `${d.kind}: ${d.preview}`));
  } else if (ev === "notice") {
    row.append(el("div", "line", d.line));
  } else if (!ev.startsWith("turn.") && ev !== "surface.cancel") {
    row.append(el("div", "line", JSON.stringify(d)));
  }
  return row;
}

function appendSurface(ev, d) {
  if (!surfaceVisible(d)) return;
  const list = $("surface-list");
  const stick = list.scrollHeight - list.scrollTop - list.clientHeight < 40;
  list.append(surfaceRow(ev, d));
  if (stick) list.scrollTop = list.scrollHeight;
}

function renderSurface() {
  const list = $("surface-list");
  list.replaceChildren(...surfaceLog.filter((x) => surfaceVisible(x.d)).map((x) => surfaceRow(x.ev, x.d)));
  list.scrollTop = list.scrollHeight;
}

// ------------------------------------------------------------ 入力

$("btn-send").onclick = send;
$("btn-stop").onclick = stop;
$("btn-distill").onclick = distill;
$("only-room").onchange = renderSurface;
$("btn-clear").onclick = () => { surfaceLog.length = 0; renderSurface(); };
$("text").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); }
});

tryConnect(candidatePorts());
