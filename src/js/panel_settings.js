// 設定ダイアログ（キー・OpenAI互換・使用量・一般・権限・場所・記憶同期・拡張機能・組み込みモジュール・MCP）。
"use strict";

async function openSettings(tab) {
  if (!Core.ws) return;
  setTab(tab || load("setTab") || "keys");
  if (!$("dlg-settings").open) $("dlg-settings").showModal();
}

function setTab(name) {
  for (const b of document.querySelectorAll(".set-tabs [data-set]")) b.classList.toggle("active", b.dataset.set === name);
  for (const p of document.querySelectorAll(".set-body [data-pane]")) p.hidden = p.dataset.pane !== name;
  store("setTab", name);
  const loader = {
    keys: loadKeys, general: loadGeneral, cmd: loadCmd, ws: loadWs,
    memory: loadMemory, ext: loadExt, screens: loadScreenEditor, icons: loadUiIcons,
  }[name];
  if (loader) loader().catch((e) => console.warn("[TTL]", e));
}

function setErr(msg) {
  const box = $("set-err");
  if (!box) return;
  box.textContent = msg || "";
  box.hidden = !msg;
}

async function setKey(key, value, node) {
  setErr("");
  try {
    await Core.call("settings.set", { key, value });
    if (node) flash(node, "ok");
  } catch (e) {
    if (node) { flash(node, "bad"); node.title = e.message; }
    setErr(`設定を保存できなかった（${key}）: ${e.message}`);
    if (typeof showToast === "function") showToast(`保存失敗: ${e.message}`, "err");
  }
}

function flash(node, cls) {
  node.classList.remove("ok", "bad");
  void node.offsetWidth;
  node.classList.add(cls);
  setTimeout(() => node.classList.remove(cls), 1200);
}

// --- 初回オンボーディング＆部屋ごとのキー未設定案内

async function checkOnboardingKeys() {
  try {
    state.keysStatus = await Core.call("keys.status");
    state.openaiCompat = (await Core.call("settings.get", { key: "adapters.openai_compat" })) || {};
  } catch (_) {
    return;
  }
  renderRoomKeyBanner();
}

function isLocalOpenaiCompat() {
  const cfg = state.openaiCompat || {};
  const u = String(cfg.base_url || "").toLowerCase();
  return u.startsWith("http://127.0.0.1") || u.startsWith("http://localhost");
}

function renderRoomKeyBanner() {
  const box = $("setup-banner");
  if (!box) return;
  const rows = state.keysStatus || [];
  if (!rows.length) { box.hidden = true; return; }
  const setNames = new Set(rows.filter((k) => k.set).map((k) => k.name));
  const mkBtn = (label, onClick) => {
    const b = el("button", "sb-act", label);
    b.type = "button";
    b.onclick = onClick;
    return b;
  };
  if (setNames.size === 0 && !isLocalOpenaiCompat()) {
    box.replaceChildren(
      icon("key"),
      el("span", "grow", "APIキーが未設定だよ。Gemini / Claude / OpenAI のキーを入れるか、Ollama 等のローカル LLM を設定してね。"),
      mkBtn("キー・LLM設定", () => openSettings("keys"))
    );
    box.hidden = false;
    return;
  }
  const r = roomOf(state.current);
  if (r && r.kind === "private" && r.members && r.members[0]) {
    const c = state.chars.find((x) => x.character_id === r.members[0]);
    const ad = c ? (c.adapter_chat || c.adapter) : "";
    const oaiEnv = String((state.openaiCompat || {}).api_key_env || "OPENAI_API_KEY");
    const needKey = ad === "gemini" ? "GEMINI_API_KEY"
      : ad === "anthropic" ? "ANTHROPIC_API_KEY"
      : (ad === "openai_compat" && !isLocalOpenaiCompat() ? oaiEnv : "");
    if (needKey && !setNames.has(needKey)) {
      const label = ADAPTER_NAMES[ad] || ad;
      box.replaceChildren(
        icon("alert"),
        el("span", "grow", `${c.display_name} は ${label} を使う設定だけど、${needKey} が未設定だよ。`),
        mkBtn("キー設定", () => openSettings("keys")),
        mkBtn("モデル変更", () => { openChars().then(() => openCharEdit(c.character_id)); })
      );
      box.hidden = false;
      return;
    }
  }
  box.hidden = true;
}

// --- キー・OpenAI互換・使用量ダッシュボード

