// 左のルーム列と、中央のトーク。中身の判断（誰が答えるか・割り込み・整形・感情）は全部カーネル。
"use strict";

// ------------------------------------------------------------ ルーム列

function renderRooms() {
  for (const [kind, ul] of [["private", $("dm-list")], ["group", $("group-list")]]) {
    ul.replaceChildren();
    for (const r of state.rooms.filter((x) => x.kind === kind)) {
      const li = el("li", "room" + (r.room_id === state.current ? " active" : "") + (state.busy.has(r.room_id) ? " busy" : ""));
      li.title = r.display_name;
      li.append(roomAvatar(r), el("span", "name", r.display_name));
      if (kind === "group") li.append(el("span", "count", String(r.members.length)));
      if (state.busy.has(r.room_id)) li.append(el("span", "busy-dot"));
      const n = state.unread.get(r.room_id);
      if (n) li.append(el("span", "badge", n > 99 ? "99+" : String(n)));
      li.onclick = () => selectRoom(r.room_id);
      ul.append(li);
    }
  }
}

function roomAvatar(r, cls) {
  if (r.kind === "private") return avatar(r.members[0], charName(r.members[0]), cls);
  return avatar(r.room_id, r.display_name, "group" + (cls ? " " + cls : ""), roomIconSrc(r));
}

async function refreshRooms() {
  state.rooms = await Core.call("room.list");
  state.busy = new Set(state.rooms.filter((r) => r.busy).map((r) => r.room_id));
  renderRooms();
  renderBusy();
}

// ------------------------------------------------------------ トーク画面（docs/spec/09）

// 個チャはキャラのトーク画面、グループは vanilla。CSS 変数だけのファイルなので、差し替えるだけで見た目が変わる
function applyTalkScreen(value) {
  const name = talkScreenName(value);
  if (state.talkScreen === name) return;
  state.talkScreen = name;
  const link = document.createElement("link");
  link.rel = "stylesheet";
  link.href = Core.url(`/api/talk_screens/${encodeURIComponent(name)}.css`);
  link.dataset.talkScreen = name;
  const drop = () => { for (const old of document.querySelectorAll("link[data-talk-screen]")) if (old !== link) old.remove(); };
  link.onload = () => { drop(); syncSkin(); };
  link.onerror = () => { link.remove(); if (name !== "vanilla") { state.talkScreen = null; applyTalkScreen("vanilla"); } };
  document.head.append(link);
}

// ------------------------------------------------------------ ヘッダー

const PURPOSE_ICON = { chat: ["chat", "雑談"], work: ["work", "作業"] };
const MODEL_NAME = { chat: "対話モデル", work: "作業モデル", auto: "自動切替" };

async function selectRoom(roomId) {
  const r = roomOf(roomId);
  if (!r) return;
  const moved = state.current !== roomId;
  state.current = roomId;
  state.unread.delete(roomId);
  applyTalkScreen(effectiveScreen(r));
  renderEmo();
  // 立ち絵の出し入れ用に、表示ルームが変わったことを表面ログへ（room_change）
  if (moved) Core.call("room.focus", { room_id: roomId }).catch(() => {});
  const ws = r.workspace || "default";
  if (state.wsName !== ws) { state.wsName = ws; refreshFiles(); }
  $("room-avatar").replaceChildren(roomAvatar(r));
  $("room-title").textContent = r.display_name;
  const kind = $("room-kind");
  kind.replaceChildren();
  if (r.kind === "group") {
    const [ic, label] = PURPOSE_ICON[r.purpose] || ["gear", MODEL_NAME[r.model] || MODEL_NAME.chat];
    kind.append(icon(ic));
    kind.title = `${label} · ${r.room_id}`;
  }
  $("btn-distill").hidden = r.kind !== "private";
  renderReminderBell();
  renderMembers(r);
  renderModelChip();
  renderRooms();
  renderBusy();
  store("room", roomId);
  await renderHistory();
  renderSurface();
  if (typeof refreshBondIfOpen === "function") refreshBondIfOpen();
  if (typeof onPortraitRoom === "function") onPortraitRoom(r);
}

