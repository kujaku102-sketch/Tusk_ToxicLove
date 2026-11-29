// 画面全体で使う小物と状態。ES モジュールにはしない（Windows で .js の MIME が崩れる環境があるので素の script で読む）。
"use strict";

const $ = (id) => document.getElementById(id);
const SVG_NS = "http://www.w3.org/2000/svg";

const state = {
  rooms: [],
  chars: [],
  current: null,             // room_id
  live: new Map(),           // turn_id -> {room_id, el, col, name}
  unread: new Map(),         // room_id -> 件数
  busy: new Set(),           // 生成中の room_id
  attachments: [],           // 入力欄に付いている選択範囲メンション（docs/spec/07）
  marks: new Map(),          // room_id -> [{ts, node}] 画面だけの印（履歴から描き直しても消えないよう時刻で差し込む）
  files: [],
  dirs: [],
  origins: {},
  wsRoot: "",
  talkScreen: null,
  wsName: null,              // 右画面のファイル一覧が見ているワークスペース（ルームの workspace）
  fileWs: null,              // 開いているファイルのワークスペース
  preview: false,            // Markdown をプレビューで見る
};

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
}

function icon(name, cls) {
  const s = document.createElementNS(SVG_NS, "svg");
  s.setAttribute("class", "ic" + (cls ? " " + cls : ""));
  s.setAttribute("aria-hidden", "true");
  const u = document.createElementNS(SVG_NS, "use");
  u.setAttribute("href", `#i-${name}`);
  s.append(u);
  return s;
}

function store(key, value) { try { localStorage.setItem("ttl." + key, value); } catch (_) { /* 無くても動く */ } }
function load(key) { try { return localStorage.getItem("ttl." + key); } catch (_) { return null; } }

// 立ち絵アイコンが届くまでは、頭文字と色で見分ける
const COLORS = ["#f08aa0", "#4a8ac6", "#5fb88a", "#eea03a", "#9b7fd1", "#e0707a", "#3fb0c4"];
function colorOf(key) {
  let h = 0;
  for (const c of String(key)) h = (h * 31 + c.codePointAt(0)) >>> 0;
  return COLORS[h % COLORS.length];
}

// 絵があれば絵（src を渡さなければキャラの絵を探す）、無ければ頭文字に色
function avatar(key, label, cls, src) {
  const e = el("div", "avatar" + (cls ? " " + cls : ""), (label || key || "?").trim().slice(0, 1));
  e.style.background = key === "user" ? "#8792a2" : colorOf(key);
  if (src === undefined && key !== "user" && typeof charIconSrc === "function") src = charIconSrc(key);
  if (src) {
    const img = el("img");
    img.alt = "";
    img.draggable = false;
    img.src = src;
    img.onerror = () => { img.remove(); e.classList.remove("pic"); };
    e.classList.add("pic");
    e.append(img);
  }
  return e;
}

function charName(cid) {
  const c = state.chars.find((x) => x.character_id === cid);
  if (!c) return cid;
  const parts = c.display_name.split(/\s+/);
  return parts[parts.length - 1];  // 「虹牙 いろは」→「いろは」（@指名にも使う）
}

// ------------------------------------------------------------ 本文の @名前 をチップに

// キャラの別名（@で呼べる名前）と、キャラがユーザーを呼ぶ名前を、長い順に1本の正規表現へ
let mentionCache = { chars: null, re: null, map: null };
function mentionTable() {
  if (mentionCache.chars === state.chars) return mentionCache;
  const map = new Map();
  const add = (name, who) => {
    const k = String(name || "").trim().toLowerCase();
    if (k && !map.has(k)) map.set(k, who);
  };
  for (const c of state.chars || []) for (const a of c.aliases || []) add(a, c.character_id);
  for (const c of state.chars || []) add(c.user_name, "user");
  add("ユーザー", "user");
  const esc = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const alts = [...map.keys()].sort((a, b) => b.length - a.length)
    .map((k) => esc(k) + (/^[\x00-\x7f]+$/.test(k) ? "(?![A-Za-z0-9_])" : ""));
  const re = alts.length ? new RegExp(`[@＠](${alts.join("|")})[ \u3000]?`, "giu") : null;
  mentionCache = { chars: state.chars, re, map };
  return mentionCache;
}

