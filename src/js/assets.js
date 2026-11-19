// アイコンの差し替え（キャラ・グループの絵、画面の線画アイコン）と、外からフォルダごと取り込む口。
// キャラの絵はキャラフォルダの icon.png など、グループは rooms/icons/、線画はユーザーデータの ui_icons/<名前>.svg。
// フォルダは落とすか選ぶと、中身を見てキャラ・拡張・トーク画面（.css）・線画（.svg）に振り分けて入れる。
"use strict";

// ------------------------------------------------------------ キャラ・グループの絵

function iconSrc(kind, key, v) {
  return v ? Core.url(`/api/icons/${kind}/${encodeURIComponent(key)}?v=${v}`) : null;
}

function charIconSrc(cid) {
  const c = state.chars.find((x) => x.character_id === cid);
  return c ? iconSrc("char", cid, c.icon_v) : null;
}

function roomIconSrc(r) {
  return r.kind === "private" ? charIconSrc(r.members[0]) : iconSrc("room", r.room_id, r.icon_v);
}

async function refreshIcons() {
  state.chars = await Core.call("character.list");
  await refreshRooms();
  if ($("dlg-chars").open) renderChars();
  if ($("dlg-rs").open && rs.room) {
    rs.room = roomOf(rs.room.room_id) || rs.room;
    $("rs-avatar").replaceChildren(editAvatar(roomAvatar(rs.room), { room_id: rs.room.room_id }));
  }
}

// 押すと画像を選ぶ、画像を落としても変わる。絵がある時だけ × で頭文字に戻せる
function editAvatar(av, target) {
  const wrap = el("label", "av-edit");
  wrap.title = "アイコン";
  const input = el("input");
  input.type = "file";
  input.accept = "image/png,image/jpeg,image/webp,image/gif";
  input.hidden = true;
  const pen = el("span", "av-pen");
  pen.append(icon("pen"));
  wrap.append(av, pen, input);
  const put = async (file) => {
    if (!file || !/^image\/(png|jpeg|webp|gif)$/.test(file.type)) return;
    if (file.size > 2_000_000) { wrap.title = "> 2MB"; wrap.classList.add("bad"); return; }
    wrap.classList.add("busy");
    try {
      await Core.call("icon.set", { ...target, data: await blobToDataUrl(file) });
      await refreshIcons();
    } catch (e) { wrap.title = e.message; wrap.classList.add("bad"); }
    wrap.classList.remove("busy");
  };
  input.onchange = () => { put(input.files[0]); input.value = ""; };
  wrap.addEventListener("dragover", (e) => { if (e.dataTransfer.types.includes("Files")) { e.preventDefault(); e.stopPropagation(); wrap.classList.add("over"); } });
  wrap.addEventListener("dragleave", () => wrap.classList.remove("over"));
  wrap.addEventListener("drop", (e) => {
    e.preventDefault();
    e.stopPropagation();
    wrap.classList.remove("over");
    put(e.dataTransfer.files[0]);
  });
  if (av.classList.contains("pic")) {
    const x = el("button", "av-clear");
    x.type = "button";
    x.title = "頭文字に戻す";
    x.append(icon("x"));
    x.onclick = async (e) => {
      e.preventDefault();
      e.stopPropagation();
      try { await Core.call("icon.set", { ...target, data: null }); await refreshIcons(); } catch (err) { wrap.title = err.message; }
    };
    wrap.append(x);
  }
  return wrap;
}

// ------------------------------------------------------------ 画面の線画アイコン（SVG の差し替え）

const UI_ICON_TAGS = new Set(["g", "path", "circle", "ellipse", "rect", "line", "polyline", "polygon"]);
const UI_ICON_ATTRS = new Set(["d", "cx", "cy", "r", "rx", "ry", "x", "y", "x1", "y1", "x2", "y2", "width", "height",
  "points", "transform", "fill", "stroke", "stroke-width", "stroke-linecap", "stroke-linejoin", "fill-rule",
  "clip-rule", "opacity", "fill-opacity", "stroke-opacity"]);
