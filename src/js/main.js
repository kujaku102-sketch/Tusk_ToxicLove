// 起動と、ttl-core から来るイベント（表面ログ）の振り分け。
"use strict";

// ------------------------------------------------------------ 接続

function setConn(ok, why) {
  $("app").classList.toggle("offline", !ok);
  $("conn").classList.toggle("ok", ok);
  $("conn").title = ok ? `ttl-core ${Core.host}` : why || "ttl-core";
}

let kernelMonacoBases = [];
let sideInitialized = false;

function ensureSideReady() {
  startEditor(kernelMonacoBases);
  if (!sideInitialized) {
    sideInitialized = true;
    refreshFiles();
  }
}

// ttl setup から「ここを開いて」（起動の引数 --settings keys / ?settings=keys、開いている時は gui.open イベント）
async function openView(v) {
  if (!v || v.view !== "settings") return;
  openSettings(document.querySelector(`.set-tabs [data-set="${CSS.escape(String(v.tab || ""))}"]`) ? v.tab : "keys");
  try { if (Core.inTauri()) await window.__TAURI__.window.getCurrentWindow().setFocus(); } catch (_) { /* 前に出せなくても開くだけ */ }
}

let startViewDone = false;
async function startView() {
  if (startViewDone) return null;
  startViewDone = true;
  const q = new URLSearchParams(location.search).get("settings");
  if (q) return { view: "settings", tab: q };
  try { return Core.inTauri() ? await window.__TAURI__.core.invoke("start_view") : null; } catch (_) { return null; }
}

Core.onOpen = async () => {
  setConn(true);
  Core.call("gui.hello").catch(() => {});
  attachBrowser();
  try {
    // 依存のない初期 RPC を並列化して起動を短縮（docs/IDE_BACKLOG_AND_PERF.md §3.3）
    const [cfg, chars] = await Promise.all([
      Core.call("gui.config"),
      Core.call("character.list"),
      loadGui(),
      refreshRooms(),
    ]);
    kernelMonacoBases = cfg.monaco_base ? [Core.url(cfg.monaco_base)] : [];
    state.chars = chars;
    applyUiIcons();
    loadCommands();
    loadScreens().catch(() => {});
    const want = state.current || load("room");
    await selectRoom(roomOf(want) ? want : (state.rooms[0] || {}).room_id);
    // 右ペインが閉じている間は Monaco 初期化とファイル一覧取得を遅延する
    if (!$("app").classList.contains("no-side")) {
      ensureSideReady();
    }
    refreshReminders();
    refreshMerge();
    refreshSyncBtn();
    refreshSabbath(true);
    syncDevMark();
    if (typeof checkOnboardingKeys === "function") checkOnboardingKeys();
    openView(await startView());
  } catch (e) {
    console.warn("[TTL] 起動に失敗:", e);
  }
};

Core.onClose = (why) => {
  setConn(false, why);
  state.live.clear();
  state.busy.clear();
  renderBusy();
  renderRooms();
};

// Monaco の探し方：ttl-core の手元（/vendor/monaco/vs）→ 同梱（./vendor/monaco/vs、scripts/fetch_monaco.py で置く）→ CDN → 素のテキスト欄
let editorStarted = false;
async function startEditor(kernelBases) {
  if (editorStarted) return;
  editorStarted = true;
  await editor.init([...kernelBases, "./vendor/monaco/vs"]);
  onEditorChange();
}

// ------------------------------------------------------------ イベント