async function loadKeys() {
  setErr("");
  const rows = await Core.call("keys.status");
  state.keysStatus = rows;
  renderRoomKeyBanner();
  $("set-keys").replaceChildren(...rows.map((k) => {
    const row = el("form", "key-row" + (k.set ? " set" : ""));
    row.title = k.name;
    const dot = el("i", "dot");
    dot.title = k.hint;
    const name = el("b", null, k.label.replace(/（.*?）/, ""));
    const input = el("input");
    input.type = "password";
    input.autocomplete = "off";
    input.placeholder = k.set ? "••••" + (k.hint.match(/…(.{4})/) || ["", ""])[1] : k.name;
    const ok = el("button", "icon");
    ok.title = "保存";
    ok.append(icon("check"));
    const del = el("button", "icon");
    del.type = "button";
    del.title = "消す";
    del.append(icon("trash"));
    del.hidden = !k.set;
    row.onsubmit = async (e) => {
      e.preventDefault();
      if (!input.value.trim()) return;
      try {
        await Core.call("keys.set", { name: k.name, value: input.value.trim() });
        input.value = "";
        await loadKeys();
        if (typeof showToast === "function") showToast(`${k.name} を保存したよ`);
      } catch (err) { flash(row, "bad"); setErr(err.message); }
    };
    del.onclick = async () => {
      try { await Core.call("keys.set", { name: k.name, value: "" }); await loadKeys(); }
      catch (err) { flash(row, "bad"); setErr(err.message); }
    };
    row.append(dot, name, input, ok, del);
    return row;
  }));
  await loadOpenaiCompatPanel();
  await loadUsagePanel();
}

const OAI_PRESETS = [
  ["openai", "OpenAI", "https://api.openai.com/v1", "OPENAI_API_KEY"],
  ["openrouter", "OpenRouter", "https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"],
  ["ollama", "Ollama", "http://127.0.0.1:11434/v1", ""],
  ["lmstudio", "LM Studio", "http://127.0.0.1:1234/v1", ""],
];

async function loadOpenaiCompatPanel() {
  const box = $("set-openai");
  if (!box) return;
  const cur = (await Core.call("settings.get", { key: "adapters.openai_compat" }).catch(() => null))
    || { preset: "openai", base_url: "https://api.openai.com/v1", api_key_env: "OPENAI_API_KEY" };
  state.openaiCompat = cur;
  const head = el("div", "usage-head");
  head.append(el("b", null, "OpenAI互換 / ローカル LLM 接続先"), el("small", null, "Ollama や LM Studio は API キー空欄で使えるよ"));
  const presets = el("div", "oai-presets");
  const urlIn = el("input");
  urlIn.type = "text";
  urlIn.value = cur.base_url || "";
  urlIn.placeholder = "http://127.0.0.1:11434/v1";
  const envIn = el("input");
  envIn.type = "text";
  envIn.value = cur.api_key_env != null ? cur.api_key_env : "";
  envIn.placeholder = "キー環境変数名（ローカルは空）";
  const saveCfg = async (presetName) => {
    const next = { preset: presetName || cur.preset || "custom", base_url: urlIn.value.trim(), api_key_env: envIn.value.trim() };
    state.openaiCompat = next;
    await setKey("adapters.openai_compat", next, box);
    renderRoomKeyBanner();
  };
  for (const [id, lbl, base, keyEnv] of OAI_PRESETS) {
    const b = el("button", "oai-pre" + (cur.preset === id ? " on" : ""), lbl);
    b.type = "button";
    b.onclick = async () => {
      urlIn.value = base;
      envIn.value = keyEnv;
      for (const x of presets.querySelectorAll(".oai-pre")) x.classList.toggle("on", x === b);
      await saveCfg(id);
    };
    presets.append(b);
  }
  urlIn.onchange = () => saveCfg("custom");
  envIn.onchange = () => saveCfg("custom");
  const row = el("div", "oai-fields");
  row.append(urlIn, envIn);
  box.replaceChildren(head, presets, row);
}

async function loadUsagePanel() {
  const box = $("set-usage");
  if (!box) return;
  try {
    const u = await Core.call("usage.summary", { days: 7 });
    const fmtN = (n) => Number(n || 0).toLocaleString("ja-JP");
    const fmtUsd = (v) => `$${Number(v || 0).toFixed(3)}`;
    const head = el("div", "usage-head");
    head.append(el("b", null, "トークン使用量・コスト目安"), el("small", null, u.est_note || ""));
    const cards = el("div", "usage-cards");
    const mkCard = (title, b) => {
      const c = el("div", "usage-card");
      c.append(
        el("div", "uc-lbl", title),
        el("div", "uc-val", `${fmtN(b.total)} tok`),
        el("div", "uc-sub", `${fmtUsd(b.est_usd)} · キャッシュ ${b.cache_pct}% · ${b.calls}回`)
      );
      return c;
    };
    cards.append(mkCard(`今日（${u.date}）`, u.today), mkCard(`直近 ${u.days} 日`, u.period));
    const limRow = el("div", "usage-limits");
    const mkLim = (lbl, key, val) => {
      const wrap = el("label", "ul-field");
      wrap.append(el("span", null, lbl));
      const inp = el("input");
      inp.type = "number";
      inp.min = "0";
      inp.step = "100000";
      inp.value = String(val || 0);
      inp.title = "0 で上限なし";
      inp.onchange = () => setKey(`limits.${key}`, Math.max(0, Number(inp.value) || 0), wrap);
      wrap.append(inp, el("small", null, "tok/日 (0=無制限)"));
      return wrap;
    };
    limRow.append(
      mkLim("自律動作上限", "auto_daily_tokens", u.limits.auto_daily_tokens),
      mkLim("全体上限", "daily_tokens", u.limits.daily_tokens)
    );
    const list = el("ul", "usage-list");
    for (const r of (u.by_char || []).slice(0, 6)) {
      const li = el("li");
      li.append(
        el("span", "ul-who", `${r.who} · ${r.model}`),
        el("span", "ul-num", `${fmtN(r.total)} tok (${r.cache_pct}% cache / ${fmtUsd(r.est_usd)})`)
      );
      list.append(li);
    }
    box.replaceChildren(head, cards, limRow, ...(list.childElementCount ? [list] : []));
  } catch (e) {
    box.replaceChildren(el("div", "ce-note", `使用量を読み込めなかった: ${e.message}`));
  }
}

