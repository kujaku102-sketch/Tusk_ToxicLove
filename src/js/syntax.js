// 文字の配色（コード・URL・強調）。有名エディタの配色から選んで、色は1つずつ上書きできる。
// 効く所：右画面のエディタ（Monaco）・Markdown プレビュー・チャットの吹き出し（`code`・```ブロック```・URL・**強調**）。
// 設定は settings.json の gui.syntax = {preset: null | "dark_plus" …, colors: {役: "#rrggbb"}}。全体だけ（部屋ごとは無し）。
// preset が null（—）の時は今までどおり：エディタはトーク画面の形に合わせる（毒パープルなら暗く）。
// 形（枠・吹き出し・効果）はトーク画面、文字の色はこっち。配色の出どころとライセンスは docs/THIRD_PARTY_COLORS.md。
"use strict";

// 役：bg 背景 / fg 地の文字 / comment / keyword / string / number / func / type / code 行内コード / link URL / strong 強調
const SYN_ROLES = ["bg", "fg", "comment", "keyword", "string", "number", "func", "type", "code", "link", "strong"];

const SYN_PRESETS = {
  dark_plus: { name: "Dark+", dark: true, bg: "#1e1e1e", fg: "#d4d4d4", comment: "#6a9955", keyword: "#569cd6",
    string: "#ce9178", number: "#b5cea8", func: "#dcdcaa", type: "#4ec9b0", code: "#ce9178", link: "#3794ff",
    strong: "#569cd6", line: "#858585", sel: "#264f78" },
  light_plus: { name: "Light+", dark: false, bg: "#ffffff", fg: "#000000", comment: "#008000", keyword: "#0000ff",
    string: "#a31515", number: "#098658", func: "#795e26", type: "#267f99", code: "#a31515", link: "#006ab1",
    strong: "#000080", line: "#237893", sel: "#add6ff" },
  monokai: { name: "Monokai", dark: true, bg: "#272822", fg: "#f8f8f2", comment: "#88846f", keyword: "#f92672",
    string: "#e6db74", number: "#ae81ff", func: "#a6e22e", type: "#66d9ef", code: "#e6db74", link: "#66d9ef",
    strong: "#fd971f", line: "#90908a", sel: "#49483e" },
  dracula: { name: "Dracula", dark: true, bg: "#282a36", fg: "#f8f8f2", comment: "#6272a4", keyword: "#ff79c6",
    string: "#f1fa8c", number: "#bd93f9", func: "#50fa7b", type: "#8be9fd", code: "#50fa7b", link: "#8be9fd",
    strong: "#ffb86c", line: "#6272a4", sel: "#44475a" },
  one_dark: { name: "One Dark", dark: true, bg: "#282c34", fg: "#abb2bf", comment: "#7f848e", keyword: "#c678dd",
    string: "#98c379", number: "#d19a66", func: "#61afef", type: "#e5c07b", code: "#98c379", link: "#61afef",
    strong: "#d19a66", line: "#495162", sel: "#3e4451" },
  solarized_dark: { name: "Solarized Dark", dark: true, bg: "#002b36", fg: "#839496", comment: "#586e75",
    keyword: "#859900", string: "#2aa198", number: "#d33682", func: "#268bd2", type: "#b58900", code: "#2aa198",
    link: "#268bd2", strong: "#cb4b16", line: "#586e75", sel: "#073642" },
  solarized_light: { name: "Solarized Light", dark: false, bg: "#fdf6e3", fg: "#657b83", comment: "#93a1a1",
    keyword: "#859900", string: "#2aa198", number: "#d33682", func: "#268bd2", type: "#b58900", code: "#2aa198",
    link: "#268bd2", strong: "#cb4b16", line: "#93a1a1", sel: "#eee8d5" },
  github_light: { name: "GitHub Light", dark: false, bg: "#ffffff", fg: "#24292f", comment: "#6e7781",
    keyword: "#cf222e", string: "#0a3069", number: "#0550ae", func: "#8250df", type: "#953800", code: "#0a3069",
    link: "#0969da", strong: "#24292f", line: "#8c959f", sel: "#b6e3ff" },
  github_dark: { name: "GitHub Dark", dark: true, bg: "#0d1117", fg: "#c9d1d9", comment: "#8b949e",
    keyword: "#ff7b72", string: "#a5d6ff", number: "#79c0ff", func: "#d2a8ff", type: "#ffa657", code: "#a5d6ff",
    link: "#58a6ff", strong: "#c9d1d9", line: "#6e7681", sel: "#264f78" },
  nord: { name: "Nord", dark: true, bg: "#2e3440", fg: "#d8dee9", comment: "#616e88", keyword: "#81a1c1",
    string: "#a3be8c", number: "#b48ead", func: "#88c0d0", type: "#8fbcbb", code: "#a3be8c", link: "#88c0d0",
    strong: "#ebcb8b", line: "#4c566a", sel: "#434c5e" },
};

