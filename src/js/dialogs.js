// ダイアログ：run_cmd・内蔵ブラウザで押す／入れる前の確認、グループを作る、未保存の確認。
// window.confirm は使わない（Tauri の WebView によっては出ない）。
"use strict";

// ------------------------------------------------------------ run_cmd の実行前確認

const approvals = { queue: [], shown: null, cmds: new Map() };  // cmds: request_id -> command（断った印に使う）

function cwdPath(cwd) {
  const root = state.wsRoot;
  const rel = cwd && cwd !== "." ? cwd : "";
  if (!root) return rel || ".";
  const sep = root.includes("\\") ? "\\" : "/";
  return rel ? root.replace(/[\\/]$/, "") + sep + rel.replace(/\//g, sep) : root;
}

function requestApproval(req) {
  approvals.queue.push(req);
  approvals.cmds.set(req.request_id, req.command);
  showNextApproval();
}

function showNextApproval() {
  if (approvals.shown || !approvals.queue.length) return;
  const req = approvals.queue[0];
  approvals.shown = req;
  const name = charName(req.character_id);
  $("ap-who").replaceChildren(avatar(req.character_id, name, "xs"), el("span", null, `${name}のリクエスト`));
  // 内蔵ブラウザ（browser_click / browser_type）・ファイル変更（*_artifact）・outside_path・run_cmd で出し分ける
  const tool = String(req.tool || "");
  const web = tool.startsWith("browser_");
  const fileWrite = tool.endsWith("_artifact");
  const typing = tool === "browser_type";
  const outside = tool === "outside_path";
  const isMcp = tool === "mcp_tool";
  const shot = tool === "sabbath_watch";
  $("ap-title").textContent = outside
    ? OUTSIDE_TITLE[req.op] || OUTSIDE_TITLE.read
    : shot
      ? "画面を撮っていい？"
      : isMcp
      ? "MCP ツールを実行する？"
      : web
        ? (typing ? "これ入力する？" : "これ押す？")
        : fileWrite
          ? "ファイル変更を反映する？"
          : "コマンド実行する？";
  $("ap-yes").textContent = outside ? "今回だけ" : shot ? "撮る" : web ? (typing ? "入力" : "押す") : fileWrite ? "反映" : "実行";
  $("dlg-approval").classList.toggle("web", web);
  $("dlg-approval").classList.toggle("outside", outside);
  $("ap-cmd").textContent = outside
    ? req.path
    : web
      ? (typing ? req.text : `「${req.target || ""}」`)
      : fileWrite
        ? (req.diff || req.command || "")
        : req.command;
  if (web && typing && req.target) $("ap-cmd").dataset.into = req.target; else delete $("ap-cmd").dataset.into;
  $("ap-cwd").textContent = outside ? "" : isMcp ? `MCP サーバー: ${req.server || ""}` : `場所: ${web ? req.url || "" : fileWrite ? req.path || "" : cwdPath(req.cwd)}`;
  $("ap-cwd").hidden = outside;
  // 「〜を常に許可」：プログラム名・サイト・フォルダを白リストへ（設定のコマンドの所で見て消せる）
  const al = req.always && req.always.value ? req.always : null;
  $("ap-always").hidden = !al;
  if (al) {
    const v = String(al.value);
    const short = al.kind === "folder" ? v.split(/[\\/]/).filter(Boolean).pop() || v : v;
    $("ap-always").replaceChildren(icon(ALWAYS_ICON[al.kind] || "unlock"), el("span", null, `${short}を常に許可`));
    $("ap-always").title = v;
  }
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
  $("dlg-approval").showModal();
  requestAnimationFrame(() => requestAnimationFrame(() => {
    bar.style.transition = `transform ${total}ms linear`;
    bar.style.transform = "scaleX(0)";
  }));
}

const OUTSIDE_TITLE = { read: "外のファイル読む？", write: "外のファイル書く？", delete: "外のファイル消す？",
  move: "外のファイル動かす？", run: "外でコマンド実行する？" };
const ALWAYS_ICON = { program: "terminal", site: "globe", folder: "folder", mcp: "puzzle" };

function closeApproval(requestId) {
  approvals.queue = approvals.queue.filter((a) => a.request_id !== requestId);
  const shown = approvals.shown;
  if (shown && shown.request_id === requestId) {
    clearInterval(shown.timer);
    approvals.shown = null;
    if ($("dlg-approval").open) $("dlg-approval").close();
  }
  showNextApproval();
}

async function answerApproval(approved, always = false) {
  const req = approvals.shown;
  if (!req) return;
  try { await Core.call("approval.respond", { request_id: req.request_id, approved, always }); }
  catch (e) { addSys(req.room_id, "alert", e.message, "error"); }
  closeApproval(req.request_id);
}

function approvalDone(d) {
  const cmd = approvals.cmds.get(d.request_id);
  approvals.cmds.delete(d.request_id);
  if (!d.approved && cmd) {
    // 断ったコマンドは取り消し線で残す
    addMark(d.room_id, sysLine("ban", el("s", null, cmd), "cancelled"));
  }
  closeApproval(d.request_id);
}

// ------------------------------------------------------------ グループを作る

function openRoomDialog() {
  if (!Core.ws) return;
  const box = $("room-members");
  box.replaceChildren();
  $("form-room").reset();
  for (const c of state.chars.filter((x) => x.enabled)) {
    const b = el("button", "mtoggle on");
    b.type = "button";
    b.dataset.id = c.character_id;
    b.title = c.display_name;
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
    const room = await Core.call("room.create", args);
    $("dlg-room").close();
    await refreshRooms();
    selectRoom(room.room_id);
  } catch (e) {
    if (/FileExists/.test(e.message)) { $("form-room").elements.room_id.classList.add("bad"); $("room-err").textContent = "ID 重複"; }
    else $("room-err").textContent = e.message;
  }
}

// ------------------------------------------------------------ 未保存の確認（"save" / "discard" / "cancel"）

function askUnsaved(path) {
  const dlg = $("dlg-unsaved");
  $("us-file").textContent = path;
  return new Promise((resolve) => {
    const done = (answer) => {
      for (const b of dlg.querySelectorAll("button")) b.onclick = null;
      dlg.oncancel = null;
      if (dlg.open) dlg.close();
      resolve(answer);
    };
    for (const b of dlg.querySelectorAll("button")) b.onclick = () => done(b.dataset.answer);
    dlg.oncancel = (e) => { e.preventDefault(); done("cancel"); };
    dlg.showModal();
    dlg.querySelector('[data-answer="save"]').focus();
  });
}

function setupDialogs() {
  $("btn-new-room").onclick = openRoomDialog;
  $("room-cancel").onclick = () => $("dlg-room").close();
  $("form-room").onsubmit = createRoom;
  for (const r of document.querySelectorAll('#form-room input[name="purpose"]')) {
    r.onchange = () => { $("room-model").hidden = r.value !== "custom" || !r.checked; };
  }
  $("ap-yes").onclick = () => answerApproval(true);
  $("ap-no").onclick = () => answerApproval(false);
  $("ap-always").onclick = () => answerApproval(true, true);
  $("dlg-approval").addEventListener("cancel", (e) => { e.preventDefault(); answerApproval(false); });
}