// --- 一般設定

async function loadGeneral() {
  const s = await Core.call("settings.get");
  const router = s.router || {};
  for (const r of document.querySelectorAll('input[name="g-order"]')) {
    r.checked = r.value === (router.order || "member_order");
    r.onchange = () => setKey("router.order", r.value, r.closest(".seg"));
  }
  const a2a = router.a2a || {};
  $("g-a2a").checked = a2a.enabled !== false;
  $("g-a2a").onchange = () => setKey("router.a2a.enabled", $("g-a2a").checked, $("g-a2a").parentNode);
  $("g-hops").value = a2a.max_hops != null ? a2a.max_hops : 4;
  $("g-hops").onchange = () => setKey("router.a2a.max_hops", Number($("g-hops").value) || 0, $("g-hops").parentNode);
  $("g-idle").value = (s.distill || {}).idle_hours || 24;
  $("g-idle").onchange = () => setKey("distill.idle_hours", Number($("g-idle").value) || 24, $("g-idle").parentNode);
  $("g-web").checked = ((s.tools || {}).web || {}).enabled !== false;
  $("g-web").onchange = () => setKey("tools.web.enabled", $("g-web").checked, $("g-web").parentNode);
  $("g-rem").checked = (s.reminders || {}).enabled !== false;
  $("g-rem").onchange = () => setKey("reminders.enabled", $("g-rem").checked, $("g-rem").parentNode);
  $("g-danmaku").checked = skin.gui.danmaku !== false;
  $("g-danmaku").onchange = () => setGui("danmaku", $("g-danmaku").checked, $("g-danmaku").parentNode);
  const hb = s.heartbeat || {};
  const lim = hb.limits || {};
  $("g-hb").checked = hb.enabled !== false;
  $("g-hb").onchange = () => setKey("heartbeat.enabled", $("g-hb").checked, $("g-hb").parentNode);
  if ($("g-hb-notify")) {
    $("g-hb-notify").checked = hb.os_notify !== false;
    $("g-hb-notify").onchange = () => setKey("heartbeat.os_notify", $("g-hb-notify").checked, $("g-hb-notify").parentNode);
  }
  for (const [id, key] of [["g-hb-max", "max_pings"], ["g-hb-gap", "min_gap_min"]]) {
    $(id).value = lim[key] != null ? lim[key] : "";
    $(id).onchange = () => {
      const v = $(id).value.trim();
      setKey(`heartbeat.limits.${key}`, v === "" ? null : Math.max(0, Number(v) || 0), $(id).parentNode);
    };
  }
  const hub = s.neutral_hub || {};
  $("g-hub").checked = hub.enabled !== false;
  $("g-hub").onchange = async () => {
    await setKey("neutral_hub.enabled", $("g-hub").checked, $("g-hub").parentNode);
    refreshSabbath(true);
  };
  $("g-hub-min").value = hub.interval_min || 60;
  $("g-hub-min").onchange = () => setKey("neutral_hub.interval_min", Math.max(5, Number($("g-hub-min").value) || 60), $("g-hub-min").parentNode);
  $("g-hub-feeds").value = (hub.feeds || []).join("\n");
  $("g-hub-feeds").onchange = () => {
    const feeds = $("g-hub-feeds").value.split(/\s+/).map((u) => u.trim()).filter((u) => /^https?:\/\//.test(u));
    setKey("neutral_hub.feeds", feeds, $("g-hub-feeds"));
  };
  if ($("g-hub-urls")) {
    $("g-hub-urls").value = (hub.browser_urls || []).map((x) => {
      if (typeof x === "string") return x;
      if (x && x.url) return (x.private ? "private " : "") + x.url;
      return "";
    }).filter(Boolean).join("\n");
    $("g-hub-urls").onchange = () => {
      const urls = $("g-hub-urls").value.split("\n").map((line) => line.trim()).filter(Boolean).map((line) => {
        const m = /^(?:private|ログイン)\s+(https?:\/\/\S+)/i.exec(line);
        if (m) return { url: m[1], private: true };
        return /^https?:\/\/\S+/.test(line) ? line.split(/\s+/)[0] : null;
      }).filter(Boolean);
      setKey("neutral_hub.browser_urls", urls, $("g-hub-urls"));
    };
  }
  if ($("g-hub-repos")) {
    $("g-hub-repos").value = (hub.github_repos || []).join("\n");
    $("g-hub-repos").onchange = () => {
      const repos = $("g-hub-repos").value.split(/\s+/).map((x) => x.trim()).filter(Boolean);
      setKey("neutral_hub.github_repos", repos, $("g-hub-repos"));
    };
  }
}

// --- コマンド実行・権限

async function loadCmd() {
  const tools = (await Core.call("settings.get", { key: "tools" })) || {};
  const rc = tools.run_cmd || {};
  const syncAllow = () => { $("c-allow").hidden = (document.querySelector('input[name="c-policy"]:checked') || {}).value === "allow_all"; };
  for (const r of document.querySelectorAll('input[name="c-policy"]')) {
    r.checked = r.value === (rc.policy || "ask");
    r.onchange = () => { setKey("tools.run_cmd.policy", r.value, r.closest(".seg")); syncAllow(); };
  }
  syncAllow();
  $("c-allow").value = (rc.allowlist || []).join("\n");
  $("c-allow").onchange = () => setKey("tools.run_cmd.allowlist",
    $("c-allow").value.split("\n").map((x) => x.trim()).filter(Boolean), $("c-allow"));
  const s = await Core.call("settings.get");
  $("c-dev").checked = !!(s.permissions || {}).developer_mode;
  $("c-dev").onchange = async () => {
    await setKey("permissions.developer_mode", $("c-dev").checked, $("c-dev").parentNode);
    syncDevMark();
  };
  allowList($("c-sites"), "browser.allow_sites", (s.browser || {}).allow_sites || [], "globe");
  allowList($("c-dirs"), "tools.files.allow_dirs", ((s.tools || {}).files || {}).allow_dirs || [], "folder");
  $("c-timeout").value = rc.timeout_sec || 120;
  $("c-timeout").onchange = () => setKey("tools.run_cmd.timeout_sec", Number($("c-timeout").value) || 120, $("c-timeout").parentNode);
  $("c-ask").value = rc.ask_timeout_sec || 300;
  $("c-ask").onchange = () => setKey("tools.run_cmd.ask_timeout_sec", Number($("c-ask").value) || 300, $("c-ask").parentNode);
  if ($("c-write-ask")) {
    $("c-write-ask").checked = ((tools.write || {}).policy || "auto") === "ask";
    $("c-write-ask").onchange = () => setKey("tools.write.policy", $("c-write-ask").checked ? "ask" : "auto", $("c-write-ask").parentNode);
  }
}

function allowList(ul, key, items, ic) {
  ul.replaceChildren(...items.map((v, i) => {
    const li = el("li");
    const x = el("button", "icon xs");
    x.title = "消す";
    x.append(icon("x"));
    x.onclick = async () => {
      const next = items.filter((_, j) => j !== i);
      await setKey(key, next, null);
      allowList(ul, key, next, ic);
    };
    li.append(icon(ic), el("span", "mono", v), x);
    return li;
  }));
  ul.hidden = !items.length;
}

async function syncDevMark() {
  try {
    const p = (await Core.call("settings.get", { key: "permissions" })) || {};
    document.documentElement.toggleAttribute("data-dev", !!p.developer_mode);
  } catch (_) { /* つながっていない */ }
}

// --- ワークスペース

async function loadWs() {
  const pickBtn = $("btn-ws-pick");
  if (pickBtn) pickBtn.hidden = !Core.inTauri();
  try {
    const roots = await Core.call("workspace.roots");
    $("ws-list").replaceChildren(...Object.entries(roots).map(([n, p]) => {
      const li = el("li");
      li.append(icon("folder"), el("b", null, n === "default" ? "—" : n), el("span", "mono", p));
      if (n !== "default") {
        const x = el("button", "icon xs");
        x.title = "外す（フォルダは消さない）";
        x.append(icon("x"));
        x.onclick = async () => { await Core.call("workspace.remove", { name: n }); loadWs(); };
        li.append(x);
      }
      return li;
    }));
  } catch (e) {
    $("ws-list").replaceChildren(el("li", "empty", String(e.message || "").includes("module_disabled")
      ? "IDE ワークスペースモジュールが OFF です（設定 > 拡張 で ON にできるよ）" : e.message));
  }
}

async function addWs(ev) {
  ev.preventDefault();
  const f = new FormData($("form-ws"));
  try {
    await Core.call("workspace.add", { name: f.get("name").trim(), path: f.get("path").trim() });
    $("form-ws").reset();
    loadWs();
  } catch (e) { flash($("form-ws"), "bad"); $("form-ws").title = e.message; }
}

// --- 記憶の同期先

// 同期先は URL を貼る（GitHub のリポ・Drive のフォルダ。Drive パソコン版のフォルダのパスも可）→ 確かめて → 紐づける
const SYNC_ICON = { github: "github", drive: "drive", gdrive: "drive" };

function syncShort(t) {
  if (!t) return "";
  if (t.provider === "github") return String(t.repo || "").split("/").pop() + (t.branch && t.branch !== "main" ? `@${t.branch}` : "");
  if (t.provider === "drive") return String(t.path || "").split(/[\\/]/).filter(Boolean).pop() || t.path;
  if (t.provider === "gdrive" && t.folder_id) return t.name || t.folder_id.slice(0, 8);
  return t.provider;
}

function syncUrl(t) {
  if (!t) return "";
  if (t.provider === "github") return `https://github.com/${t.repo}` + (t.branch && t.branch !== "main" ? `/tree/${t.branch}` : "");
  if (t.provider === "gdrive" && t.folder_id) return `https://drive.google.com/drive/folders/${t.folder_id}`;
  return t.path || "";
}

function syncWho(scope, id, row) {
  if (scope === "character") return [avatar(id, charName(id), "xs"), el("b", null, charName(id))];
  const r = roomOf(id);
  const name = (r && r.display_name) || (row && row.display_name) || id;
  return [r ? roomAvatar(r, "xs") : avatar(id, name, "group xs"), el("b", null, name)];
}

// 紐づける前の確認：誰の → どこへ。向こうに記憶があれば件数、付け替えなら今の先。OK で true
function askSync(scope, id, chk, row) {
  const dlg = $("dlg-sync");
  const t = chk && chk.target;
  $("sy-title").textContent = t ? "紐づける？" : "外す？";
  $("sy-yes").textContent = t ? "紐づける" : "外す";
  dlg.classList.toggle("off", !t);
  const where = el("span", "sy-where");
  if (t) where.append(icon(SYNC_ICON[t.provider] || "cloud"), el("b", null, syncShort(t)));
  else where.append(icon("folder"), el("b", null, "手元だけ"));
  $("sy-who").replaceChildren(...syncWho(scope, id, row), el("span", "sy-arrow", "→"), where);
  $("sy-url").textContent = t ? chk.url || syncUrl(t) : chk.from || "";
  const note = [];
  if (t && chk.files) note.push(`向こうに${chk.files}件 → 合わせる`);
  if (t && chk.replaces) note.push(`いま: ${chk.replaces}`);
  $("sy-note").textContent = note.join("　");
  $("sy-note").hidden = !note.length;
  return new Promise((resolve) => {
    const done = (v) => {
      $("sy-yes").onclick = $("sy-no").onclick = dlg.oncancel = null;
      if (dlg.open) dlg.close();
      resolve(v);
    };
    $("sy-yes").onclick = () => done(true);
    $("sy-no").onclick = () => done(false);
    dlg.oncancel = (e) => { e.preventDefault(); done(false); };
    dlg.showModal();
    $("sy-yes").focus();
  });
}

function syncPicker(scope, id, row, known, onDone) {
  const box = el("div", "sync-pick");
  const t = row && row.target;
  const last = (row && row.last) || {};
  const chip = el("button", "sync-chip" + (t ? " on" : "") + (last.error ? " err" : ""));
  chip.type = "button";
  chip.append(icon(t ? SYNC_ICON[t.provider] || "cloud" : "ban"));
  chip.append(el("span", "mono", t ? syncShort(t) : "—"));
  chip.title = last.error ? memErr(last.error) : (t ? syncUrl(t) || row.label : "手元だけ");
  box.append(chip);
  chip.onclick = () => {
    const ed = el("div", "sync-edit");
    const inp = el("input", "mono");
    inp.autocomplete = "off";
    inp.spellcheck = false;
    inp.placeholder = "URL";
    inp.value = syncUrl(t);
    const dl = el("datalist");
    dl.id = `dl-sk-${scope}-${id}`;
    inp.setAttribute("list", dl.id);
    dl.replaceChildren(...(known || []).map((x) => new Option(x.url || syncUrl(x), x.label || "")));
    const kindIc = el("span", "sync-kind");
    const guess = () => {
      const v = inp.value.trim();
      const k = /github\.com|^[\w.-]+\/[\w.-]+$/.test(v) ? "github" : /drive\.google\.com/.test(v) ? "gdrive"
        : /^([A-Za-z]:[\\/]|\\\\|\/|~)/.test(v) ? "drive" : "";
      kindIc.replaceChildren(icon(k ? SYNC_ICON[k] : "link"));
      kindIc.classList.toggle("on", !!k);
    };
    const msgEl = el("span", "sync-msg");
    msgEl.hidden = true;
    inp.oninput = () => { guess(); ed.classList.remove("bad"); ed.title = ""; msgEl.hidden = true; };
    const ok = el("button", "icon");
    ok.type = "button";
    ok.title = "決める";
    ok.append(icon("check"));
    const off = el("button", "icon");
    off.type = "button";
    off.title = "外す";
    off.append(icon("ban"));
    off.hidden = !t;
    const close = () => ed.replaceWith(chip);
    const fail = (msg) => {
      ok.classList.remove("spin");
      flash(ed, "bad");
      ed.classList.add("bad");
      ed.title = memErr(msg);
      inp.title = ed.title;
      msgEl.textContent = ed.title;
      msgEl.hidden = false;
    };
    const commit = async (target) => {
      ok.classList.add("spin");
      try {
        const res = await Core.call("memory.target", { scope, id, target });
        if (res.error) throw new Error(res.error);
        if (onDone) await onDone();
        else close();
      } catch (e) {
        fail(e.message);
        if (onDone) await onDone(memErr(e.message));
      }
    };
    const go = async () => {
      const v = inp.value.trim();
      if (!v) { inp.focus(); return; }
      if (t && v === syncUrl(t)) { close(); return; }
      ok.classList.add("spin");
      let chk;
      try {
        chk = await Core.call("memory.target_check", { scope, id, url: v });
      } catch (e) { fail(e.message); return; }
      if (chk.error) { fail(chk.error); return; }
      ok.classList.remove("spin");
      if (await askSync(scope, id, chk, row)) await commit(chk.target);
      else inp.focus();
    };
    ok.onclick = go;
    off.onclick = async () => {
      if (await askSync(scope, id, { target: null, from: syncUrl(t) }, row)) await commit(null);
    };
    inp.onkeydown = (e) => {
      if (e.key === "Enter") { e.preventDefault(); go(); }
      if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); close(); }
    };
    ed.append(kindIc, inp, dl, ok, off, msgEl);
    chip.replaceWith(ed);
    guess();
    inp.focus();
    inp.select();
  };
  if (t) {
    const sync = el("button", "icon xs");
    sync.type = "button";
    sync.title = "今すぐ";
    sync.append(icon("sync"));
    sync.onclick = async () => {
      sync.classList.add("spin");
      try { await Core.call("memory.sync", { scope, id }); flash(box, "ok"); }
      catch (e) { flash(box, "bad"); box.title = memErr(e.message); }
      sync.classList.remove("spin");
      if (onDone) onDone();
      refreshSyncBtn();
    };
    box.append(sync);
  }
  return box;
}

