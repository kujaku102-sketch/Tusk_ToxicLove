// 本体トーク画面の軽量立ち絵・表情差分ビュー（portrait.js）。
// portraits/ に画像があるキャラだけ自然に表示し、素材が無いキャラでは完全に隠す。
"use strict";

const portrait = {
  cache: new Map(),  // cid -> { available: {key: url}, default: key }
  cid: null,
  mode: null,
  emo: null,
  url: null,
};

async function getPortraitCatalog(cid) {
  if (!cid) return null;
  if (portrait.cache.has(cid)) return portrait.cache.get(cid);
  try {
    const cat = await Core.call("character.portraits", { character_id: cid });
    portrait.cache.set(cid, cat);
    return cat;
  } catch (_) {
    return null;
  }
}

function pickPortraitKey(cat, mode, emo) {
  const avail = (cat && cat.available) || {};
  const m = String(mode || "").trim().toLowerCase();
  if (m && avail[m]) return m;
  if (emo && typeof emo === "object") {
    let bestK = null, bestV = 0.35;
    for (const k of ["joy", "anger", "sorrow", "fun"]) {
      const v = Number(emo[k] || 0);
      if (v >= bestV && avail[k]) {
        bestV = v;
        bestK = k;
      }
    }
    if (bestK) return bestK;
  }
  return cat && cat.default && avail[cat.default] ? cat.default : null;
}

async function updatePortrait(cid, mode, emo) {
  const layer = $("portrait-layer");
  const img = $("portrait-img");
  const btn = $("btn-portrait");
  if (!layer || !img) return;
  portrait.cid = cid || null;
  if (mode != null) portrait.mode = mode;
  if (emo != null) portrait.emo = emo;
  if (!cid) {
    layer.hidden = true;
    if (btn) btn.hidden = true;
    return;
  }
  const cat = await getPortraitCatalog(cid);
  if (portrait.cid !== cid) return;
  const hasAny = !!(cat && cat.available && Object.keys(cat.available).length > 0);
  if (btn) {
    btn.hidden = !hasAny;
    btn.classList.toggle("on", hasAny && skin.gui.portrait !== false);
  }
  if (!hasAny || skin.gui.portrait === false) {
    layer.hidden = true;
    return;
  }
  const key = pickPortraitKey(cat, portrait.mode, portrait.emo);
  if (!key) {
    layer.hidden = true;
    return;
  }
  const url = Core.url(cat.available[key]);
  layer.hidden = false;
  if (portrait.url !== url) {
    portrait.url = url;
    img.classList.add("swap");
    img.src = url;
    img.onload = () => img.classList.remove("swap");
    img.onerror = () => { layer.hidden = true; };
  }
}

function onPortraitRoom(r) {
  portrait.mode = null;
  portrait.emo = null;
  if (!r || !r.members || !r.members.length) {
    updatePortrait(null, null, null);
    return;
  }
  const cid = r.kind === "private" ? r.members[0] : r.members[0];
  const emo = r.kind === "private" ? skin.emo.get(r.room_id) : skin.emo.get(`${r.room_id}|${cid}`);
  updatePortrait(cid, null, emo || null);
}

function onPortraitSpeech(roomId, speaker, mode, emo) {
  if (roomId !== state.current || !speaker) return;
  updatePortrait(speaker, mode, emo);
}

function setupPortrait() {
  const btn = $("btn-portrait");
  if (!btn) return;
  btn.onclick = async () => {
    const next = skin.gui.portrait === false;
    await setGui("portrait", next, btn);
    updatePortrait(portrait.cid, portrait.mode, portrait.emo);
  };
}