function renderMembers(r) {
  const box = $("members");
  box.replaceChildren();
  if (r.kind !== "group") return;
  for (const cid of r.members) {
    const b = el("button", "member tint");
    b.title = `@${charName(cid)}`;
    b.dataset.cid = cid;
    b.style.setProperty("--mc", memberColor(cid, r.room_id));
    const emo = el("span", "memo");  // そのキャラの感情（toxic の時だけ見える。skin.js の renderEmo）
    for (const [k, c] of EMO_KEYS) { const i = el("i"); i.dataset.k = k; i.style.setProperty("--c", c); emo.append(i); }
    b.append(avatar(cid, charName(cid), "xs"), el("span", null, charName(cid)), emo);
    b.onclick = () => mentionName(cid);
    box.append(b);
  }
  renderEmo();
}

function mentionName(cid) {
  const t = $("text");
  const tag = `@${charName(cid)} `;
  if (!t.value.includes(tag)) t.value = tag + t.value;
  t.focus();
  autoGrow();
}

// ------------------------------------------------------------ 吹き出し

// 履歴の本文には選択範囲メンションが「[📌 path:Ls-Le] + コード」の形で入っているので、見出しだけ取り出す
// コンソールの出力は「[💻 $ cmd · 0] + 囲み」、検索のヒットは「[🔍 語 · 12] + 囲み」（囲みは ``` 以上の長さ）
// ファイルの添付は「[📎 path]（…）」、画像は「[🖼 名前]」、声は「[🎤 0:12]」の1行
const ATT_RE = /\n*\[(📌|💻|🔍) ([^\]\n]+)\][^\n]*\n(`{3,})[^\n]*\n[\s\S]*?\n\3|\n*\[(📎|🖼|🎤) ([^\]\n]+)\][^\n]*/g;
const ATT_KIND = { "📌": "selection", "💻": "console", "🔍": "grep", "📎": "file", "🖼": "image", "🎤": "audio" };
function splitAttachments(text) {
  const atts = [];
  const body = (text || "").replace(ATT_RE, (_, m1, h1, _f, m2, h2) => {
    atts.push(m1 ? { kind: ATT_KIND[m1], head: h1 } : { kind: ATT_KIND[m2], head: h2 });
    return "";
  }).trim();
  return { body, atts };
}

function attLink(att) {
  const a = el("button", "att");
  const head = att.head;
  a.append(icon({ file: "clip", image: "image", audio: "mic", console: "terminal", grep: "search" }[att.kind] || "pin"),
    el("span", null, head));
  if (att.kind === "audio") return playable(a, att.url);
  if (att.kind === "console") { a.onclick = () => showSide("console"); return a; }
  if (att.kind === "grep") {
    a.onclick = () => { showSide("artifact"); setGrep(true, head.replace(/ · \d+\+?$/, "")); };
    return a;
  }
  if (att.kind === "image" && !att.path) { a.disabled = true; return a; }  // 貼り付けた画像はファイルが無い
  const m = /^(.*?)(?::L(\d+)-L(\d+))?$/.exec(att.path || head);
  a.onclick = () => openFile(m[1], m[2] ? { start_line: +m[2], end_line: +m[3] } : null);
  return a;
}

// 送った声は、その場でだけ聞き直せる（履歴から描き直したものは声を持っていない）
function playable(btn, url) {
  if (!url) { btn.disabled = true; return btn; }
  let au = null;
  btn.onclick = () => {
    if (!au) { au = new Audio(url); au.onended = () => btn.classList.remove("on"); }
    if (au.paused) { au.currentTime = 0; au.play(); btn.classList.add("on"); }
    else { au.pause(); btn.classList.remove("on"); }
  };
  return btn;
}

function msgRow(speaker, name, cls, roomId) {
  const row = el("div", "msg " + cls);
  if (!cls.startsWith("user") && isGroup(roomId)) {  // グループはメンバーごとに色分け
    row.classList.add("tint");
    row.style.setProperty("--mc", memberColor(speaker, roomId));
  }
  if (!cls.startsWith("user")) row.append(avatar(speaker, name));
  const col = el("div", "col");
  if (!cls.startsWith("user")) col.append(el("div", "who", name));
  row.append(col);
  return { row, col };
}

function stamp(col, ts) {
  if (ts) col.append(el("div", "time", fmtTime(ts)));
}

function userRow(text, heads, ts) {
  const { row, col } = msgRow("user", "", "user");
  if (text) col.append(bubble(text));
  for (const h of heads) col.append(attLink(h));
  stamp(col, ts);
  return row;
}

function cutMark() {
  const c = el("div", "cut-mark");
  c.title = "途中で止まった";
  c.append(icon("cut"));
  return c;
}

function sysLine(ic, text, cls) {
  const line = el("div", "sys" + (cls ? " " + cls : ""));
  if (ic) line.append(icon(ic));
  if (text instanceof Node) line.append(text);
  else if (text) line.append(el("span", null, text));
  return line;
}

function historyRow(m) {
  if (m.kind === "heartbeat") return null;  // 自発発話のきっかけ（ping）は見せない。キャラの返事だけ出す
  if (m.kind === "user") {
    const { body, atts } = splitAttachments(m.text);
    return userRow(body, atts, m.ts);
  }
  if (m.kind === "char") {
    const { row, col } = msgRow(m.speaker, m.name || charName(m.speaker), "char" + (m.interrupted ? " cut" : ""));
    if (m.turn_id) row.dataset.turn = m.turn_id;  // 書き換えた発言なら、あとで差分の小札を付ける（changes.js）
    // 短く連投：空行ごとに吹き出しを分ける。話したコード・URL（atts）は話した位置に差し込む
    const atts = Array.isArray(m.atts) ? m.atts.slice() : [];
    const text = String(m.text || "").trim();
    let at = 0;
    for (const part of replyParts(text)) {
      const start = Math.max(at, text.indexOf(part, at));
      while (atts.length && (atts[0].at || 0) <= start) col.append(speechAttachment(atts.shift()));
      col.append(bubble(part));
      at = start + part.length;
    }
    for (const a of atts) col.append(speechAttachment(a));
    if (m.interrupted) col.append(cutMark());
    stamp(col, m.ts);
    return row;
  }
  return sysLine(null, m.text);
}

// 今描いてあるルームと、描いた発言の id。turn.end では増えた分だけ足す（全部描き直さない）
const shown = { room: null, ids: new Set(), seq: 0 };
const HIST_MAX_ROWS = 200;

function rowOf(m) {
  const node = historyRow(m);
  if (node) { node.dataset.id = m.id; node.dataset.ts = m.ts || 0; }
  return node;
}

async function renderHistory() {
  const roomId = state.current;
  if (!roomId) return;
  const seq = ++shown.seq;
  const items = await Core.call("room.history", { room_id: roomId, limit: 100 });
  if (roomId !== state.current || seq !== shown.seq) return;
  const list = $("talk-list");
  const rows = items.map((m) => ({ ts: m.ts || 0, node: rowOf(m) })).filter((r) => r.node);
  for (const mk of state.marks.get(roomId) || []) {
    const i = rows.findIndex((r) => r.ts > mk.ts);
    rows.splice(i < 0 ? rows.length : i, 0, mk);
  }
  list.replaceChildren(...rows.map((r) => r.node));
  shown.room = roomId;
  shown.ids = new Set(items.map((m) => m.id));
  // 生成中の発言は履歴にまだ無いので、生きている吹き出しを後ろに付け直す
  for (const t of state.live.values()) if (t.room_id === roomId) list.append(t.el);
  scrollDown(true);
  decorateChanges(roomId, list);
}

// ts の順に、生きている吹き出しより前へ差し込む
function placeRow(list, node, ts) {
  let at = null;
  for (let n = list.lastElementChild; n; n = n.previousElementSibling) {
    if (n.dataset.live || +(n.dataset.ts || 0) > ts) at = n; else break;
  }
  list.insertBefore(node, at);
}

// turn.end：履歴の後ろだけ読んで、まだ描いていない発言を足す
async function appendHistory() {
  const roomId = state.current;
  if (!roomId) return;
  if (shown.room !== roomId) return renderHistory();
  const seq = ++shown.seq;
  const items = await Core.call("room.history", { room_id: roomId, limit: 30 });
  if (roomId !== state.current || seq !== shown.seq) return;
  if (shown.ids.size && items.length && !items.some((m) => shown.ids.has(m.id))) return renderHistory();  // 間が空いた
  const list = $("talk-list");
  const fresh = [];
  for (const m of items) {
    if (shown.ids.has(m.id)) continue;
    shown.ids.add(m.id);
    const ts = m.ts || 0;
    if (m.speaker === "user") {
      // 送った時に先に置いた行を本物にする（声の聞き直しを残すため、ふつうの発言は作り直さない）
      const pend = list.querySelector(".msg[data-pending]");
      if (pend && m.kind === "user") {
        delete pend.dataset.pending;
        pend.dataset.id = m.id;
        pend.dataset.ts = ts;
        continue;
      }
      const node = rowOf(m);
      if (pend) { if (node) pend.replaceWith(node); else pend.remove(); continue; }
      if (node) placeRow(list, node, ts);
      continue;
    }
    const node = rowOf(m);
    const live = m.turn_id && list.querySelector(`.msg[data-live="${CSS.escape(m.turn_id)}"]`);
    if (live) { if (node) live.replaceWith(node); else live.remove(); }
    else if (node) placeRow(list, node, ts);
    if (node && node.dataset.turn) fresh.push(node);
  }
  // 何も話さずに終わったターンの吹き出しを片づける
  for (const n of list.querySelectorAll(".msg[data-live]")) if (!state.live.has(n.dataset.live)) n.remove();
  while (list.childElementCount > HIST_MAX_ROWS) list.firstElementChild.remove();
  scrollDown();
  if (fresh.length) decorateChanges(roomId, list, fresh);
}

function scrollDown(force) {
  const l = $("talk-list");
  if (force || l.scrollHeight - l.scrollTop - l.clientHeight < 120) l.scrollTop = l.scrollHeight;
}

function addMark(roomId, node) {
  if (roomId) {
    if (!state.marks.has(roomId)) state.marks.set(roomId, []);
    const ts = Date.now() / 1000;
    node.dataset.ts = ts;
    state.marks.get(roomId).push({ ts, node });
    if (roomId !== state.current) return;
  }
  $("talk-list").append(node);
  scrollDown();
}

function addSys(roomId, ic, text, cls) { addMark(roomId, sysLine(ic, text, cls)); }

// ------------------------------------------------------------ 送る・止める・蒸留

async function send() {
  const t = $("text");
  const text = t.value.trim();
  const attachments = state.attachments.slice();
  if ((!text && !attachments.length) || !state.current || !Core.ws) return;
  // スラッシュコマンド（play.js）：画面だけのもの（/fx など）はここで済ませる。しぐさ（/pat）は見た目を出して送る
  const cmd = attachments.length ? null : interceptSlash(text);
  if (cmd && cmd.done) { t.value = ""; autoGrow(); return; }
  const roomId = state.current;
  t.value = "";
  autoGrow();
  state.attachments = [];
  renderChips();
  // ユーザー発言はイベントで来ないので先に置く（turn.end で履歴の本物と入れ替わる）
  const mine = userRow(cmd && cmd.action ? cmd.action.text || text : text, attachments.map(chipAtt), Date.now() / 1000);
  mine.dataset.pending = "1";
  mine.dataset.ts = Date.now() / 1000;
  $("talk-list").append(mine);
  scrollDown(true);
  try {
    // 画面用の絵（preview）は送らない。ワークスペースの画像はカーネルが path から読む
    await Core.call("room.post", { room_id: roomId, text, attachments: attachments.map(({ preview, url, ...x }) => x) });
    state.busy.add(roomId);
    renderBusy();
    renderRooms();
  } catch (e) {
    addSys(roomId, "alert", e.message, "error");
  }
}

async function stop() {
  if (!state.current) return;
  try { await Core.call("room.cancel", { room_id: state.current }); }
  catch (e) { addSys(state.current, "alert", e.message, "error"); }
}

async function distill() {
  const r = roomOf(state.current);
  if (!r || r.kind !== "private") return;
  try {
    const res = await Core.call("distill.run", { character_id: r.members[0], room_id: r.room_id });
    if (!res.distilled) addSys(r.room_id, "moon", "—");
  } catch (e) { addSys(r.room_id, "alert", e.message, "error"); }
}

function renderBusy() {
  const busy = !!state.current && state.busy.has(state.current);
  $("btn-stop").hidden = !busy;
  const speaking = [...state.live.values()].filter((t) => t.room_id === state.current);
  const box = $("typing");
  box.hidden = !busy;
  box.replaceChildren(...speaking.map((t) => avatar(t.speaker, t.name, "xs")), el("i", "dots"));
}

function autoGrow() {
  const t = $("text");
  t.style.height = "auto";
  t.style.height = `${Math.min(t.scrollHeight, 200)}px`;
}

// ------------------------------------------------------------ 選択範囲メンション（docs/spec/07）

function chipLabel(a) {
  if (a.kind === "selection") return `${a.path}:L${a.start_line}-L${a.end_line}`;
  if (a.kind === "console") return `$ ${a.command} · ${a.exit_code}`;
  if (a.kind === "grep") return `${a.query} · ${a.hits.length}${a.truncated ? "+" : ""}`;
  return a.path || a.name || "";
}

function chipAtt(a) {
  if (a.kind === "audio") return { kind: "audio", head: fmtSec(a.seconds), url: a.url };
  return { kind: a.kind, head: chipLabel(a), path: a.kind === "image" ? a.path : null };
}

function fmtSec(s) {
  const n = Math.floor(s || 0);
  return `${Math.floor(n / 60)}:${String(n % 60).padStart(2, "0")}`;
}

function renderChips() {
  const box = $("chips");
  box.replaceChildren();
  state.attachments.forEach((a, i) => {
    const c = el("span", "mchip" + (a.kind === "image" ? " img" : ""));
    if (a.kind === "selection" || a.kind === "console") {
      c.title = a.text.length > 300 ? a.text.slice(-300) : a.text;
      c.append(icon(a.kind === "console" ? "terminal" : "pin"), el("span", null, chipLabel(a)));
    } else if (a.kind === "grep") {
      c.title = a.hits.slice(0, 12).map((h) => `${h.path}:${h.line}`).join("\n");
      c.append(icon("search"), el("span", null, chipLabel(a)));
    } else if (a.kind === "image") {
      c.title = chipLabel(a);
      const img = document.createElement("img");
      img.src = a.data || a.preview || "";
      img.alt = "";
      c.append(img);
    } else {
      c.title = chipLabel(a);
      c.append(icon("clip"), el("span", null, chipLabel(a)));
    }
    const x = el("button", null);
    x.title = "外す";
    x.append(icon("x"));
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

// コンソールの出力・検索のヒットを、入力欄のチップにする（キャラにそのまま見せる）
const ATTACH_TEXT_MAX = 6000;
function attachConsole(e) {
  const both = [e.out, e.err ? (e.out ? "\n" : "") + e.err : ""].join("");
  state.attachments.push({
    kind: "console", command: e.command || "", cwd: e.cwd || ".",
    exit_code: e.running ? "…" : e.stopped ? "■" : e.exit_code,
    text: both.length > ATTACH_TEXT_MAX ? "…" + both.slice(-ATTACH_TEXT_MAX) : both,
  });
  renderChips();
  $("text").focus();
}

function attachGrep(query, hits, truncated) {
  state.attachments.push({
    kind: "grep", query, truncated: !!truncated || hits.length > 60,
    hits: hits.slice(0, 60).map((h) => ({ path: h.path, line: h.line, text: h.text })),
  });
  renderChips();
  $("text").focus();
}