async function loadMemory(err) {
  const box = $("mem-status");
  let st;
  try {
    st = await Core.call("memory.status");
  } catch (e) {
    box.replaceChildren(el("div", "ce-note", String(e.message || "").includes("module_disabled")
      ? "記憶同期モジュールが OFF です（設定 > 拡張 で ON にできるよ）" : e.message));
    $("mem-err").textContent = "";
    return;
  }
  box.replaceChildren();
  const rows = [
    ...(st.chars || []).map((c) => ({
      scope: "character", id: c.character_id, row: c,
      av: avatar(c.character_id, charName(c.character_id), "xs"), name: charName(c.character_id),
    })),
    ...(st.groups || []).map((g) => ({
      scope: "group", id: g.room_id, row: g,
      av: roomOf(g.room_id) ? roomAvatar(roomOf(g.room_id), "xs") : avatar(g.room_id, g.display_name, "group xs"),
      name: g.display_name,
    })),
  ];
  const on = rows.filter((r) => r.row.target).length;
  const head = el("div", "mem-head" + (on ? " on" : ""));
  head.append(icon(on ? "cloud" : "folder"), el("span", "grow", on ? `${on}` : "—"));
  if (on) {
    const all = el("button", "icon");
    all.type = "button";
    all.title = "全部いま";
    all.append(icon("sync"));
    all.onclick = async () => {
      all.classList.add("spin");
      try { await Core.call("memory.sync"); flash(head, "ok"); } catch (e) { $("mem-err").textContent = memErr(e.message); }
      all.classList.remove("spin");
      loadMemory();
      refreshSyncBtn();
    };
    head.append(all);
  }
  box.append(head);
  const list = el("ul", "mem-chars");
  for (const r of rows) {
    const li = el("li", "mem-char" + (r.row.target ? " on" : ""));
    li.append(r.av, el("span", "grow", r.name));
    li.append(syncPicker(r.scope, r.id, r.row, st.known, async (e) => { await loadMemory(e); refreshSyncBtn(); }));
    list.append(li);
  }
  box.append(list);
  $("mem-err").textContent = err || (!st.gh && rows.some((r) => r.row.target && r.row.target.provider === "github") ? "gh が無い" : "");
}