Core.onEvent = (ev, d) => {
  if (ev === "gui.open") { openView(d); return; }
  pushSurface(ev, d);
  const rid = d.room_id;
  if (ev === "turn.start") {
    state.busy.add(rid);
    const name = charName(d.speaker);
    const { row, col } = msgRow(d.speaker, name, "char live", rid);
    row.dataset.live = d.turn_id;  // turn.end で履歴の本物と入れ替える（talk.js appendHistory）
    // 返事は1本にまとまるまで見せない（表面ログの細切れが並ばないように）。それまでは「入力中」の点
    const dots = el("div", "bubble typing-bubble");
    dots.append(el("i"), el("i"), el("i"));
    col.append(dots);
    state.live.set(d.turn_id, { room_id: rid, el: row, col, dots, name, speaker: d.speaker, chunks: [], bubble: 0, mark: 0 });
    if (rid === state.current) { $("talk-list").append(row); scrollDown(); }
  } else if (ev === "speech.chunk") {
    const t = state.live.get(d.turn_id);
    if (t && d.text) {
      // 短く連投（split_reply）：次の吹き出しの言葉が来たら、言い終わった吹き出しを先に出す。最後の1つは turn.end で履歴から
      if (d.bubble != null && d.bubble > t.bubble) {
        const said = t.chunks.slice(t.mark).join("");
        if (said) { t.dots.before(bubble(said)); if (rid === state.current) scrollDown(); }
        t.bubble = d.bubble;
        t.mark = t.chunks.length;
      }
      t.chunks.push(d.text);  // 溜めるだけ。turn.end で履歴から描き直す
    }
    noteEmo(rid, d.voice_emotion, d.speaker);
    if (typeof onPortraitSpeech === "function") onPortraitSpeech(rid, d.speaker, d.mode, d.voice_emotion);
    if (rid !== state.current && d.text) state.unread.set(rid, (state.unread.get(rid) || 0) + 1);
  } else if (ev === "surface.cancel") {
    const t = state.live.get(d.turn_id);
    if (t) {
      // 止めた時は、そこまでに話した分を1本で出す
      const said = t.chunks.slice(t.mark).join("");
      if (said) t.dots.replaceWith(bubble(said)); else t.dots.remove();
      t.el.classList.add("cut");
      t.col.append(cutMark());
    }
  } else if (ev === "surface.attachment") {
    const t = state.live.get(d.turn_id);
    if (t) {
      t.dots.before(speechAttachment(d));
    }
  } else if (ev === "turn.end") {
    const t = state.live.get(d.turn_id);
    if (t) flowSpeech(rid, t.speaker, t.name, t.chunks.join(""));  // チャットを見ていなければ画面に流す（play.js）
    state.live.delete(d.turn_id);
    // 履歴が正。増えた分だけ足す。ファイル一覧は workspace.changed 受信時だけ更新して雑談ターンを軽くする
    if (rid === state.current) appendHistory();
    if (typeof refreshBondIfOpen === "function") refreshBondIfOpen();
    refreshRooms();
    refreshReminders();
  } else if (ev === "workspace.changed") {
    if (!$("app").classList.contains("no-side") || sideInitialized) {
      refreshFilesSoon();
      reloadOpenFile();
    }
  } else if (ev.startsWith("console.")) {
    onConsoleEvent(ev, d);
  } else if (ev === "distill.start") {
    addSys(rid, "moon", el("span", "pending", charName(d.character_id)));
  } else if (ev === "distill.end") {
    const s = el("span", null, charName(d.character_id));
    s.append(icon(d.ok ? "check" : "alert"));
    addSys(rid, "moon", s, d.ok ? "" : "error");
    refreshSyncBtn();  // 蒸留で記憶が変わる（送っていない数が増える）
  } else if (ev === "notice") {
    addSys(null, null, d.line);
  } else if (ev === "artifact.open") {
    refreshFiles().then(() => openFile(d.path, d.range, d.workspace));
  } else if (ev === "browser.cmd") {
    onBrowserCmd(d);
    return;
  } else if (ev === "sabbath.status" || ev === "hub.seeds" || ev === "hub.stickies") {
    onSabbathEvent(ev, d);
    return;
  } else if (ev === "approval.request") {
    requestApproval(d);
  } else if (ev === "permissions.changed") {
    if (document.querySelector('[data-pane="cmd"]:not([hidden])')) loadCmd();
  } else if (ev === "approval.done") {
    approvalDone(d);
  } else if (ev === "reminder.fired") {
    addSys(rid, "bell", d.text);
    refreshReminders();
  } else if (ev === "icon.updated" || ev === "characters.changed") {
    refreshIcons();
  } else if (ev === "changes.reverted") {
    if ($("dlg-changes").open && chg.cur && chg.cur.turn_id === d.turn_id) reloadTurn(d.turn_id);
    afterRevert();
  } else if (ev === "memory.conflicts") {
    refreshMerge();
  } else if (ev === "memory.targets") {
    refreshSyncBtn();
  } else if (ev === "ui_icons.changed") {
    applyUiIcons();
  } else if (ev === "tool.status") {
    if (typeof onToolStatus === "function") onToolStatus(d);
    return;
  } else if (ev === "room.rewound") {
    if (rid === state.current) renderHistory();
    refreshRooms();
  } else if (ev === "room.updated" || ev === "room.deleted") {
    refreshRooms().then(() => {
      if (!roomOf(state.current) && state.rooms[0]) selectRoom(state.rooms[0].room_id);
    });
  }
  renderBusy();
  renderRooms();
};

// ------------------------------------------------------------ 入力・閉じる時

function setupInput() {
  $("btn-send").onclick = send;
  $("btn-stop").onclick = stop;
  $("btn-distill").onclick = distill;
  const t = $("text");
  t.addEventListener("input", autoGrow);
  t.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); }
  });
}

function setupClose() {
  // ブラウザで開いている時
  window.addEventListener("beforeunload", (e) => { if (editor.anyDirty()) { e.preventDefault(); e.returnValue = ""; } });
  // Tauri の殻の中：未保存タブがあれば閉じる前に聞く
  const T = window.__TAURI__;
  if (!T || !T.window || !T.window.getCurrentWindow) return;
  const win = T.window.getCurrentWindow();
  win.onCloseRequested(async (e) => {
    const dirty = editor.dirtyTabs();
    if (!dirty.length) return;
    e.preventDefault();
    for (const tab of dirty) {
      editor.switchTab(tab.key);
      const answer = await askUnsaved(tab.path);
      if (answer === "cancel") return;
      if (answer === "save" && !(await save())) return;
      editor.markClean(tab.key);
    }
    await win.destroy();
  });
}

setupSide();
setupDialogs();
setupEmo();
setupDanmaku();
setupSlash();
setupPalette();
setupInput();
setupClose();
setupBrowser();
if (typeof setupBond === "function") setupBond();
if (typeof setupPortrait === "function") setupPortrait();
setupSabbath();
setConn(false);
Core.connect(false);
// つながらなくても右画面が開いている時だけ Monaco を遅延起動
setTimeout(() => { if (!$("app").classList.contains("no-side")) startEditor([]); }, 10000);
