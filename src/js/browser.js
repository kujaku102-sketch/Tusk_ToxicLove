// 内蔵ブラウザ（docs/spec/12_browser.md）。窓は殻（src-tauri/src/browser.rs）、判断は ttl-core。
// この画面がやるのは中継だけ：ttl-core の browser.cmd を殻の browser_exec に渡して、答えを browser.respond で返す。
// 殻が browser を持っていない（普通のブラウザで開いた画面・ブラウザを外した殻）なら何もしない＝キャラに browser_* が出ない。
"use strict";

const browser = { ok: null, open: false, url: "" };

async function browserSupported() {
  if (browser.ok !== null) return browser.ok;
  if (!Core.inTauri()) return (browser.ok = false);
  try {
    const s = await window.__TAURI__.core.invoke("browser_bar", { action: "state" });
    browser.ok = true;
    drawBrowserBtn(s);
  } catch (_) {
    browser.ok = false;  // コマンドが無い殻
  }
  return browser.ok;
}

// つながるたびに「この画面がブラウザを持っている」と名乗る（カーネルはそれを見て browser_* を出す）
async function attachBrowser() {
  if (!(await browserSupported())) return;
  $("btn-browser").hidden = false;
  Core.call("browser.attach").catch(() => {});
}

function drawBrowserBtn(s) {
  if (!s) return;
  if (s.open !== undefined) browser.open = !!s.open;
  if (s.url !== undefined) browser.url = String(s.url || "");
  const b = $("btn-browser");
  b.classList.toggle("on", browser.open);
  b.classList.toggle("hands-off", !!s.hands_off && browser.open);
  b.title = browser.url ? `ブラウザ: ${browser.url}` : "ブラウザ";
}

async function openUrlInBrowser(url) {
  if (!(await browserSupported()) || !url) return;
  try {
    const st = await window.__TAURI__.core.invoke("browser_show");
    drawBrowserBtn(st);
    await window.__TAURI__.core.invoke("browser_exec", { op: "open", args: { url }, who: null });
  } catch (e) {
    console.warn("[TTL] ブラウザで開けなかった:", e);
  }
}

async function onBrowserCmd(d) {
  const who = d.who || {};
  const cid = who.character_id;
  const args = { op: d.op, args: d.args || {}, who: cid ? { name: charName(cid), color: colorOf(cid) } : null };
  let res;
  try {
    res = { ok: true, result: await window.__TAURI__.core.invoke("browser_exec", args) };
  } catch (e) {
    res = { ok: false, error: String(e && e.message ? e.message : e) };
  }
  Core.call("browser.respond", { request_id: d.request_id, ...res }).catch(() => {});
}

function setupBrowser() {
  $("btn-browser").onclick = () => window.__TAURI__.core.invoke("browser_show").then(drawBrowserBtn).catch(() => {});
  if (!Core.inTauri() || !window.__TAURI__.event) return;
  window.__TAURI__.event.listen("browser-state", (e) => drawBrowserBtn(e.payload)).catch(() => {});
}
