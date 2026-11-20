// アーティファクト画面のエディタ。Monaco を読めたら Monaco、読めなかったら素の textarea で代わりをする。
// ビルドなし・TypeScript なし。Monaco の探し方は main.js（同梱 → ttl-core の手元 → CDN）。
// 仮 GUI（gui/mock/editor.js）から持ってきた部品。
"use strict";

const MONACO_VERSION = "0.52.2";
const CDN_BASES = [
  `https://cdn.jsdelivr.net/npm/monaco-editor@${MONACO_VERSION}/min/vs`,
  `https://cdnjs.cloudflare.com/ajax/libs/monaco-editor/${MONACO_VERSION}/min/vs`,
];

const LANGS = {
  py: "python", js: "javascript", mjs: "javascript", cjs: "javascript", ts: "typescript", json: "json",
  md: "markdown", markdown: "markdown", html: "html", htm: "html", css: "css", rs: "rust",
  toml: "ini", ini: "ini", cfg: "ini", yaml: "yaml", yml: "yaml", sh: "shell", bash: "shell",
  bat: "bat", cmd: "bat", ps1: "powershell", c: "c", h: "c", cpp: "cpp", hpp: "cpp", cs: "csharp",
  java: "java", go: "go", rb: "ruby", lua: "lua", sql: "sql", xml: "xml", svg: "xml", txt: "plaintext",
};
function languageOf(path) {
  const m = /\.([^./\\]+)$/.exec(path || "");
  return (m && LANGS[m[1].toLowerCase()]) || "plaintext";
}

function loadScript(src, timeoutMs) {
  return new Promise((resolve, reject) => {
    const s = document.createElement("script");
    const timer = setTimeout(() => reject(new Error("timeout " + src)), timeoutMs);
    s.src = src;
    s.onload = () => { clearTimeout(timer); resolve(); };
    s.onerror = () => { clearTimeout(timer); s.remove(); reject(new Error("load " + src)); };
    document.head.append(s);
  });
}

async function loadMonaco(bases) {
  for (const base of bases) {
    try {
      const abs = new URL(base, location.href).href.replace(/\/$/, "");
      await loadScript(abs + "/loader.js", 8000);
      // ワーカーは別オリジンから直接読めないので、data: URL から importScripts で読ませる
      const root = abs.replace(/vs$/, "");
      window.MonacoEnvironment = {
        getWorkerUrl: () => "data:text/javascript;charset=utf-8," + encodeURIComponent(
          `self.MonacoEnvironment={baseUrl:${JSON.stringify(root)}};importScripts(${JSON.stringify(abs + "/base/worker/workerMain.js")});`),
      };
      await new Promise((resolve, reject) => {
        const timer = setTimeout(() => reject(new Error("timeout editor.main")), 20000);
        window.require.config({ paths: { vs: abs } });
        window.require(["vs/editor/editor.main"], () => { clearTimeout(timer); resolve(); },
          (err) => { clearTimeout(timer); reject(err); });
      });
      return { monaco: window.monaco, base: abs };
    } catch (e) {
      console.warn("[TTL] Monaco を読めなかった:", base, e);
    }
  }
  return null;
}

class ArtifactEditor {
  constructor(host, noteEl) {
    this.host = host;
    this.note = noteEl;
    this.kind = null;        // "monaco" | "textarea"
    this.path = null;
    this.clean = "";
    this.decos = [];
    this.onChange = () => {};
    this.onMention = () => {};
    this.onSave = () => {};
    this.onSelect = () => {};  // 選択範囲が変わった時（浮きボタン用）。null か {x, y}（host の中の座標）
    this.overlay = document.createElement("div");
    this.overlay.className = "placeholder";
  }