const syn = { preset: null, colors: {}, palette: null };

const isHex = (v) => /^#[0-9a-f]{6}$/i.test(String(v || ""));

function synLoad(g) {
  const s = (g && g.syntax) || {};
  syn.preset = SYN_PRESETS[s.preset] ? s.preset : null;
  syn.colors = {};
  for (const [k, v] of Object.entries(s.colors || {})) if (SYN_ROLES.includes(k) && isHex(v)) syn.colors[k] = v.toLowerCase();
}

// — の時の土台：毒パープルなど暗い形なら Dark+ をトーク画面の地の色に、ふだんは Light+（今までの "vs" と同じ見た目）
function synBase() {
  if (syn.preset) return SYN_PRESETS[syn.preset];
  const css = (n) => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
  if (document.documentElement.dataset.skin === "toxic" && css("--ttl-dark") === "1") {
    const p = { ...SYN_PRESETS.dark_plus };
    if (isHex(css("--fx-editor-bg"))) p.bg = css("--fx-editor-bg");
    if (isHex(css("--ui-text"))) p.fg = css("--ui-text");
    if (isHex(css("--ui-dim"))) p.line = css("--ui-dim");
    return p;
  }
  return SYN_PRESETS.light_plus;
}

function synPalette() { return { ...synBase(), ...syn.colors }; }

