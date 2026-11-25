// 右画面のコンソール。自分で打ったコマンドも、キャラの run_cmd も、出た分から流れてくる。
// 走っている間は ■ で止める。出力は 💬 で入力欄にチップとして貼って、そのままキャラに見せられる。
"use strict";

const consoleLog = [];               // { id, source, speaker, speaker_name, command, cwd, ts, out, err, running, exit_code, node }
const consoleById = new Map();
const consoleHist = { list: [], at: -1 };
const CONSOLE_KEEP = 100;
const CONSOLE_TEXT_MAX = 200_000;

function consoleEntry(d) {
  let e = d.id ? consoleById.get(d.id) : null;
  if (!e) {
    e = { id: d.id || `x${Date.now()}`, out: "", err: "", running: false, node: null };
    consoleLog.push(e);
    if (d.id) consoleById.set(d.id, e);
    while (consoleLog.length > CONSOLE_KEEP) {
      const old = consoleLog.shift();
      consoleById.delete(old.id);
      if (old.node) old.node.remove();
    }
  }
  for (const k of ["source", "speaker", "speaker_name", "command", "cwd", "room_id"]) if (d[k] != null) e[k] = d[k];
  if (!e.ts) e.ts = d.ts || Date.now() / 1000;
  return e;
}

function clip(text) { return text.length > CONSOLE_TEXT_MAX ? "…" + text.slice(-CONSOLE_TEXT_MAX) : text; }

// ------------------------------------------------------------ イベント（main.js から）

function onConsoleEvent(ev, d) {
  if (ev === "console.start") {
    const e = consoleEntry(d);
    e.running = true;
    paintConsole(e, true);
  } else if (ev === "console.chunk") {
    const e = consoleById.get(d.id);
    if (!e) return;
    if (d.stream === "stderr") e.err = clip(e.err + d.text); else e.out = clip(e.out + d.text);
    appendConsoleText(e, d.stream, d.text);
  } else if (ev === "console.output") {
    const e = consoleEntry(d);
    e.running = false;
    e.exit_code = d.exit_code;
    e.stopped = !!d.stopped;
    e.timed_out = !!d.timed_out;
    if (!e.out && !e.err) { e.out = d.stdout || ""; e.err = d.stderr || ""; }  // 始まりを見ていなかった分
    paintConsole(e, false);
  }
}

// 古い呼び名（エラーを出した時など、まとめて1件だけ足す）
function pushConsole(d) { onConsoleEvent("console.output", d); }

// ------------------------------------------------------------ 描く

function consolePane() {
  const pane = $("pane-console");
  return pane && !pane.hidden ? $("console-list") : null;
}

function paintConsole(e, scroll) {
  const list = consolePane();
  if (!list) return;
  const stick = list.scrollHeight - list.scrollTop - list.clientHeight < 40;
  const node = consoleRow(e);
  if (e.node && e.node.isConnected) e.node.replaceWith(node); else list.append(node);
  e.node = node;
  if (scroll || stick) list.scrollTop = list.scrollHeight;
}

function appendConsoleText(e, stream, text) {
  const list = consolePane();
  if (!list || !e.node || !e.node.isConnected) return;
  const stick = list.scrollHeight - list.scrollTop - list.clientHeight < 40;
  const cls = stream === "stderr" ? "console-err" : "console-out";
  let pre = e.node.querySelector("pre." + cls);
  if (!pre) { pre = el("pre", cls); e.node.append(pre); }
  pre.append(document.createTextNode(text));
  if (stick) list.scrollTop = list.scrollHeight;
}

function consoleRow(e) {
  const box = el("div", "console-entry" + (e.running ? " running" : ""));
  const head = el("div", "console-head");
  const ts = new Date((e.ts || Date.now() / 1000) * 1000).toLocaleTimeString();
  const who = e.source === "agent" ? (e.speaker_name || charName(e.speaker) || "agent") : "";
  head.append(el("span", "ts", ts));
  if (who) head.append(el("span", "who", who));
  head.append(el("span", "ccmd", `$ ${e.command || ""}`));
  if (e.running) {
    head.append(actBtn("stop", "", () => Core.call("workspace.exec_stop", { id: e.id }).catch(() => {}), "stop"));
  } else {
    const bad = e.exit_code !== 0;
    const rc = el("span", "rc" + (bad ? " err" : ""));
    if (e.stopped) rc.append(icon("stop"));
    else if (e.timed_out) rc.append(icon("clock"));
    else rc.textContent = String(e.exit_code);
    head.append(rc);
  }
  head.append(actBtn("chat", "", () => attachConsole(e), "show"));
  box.append(head);
  if (e.out) box.append(el("pre", "console-out", e.out));
  if (e.err) box.append(el("pre", "console-err", e.err));
  return box;
}

function renderConsole() {
  const list = consolePane();
  if (!list) return;
  const nodes = consoleLog.map((e) => (e.node = consoleRow(e)));
  list.replaceChildren(...nodes);
  list.scrollTop = list.scrollHeight;
}

// ------------------------------------------------------------ 打つ

function runConsole(cmd) {
  const id = `u${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`;
  consoleHist.list.push(cmd);
  if (consoleHist.list.length > 50) consoleHist.list.shift();
  consoleHist.at = -1;
  Core.call("workspace.exec", { workspace: state.wsName, room_id: state.current, command: cmd, id })
    .catch((err) => onConsoleEvent("console.output", {
      id, source: "user", command: cmd, exit_code: 1, stdout: "", stderr: err.message, ts: Date.now() / 1000,
    }));
}

function setupConsole() {
  $("btn-console-clear").onclick = () => {
    for (let i = consoleLog.length - 1; i >= 0; i--) {
      if (consoleLog[i].running) continue;
      consoleById.delete(consoleLog[i].id);
      consoleLog.splice(i, 1);
    }
    renderConsole();
  };
  const inp = $("console-cmd");
  $("console-form").onsubmit = (e) => {
    e.preventDefault();
    const cmd = (inp.value || "").trim();
    if (!cmd) return;
    inp.value = "";
    runConsole(cmd);
  };
  inp.addEventListener("keydown", (e) => {
    if (e.isComposing || (e.key !== "ArrowUp" && e.key !== "ArrowDown")) return;
    const h = consoleHist;
    if (!h.list.length) return;
    e.preventDefault();
    if (e.key === "ArrowUp") h.at = h.at < 0 ? h.list.length - 1 : Math.max(0, h.at - 1);
    else h.at = h.at < 0 ? -1 : h.at + 1 >= h.list.length ? -1 : h.at + 1;
    inp.value = h.at < 0 ? "" : h.list[h.at];
  });
}
