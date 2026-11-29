// ルーム設定ダイアログとヘッダーのリマインダーベル。
"use strict";

const rs = { room: null, screen: null, confirmDelete: false };

async function openRoomSettings() {
  const r = roomOf(state.current);
  if (!r || !Core.ws) return;
  rs.room = r;
  rs.confirmDelete = false;
  const f = $("form-rs");
  f.reset();
  $("rs-err").textContent = "";
  const group = r.kind === "group";
  for (const n of document.querySelectorAll("#dlg-rs .group-only")) n.hidden = !group;
  $("rs-avatar").replaceChildren(editAvatar(roomAvatar(r), { room_id: r.room_id }));
  const name = $("rs-name");
  name.value = r.display_name;
  name.readOnly = !group;
  name.tabIndex = group ? 0 : -1;
  const box = $("rs-members");
  box.replaceChildren();
  box.hidden = !group;
  if (group) {
    for (const c of state.chars.filter((x) => x.enabled || r.members.includes(x.character_id))) {
      const b = el("button", "mtoggle" + (r.members.includes(c.character_id) ? " on" : ""));
      b.type = "button";
      b.dataset.id = c.character_id;
      b.title = c.display_name;
      b.append(avatar(c.character_id, charName(c.character_id)), el("span", null, charName(c.character_id)));
      b.onclick = () => b.classList.toggle("on");
      box.append(b);
    }
  }
  f.elements.purpose.value = r.purpose || "chat";
  f.elements.model.value = r.model || "chat";
  $("rs-model").hidden = f.elements.purpose.value !== "custom";
  f.elements.order.value = r.order || "";
  const a2a = r.a2a || {};
  let defaults = {};
  try { defaults = (await Core.call("settings.get", { key: "router.a2a" })) || {}; } catch (_) { /* 既定値で */ }
  f.elements.a2a.checked = a2a.enabled != null ? a2a.enabled : defaults.enabled !== false;
  f.elements.max_hops.value = a2a.max_hops != null ? a2a.max_hops : (defaults.max_hops != null ? defaults.max_hops : 4);
  f.elements.split_reply.value = r.split_reply == null ? "" : (r.split_reply ? "on" : "off");
  rs.screen = talkScreenName(r.talk_screen);
  const sw = $("rs-screens");
  sw.replaceChildren();
  try {
    await loadScreens(true);
    for (const t of screens.list) sw.append(swatch(t.name, t.name === rs.screen, (n, b) => { rs.screen = n; pickOne(sw, b); }));
  } catch (_) { /* 古いカーネル */ }
  const sel = $("rs-ws");
  sel.replaceChildren();
  try {
    const roots = await Core.call("workspace.roots");
    for (const [n, p] of Object.entries(roots)) {
      const o = el("option", null, n === "default" ? `— ${p}` : `${n}  ${p}`);
      o.value = n;
      sel.append(o);
    }
  } catch (_) {
    const o = el("option", null, "既定");
    o.value = "default";
    sel.append(o);
  }
  sel.value = r.workspace || "default";
  if (group) mountSyncPicker($("rs-sync"), "group", r.room_id);
  else $("rs-sync").replaceChildren();
  syncDelete();
  $("dlg-rs").showModal();
}

function syncDelete() {
  const b = $("rs-delete");
  b.classList.toggle("armed", rs.confirmDelete);
  b.replaceChildren(icon(rs.confirmDelete ? "check" : "trash"));
  b.title = rs.confirmDelete ? "消す（もう一度）" : "消す";
}

async function saveRoomSettings(ev) {
  ev.preventDefault();
  const r = rs.room;
  const f = $("form-rs").elements;
  const changes = {
    purpose: f.purpose.value,
    talk_screen: rs.screen,
    workspace: f.workspace.value || "default",
    split_reply: f.split_reply.value === "" ? null : f.split_reply.value === "on",
  };
  if (changes.purpose === "custom") changes.model = f.model.value;
  if (r.kind === "group") {
    changes.display_name = f.display_name.value.trim();
    changes.members = [...$("rs-members").querySelectorAll(".mtoggle.on")].map((b) => b.dataset.id);
    changes.order = f.order.value || null;
    changes.a2a = { enabled: f.a2a.checked, max_hops: Number(f.max_hops.value) || 0 };
  } else if (talkScreenName(r.talk_screen) === rs.screen) {
    delete changes.talk_screen;
  }
  try {
    await Core.call("room.update", { room_id: r.room_id, ...changes });
    $("dlg-rs").close();
    state.talkScreen = null;
    await refreshRooms();
    await selectRoom(r.room_id);
  } catch (e) {
    $("rs-err").textContent = e.message;
  }
}

async function deleteRoom() {
  if (!rs.confirmDelete) { rs.confirmDelete = true; syncDelete(); return; }
  try {
    await Core.call("room.delete", { room_id: rs.room.room_id });
    $("dlg-rs").close();
    await refreshRooms();
    const first = state.rooms[0];
    if (first) selectRoom(first.room_id);
  } catch (e) { $("rs-err").textContent = e.message; }
}

// ------------------------------------------------------------ リマインダー（ヘッダーのベル）

const reminders = { list: [] };

async function refreshReminders() {
  try { reminders.list = await Core.call("reminder.list"); } catch (_) { reminders.list = []; }
  renderReminderBell();
}

function renderReminderBell() {
  const mine = reminders.list.filter((x) => x.room_id === state.current);
  $("btn-reminders").hidden = !mine.length;
  $("reminder-count").textContent = mine.length > 1 ? String(mine.length) : "";
  if (!$("reminder-pop").hidden) renderReminderPop();
}

function renderReminderPop() {
  const pop = $("reminder-pop");
  const mine = reminders.list.filter((x) => x.room_id === state.current).sort((a, b) => a.at - b.at);
  if (!mine.length) { pop.hidden = true; return; }
  pop.replaceChildren(...mine.map((r) => {
    const row = el("div", "rem");
    const d = new Date(r.at * 1000);
    const today = new Date().toDateString() === d.toDateString();
    row.append(
      avatar(r.character_id, charName(r.character_id), "xs"),
      el("span", "when", (today ? "" : `${d.getMonth() + 1}/${d.getDate()} `) + fmtTime(r.at)),
      el("span", "what", r.text)
    );
    const x = el("button", "icon xs");
    x.title = "取り消す";
    x.append(icon("x"));
    x.onclick = async () => { await Core.call("reminder.cancel", { reminder_id: r.reminder_id }); refreshReminders(); };
    row.append(x);
    return row;
  }));
}

function toggleReminderPop() {
  const pop = $("reminder-pop");
  pop.hidden = !pop.hidden;
  if (!pop.hidden) renderReminderPop();
}

function setupRoomPanel() {
  $("btn-room-settings").onclick = openRoomSettings;
  $("form-rs").onsubmit = saveRoomSettings;
  $("rs-cancel").onclick = () => $("dlg-rs").close();
  $("rs-delete").onclick = deleteRoom;
  for (const r of $("form-rs").elements.purpose) {
    r.onchange = () => { $("rs-model").hidden = $("form-rs").elements.purpose.value !== "custom"; };
  }
  $("btn-reminders").onclick = toggleReminderPop;
  document.addEventListener("click", (e) => {
    if (!$("reminder-pop").hidden && !e.target.closest("#reminder-pop, #btn-reminders")) $("reminder-pop").hidden = true;
  });
}
setupRoomPanel();