// 色の見やすさ（WCAG のコントラスト比）。吹き出しの上で読めない色なら、吹き出しの文字色に戻す
function lum(hex) {
  const n = parseInt(hex.slice(1), 16);
  const ch = [(n >> 16) & 255, (n >> 8) & 255, n & 255].map((c) => {
    c /= 255;
    return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * ch[0] + 0.7152 * ch[1] + 0.0722 * ch[2];
}
function contrast(a, b) {
  const x = lum(a), y = lum(b);
  return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05);
}
// 背景はグラデーションのこともあるので、中の色を全部拾って一番読みにくい色で比べる。拾えなければ戻す側に倒す
function bgColors(v) {
  const out = [];
  for (const m of String(v || "").matchAll(/#([0-9a-f]{6}|[0-9a-f]{3})\b|rgba?\(\s*(\d+)[\s,]+(\d+)[\s,]+(\d+)/gi)) {
    if (m[1]) out.push("#" + (m[1].length === 3 ? m[1].replace(/./g, "$&$&") : m[1]));
    else out.push("#" + [m[2], m[3], m[4]].map((n) => Math.min(255, +n).toString(16).padStart(2, "0")).join(""));
  }
  return out;
}
function readableOn(color, bgVar, fallback) {
  const bgs = bgColors(getComputedStyle(document.documentElement).getPropertyValue(bgVar));
  if (!bgs.length) return fallback;
  return Math.min(...bgs.map((b) => contrast(color, b))) >= 3 ? color : fallback;
}

// 画面へ反映：CSS 変数（--syn-*）とエディタ。トーク画面を読み替えた後（syncSkin）にも呼ばれる
function applySyntax() {
  const p = synPalette();
  syn.palette = p;
  const root = document.documentElement.style;
  for (const k of SYN_ROLES) root.setProperty("--syn-" + k, p[k]);
  // 吹き出しの上の URL・強調。読めない組み合わせなら吹き出しの文字色（URL は下線が残る）
  root.setProperty("--syn-link-char", readableOn(p.link, "--talk-bubble-char-bg", "inherit"));
  root.setProperty("--syn-link-user", readableOn(p.link, "--talk-bubble-user-bg", "inherit"));
  root.setProperty("--syn-strong-char", readableOn(p.strong, "--talk-bubble-char-bg", "inherit"));
  root.setProperty("--syn-strong-user", readableOn(p.strong, "--talk-bubble-user-bg", "inherit"));
  root.setProperty("--syn-link-panel", readableOn(p.link, "--ui-panel", "inherit"));
  if (typeof editor !== "undefined" && editor.setSyntax) {
    editor.setSyntax(syn.preset || Object.keys(syn.colors).length ? p : null);
  }
  const card = document.getElementById("syn-sample");
  if (card) drawSynSample(card);
  const reset = document.getElementById("syn-reset");
  if (reset) reset.hidden = !Object.keys(syn.colors).length;
}

async function setSyntax(preset, colors, node) {
  syn.preset = preset && SYN_PRESETS[preset] ? preset : null;
  syn.colors = colors || {};
  applySyntax();
  if (typeof setGui === "function") await setGui("syntax", { preset: syn.preset, colors: syn.colors }, node);
}

// Monaco のテーマ（rules は Monaco のトークン名）
function monacoSyntaxTheme(p) {
  const c = (v) => v.replace("#", "");
  const rules = [
    { token: "", foreground: c(p.fg) },
    { token: "comment", foreground: c(p.comment), fontStyle: "italic" },
    { token: "keyword", foreground: c(p.keyword) },
    { token: "storage", foreground: c(p.keyword) },
    { token: "tag", foreground: c(p.keyword) },
    { token: "string", foreground: c(p.string) },
    { token: "attribute.value", foreground: c(p.string) },
    { token: "regexp", foreground: c(p.string) },
    { token: "number", foreground: c(p.number) },
    { token: "constant", foreground: c(p.number) },
    { token: "type", foreground: c(p.type) },
    { token: "type.identifier", foreground: c(p.type) },
    { token: "predefined", foreground: c(p.func) },
    { token: "attribute.name", foreground: c(p.func) },
    { token: "identifier", foreground: c(p.fg) },
    { token: "delimiter", foreground: c(p.fg) },
    { token: "string.link", foreground: c(p.link) },
    { token: "strong", foreground: c(p.strong), fontStyle: "bold" },
    { token: "variable.source", foreground: c(p.code) },  // Markdown の `code`
  ];
  return {
    base: p.dark ? "vs-dark" : "vs", inherit: true, rules,
    colors: {
      "editor.background": p.bg, "editor.foreground": p.fg,
      "editorLineNumber.foreground": p.line || p.comment,
      "editor.selectionBackground": (p.sel || p.keyword) + (p.sel ? "" : "55"),
      "editor.lineHighlightBackground": p.dark ? "#ffffff0a" : "#0000000a",
      "editorCursor.foreground": p.fg, "editorLink.activeForeground": p.link,
    },
  };
}

// ------------------------------------------------------------ チャットの色づけ（軽い字句わけ。Monaco が無くても動く）

const SYN_KW = new Set(("if else elif for while do return break continue def class function fn func let const var " +
  "import from export as in of is not and or new delete try catch except finally raise throw with yield await async " +
  "lambda pass match case switch default public private protected static struct enum impl trait use mod pub mut " +
  "self this super true false null None True False nil undefined void int float str bool string type interface " +
  "package go select defer local then end echo fi done esac").split(" "));

const LINE_COMMENT = {
  python: "#", shell: "#", yaml: "#", ini: "#", ruby: "#", powershell: "#", toml: "#",
  sql: "--", lua: "--", bat: "REM",
};

function synLang(name) {
  const k = String(name || "").toLowerCase();
  if (!k) return "";
  if (typeof LANGS !== "undefined" && LANGS[k]) return LANGS[k];
  return { python: "python", javascript: "javascript", typescript: "typescript", rust: "rust", shell: "shell",
    zsh: "shell", console: "shell", powershell: "powershell", pwsh: "powershell", "c++": "cpp", csharp: "csharp",
    golang: "go", jsonc: "json", js: "javascript", jsx: "javascript", tsx: "typescript" }[k] || k;
}

// text をトークンに分けて parent に入れる（textContent だけ。HTML は通さない）
function synHighlight(parent, text, lang) {
  const L = synLang(lang);
  const lc = LINE_COMMENT[L] || "//";
  const block = L === "html" || L === "xml" || L === "markdown" ? ["<!--", "-->"] : L === "python" || L === "shell" ? null : ["/*", "*/"];
  const esc = (s) => s.replace(/[.*+?^${}()|[\]\\/]/g, "\\$&");
  const parts = [];
  if (block) parts.push(`${esc(block[0])}[\\s\\S]*?(?:${esc(block[1])}|$)`);
  parts.push(lc === "REM" ? "(?:^|\\n)\\s*(?:REM|::)[^\\n]*" : `${esc(lc)}[^\\n]*`);
  const re = new RegExp(`(${parts.join("|")})|("(?:\\\\.|[^"\\\\\\n])*"|'(?:\\\\.|[^'\\\\\\n])*'|\`(?:\\\\.|[^\`\\\\])*\`)|` +
    "(\\b(?:0x[0-9a-f]+|\\d[\\d_]*(?:\\.\\d+)?(?:e[+-]?\\d+)?)\\b)|([A-Za-z_$][\\w$]*)(?=\\s*\\()|([A-Za-z_$][\\w$]*)", "gi");
  let last = 0, m;
  const put = (s, cls) => { if (!s) return; if (!cls) { parent.append(s); return; } parent.append(el("span", cls, s)); };
  while ((m = re.exec(text))) {
    put(text.slice(last, m.index));
    if (m[1]) put(m[1], "t-c");
    else if (m[2]) put(m[2], "t-s");
    else if (m[3]) put(m[3], "t-n");
    else if (m[4]) put(m[4], SYN_KW.has(m[4]) ? "t-k" : "t-f");
    else if (m[5]) put(m[5], SYN_KW.has(m[5]) ? "t-k" : /^[A-Z][a-z]\w*/.test(m[5]) ? "t-t" : null);
    last = re.lastIndex;
  }
  put(text.slice(last));
}

// コードのカード（チャットの ```ブロック```・キャラが話したコード）
function codeCard(code, lang) {
  const card = el("div", "syn-card");
  const clean = String(code || "").replace(/\n$/, "");
  const cp = el("button", "syn-copy");
  cp.type = "button";
  cp.title = "コードをコピー";
  cp.append(icon("copy"));
  cp.onclick = (e) => {
    e.stopPropagation();
    try { navigator.clipboard.writeText(clean); } catch (_) { /* 権限なし */ }
    cp.replaceChildren(icon("check"));
    cp.classList.add("copied");
    setTimeout(() => { cp.replaceChildren(icon("copy")); cp.classList.remove("copied"); }, 1200);
  };
  const pre = el("pre");
  synHighlight(pre, clean, lang);
  if (lang) card.dataset.lang = lang;
  card.append(cp, pre);
  card.title = lang || "";
  return card;
}

// URL：押すとコピー（外へは開かない）
function synLink(url, label) {
  const a = el("a", "syn-link", label || url);
  a.href = "#";
  a.title = url;
  a.onclick = (e) => {
    e.preventDefault();
    try { navigator.clipboard.writeText(url); } catch (_) { /* 権限なし */ }
    a.classList.remove("copied");
    void a.offsetWidth;
    a.classList.add("copied");
  };
  return a;
}

// インライン要素（`code`・**強調**・URL・plain）
const CHAT_INLINE_RE = /`([^`\n]+)`|\*\*([^*\n][^\n]*?)\*\*|(https?:\/\/[^\s　「」『』（）()<>\]]+[^\s　「」『』（）()<>\].,、。!?！？:;'"])/g;

function richInline(parent, text, plain) {
  const s = String(text || "");
  const re = new RegExp(CHAT_INLINE_RE.source, "g");
  let last = 0, m;
  while ((m = re.exec(s))) {
    if (m.index > last) plain(parent, s.slice(last, m.index));
    if (m[1] != null) parent.append(el("code", "syn-code", m[1]));
    else if (m[2] != null) { const b = el("strong", "syn-strong"); richInline(b, m[2], plain); parent.append(b); }
    else if (m[3]) parent.append(synLink(m[3]));
    last = re.lastIndex;
  }
  if (last < s.length) plain(parent, s.slice(last));
}

function isTableSep(line) {
  return /^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*$/.test(line);
}

function splitTableRow(line) {
  return line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());
}

// コードブロック以外のテキストを軽量 Markdown ブロック（見出し・箇条書き・番号・引用・表）＋インラインへ変換
function richBlocks(parent, text, plain) {
  const lines = String(text || "").split("\n");
  let i = 0, plainBuf = [];
  const flushPlain = () => {
    if (!plainBuf.length) return;
    richInline(parent, plainBuf.join("\n"), plain);
    plainBuf = [];
  };
  const sep = () => { if (parent.childNodes.length && parent.lastChild.nodeType === 3) parent.append("\n"); };

  while (i < lines.length) {
    const line = lines[i];
    // テーブル
    if (line.includes("|") && i + 1 < lines.length && isTableSep(lines[i + 1])) {
      flushPlain();
      const tbl = el("table", "md-table");
      const thead = document.createElement("thead");
      const htr = document.createElement("tr");
      for (const cell of splitTableRow(line)) {
        const th = document.createElement("th");
        richInline(th, cell, plain);
        htr.append(th);
      }
      thead.append(htr);
      tbl.append(thead);
      i += 2;
      const tbody = document.createElement("tbody");
      while (i < lines.length && lines[i].includes("|") && lines[i].trim()) {
        const tr = document.createElement("tr");
        for (const cell of splitTableRow(lines[i])) {
          const td = document.createElement("td");
          richInline(td, cell, plain);
          tr.append(td);
        }
        tbody.append(tr);
        i++;
      }
      tbl.append(tbody);
      parent.append(tbl);
      continue;
    }
    // 見出し（#〜###）
    const hm = /^(#{1,3})\s+(.+)$/.exec(line);
    if (hm) {
      flushPlain();
      const h = el("div", `md-h md-h${hm[1].length}`);
      richInline(h, hm[2].trim(), plain);
      parent.append(h);
      i++;
      continue;
    }
    // 引用（> ）
    if (/^\s*>\s?/.test(line)) {
      flushPlain();
      const q = el("blockquote", "md-quote");
      const qlines = [];
      while (i < lines.length && /^\s*>\s?/.test(lines[i])) {
        qlines.push(lines[i].replace(/^\s*>\s?/, ""));
        i++;
      }
      richInline(q, qlines.join("\n"), plain);
      parent.append(q);
      continue;
    }
    // 箇条書き（- / *）
    if (/^\s*[-*]\s+/.test(line)) {
      flushPlain();
      const ul = el("ul", "md-list");
      while (i < lines.length && /^\s*[-*]\s+/.test(lines[i])) {
        const li = document.createElement("li");
        richInline(li, lines[i].replace(/^\s*[-*]\s+/, ""), plain);
        ul.append(li);
        i++;
      }
      parent.append(ul);
      continue;
    }
    // 番号付きリスト（1. ）
    if (/^\s*\d+\.\s+/.test(line)) {
      flushPlain();
      const ol = el("ol", "md-list");
      while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
        const li = document.createElement("li");
        richInline(li, lines[i].replace(/^\s*\d+\.\s+/, ""), plain);
        ol.append(li);
        i++;
      }
      parent.append(ol);
      continue;
    }
    sep();
    plainBuf.push(line);
    i++;
  }
  flushPlain();
}

// 吹き出しの中身：```ブロック``` を最優先で分離し、それ以外を軽量 Markdown＋インライン装飾へ
const FENCE_RE = /```[ \t]*([\w+#.-]*)[^\n]*\n([\s\S]*?)(?:\n[ \t]*```|$(?![\s\S]))/g;

function richText(parent, text, plain) {
  const s = String(text || "");
  const re = new RegExp(FENCE_RE.source, "g");
  let last = 0, m;
  while ((m = re.exec(s))) {
    const before = s.slice(last, m.index).replace(/\n[ \t]*$/, "");
    if (before) richBlocks(parent, before, plain);
    parent.append(codeCard(m[2], m[1]));
    if (s[re.lastIndex] === "\n") re.lastIndex++;
    last = re.lastIndex;
  }
  if (last < s.length) richBlocks(parent, s.slice(last), plain);
}

// ------------------------------------------------------------ 設定（テーマの画面）

// 見本：押した所の役の色を変える。文字のラベルは置かない（見本そのものが何の色かを見せる）
const SYN_SAMPLE = [
  [["comment", "// 見本"]],
  [["keyword", "if"], ["fg", " (n > "], ["number", "42"], ["fg", ") "], ["func", "say"], ["fg", "("], ["string", "\"やっほー\""], ["fg", ");"]],
  [["keyword", "class"], ["fg", " "], ["type", "Iroha"], ["fg", " { }"]],
  [["code", "`ttl gui`"], ["fg", " "], ["link", "https://example.com"], ["fg", " "], ["strong", "強調"]],
];

function drawSynSample(box) {
  const p = syn.palette || synPalette();
  box.replaceChildren();
  box.style.background = p.bg;
  box.classList.toggle("over-bg", !!syn.colors.bg);
  for (const line of SYN_SAMPLE) {
    const row = el("div");
    for (const [role, text] of line) {
      const s = el("span", "syn-tok" + (syn.colors[role] ? " over" : ""), text);
      s.style.color = p[role];
      if (role === "strong") s.style.fontWeight = "700";
      if (role === "link") s.style.textDecoration = "underline";
      if (role === "code") s.style.fontFamily = "var(--ui-mono)";
      s.dataset.role = role;
      row.append(s);
    }
    box.append(row);
  }
}

function pickSynColor(role, anchor) {
  const inp = document.getElementById("syn-color");
  inp.value = (syn.palette || synPalette())[role];
  inp.oninput = () => {
    syn.colors = { ...syn.colors, [role]: inp.value.toLowerCase() };
    applySyntax();
  };
  inp.onchange = () => setSyntax(syn.preset, { ...syn.colors, [role]: inp.value.toLowerCase() }, anchor);
  try { if (inp.showPicker) inp.showPicker(); else inp.click(); } catch (_) { inp.click(); }
}

function synSwatch(key, active, onPick) {
  const p = key ? SYN_PRESETS[key] : null;
  const b = el("button", "swatch syn-sw" + (active ? " on" : ""));
  b.type = "button";
  b.title = p ? p.name : "—";
  const i = el("i");
  if (p) {
    i.style.setProperty("--sw-bg", p.bg);
    i.style.setProperty("--s1", p.keyword);
    i.style.setProperty("--s2", p.string);
    i.style.setProperty("--s3", p.func);
  } else i.className = "auto";
  b.append(i, el("span", null, p ? p.name : "—"));
  b.onclick = () => onPick(key, b);
  return b;
}

function renderSyntaxPanel() {
  const box = document.getElementById("syn-list");
  if (!box) return;
  const pick = (key, b) => {
    for (const x of box.querySelectorAll(".swatch")) x.classList.toggle("on", x === b);
    setSyntax(key, {}, box);  // 配色を変えたら個別の色は捨てる（混ぜると何の配色か分からなくなる）
  };
  box.replaceChildren(synSwatch(null, !syn.preset, pick),
    ...Object.keys(SYN_PRESETS).map((k) => synSwatch(k, syn.preset === k, pick)));
  const sample = document.getElementById("syn-sample");
  sample.onclick = (e) => {
    const t = e.target.closest(".syn-tok");
    pickSynColor(t ? t.dataset.role : "bg", sample);
  };
  sample.oncontextmenu = (e) => {  // 右クリックでその色だけ配色に戻す
    const t = e.target.closest(".syn-tok");
    const role = t ? t.dataset.role : "bg";
    if (!syn.colors[role]) return;
    e.preventDefault();
    const { [role]: _, ...rest } = syn.colors;
    setSyntax(syn.preset, rest, sample);
  };
  const reset = document.getElementById("syn-reset");
  reset.hidden = !Object.keys(syn.colors).length;
  reset.onclick = () => setSyntax(syn.preset, {}, sample).then(renderSyntaxPanel);
  drawSynSample(sample);
}

// キャラが話したコード・URL（表面ログの attachment。履歴では発言の atts に残る）
function speechAttachment(a) {
  if (a.kind === "code") return codeCard(a.preview, a.language);
  if (a.kind === "link") {
    const c = el("div", "chip syn-chip");
    c.append(icon("link"), synLink(a.preview, a.label || a.preview));
    return c;
  }
  const chip = el("div", "chip");
  chip.append(icon("clip"), el("span", null, `${a.kind}: ${a.preview}`));
  return chip;
}