async function mountSyncPicker(holder, scope, id) {
  if (!holder) return;
  let st;
  try { st = await Core.call("memory.status"); } catch (_) { holder.replaceChildren(); return; }
  const row = (scope === "character" ? st.chars.find((c) => c.character_id === id) : st.groups.find((g) => g.room_id === id)) || {};
  holder.replaceChildren(syncPicker(scope, id, row, st.known, async (e) => {
    await mountSyncPicker(holder, scope, id);
    if (e) holder.title = e;
    refreshSyncBtn();
  }));
}

const MEM_ERR = [
  ["gh_not_installed", "gh が無い"],
  ["github_auth", "GitHub にログインできてない（gh auth login）"],
  ["git_not_installed", "git が無い"],
  ["remote_is_public", "公開リポはだめ"],
  ["distribution_repo", "TTL 本体のリポはだめ"],
  ["bad_repo", "owner/リポ の形で"],
  ["bad_url", "GitHub か Drive の URL を"],
  ["no_url", "URL を"],
  ["gdrive_token_not_found", "Google にログインしてない（token.json が無い）"],
  ["gdrive_auth", "Google にログインできてない"],
  ["drive_folder_not_found", "フォルダが見つからない"],
  ["not_a_folder", "フォルダの URL を"],
  ["repo_not_found", "リポが見つからない"],
  ["folder_missing", "フォルダが無い"],
  ["inside_user_data", "TTL の中はだめ"],
  ["remote_moved", "向こうが動いた。もう一回"],
  [/Authentication failed|could not read Username|Permission denied|403/i, "GitHub にログインできてない"],
  [/Could not resolve host|unable to access/i, "つながらない"],
  [/Repository not found|not found/i, "リポが見つからない"],
];
function memErr(msg) {
  const hit = MEM_ERR.find(([k]) => (k instanceof RegExp ? k.test(msg) : String(msg).includes(k)));
  return hit ? hit[1] : msg;
}