  // bases：先に試す場所（同梱の ./vendor/monaco/vs、ttl-core が配る /vendor/monaco/vs）。最後に CDN。
  async init(bases) {
    this.host.replaceChildren(this.overlay);
    this.overlay.classList.add("loading");  // 読み込み中はくるくる
    this.message("");
    const got = await loadMonaco([...(bases || []), ...CDN_BASES]);
    if (got) {
      this.kind = "monaco";
      this.monaco = got.monaco;
      const box = document.createElement("div");
      box.style.cssText = "position:absolute;inset:0";
      this.host.prepend(box);
      this.ed = got.monaco.editor.create(box, {
        value: "", language: "plaintext", automaticLayout: true, readOnly: true,
        theme: "vs", minimap: { enabled: false }, wordWrap: "on",
        fontSize: 13, scrollBeyondLastLine: false, unicodeHighlight: { ambiguousCharacters: false },
      });
      const K = got.monaco.KeyMod, C = got.monaco.KeyCode;
      this.ed.addCommand(K.CtrlCmd | C.KeyL, () => this.onMention());
      this.ed.addCommand(K.CtrlCmd | C.KeyS, () => this.onSave());
      this.ed.onDidChangeModelContent(() => this.onChange());
      const anchor = () => this.onSelect(this.selectionAnchor());
      this.ed.onDidChangeCursorSelection(anchor);
      this.ed.onDidScrollChange(anchor);
      this.ed.onDidBlurEditorWidget(() => setTimeout(() => { if (!this.ed.hasTextFocus()) this.onSelect(null); }, 150));
      this.setSkin(this.skinColors);
      const cdn = CDN_BASES.some((b) => got.base.startsWith(b));
      console.info(`[TTL] Monaco ${MONACO_VERSION}（${cdn ? "CDN" : "手元"}）: ${got.base}`);
    } else {
      this.kind = "textarea";
      this.ta = document.createElement("textarea");
      this.ta.className = "fallback";
      this.ta.spellcheck = false;
      this.ta.readOnly = true;
      this.ta.addEventListener("input", () => this.onChange());
      const anchor = () => this.onSelect(this.selectionAnchor());
      this.ta.addEventListener("select", anchor);
      this.ta.addEventListener("keyup", anchor);
      this.ta.addEventListener("mouseup", anchor);
      this.ta.addEventListener("keydown", (e) => {
        const mod = e.ctrlKey || e.metaKey;
        if (mod && e.key.toLowerCase() === "l") { e.preventDefault(); this.onMention(); }
        if (mod && e.key.toLowerCase() === "s") { e.preventDefault(); this.onSave(); }
        if (e.key === "Tab" && !e.shiftKey) {
          e.preventDefault();
          this.ta.setRangeText("\t", this.ta.selectionStart, this.ta.selectionEnd, "end");
          this.onChange();
        }
      });
      this.host.prepend(this.ta);
      this.note.textContent = "簡易エディタ";
      this.note.title = "Monaco を読めなかった（ネットか、手元の Monaco が要る）";
    }
    this.overlay.classList.remove("loading");
    this.message("");  // 空の時は CSS で薄いファイルの絵を出す
  }

