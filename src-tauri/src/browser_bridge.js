// 内蔵ブラウザのページに入れる操作の口（docs/spec/12_browser.md）。殻（browser.rs）が各ページに注入する。
// 目：見えている文と、押せる・入れられるものに番号を振って返す。手：ページの中だけで押す・入れる・スクロールする。
// 本物のマウスとキーボードには触らない（OS の SendInput は使わない）。キャラの仮想カーソルを最前面に描く。
//
// ページの CSP / Trusted Types に引っかからないよう、innerHTML と <style> は使わない（要素は createElement、
// 見た目は style のプロパティ、動きは Web Animations）。外から何も読み込まない。
//
// 殻との約束：window.__ttlb.start(id, op, args, who) で始めて、window.__ttlb.take(id) で答え（JSON の文字列）を取る。
// ページの中のスクリプトはこれを書き換えられる。だから答えは「そのページが言っていること」として扱う。
(function () {
  "use strict";
  if (window.__ttlb) return;

  const S = { items: new Map(), gen: 0, results: Object.create(null), cursor: null, hide: 0 };
  const SEL = 'a[href],button,input:not([type=hidden]),textarea,select,[contenteditable=""],[contenteditable=true],'
    + '[role=button],[role=link],[role=tab],[role=menuitem],[role=checkbox],[role=switch],[role=option],[role=textbox],[role=searchbox]';
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const squash = (s) => String(s || "").replace(/\s+/g, " ").trim();

  function visible(el) {
    if (!el || !el.getBoundingClientRect) return false;
    const r = el.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) return false;
    const cs = getComputedStyle(el);
    return cs.visibility !== "hidden" && cs.display !== "none" && Number(cs.opacity) > 0.05;
  }

  function nearView(el, scope) {
    if (scope === "all") return true;
    const r = el.getBoundingClientRect();
    const h = innerHeight;
    return r.bottom > -h * 0.25 && r.top < h * 1.25;
  }

  function kindOf(el) {
    const tag = el.tagName.toLowerCase();
    const role = (el.getAttribute("role") || "").toLowerCase();
    const type = (el.getAttribute("type") || "").toLowerCase();
    if (tag === "a" && el.getAttribute("href") && !role) return "link";
    if (tag === "input") {
      if (type === "checkbox" || type === "radio") return "check";
      if (["button", "submit", "reset", "image"].includes(type)) return "button";
      return "input";
    }
    if (tag === "textarea" || el.isContentEditable || role === "textbox" || role === "searchbox") return "input";
    if (tag === "select") return "select";
    if (role === "checkbox" || role === "switch") return "check";
    return "button";
  }

  function labelOf(el) {
    const by = el.getAttribute("aria-labelledby");
    let t = el.getAttribute("aria-label")
      || (by && squash(by.split(/\s+/).map((id) => (document.getElementById(id) || {}).innerText).join(" ")))
      || "";
    if (!t && kindOf(el) !== "input") t = el.innerText;
    if (!t) t = el.getAttribute("placeholder") || el.getAttribute("title") || el.getAttribute("alt") || "";
    if (!t) { const img = el.querySelector && el.querySelector("img[alt]"); if (img) t = img.alt; }
    if (!t && "value" in el && el.type !== "password") t = el.value;
    return squash(t).slice(0, 80);
  }

  function textOf(scope) {
    const cap = scope === "all" ? 20000 : 6000;
    const skip = new Set(["SCRIPT", "STYLE", "NOSCRIPT", "TEMPLATE", "SVG"]);
    const walker = document.createTreeWalker(document.body || document.documentElement, NodeFilter.SHOW_TEXT);
    const out = [];
    let len = 0, last = null, cut = false, n;
    const seen = new Map();  // 親要素ごとに見えるか・近いかを1回だけ測る
    while ((n = walker.nextNode())) {
      const t = squash(n.nodeValue);
      if (!t) continue;
      const p = n.parentElement;
      if (!p || skip.has(p.tagName)) continue;
      let ok = seen.get(p);
      if (ok === undefined) { ok = visible(p) && nearView(p, scope); seen.set(p, ok); }
      if (!ok) continue;
      if (p.closest && p.closest("[data-ttl-cursor]")) continue;
      const block = p.closest("p,li,div,article,section,h1,h2,h3,h4,td,th,pre,blockquote") || p;
      if (last && block !== last) out.push("\n");
      else if (out.length) out.push(" ");
      out.push(t);
      last = block;
      len += t.length;
      if (len > cap) { cut = true; break; }
    }
    return { text: out.join("").replace(/\n{3,}/g, "\n\n").slice(0, cap), cut };
  }

  function read(args) {
    const scope = args.scope === "all" ? "all" : "view";
    S.items.clear();
    S.gen++;
    const cap = scope === "all" ? 150 : 60;
    let k = 0;
    const items = [];
    for (const el of document.querySelectorAll(SEL)) {
      if (k >= cap) break;
      if (!visible(el) || !nearView(el, scope)) continue;
      if (el.closest("[aria-hidden=true]") || el.disabled) continue;
      const kind = kindOf(el);
      const label = labelOf(el);
      if (!label && kind !== "input") continue;
      k++;
      S.items.set(k, el);
      const it = { n: k, kind, label };
      if (kind === "link") it.href = el.href;
      items.push(it);
    }
    const t = textOf(scope);
    const se = document.scrollingElement || document.documentElement;
    return { url: location.href, title: document.title, text: t.text, truncated: t.cut, items,
             scroll_y: Math.round(se.scrollTop), scroll_h: se.scrollHeight, view_h: innerHeight };
  }

  function pick(n, label) {
    const el = S.items.get(Number(n));
    if (!el) throw new Error("no_target");
    if (!el.isConnected || (label != null && labelOf(el) !== label)) throw new Error("stale");
    return el;
  }

  // 押してもページの JS が動かない、ただ移動するだけのリンクか（docs/spec/12_browser.md）。
  // href="#"・javascript:・onclick 付き・data-method（Rails の DELETE など）・download は「普通のリンク」にしない
  const SCRIPTED_ATTRS = ["onclick", "onmousedown", "onmouseup", "onpointerdown", "onpointerup", "data-method",
                          "data-remote", "data-turbo-method", "data-confirm", "data-turbo-confirm", "download", "ping"];
  function plainLink(el) {
    if (el.tagName !== "A") return false;
    const raw = (el.getAttribute("href") || "").trim();
    if (!raw || raw.startsWith("#") || /^javascript:/i.test(raw)) return false;
    if (!/^https?:/.test(el.href)) return false;
    if (SCRIPTED_ATTRS.some((a) => el.hasAttribute(a))) return false;
    const here = location.href.split("#")[0];
    if (el.href.includes("#") && el.href.split("#")[0] === here) return false;
    return true;
  }

  function inspect(args) {
    const el = pick(args.n);
    const kind = kindOf(el);
    const out = { n: Number(args.n), kind, label: labelOf(el), url: location.href };
    if (kind === "link") {
      out.href = el.href;
      out.raw_href = el.getAttribute("href") || "";
      out.plain = plainLink(el);
    }
    return out;
  }

  // ---------------------------------------------------------------- 仮想カーソル

  function cursor(who) {
    let c = S.cursor;
    if (!c || !c.host.isConnected) {
      const host = document.createElement("div");
      host.setAttribute("data-ttl-cursor", "");
      Object.assign(host.style, { position: "fixed", inset: "0", pointerEvents: "none", zIndex: "2147483647" });
      const root = host.attachShadow({ mode: "closed" });
      const box = document.createElement("div");
      Object.assign(box.style, { position: "absolute", left: "0", top: "0", transition: "transform 460ms cubic-bezier(.3,.7,.2,1), opacity 300ms",
                                 transform: `translate(${innerWidth / 2}px, ${innerHeight / 2}px)`, opacity: "0", willChange: "transform" });
      const NS = "http://www.w3.org/2000/svg";
      const svg = document.createElementNS(NS, "svg");
      svg.setAttribute("width", "26"); svg.setAttribute("height", "26"); svg.setAttribute("viewBox", "0 0 24 24");
      svg.style.display = "block";
      svg.style.filter = "drop-shadow(0 2px 3px rgba(0,0,0,.35))";
      const path = document.createElementNS(NS, "path");
      path.setAttribute("d", "M3 2.5 20 10.2l-7.4 2.1L9.6 20z");
      path.setAttribute("stroke", "#fff"); path.setAttribute("stroke-width", "1.6"); path.setAttribute("stroke-linejoin", "round");
      svg.append(path);
      const tag = document.createElement("span");
      Object.assign(tag.style, { position: "absolute", left: "20px", top: "20px", padding: "2px 8px", borderRadius: "9px",
                                 font: "600 11px/1.5 system-ui, sans-serif", color: "#fff", whiteSpace: "nowrap",
                                 boxShadow: "0 2px 6px rgba(0,0,0,.25)" });
      box.append(svg, tag);
      root.append(box);
      document.documentElement.append(host);
      c = S.cursor = { host, root, box, path, tag, x: innerWidth / 2, y: innerHeight / 2 };
    }
    if (who) {
      c.path.setAttribute("fill", who.color || "#e2508c");
      c.tag.style.background = who.color || "#e2508c";
      c.tag.textContent = who.name || "";
      c.tag.style.display = who.name ? "" : "none";
    }
    return c;
  }

  async function moveTo(x, y, who) {
    const c = cursor(who);
    clearTimeout(S.hide);
    c.box.style.opacity = "1";
    const d = Math.hypot(x - c.x, y - c.y);
    const ms = Math.round(Math.min(700, 220 + d * 0.6));
    c.box.style.transition = `transform ${ms}ms cubic-bezier(.3,.7,.2,1), opacity 300ms`;
    c.box.style.transform = `translate(${x}px, ${y}px)`;
    c.x = x; c.y = y;
    await sleep(ms + 40);
    S.hide = setTimeout(() => { c.box.style.opacity = "0"; }, 6000);
  }

  function ripple(x, y, color) {
    const c = S.cursor;
    if (!c) return;
    const r = document.createElement("div");
    Object.assign(r.style, { position: "absolute", left: `${x - 18}px`, top: `${y - 18}px`, width: "36px", height: "36px",
                             borderRadius: "50%", border: `3px solid ${color || "#e2508c"}`, boxSizing: "border-box" });
    c.root.append(r);
    const a = r.animate([{ transform: "scale(.3)", opacity: 1 }, { transform: "scale(1.6)", opacity: 0 }],
                        { duration: 520, easing: "ease-out" });
    a.onfinish = () => r.remove();
  }

  async function aim(el, who) {
    let r = el.getBoundingClientRect();
    if (r.top < 0 || r.bottom > innerHeight || r.left < 0 || r.right > innerWidth) {
      el.scrollIntoView({ block: "center", inline: "center", behavior: "smooth" });
      await sleep(380);
      r = el.getBoundingClientRect();
    }
    const x = Math.round(r.left + Math.min(r.width / 2, 40)), y = Math.round(r.top + r.height / 2);
    await moveTo(x, y, who);
    ripple(x, y, who && who.color);
    return { x, y };
  }

  // ---------------------------------------------------------------- 手

  async function click(args, who) {
    const el = pick(args.n, args.label);
    if (args.navigate || plainLink(el)) {
      // 普通のリンク（聞かずに押すもの）：ページの click 処理を動かさず、URL へ移動するだけにする
      if (!plainLink(el)) throw new Error("not_plain_link");
      await aim(el, who);
      location.assign(el.href);
      await sleep(500);
      return { url: location.href };
    }
    const { x, y } = await aim(el, who);
    const opts = { bubbles: true, cancelable: true, composed: true, clientX: x, clientY: y, button: 0, view: window };
    const P = window.PointerEvent || MouseEvent;
    el.dispatchEvent(new P("pointerdown", { ...opts, pointerType: "mouse", isPrimary: true }));
    el.dispatchEvent(new MouseEvent("mousedown", opts));
    if (el.focus) el.focus({ preventScroll: true });
    el.dispatchEvent(new P("pointerup", { ...opts, pointerType: "mouse", isPrimary: true }));
    el.dispatchEvent(new MouseEvent("mouseup", opts));
    if (el.tagName === "A" && el.target && el.target !== "_self" && /^https?:/.test(el.href)) location.assign(el.href);
    else el.click();
    await sleep(500);
    return { url: location.href };
  }

  function setValue(el, text) {
    const proto = el.tagName === "TEXTAREA" ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    const desc = Object.getOwnPropertyDescriptor(proto, "value");
    if (desc && desc.set) desc.set.call(el, text); else el.value = text;  // React が持っている値も一緒に変わるように
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
  }

  function insertEditable(el, text) {
    // X などの contenteditable（Draft.js）は value では変わらない。中身を選んで insertText、だめなら貼り付けを装う
    const sel = getSelection();
    const range = document.createRange();
    range.selectNodeContents(el);
    sel.removeAllRanges();
    sel.addRange(range);
    let ok = false;
    try { ok = document.execCommand("insertText", false, text); } catch (_) { ok = false; }
    if (!ok || !squash(el.innerText).includes(squash(text).slice(0, 20))) {
      const dt = new DataTransfer();
      dt.setData("text/plain", text);
      el.dispatchEvent(new ClipboardEvent("paste", { clipboardData: dt, bubbles: true, cancelable: true }));
    }
  }

  async function type(args, who) {
    const el = pick(args.n, args.label);
    await aim(el, who);
    if (el.focus) el.focus({ preventScroll: true });
    const text = String(args.text || "");
    // role=textbox の箱の中に本物の contenteditable がある作りもある
    const target = el.isContentEditable || "value" in el ? el : (el.querySelector('[contenteditable=""],[contenteditable=true]') || el);
    if (target.isContentEditable) insertEditable(target, text); else setValue(target, text);
    if (args.enter) {
      const k = { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true };
      const go = target.dispatchEvent(new KeyboardEvent("keydown", k));
      target.dispatchEvent(new KeyboardEvent("keypress", k));
      target.dispatchEvent(new KeyboardEvent("keyup", k));
      if (go && target.form && target.form.requestSubmit) target.form.requestSubmit();
    }
    await sleep(300);
    return { url: location.href };
  }

  async function scroll(args) {
    const se = document.scrollingElement || document.documentElement;
    const dy = Math.round(Number(args.pages || 1) * innerHeight * 0.85);
    window.scrollBy({ top: dy, behavior: "smooth" });
    await sleep(520);
    return { scroll_y: Math.round(se.scrollTop), max_y: Math.max(0, se.scrollHeight - innerHeight) };
  }

  const OPS = { read, inspect, click, type, scroll,
                info: () => ({ url: location.href, title: document.title }) };

  window.__ttlb = Object.freeze({
    start(id, op, args, who) {
      const fn = OPS[op];
      const put = (v) => { S.results[id] = JSON.stringify(v); };
      if (!fn) { put({ ok: false, error: "unknown_op:" + op }); return true; }
      Promise.resolve()
        .then(() => fn(args || {}, who || null))
        .then((result) => put({ ok: true, result }), (e) => put({ ok: false, error: String((e && e.message) || e) }));
      return true;
    },
    take(id) {
      const v = S.results[id];
      if (v === undefined) return null;
      delete S.results[id];
      return v;
    },
  });
})();