let memRail = null;
function railTargets() {
  if (!memRail) return [];
  return [...(memRail.chars || []), ...(memRail.groups || [])].filter((r) => r.target);
}
async function refreshSyncBtn() {
  const b = $("btn-sync");
  try { memRail = await Core.call("memory.status"); } catch (_) { memRail = null; b.classList.remove("on", "err"); $("sync-count").textContent = ""; return; }
  const ts = railTargets();
  const bad = ts.filter((r) => r.last && r.last.error);
  b.classList.toggle("on", ts.length > 0);
  b.classList.toggle("err", bad.length > 0);
  b.querySelector("use").setAttribute("href", ts.length ? "#i-sync" : "#i-cloud");
  $("sync-count").textContent = bad.length ? String(bad.length) : "";
  b.title = bad.length ? memErr(bad[0].last.error) : (ts.length ? `同期 · ${ts.length}` : "同期先");
}

async function railSync() {
  const b = $("btn-sync");
  if (!railTargets().length) { openSettings("memory"); return; }
  if (b.classList.contains("spin")) return;
  b.classList.add("spin");
  try {
    await Core.call("memory.sync");
    flash(b, "ok");
  } catch (e) {
    flash(b, "bad");
  }
  b.classList.remove("spin");
  refreshSyncBtn();
}

