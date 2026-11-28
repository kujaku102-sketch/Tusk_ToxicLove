// サバスちゃん：中立ハブ（backend/ttl/neutral_hub.py）の巡回係。トーク画面の右下にふわふわ浮いて、
// いま見ている物を20字の吹き出しで実況する。押すと集めた話のタネ（シード）の一覧。
// 絵は src/img/sabbath/ の6種（idle / peek / sparkle / powerup / happy / sleep）。気持ちは目だけで出す。
"use strict";

const sabbath = { on: false, state: "idle", timer: 0, seeds: [] };
const SABBATH_SRC = { chat: "chat", inbox: "import", trend: "globe" };

function sabbathPose(st, text) {
  const box = $("sabbath");
  const s = ["idle", "peek", "sparkle", "powerup", "happy", "sleep"].includes(st) ? st : "idle";
  sabbath.state = s;
  box.dataset.state = s;
  box.querySelector("img").src = `img/sabbath/${s}.png`;
  const say = box.querySelector(".say");
  clearTimeout(sabbath.timer);
  if (text) {
    say.textContent = text;
    say.classList.add("show");
    // 巡回中は出しっぱなし。それ以外は少しで消えて、待機の目に戻る
    if (s !== "peek") {
      sabbath.timer = setTimeout(() => {
        say.classList.remove("show");
        if (sabbath.state !== "sleep") sabbathPose("idle");
      }, 6000);
    }
  } else {
    say.classList.remove("show");
  }
}

// initial：つないだ時・ON にした時だけ絵を今の状態に合わせる（それ以外は吹き出しを邪魔しない）
async function refreshSabbath(initial) {
  let st;
  try { st = await Core.call("hub.status"); } catch (_) { return; }
  const wasOn = sabbath.on;
  sabbath.on = !!st.enabled;
  sabbath.seeds = st.seeds || [];
  $("sabbath").hidden = !sabbath.on;
  if (!sabbath.on) { $("sabbath-pop").hidden = true; return; }
  const last = st.sabbath || {};
  if (initial || !wasOn) sabbathPose(st.adapter ? (last.state === "peek" ? "peek" : (last.state || "idle")) : "sleep",
              st.adapter ? "" : "ｷｰ ｶﾞ ﾅｲﾖ…");
  if (!$("sabbath-pop").hidden) renderSabbathPop();
}

function renderSabbathPop() {
  const pop = $("sabbath-pop");
  pop.replaceChildren();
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
  head.append(el("b", null, String(sabbath.seeds.length)), el("span", "grow"), crawl);
  pop.append(head);
  if (!sabbath.seeds.length) {
    pop.append(el("div", "sb-empty", "ﾈﾀ ﾏﾀﾞ ﾅｲﾖ"));
    return;
  }
  for (const sd of sabbath.seeds) {
    const row = el("div", "sb-seed" + (sd.scope === "PUBLIC_SAFE" ? "" : " private"));
    row.title = `${sd.summary}${(sd.consumed_by || []).length ? "\n✓ " + sd.consumed_by.map(charName).join("・") : ""}`;
    const src = icon(SABBATH_SRC[sd.source] || "dot");
    src.classList.add("src");
    const txt = el("div", "sb-text");
    txt.append(el("span", "topic", sd.topic), el("span", "sum", sd.summary));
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
    if (!pop.hidden) { renderSabbathPop(); refreshSabbath(); }
    // 押されたら一瞬だけ性能解放の目
    if (sabbath.state !== "sleep" && sabbath.state !== "peek") {
      sabbathPose("powerup");
      clearTimeout(sabbath.timer);
      sabbath.timer = setTimeout(() => sabbathPose("idle"), 900);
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
  }
}
