// 右ペイン「絆・思い出」タブ（bond.js）。
// state.json・本音ログ（t13）・長期記憶の日記・イベント履歴を読み取り専用で可視化する。
"use strict";

const bond = {
  cid: null,
  snap: null,
  query: "",
};

function bondTargetChar() {
  const r = roomOf(state.current);
  if (!r) return null;
  if (r.kind === "private") return r.members[0] || null;
  const sel = $("bond-char");
  if (sel && sel.value && r.members.includes(sel.value)) return sel.value;
  return r.members[0] || null;
}

function syncBondSelector() {
  const sel = $("bond-char");
  if (!sel) return;
  const r = roomOf(state.current);
  if (!r || r.kind !== "group" || !r.members.length) {
    sel.hidden = true;
    sel.replaceChildren();
    return;
  }
  const prev = sel.value;
  sel.replaceChildren(...r.members.map((cid) => {
    const o = document.createElement("option");
    o.value = cid;
    o.textContent = charName(cid);
    return o;
  }));
  if (r.members.includes(prev)) sel.value = prev;
  sel.hidden = false;
}

function refreshBondIfOpen() {
  syncBondSelector();
  const pane = $("pane-bond");
  if (pane && !pane.hidden) refreshBond();
}

async function refreshBond() {
  syncBondSelector();
  const cid = bondTargetChar();
  const host = $("bond-view");
  if (!host) return;
  if (!cid) {
    host.replaceChildren(el("div", "bond-empty", "キャラが選ばれてないよ"));
    return;
  }
  bond.cid = cid;
  try {
    const snap = await Core.call("character.bond_snapshot", { character_id: cid });
    if (bond.cid !== cid) return;
    bond.snap = snap;
    renderBond(snap);
  } catch (e) {
    host.replaceChildren(el("div", "bond-empty", `読み込み失敗: ${e.message}`));
  }
}

function bondMeter(label, value, cls) {
  const num = Number(value);
  const pct = Number.isFinite(num) ? Math.max(0, Math.min(100, Math.round(num * 100))) : 0;
  const row = el("div", "bond-meter " + (cls || ""));
  const bar = el("div", "bond-bar");
  const fill = document.createElement("i");
  fill.style.width = `${pct}%`;
  bar.append(fill);
  row.append(
    el("span", "bm-label", label),
    bar,
    el("span", "bm-val", Number.isFinite(num) ? `${pct}%` : "—"),
  );
  return row;
}

function renderBond(snap) {
  const host = $("bond-view");
  if (!host || !snap) return;
  const st = snap.state || {};
  const frag = document.createDocumentFragment();

  // 1) 関係性・感情カード
  const top = el("section", "bond-card");
  const head = el("div", "bond-head");
  head.append(
    avatar(snap.character_id, snap.short_name || snap.display_name, "sm"),
    el("div", "bond-title", `${snap.display_name}`),
  );
  if (st.current_mode) head.append(el("span", "bond-pill", st.current_mode));
  if (st.affection_label) head.append(el("span", "bond-pill accent", st.affection_label));
  top.append(head);

  if (st.affection != null) top.append(bondMeter("好感度", st.affection, "k-aff"));
  if (st.tone_anchor) {
    const tone = el("div", "bond-tone");
    tone.append(el("small", null, "いまの空気"), el("p", null, st.tone_anchor));
    top.append(tone);
  }

  const emo = st.voice_emotion || {};
  const emoGrid = el("div", "bond-grid");
  for (const [k, jp] of [["joy", "喜"], ["fun", "楽"], ["anger", "怒"], ["sorrow", "哀"]]) {
    emoGrid.append(bondMeter(jp, emo[k] || 0, "k-" + k));
  }
  top.append(emoGrid);

  const sub = el("div", "bond-sub");
  for (const [k, jp] of [["boredom", "退屈"], ["anxiety", "不安"], ["combat_focus", "集中"]]) {
    if (st[k] != null) sub.append(el("span", "bond-kv", `${jp} ${Math.round(Number(st[k]) * 100)}%`));
  }
  if (st.active_target_person) sub.append(el("span", "bond-kv", `呼称: ${st.active_target_person}`));
  if (sub.childElementCount) top.append(sub);
  frag.append(top);

  // 2) 本音ログ（t13）
  const spCard = el("section", "bond-card");
  spCard.append(el("h4", "bond-sec-title", `本音ログ（${(snap.spillovers || []).length}）`));
  if (!(snap.spillovers || []).length) {
    spCard.append(el("div", "bond-dim", "まだ本音こぼれは記録されてないよ"));
  } else {
    const ul = el("ul", "bond-spills");
    for (const item of snap.spillovers.slice(0, 12)) {
      const li = el("li", null);
      li.append(el("span", "bond-room", item.room), el("span", null, item.text));
      ul.append(li);
    }
    spCard.append(ul);
  }
  frag.append(spCard);

  // 3) 思い出日記
  const dCard = el("section", "bond-card");
  const dHead = el("div", "bond-sec-head");
  dHead.append(el("h4", "bond-sec-title", `思い出日記（${(snap.diaries || []).length}）`));
  const search = document.createElement("input");
  search.type = "search";
  search.className = "bond-search";
  search.placeholder = "日記を絞り込み…";
  search.value = bond.query;
  dHead.append(search);
  dCard.append(dHead);

  const dList = el("div", "bond-diaries");
  const paintDiaries = () => {
    const q = (bond.query || "").trim().toLowerCase();
    const rows = (snap.diaries || []).filter((d) => !q || (d.heading + " " + d.body).toLowerCase().includes(q));
    if (!rows.length) {
      dList.replaceChildren(el("div", "bond-dim", q ? "一致する日記がないよ" : "まだ日記がないよ"));
      return;
    }
    dList.replaceChildren(...rows.map((d, idx) => {
      const det = document.createElement("details");
      det.className = "bond-diary";
      if (idx === 0 && !q) det.open = true;
      const sum = document.createElement("summary");
      sum.textContent = d.heading;
      const body = el("div", "bond-diary-body", d.body || "（本文なし）");
      det.append(sum, body);
      return det;
    }));
  };
  search.oninput = () => { bond.query = search.value; paintDiaries(); };
  paintDiaries();
  dCard.append(dList);
  frag.append(dCard);

  // 4) イベント履歴
  const ev = snap.events || {};
  const cleared = ev.cleared || [];
  if (cleared.length || Object.keys(ev.extra || {}).length) {
    const eCard = el("section", "bond-card");
    eCard.append(el("h4", "bond-sec-title", `イベント（${cleared.length}）`));
    const tags = el("div", "bond-tags");
    for (const id of cleared) tags.append(el("span", "bond-pill", id));
    eCard.append(tags);
    frag.append(eCard);
  }

  host.replaceChildren(frag);
}

function setupBond() {
  const btn = $("btn-bond-refresh");
  if (btn) btn.onclick = () => refreshBond();
  const sel = $("bond-char");
  if (sel) sel.onchange = () => refreshBond();
}