// --- 拡張機能・組み込みモジュール（Tusk_core 着脱）・MCP

async function loadExt() {
  const rows = await Core.call("extension.list");
  const ul = $("ext-list");
  if (!rows.length) {
    ul.replaceChildren(el("li", "empty", "—"));
  } else {
    ul.replaceChildren(...rows.map((x) => {
      const li = el("li");
      li.append(icon(x.kind === "module" ? "puzzle" : "pulse"), el("b", null, x.extension_id));
      if (x.problems.length) {
        const a = el("span", "warn");
        a.append(icon("alert"));
        a.title = x.problems.join("\n");
        li.append(a);
      }
      const sw = el("label", "toggle");
      const box = el("input");
      box.type = "checkbox";
      box.checked = x.enabled;
      box.onchange = async () => { await Core.call("extension.set", { extension_id: x.extension_id, enabled: box.checked }); loadExt(); };
      sw.append(box, el("i"));
      li.append(el("span", "grow"), sw);
      return li;
    }));
  }
  await loadModulesPanel();
  await loadMcpPanel();
}

async function loadModulesPanel() {
  const box = $("modules-panel");
  if (!box) return;
  try {
    const mods = await Core.call("modules.list");
    const head = el("div", "mcp-head");
    head.append(el("b", null, "組み込み機能モジュール（Tusk_core）"));
    const note = el("div", "ce-note", "不要なモジュールを OFF にすると RPC・ツール・クロックを完全停止できるよ");
    const list = el("ul", "kv-list");
    for (const m of mods || []) {
      const li = el("li");
      li.title = `${m.module_id}: ${m.description || ""}`;
      const info = el("span", "grow");
      info.append(el("b", null, m.title || m.module_id), el("small", null, `  ${m.description || ""}`));
      if (m.error) {
        const w = el("span", "warn");
        w.append(icon("alert"));
        w.title = m.error;
        li.append(w);
      }
      const sw = el("label", "toggle");
      const cb = el("input");
      cb.type = "checkbox";
      cb.checked = !!m.enabled;
      cb.onchange = async () => {
        cb.disabled = true;
        try {
          await Core.call("modules.set", { module_id: m.module_id, enabled: cb.checked });
          if (typeof showToast === "function") showToast(`${m.title || m.module_id} を ${cb.checked ? "ON" : "OFF"} にしたよ`);
          await loadModulesPanel();
          if (m.module_id === "mcp_bridge") await loadMcpPanel();
          if (m.module_id === "neutral_hub" && typeof refreshSabbath === "function") refreshSabbath(true);
          if (m.module_id === "memory_sync") refreshSyncBtn();
          if (m.module_id === "autonomy" && typeof refreshReminders === "function") refreshReminders();
        } catch (e) {
          cb.checked = !cb.checked;
          setErr(e.message);
        }
        cb.disabled = false;
      };
      sw.append(cb, el("i"));
      li.append(info, sw);
      list.append(li);
    }
    box.replaceChildren(head, note, list);
  } catch (e) {
    box.replaceChildren(el("div", "ce-note", `モジュール一覧を取れなかった: ${e.message}`));
  }
}

