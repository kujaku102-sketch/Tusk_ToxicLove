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
