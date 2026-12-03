// サバスちゃん v2：中立クローラー兼、性能解放サブエージェント（backend/ttl/neutral_hub.py）。
// トーク画面右下に浮遊し、実動作と連動した目の表情（idle / peek / sparkle / powerup / happy / sleep）と
// 20字の半角カナ吹き出しで実況する。押すと「命令ハブ（直接命令＋付箋＋シード一覧）」が開く。
"use strict";

const sabbath = { on: false, state: "idle", timer: 0, seeds: [], stickies: [], log: [] };
const SABBATH_SRC = { chat: "chat", inbox: "import", trend: "sparkle", browser: "globe", github: "github", screen: "tv" };

function sabbathPose(st, text) {
  const box = $("sabbath");
  if (!box) return;
  const s = ["idle", "peek", "sparkle", "powerup", "happy", "sleep"].includes(st) ? st : "idle";
  sabbath.state = s;
  box.dataset.state = s;
  box.querySelector("img").src = `img/sabbath/${s}.png`;
  const say = box.querySelector(".say");
  clearTimeout(sabbath.timer);
  if (text) {
    say.textContent = text;
    say.classList.add("show");
    // 巡回中（peek）と性能解放中（powerup）は動作が終わるまで出しっぱなし
    if (s !== "peek" && s !== "powerup") {
      sabbath.timer = setTimeout(() => {
        say.classList.remove("show");
        if (sabbath.state !== "sleep") sabbathPose("idle");
      }, 6000);
    }
  } else {
    say.classList.remove("show");
  }
}

function renderStickiesOverlay() {
  const box = $("sabbath-stickies");
  if (!box) return;
  const rows = sabbath.on ? (sabbath.stickies || []).filter((x) => !x.done) : [];
  box.hidden = !rows.length;
  if (!rows.length) { box.replaceChildren(); return; }
  box.replaceChildren(...rows.slice(0, 5).map((st) => {
    const item = el("div", "sb-sticky-pill");
    item.title = st.owner && st.owner !== "user" ? `${charName(st.owner)} からの付箋` : "タスク付箋";
    const done = el("button", "sb-sticky-ok");
    done.type = "button";
    done.title = "完了にする";
    done.append(icon("check"));
    done.onclick = async () => {
      await Core.call("hub.sticky_done", { sticky_id: st.id }).catch(() => {});
      refreshSabbath();
    };
    item.append(done, el("span", "sb-sticky-txt", st.text));
    return item;
  }));
}

// initial：つないだ時・ON にした時だけ絵を今の状態に合わせる（それ以外は吹き出しを邪魔しない）
async function refreshSabbath(initial) {
  let st;
  try { st = await Core.call("hub.status"); } catch (_) { return; }
  const wasOn = sabbath.on;
  sabbath.on = !!st.enabled;
  sabbath.seeds = st.seeds || [];
  sabbath.stickies = st.stickies || [];
  sabbath.log = st.log || [];
  $("sabbath").hidden = !sabbath.on;
  renderStickiesOverlay();
  if (!sabbath.on) { $("sabbath-pop").hidden = true; return; }
  const last = st.sabbath || {};
  if (initial || !wasOn) {
    const busy = last.state === "peek" || last.state === "powerup";
    sabbathPose(st.adapter ? (busy ? last.state : (last.state || "idle")) : "sleep",
                st.adapter ? (busy ? last.text : "") : "ｷｰ ｶﾞ ﾅｲﾖ…");
  }
  if (!$("sabbath-pop").hidden) renderSabbathPop();
}