const uiIconOrig = new Map();  // 組み込みの形（差し替えを外したら戻す）
let uiIconOver = {};

function copySvgSafe(src, dst) {
  for (const n of src.children) {
    const tag = n.localName;
    if (!UI_ICON_TAGS.has(tag)) continue;
    const e = document.createElementNS(SVG_NS, tag);
    for (const a of n.attributes) {
      if (UI_ICON_ATTRS.has(a.name) && !/url\s*\(|javascript:/i.test(a.value)) e.setAttribute(a.name, a.value);
    }
    if (tag === "g") copySvgSafe(n, e);
    dst.append(e);
  }
}

function parseUiIcon(text) {
  const doc = new DOMParser().parseFromString(text, "image/svg+xml");
  const root = doc.documentElement;
  if (!root || root.localName !== "svg") return null;
  const box = document.createElementNS(SVG_NS, "g");
  copySvgSafe(root, box);
  return { viewBox: root.getAttribute("viewBox") || `0 0 ${root.getAttribute("width") || 24} ${root.getAttribute("height") || 24}`, nodes: [...box.childNodes] };
}

async function applyUiIcons() {
  try { uiIconOver = await Core.call("ui_icons.list"); } catch (_) { return; }
  for (const sym of document.querySelectorAll("svg symbol[id^='i-']")) {
    const name = sym.id.slice(2);
    if (!uiIconOrig.has(sym.id)) uiIconOrig.set(sym.id, { viewBox: sym.getAttribute("viewBox"), nodes: [...sym.childNodes].map((n) => n.cloneNode(true)) });
    const over = uiIconOver[name] ? parseUiIcon(uiIconOver[name]) : null;
    const use = over || uiIconOrig.get(sym.id);
    sym.setAttribute("viewBox", use.viewBox);
    sym.replaceChildren(...use.nodes.map((n) => n.cloneNode(true)));
    sym.classList.toggle("custom", !!over);
  }
  if ($("dlg-settings").open && !$("ui-icon-grid").closest("[data-pane]").hidden) loadUiIcons();
}

// 設定 > アイコン：全部並べて、押すと .svg を選んで差し替え、× で組み込みに戻す
async function loadUiIcons() {
  const box = $("ui-icon-grid");
  const names = [...document.querySelectorAll("svg symbol[id^='i-']")].map((s) => s.id.slice(2)).sort();
  box.replaceChildren(...names.map((name) => {
    const cell = el("label", "ui-icon" + (uiIconOver[name] ? " custom" : ""));
    cell.title = name;
    const input = el("input");
    input.type = "file";
    input.accept = ".svg,image/svg+xml";
    input.hidden = true;
    input.onchange = async () => {
      const f = input.files[0];
      input.value = "";
      if (!f) return;
      try {
        await Core.call("ui_icons.save", { name, svg: await f.text() });
        await applyUiIcons();
      } catch (e) { $("ui-icon-err").textContent = `${name}: ${e.message}`; }
    };
    cell.append(icon(name), input);
    if (uiIconOver[name]) {
      const x = el("button", "av-clear");
      x.type = "button";
      x.title = "元に戻す";
      x.append(icon("x"));
      x.onclick = async (e) => {
        e.preventDefault();
        e.stopPropagation();
        await Core.call("ui_icons.save", { name, svg: null });
        await applyUiIcons();
      };
      cell.append(x);
    }
    return cell;
  }));
  $("ui-icon-err").textContent = "";
}

// ------------------------------------------------------------ フォルダごと取り込み

const IMPORT_MAX_BYTES = 50_000_000;
const IMPORT_SKIP = /(^|\/)(\.git|__pycache__|node_modules|\.DS_Store)(\/|$)/;

// 落としたものからフォルダを読む。items は drop の間しか読めないので、先に entry を全部取る
function droppedEntries(dt) {
  return [...(dt.items || [])].map((i) => (i.webkitGetAsEntry ? i.webkitGetAsEntry() : null)).filter(Boolean);
}

function hasFolder(dt) {
  return droppedEntries(dt).some((e) => e.isDirectory);
}

async function readEntries(entries) {
  const out = [];
  const walk = async (entry, prefix) => {
    const path = prefix + entry.name;
    if (IMPORT_SKIP.test(path)) return;
    if (entry.isFile) {
      out.push({ path, file: await new Promise((ok, ng) => entry.file(ok, ng)) });
      return;
    }
    const reader = entry.createReader();
    for (;;) {
      const batch = await new Promise((ok, ng) => reader.readEntries(ok, ng));
      if (!batch.length) break;
      for (const child of batch) await walk(child, path + "/");
    }
  };
  for (const e of entries) await walk(e, "");
  return out;
}

function inputFiles(input) {
  return [...input.files].map((file) => ({ path: file.webkitRelativePath || file.name, file }))
    .filter((x) => !IMPORT_SKIP.test(x.path));
}

const KIND_ICON = { character: "users", extension: "puzzle", talk_screen: "palette", talk_screens: "palette", ui_icon: "shapes", ui_icons: "shapes", many: "box" };

// 取り込めるフォルダの形（4種類）。印のファイル名と、説明書つきの雛形
const KITS = [
  { kind: "character", icon: "users", mark: "character.json", title: "キャラ" },
  { kind: "extension", icon: "puzzle", mark: "extension.json", title: "拡張" },
  { kind: "talk_screens", icon: "palette", mark: "*.css", title: "トーク画面" },
  { kind: "ui_icons", icon: "shapes", mark: "*.svg", title: "アイコン" },
];

function renderKits(want) {
  $("kits").replaceChildren(...KITS.map((k) => {
    const b = el("button", "kit" + (want ? " want" : ""));
    b.type = "button";
    b.title = `${k.title}の雛形（説明書つき）`;
    b.append(icon(k.icon), el("span", "mono", k.mark), icon("box", "dl"));
    b.onclick = () => downloadKit(k.kind, b);
    return b;
  }));
}

// 画面のアイコンの雛形は、今の形（差し替え後も）を SVG にして同封する
function currentIconSvgs() {
  const out = {};
  for (const sym of document.querySelectorAll("svg symbol[id^='i-']")) {
    out[sym.id.slice(2)] = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="${sym.getAttribute("viewBox") || "0 0 24 24"}" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${sym.innerHTML.trim()}</svg>\n`;
  }
  return out;
}

async function downloadKit(kind, btn) {
  btn.classList.add("busy");
  try {
    const res = await Core.call("bundle.kit", { kind, icons: kind === "ui_icons" ? currentIconSvgs() : undefined });
    const bin = atob(res.data);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    const url = URL.createObjectURL(new Blob([bytes], { type: "application/zip" }));
    const a = el("a");
    a.href = url;
    a.download = res.name;
    document.body.append(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
    flash(btn, "ok");
  } catch (e) { $("ni-err").textContent = e.message; }
  btn.classList.remove("busy");
}

// 取り込めなかった時：何として見たか・何が足りないかを ✓ ✕ で並べる（何も入れていない）
async function showImportCheck(check) {
  if (!$("dlg-chars").open) await openChars();
  showCharForm("import");
  const box = $("ni-check");
  box.hidden = false;
  if (!check.kind) {  // 何のフォルダか分からない：4つの形を光らせる
    box.replaceChildren(el("div", "ic-head unknown", "?"));
    renderKits(true);
    return;
  }
  const groups = check.children || [check];
  box.replaceChildren(...groups.map((c) => {
    const g = el("div", "ic-group" + (c.ok ? " ok" : ""));
    const head = el("div", "ic-head");
    head.append(icon(KIND_ICON[c.kind] || "box"), el("b", "mono", c.id || ""));
    g.append(head);
    for (const it of c.items) {
      const row = el("div", "ic-row " + (it.ok ? "ok" : it.optional ? "opt" : "ng"));
      row.append(icon(it.ok ? "check" : it.optional ? "dot" : "x"), el("span", "mono", it.path));
      if (!it.ok && it.why) row.append(el("small", null, it.why));
      g.append(row);
    }
    return g;
  }));
}

async function importBundle(list, errNode) {
  if (!list.length) return [];
  const size = list.reduce((n, x) => n + x.file.size, 0);
  if (size > IMPORT_MAX_BYTES) { importFailed("> 50MB", errNode); return []; }
  document.body.classList.add("importing");
  try {
    const files = [];
    for (const x of list) files.push({ path: x.path, data: await blobToDataUrl(x.file) });
    const res = await Core.call("bundle.import", { files });
    if (res.check) { showImportCheck(res.check); return []; }
    await afterImport(res.added);
    return res.added;
  } catch (e) {
    importFailed(e.message, errNode);
    return [];
  } finally {
    document.body.classList.remove("importing");
  }
}

async function importPath(path, errNode) {
  try {
    const res = await Core.call("bundle.import", { path });
    if (res.check) { showImportCheck(res.check); return []; }
    await afterImport(res.added);
    return res.added;
  } catch (e) { importFailed(e.message, errNode); return []; }
}

function importFailed(why, errNode) {
  if (errNode) errNode.textContent = why;
  else addSys(state.current, "alert", why, "error");
}

async function afterImport(added) {
  const kinds = new Set(added.map((a) => a.kind));
  if (kinds.has("character")) await refreshIcons();
  if (kinds.has("ui_icon")) await applyUiIcons();
  if (kinds.has("extension") && $("dlg-settings").open) loadExt();
  if (kinds.has("talk_screen") && $("dlg-settings").open) loadScreenEditor();
  for (const a of added) addSys(state.current, KIND_ICON[a.kind] || "import", a.id);
  const ch = added.find((a) => a.kind === "character");
  if (ch && roomOf(`dm:${ch.id}`)) selectRoom(`dm:${ch.id}`);
  if (kinds.has("extension")) openSettings("ext");  // 拡張は入れただけ。有効にするかは自分で
}

// .pick-dir（フォルダを選ぶボタン）を全部つなぐ
function setupFolderPickers() {
  for (const input of document.querySelectorAll(".pick-dir input[type=file]")) {
    input.webkitdirectory = true;
    input.onchange = async () => {
      const list = inputFiles(input);
      input.value = "";
      const err = input.closest("form, [data-pane]")?.querySelector(".err");
      if (err) err.textContent = "";
      const added = await importBundle(list, err);
      if (added.length && $("dlg-chars").open) showCharForm(null);
    };
  }
}

// 画面のどこに落としてもフォルダなら取り込む（トーク欄への画像はそっちが受ける）
function setupFolderDrop() {
  const folderish = (e) => e.dataTransfer && [...e.dataTransfer.types].includes("Files");
  document.addEventListener("dragover", (e) => {
    if (!folderish(e)) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = "copy";
  });
  document.addEventListener("drop", async (e) => {
    if (!folderish(e)) return;
    e.preventDefault();  // 落とした画像やファイルでページが開き直らないように
    if (e.target.closest(".talk, .av-edit")) return;
    const entries = droppedEntries(e.dataTransfer);
    if (!entries.some((x) => x.isDirectory)) return;
    const err = e.target.closest("dialog")?.querySelector("form:not([hidden]) .err, [data-pane]:not([hidden]) .err");
    const added = await importBundle(await readEntries(entries), err);
    if (added.length && $("dlg-chars").open) showCharForm(null);
  });
}

setupFolderPickers();
setupFolderDrop();
