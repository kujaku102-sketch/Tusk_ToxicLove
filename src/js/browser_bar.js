// 内蔵ブラウザの URL バー（browser.html）。殻の browser_bar を呼んで、browser-state を受けて描くだけ。
"use strict";

const T = window.__TAURI__;
const $ = (id) => document.getElementById(id);
const call = (action, url) => T.core.invoke("browser_bar", { action, url }).then(draw).catch((e) => flash(String(e)));

let editing = false;

function draw(s) {
  if (!s || s.open === false) return;
  document.body.classList.toggle("loading", !!s.loading);
  document.body.classList.toggle("secure", String(s.url || "").startsWith("https://"));
  document.body.classList.toggle("hands-off", !!s.hands_off);
  $("b-hands").classList.toggle("on", !!s.hands_off);
  if (!editing) $("b-url").value = s.url || "";
}

function flash(why) {
  const u = $("b-url");
  u.animate([{ transform: "translateX(-4px)" }, { transform: "translateX(4px)" }, { transform: "none" }], { duration: 220 });
  console.warn("[TTL browser]", why);
}

// 打った文字を URL に。スキームが無ければ https://、空白入り・点なしは検索
function toUrl(text) {
  const t = text.trim();
  if (!t) return "";
  if (/^https?:\/\//i.test(t)) return t;
  if (/^(localhost|127\.0\.0\.1|\[::1\])(:\d+)?(\/|$)/i.test(t)) return "http://" + t;
  if (!/\s/.test(t) && /^[^/]+\.[a-z]{2,}(:\d+)?(\/.*)?$/i.test(t)) return "https://" + t;
  return "https://www.google.com/search?q=" + encodeURIComponent(t);
}

$("bar").addEventListener("submit", (e) => {
  e.preventDefault();
  const url = toUrl($("b-url").value);
  if (!url) return;
  editing = false;
  $("b-url").blur();
  call("go", url);
});
$("b-url").addEventListener("focus", () => { editing = true; setTimeout(() => $("b-url").select(), 0); });
$("b-url").addEventListener("blur", () => { editing = false; });
$("b-url").addEventListener("keydown", (e) => { if (e.key === "Escape") { editing = false; $("b-url").blur(); call("state"); } });
$("b-back").onclick = () => call("back");
$("b-fwd").onclick = () => call("forward");
$("b-reload").onclick = () => call(document.body.classList.contains("loading") ? "stop" : "reload");
$("b-hands").onclick = () => call("hands_off");

T.event.listen("browser-state", (e) => draw(e.payload));
call("state");