function renderSabbathPop() {
  const pop = $("sabbath-pop");
  pop.replaceChildren();

  // 1) ヘッダー
  const head = el("div", "sb-head");
  const crawl = el("button", "icon sm");
  crawl.title = "いま見回る";
  crawl.append(icon("refresh"));
  crawl.onclick = async () => {
    crawl.disabled = true;
    try { await Core.call("hub.crawl"); } catch (_) { /* 吹き出しで分かる */ }
    crawl.disabled = false;
    refreshSabbath();
  };
  head.append(el("b", null, `サバスちゃんハブ · ${sabbath.seeds.length}`), el("span", "grow"), crawl);
  pop.append(head);

  // 2) 直接命令バー（付箋 / 下調べ / 巡回 / URL・リポ追加 / 自由文）
  const form = document.createElement("form");
  form.className = "sb-cmd-form";
  const inp = document.createElement("input");
  inp.type = "text";
  inp.className = "sb-cmd-in";
  inp.placeholder = "付箋: … / 調べて … / 画面: … / 動画: … / 巡回";
  inp.autocomplete = "off";
  const send = el("button", "icon sm");
  send.type = "submit";
  send.title = "サバスちゃんに命令";
  send.append(icon("send"));
  form.append(inp, send);
  form.onsubmit = async (ev) => {
    ev.preventDefault();
    const text = (inp.value || "").trim();
    if (!text) return;
    inp.value = "";
    inp.disabled = true;
    send.disabled = true;
    try {
      await Core.call("hub.command", { text });
    } catch (e) {
      sabbath.log.push({ ts: Date.now() / 1000, action: "err", input: text, reply: e.message });
    }
    inp.disabled = false;
    send.disabled = false;
    await refreshSabbath();
    inp.focus();
  };
  pop.append(form);

  // 3) 直近の命令返答ログ
  if (sabbath.log.length) {
    const logBox = el("div", "sb-log");
    for (const row of sabbath.log.slice(-3).reverse()) {
      const item = el("div", "sb-log-row");
      item.append(el("span", "sb-log-q", `› ${row.input}`), el("div", "sb-log-a", row.reply));
      logBox.append(item);
    }
    pop.append(logBox);
  }

  // 4) アクティブ付箋
  if (sabbath.stickies.length) {
    const sec = el("div", "sb-sec-label", `タスク付箋（${sabbath.stickies.length}）`);
    pop.append(sec);
    for (const st of sabbath.stickies) {
      const row = el("div", "sb-seed sb-sticky-row");
      const ok = el("button", "icon xs");
      ok.title = "完了にする";
      ok.append(icon("check"));
      ok.onclick = async (e) => {
        e.stopPropagation();
        await Core.call("hub.sticky_done", { sticky_id: st.id }).catch(() => {});
        refreshSabbath();
      };
      const txt = el("div", "sb-text");
      txt.append(el("span", "topic", st.text));
      if (st.owner && st.owner !== "user") txt.append(el("span", "sum", `依頼: ${charName(st.owner)}`));
      row.append(ok, txt);
      pop.append(row);
    }
  }

  // 5) 集めたシード一覧
  pop.append(el("div", "sb-sec-label", `話のタネ（${sabbath.seeds.length}）`));
  if (!sabbath.seeds.length) {
    pop.append(el("div", "sb-empty", "ﾈﾀ ﾏﾀﾞ ﾅｲﾖ"));
    return;
  }
  for (const sd of sabbath.seeds) {
    const row = el("div", "sb-seed" + (sd.scope === "PUBLIC_SAFE" ? "" : " private"));
    row.title = `[${sd.source}] ${sd.summary}${(sd.consumed_by || []).length ? "\n✓ " + sd.consumed_by.map(charName).join("・") : ""}`;
    const src = icon(SABBATH_SRC[sd.source] || "dot");
    src.classList.add("src");
    const txt = el("div", "sb-text");
    txt.append(el("span", "topic", sd.topic), el("span", "sum", sd.summary));
    if (sd.artifact_path) {
      row.style.cursor = "pointer";
      row.onclick = () => {
        if (typeof openFile === "function") openFile(sd.artifact_path, null, sd.workspace || "default");
        $("sabbath-pop").hidden = true;
      };
    }
    const used = el("span", "used", (sd.consumed_by || []).length ? String(sd.consumed_by.length) : "");
    const rm = el("button", "icon xs");
    rm.title = "消す";
    rm.append(icon("x"));
    rm.onclick = async (e) => {
      e.stopPropagation();
      await Core.call("hub.remove", { seed_id: sd.id }).catch(() => {});
      refreshSabbath();
    };
    row.append(src, txt, used, rm);
    pop.append(row);
  }
}

function setupSabbath() {
  $("sabbath").onclick = () => {
    const pop = $("sabbath-pop");
    pop.hidden = !pop.hidden;
    if (!pop.hidden) {
      renderSabbathPop();
      refreshSabbath();
      const inp = pop.querySelector(".sb-cmd-in");
      if (inp) inp.focus();
    }
  };
  document.addEventListener("pointerdown", (e) => {
    if (!e.target.closest("#sabbath, #sabbath-pop")) $("sabbath-pop").hidden = true;
  });
}

function onSabbathEvent(ev, d) {
  if (ev === "sabbath.status") {
    if (!sabbath.on) return;
    sabbathPose(d.state, d.text);
  } else if (ev === "hub.seeds") {
    refreshSabbath();
  } else if (ev === "hub.stickies") {
    sabbath.stickies = (d && d.stickies) || [];
    renderStickiesOverlay();
    if (!$("sabbath-pop").hidden) renderSabbathPop();
  }
}