async function loadMcpPanel() {
  const box = $("mcp-panel");
  if (!box) return;
  try {
    const st = await Core.call("mcp.status");
    const head = el("div", "mcp-head");
    const rel = el("button", "icon xs");
    rel.type = "button";
    rel.title = "mcp.json を再読込";
    rel.append(icon("refresh"));
    rel.onclick = async () => {
      rel.disabled = true;
      try { await Core.call("mcp.reload"); await loadMcpPanel(); if (typeof showToast === "function") showToast("MCP を再読込したよ"); }
      catch (e) { setErr(e.message); }
      rel.disabled = false;
    };
    head.append(el("b", null, "MCP サーバー"), el("span", "grow"), rel);
    const note = el("div", "ce-note mono", `設定ファイル: ${st.config_path}`);
    const list = el("ul", "kv-list");
    if (st.config_error) {
      list.append(el("li", "err", st.config_error));
    } else if (!(st.servers || []).length) {
      list.append(el("li", "empty", st.config_exists ? "有効なサーバーなし" : "mcp.json 未作成（Claude Desktop 等と同じ mcpServers 形式を置くと自動接続）"));
    } else {
      for (const s of st.servers) {
        const li = el("li");
        const dot = el("i", "mcp-dot" + (s.connected ? " ok" : " err"));
        const info = s.connected ? `${(s.tools || []).length} ツール` : (s.error || "未接続");
        li.append(dot, el("b", null, s.name), el("span", "grow mono", info));
        list.append(li);
      }
    }
    box.replaceChildren(head, note, list);
  } catch (e) {
    const msg = String(e.message || "").includes("module_disabled")
      ? "MCP クライアントモジュールが OFF です（上のモジュール設定で ON にできるよ）"
      : `MCP 状態を取れなかった: ${e.message}`;
    box.replaceChildren(el("div", "ce-note", msg));
  }
}

function setupSettingsPanel() {
  $("btn-settings").onclick = () => openSettings();
  $("btn-sync").onclick = railSync;
  $("btn-sync").oncontextmenu = (e) => { e.preventDefault(); openSettings("memory"); };
  $("dlg-settings").addEventListener("close", () => refreshSyncBtn());
  setInterval(() => { if (Core.ws) refreshSyncBtn(); }, 120000);
  $("set-close").onclick = () => $("dlg-settings").close();
  for (const b of document.querySelectorAll(".set-tabs [data-set]")) b.onclick = () => setTab(b.dataset.set);
  $("form-ws").onsubmit = addWs;
  if ($("btn-ws-pick")) {
    $("btn-ws-pick").onclick = async () => {
      try {
        const picked = await window.__TAURI__.core.invoke("pick_folder");
        if (!picked) return;
        const f = $("form-ws").elements;
        f.path.value = picked;
        if (!f.name.value.trim()) {
          const base = picked.split(/[\\/]/).filter(Boolean).pop() || "proj";
          f.name.value = base.replace(/[^A-Za-z0-9_-]/g, "_").slice(0, 24) || "proj";
        }
      } catch (e) { setErr(String(e)); }
    };
  }
}
setupSettingsPanel();