function mentionChip(who, name) {
  const chip = el("span", "mention" + (who === "user" ? " me" : ""));
  chip.title = "@" + name;
  chip.append(avatar(who, name, "xs"), el("span", null, who === "user" ? name : charName(who)));
  if (who !== "user") chip.style.setProperty("--mc", memberColor(who));
  return chip;
}

// 吹き出し：@名前 はチップにして本文から切り離す（生の @ を本文にくっつけて見せない）
// キャラの1発言を吹き出しごとに（split_reply.py。吹き出しの間は空行）
// ```コード``` の中の空行では分けない
function replyParts(text) {
  const out = [];
  let cur = [], fence = false;
  for (const line of String(text || "").split("\n")) {
    if (!fence && !/[^ \t\u3000]/.test(line)) { out.push(cur.join("\n")); cur = []; continue; }
    if (/^[ \t]*```/.test(line)) fence = !fence;
    cur.push(line);
  }
  out.push(cur.join("\n"));
  return out.map((s) => s.trim()).filter(Boolean);
}

function bubble(text) {
  const b = el("div", "bubble");
  const { re, map } = mentionTable();
  const plain = (parent, s) => {
    if (!re) { parent.append(s); return; }
    let last = 0;
    for (const m of s.matchAll(re)) {
      if (m.index > last) parent.append(s.slice(last, m.index));
      parent.append(mentionChip(map.get(m[1].toLowerCase()), m[1]));
      last = m.index + m[0].length;
    }
    if (last < s.length) parent.append(s.slice(last));
  };
  // `code`・```ブロック```・URL・**強調** は文字の配色で（syntax.js）
  if (typeof richText === "function") richText(b, String(text || ""), plain);
  else plain(b, String(text || ""));
  return b;
}

// 流れるコメントなど1行で見せる所では、@名前 ごと落とす
function stripMentions(text) {
  const { re } = mentionTable();
  return re ? String(text || "").replace(re, "") : String(text || "");
}

// グループのメンバー色：メンバーの並び順で決め打ち（何番目なら何色）。個チャなどは今まで通り名前から
const MEMBER_COLORS = ["#e0507f", "#3d8be0", "#3fae6a", "#e8962e", "#9a6ce0", "#2bb3c0", "#d4b02a", "#e06a4a"];
function memberColor(cid, roomId) {
  const r = roomOf(roomId || state.current);
  const i = r && r.kind === "group" ? r.members.indexOf(cid) : -1;
  return i >= 0 ? MEMBER_COLORS[i % MEMBER_COLORS.length] : colorOf(cid);
}

function isGroup(roomId) {
  const r = roomOf(roomId || state.current);
  return !!r && r.kind === "group";
}

function roomOf(id) { return state.rooms.find((r) => r.room_id === id); }

function fmtTime(ts) {
  if (!ts) return "";
  const d = new Date(ts * 1000);
  return `${d.getHours()}:${String(d.getMinutes()).padStart(2, "0")}`;
}

function fmtSize(n) {
  return n < 1024 ? `${n} B` : n < 1048576 ? `${(n / 1024).toFixed(1)} KB` : `${(n / 1048576).toFixed(1)} MB`;
}

// character.json / ルームの talk_screen（"vanilla"、"iroha"、"talk_screens/iroha.css"）を名前にそろえる
function talkScreenName(value) {
  let name = String(value || "vanilla").replace(/\\/g, "/").split("/").pop();
  if (name.endsWith(".css")) name = name.slice(0, -4);
  return name || "vanilla";
}

let _toastTimer = null;
function showToast(msg, kind) {
  const box = $("toast");
  if (!box || !msg) return;
  box.textContent = String(msg);
  box.className = "toast" + (kind ? " " + kind : "");
  box.hidden = false;
  clearTimeout(_toastTimer);
  _toastTimer = setTimeout(() => { box.hidden = true; }, kind === "err" ? 4200 : 2200);
}