  // 画面の形（skin.js）に合わせて Monaco の色を変える。c が null なら素の vs
  setSkin(c) {
    this.skinColors = c || null;
    if (this.kind !== "monaco") return;
    const m = this.monaco.editor;
    if (!c) { m.setTheme("vs"); return; }
    const hex = (v, d) => (/^#[0-9a-f]{6}$/i.test(v || "") ? v : d);
    m.defineTheme("ttl-skin", {
      base: c.dark ? "vs-dark" : "vs", inherit: true, rules: [],
      colors: {
        "editor.background": hex(c.bg, c.dark ? "#1e1e1e" : "#ffffff"),
        "editor.foreground": hex(c.text, c.dark ? "#d4d4d4" : "#000000"),
        "editorLineNumber.foreground": hex(c.dim, "#858585"),
        "editor.selectionBackground": hex(c.accent, "#264f78") + "55",
        "editor.lineHighlightBackground": c.dark ? "#ffffff0a" : "#0000000a",
        "editorCursor.foreground": hex(c.focus, "#aeafad"),
      },
    });
    m.setTheme("ttl-skin");
  }

  message(text) {
    this.overlay.textContent = text;
    this.overlay.hidden = false;
  }

  value() {
    if (this.kind === "monaco") return this.ed.getValue();
    if (this.kind === "textarea") return this.ta.value;
    return "";
  }

  isDirty() { return this.path != null && this.value() !== this.clean; }

  open(path, text) {
    this.path = path;
    this.clean = text;
    this.overlay.hidden = true;
    if (this.kind === "monaco") {
      const old = this.ed.getModel();
      this.ed.setModel(this.monaco.editor.createModel(text, languageOf(path)));
      if (old) old.dispose();
      this.ed.updateOptions({ readOnly: false });
      this.decos = [];
    } else if (this.kind === "textarea") {
      this.ta.value = text;
      this.ta.readOnly = false;
      this.ta.scrollTop = 0;
    }
    this.onChange();
  }

  close(reason) {
    this.path = null;
    this.clean = "";
    if (this.kind === "monaco") { this.ed.setValue(""); this.ed.updateOptions({ readOnly: true }); }
    if (this.kind === "textarea") { this.ta.value = ""; this.ta.readOnly = true; }
    this.message(reason);
    this.onChange();
  }

  // キャラが書き換えた時など、ディスクの中身に差し替える（カーソル位置は残す）
  replace(text) {
    this.clean = text;
    if (this.kind === "monaco") {
      const view = this.ed.saveViewState();
      this.ed.getModel().setValue(text);
      if (view) this.ed.restoreViewState(view);
    } else if (this.kind === "textarea") {
      const { selectionStart: s, selectionEnd: e, scrollTop } = this.ta;
      this.ta.value = text;
      this.ta.setSelectionRange(s, e);
      this.ta.scrollTop = scrollTop;
    }
    this.onChange();
  }

  markClean() { this.clean = this.value(); this.onChange(); }

  // 選択範囲（空ならカーソルの行）を {start_line, end_line, text} で返す
  selection() {
    if (this.path == null) return null;
    if (this.kind === "monaco") {
      const model = this.ed.getModel();
      let sel = this.ed.getSelection();
      if (!sel) return null;
      if (sel.isEmpty()) {
        const ln = sel.startLineNumber;
        sel = new this.monaco.Selection(ln, 1, ln, model.getLineMaxColumn(ln));
      }
      let end = sel.endLineNumber;
      if (end > sel.startLineNumber && sel.endColumn === 1) end -= 1;  // 行をまるごと選んだ時
      return { start_line: sel.startLineNumber, end_line: end, text: model.getValueInRange(sel) };
    }
    const v = this.ta.value;
    let s = this.ta.selectionStart, e = this.ta.selectionEnd;
    if (s === e) {
      s = v.lastIndexOf("\n", s - 1) + 1;
      const nl = v.indexOf("\n", e);
      e = nl === -1 ? v.length : nl;
    }
    const start = v.slice(0, s).split("\n").length;
    let endLine = v.slice(0, e).split("\n").length;
    if (endLine > start && v[e - 1] === "\n") endLine -= 1;
    return { start_line: start, end_line: endLine, text: v.slice(s, e) };
  }

  // 空でない選択範囲の終わりの位置（host の中の座標）。無ければ null
  selectionAnchor() {
    if (this.path == null) return null;
    if (this.kind === "monaco") {
      const sel = this.ed.getSelection();
      if (!sel || sel.isEmpty()) return null;
      const p = this.ed.getScrolledVisiblePosition(sel.getEndPosition());
      if (!p) return null;
      const lay = this.ed.getLayoutInfo();
      if (p.top < 0 || p.top > lay.height - p.height) return null;  // 見えていない所
      return { x: Math.min(p.left + 8, lay.width - 40), y: p.top + p.height + 4 };
    }
    if (this.kind === "textarea" && this.ta.selectionStart !== this.ta.selectionEnd) {
      return { x: this.ta.clientWidth - 44, y: 8 };
    }
    return null;
  }

  reveal(startLine, endLine) {
    const s = Math.max(1, Number(startLine) || 1);
    const e = Math.max(s, Number(endLine) || s);
    if (this.kind === "monaco") {
      this.ed.revealLinesInCenter(s, e);
      this.decos = this.ed.deltaDecorations(this.decos, [{
        range: new this.monaco.Range(s, 1, e, 1), options: { isWholeLine: true, className: "line-flash" },
      }]);
      setTimeout(() => { this.decos = this.ed.deltaDecorations(this.decos, []); }, 4000);
      this.ed.setPosition({ lineNumber: s, column: 1 });
      this.ed.focus();
    } else if (this.kind === "textarea") {
      const lines = this.ta.value.split("\n");
      const a = lines.slice(0, s - 1).join("\n").length + (s > 1 ? 1 : 0);
      const b = lines.slice(0, e).join("\n").length;
      this.ta.focus();
      this.ta.setSelectionRange(a, b);
      const lh = parseFloat(getComputedStyle(this.ta).lineHeight) || 19;
      this.ta.scrollTop = Math.max(0, (s - 3) * lh);
    }
  }

  focus() {
    if (this.kind === "monaco") this.ed.focus();
    if (this.kind === "textarea") this.ta.focus();
  }
}

window.ArtifactEditor = ArtifactEditor;
window.languageOf = languageOf;
