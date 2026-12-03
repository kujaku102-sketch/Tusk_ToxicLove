// Markdown の簡単なプレビュー（右画面）。HTML は一切通さず、DOM を組み立てて textContent で入れる。
// 見出し・段落・箇条書き（番号つきも）・引用・コードブロック・表・区切り線・太字・斜体・取り消し線・コード・リンク。
// ワークスペースの中への相対リンクは押すとそのファイルを開く。外へのリンクは開かない（行き先はマウスで出る）。
"use strict";

function renderMarkdown(src, openLocal) {
  const root = el("div", "md-body");
  const lines = String(src || "").replace(/\r\n?/g, "\n").split("\n");
  let i = 0;
  let para = [];
  const flush = () => {
    if (para.length) { const p = el("p"); inlineMd(p, para.join("\n"), openLocal); root.append(p); }
    para = [];
  };
  while (i < lines.length) {
    const line = lines[i];
    let m;
    if ((m = /^\s*(```+|~~~+)\s*([\w+-]*)/.exec(line))) {
      flush();
      const fence = m[1];
      const body = [];
      i++;
      while (i < lines.length && !lines[i].trim().startsWith(fence)) body.push(lines[i++]);
      i++;
      const pre = el("pre");
      const code = el("code");
      if (typeof synHighlight === "function") synHighlight(code, body.join("\n"), m[2]);
      else code.textContent = body.join("\n");
      if (m[2]) code.dataset.lang = m[2];
      pre.append(code);
      root.append(pre);
      continue;
    }
    if ((m = /^(#{1,6})\s+(.*?)\s*#*\s*$/.exec(line))) {
      flush();
      const h = el(`h${m[1].length}`);
      inlineMd(h, m[2], openLocal);
      root.append(h);
      i++;
      continue;
    }
    if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) { flush(); root.append(el("hr")); i++; continue; }
    if (/^\s*>/.test(line)) {
      flush();
      const body = [];
      while (i < lines.length && /^\s*>/.test(lines[i])) body.push(lines[i++].replace(/^\s*>\s?/, ""));
      const q = el("blockquote");
      q.append(renderMarkdown(body.join("\n"), openLocal));
      root.append(q);
      continue;
    }
    if (/^\s*\|.*\|\s*$/.test(line) && i + 1 < lines.length && /^\s*\|?\s*:?-{2,}/.test(lines[i + 1])) {
      flush();
      const cells = (l) => l.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
      const table = el("table");
      const tr = el("tr");
      for (const c of cells(line)) { const th = el("th"); inlineMd(th, c, openLocal); tr.append(th); }
      table.append(tr);
      i += 2;
      while (i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i])) {
        const row = el("tr");
        for (const c of cells(lines[i++])) { const td = el("td"); inlineMd(td, c, openLocal); row.append(td); }
        table.append(row);
      }
      root.append(table);
      continue;
    }
    if ((m = /^(\s*)([-*+]|\d+[.)])\s+/.exec(line))) {
      flush();
      const ordered = /\d/.test(m[2]);
      const list = el(ordered ? "ol" : "ul");
      while (i < lines.length && (m = /^(\s*)([-*+]|\d+[.)])\s+(.*)$/.exec(lines[i]))) {
        const li = el("li");
        let text = m[3];
        const task = /^\[( |x|X)\]\s+/.exec(text);
        if (task) {
          const box = el("input");
          box.type = "checkbox";
          box.checked = task[1] !== " ";
          box.disabled = true;
          li.append(box);
          text = text.slice(task[0].length);
        }
        inlineMd(li, text, openLocal);
        if (m[1].length >= 2) li.classList.add("nested");
        list.append(li);
        i++;
      }
      root.append(list);
      continue;
    }
    if (!line.trim()) { flush(); i++; continue; }
    para.push(line);
    i++;
  }
  flush();
  return root;
}

// 行内：`code` → **太字** → *斜体* / _斜体_ → ~~消し~~ → [文字](先) / ![代わり](画像)
const INLINE_RE = /(`+)([\s\S]*?)\1|\*\*([\s\S]+?)\*\*|__([\s\S]+?)__|~~([\s\S]+?)~~|\*([^*\n]+)\*|(^|[^\w])_([^_\n]+)_(?!\w)|(!?)\[([^\]]*)\]\(([^)\s]+)(?:\s+"[^"]*")?\)/g;

function inlineMd(parent, text, openLocal) {
  let last = 0;
  const re = new RegExp(INLINE_RE.source, "g");  // 入れ子で呼ぶので、正規表現の位置を共有しない
  let m;
  const plain = (t) => {
    const parts = t.split("\n");
    parts.forEach((p, k) => { if (k) parent.append(el("br")); if (p) parent.append(document.createTextNode(p)); });
  };
  while ((m = re.exec(text))) {
    plain(text.slice(last, m.index));
    if (m[1]) parent.append(el("code", null, m[2]));
    else if (m[3] || m[4]) { const b = el("strong"); inlineMd(b, m[3] || m[4], openLocal); parent.append(b); }
    else if (m[5]) { const d = el("del"); inlineMd(d, m[5], openLocal); parent.append(d); }
    else if (m[6]) { const e = el("em"); inlineMd(e, m[6], openLocal); parent.append(e); }
    else if (m[8]) { plain(m[7]); const e = el("em"); inlineMd(e, m[8], openLocal); parent.append(e); }
    else if (m[11] != null) {
      const href = m[11];
      if (m[9]) {  // 画像は代わりの文字だけ（外から読み込まない）
        const s = el("span", "md-img");
        s.append(icon("image"), document.createTextNode(m[10] || href));
        s.title = href;
        parent.append(s);
      } else {
        const local = !/^[a-z][a-z0-9+.-]*:/i.test(href) && !href.startsWith("//") && !href.startsWith("#");
        const a = el("a", local ? "local" : "ext");
        inlineMd(a, m[10] || href, openLocal);
        a.title = href;
        a.href = "#";
        a.onclick = (e) => {
          e.preventDefault();
          if (!(local && openLocal)) return;
          const rel = href.replace(/^\.\//, "").split("#")[0];
          let path = rel;
          try { path = decodeURIComponent(rel); } catch (_) { /* 「%」がそのまま入ったリンクは、そのままの名前で開く */ }
          openLocal(path);
        };
        parent.append(a);
      }
    }
    last = re.lastIndex;
  }
  plain(text.slice(last));
}

window.renderMarkdown = renderMarkdown;
