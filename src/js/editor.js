// アーティファクト画面の複数タブ対応エディタ。Monaco を読めたら Monaco、読めなかったら素の textarea で代わりをする。
// ビルドなし・TypeScript なし。Monaco の探し方は main.js（同梱 → ttl-core の手元 → CDN）。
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
    const timer = setTimeout(() => { s.remove(); reject(new Error("timeout " + src)); }, timeoutMs);
    s.src = src;
    s.onload = () => { clearTimeout(timer); resolve(); };
    s.onerror = () => { clearTimeout(timer); s.remove(); reject(new Error("load " + src)); };
    document.head.append(s);
  });
}

async function loadMonaco(localBases) {
  const candidates = [...(localBases || [])];
  // オフライン時は CDN タイムアウト待ちを回避（docs/IDE_BACKLOG_AND_PERF.md §3.5）
  if (typeof navigator === "undefined" || navigator.onLine !== false) {
    candidates.push(...CDN_BASES);
  }
  for (const base of candidates) {
    const isCdn = CDN_BASES.includes(base);
    const scriptTimeout = isCdn ? 3000 : 2500;
    const mainTimeout = isCdn ? 8000 : 12000;
    try {
      const abs = new URL(base, location.href).href.replace(/\/$/, "");
      await loadScript(abs + "/loader.js", scriptTimeout);
      const root = abs.replace(/vs$/, "");
      window.MonacoEnvironment = {
        getWorkerUrl: () => "data:text/javascript;charset=utf-8," + encodeURIComponent(
          `self.MonacoEnvironment={baseUrl:${JSON.stringify(root)}};importScripts(${JSON.stringify(abs + "/base/worker/workerMain.js")});`),
      };
      await new Promise((resolve, reject) => {
        const timer = setTimeout(() => reject(new Error("timeout editor.main")), mainTimeout);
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

function tabKey(ws, path) {
  return `${ws || ""}::${path}`;
}

class ArtifactEditor {
  constructor(host, noteEl) {
    this.host = host;
    this.note = noteEl;
    this.kind = null;        // "monaco" | "textarea"
    this.tabs = new Map();   // key -> { key, path, ws, model, text, clean, viewState }
    this.activeKey = null;
    this.path = null;
    this.ws = null;
    this.clean = "";
    this.decos = [];
    this._switching = false;
    this.onChange = () => {};
    this.onMention = () => {};
    this.onSave = () => {};
    this.onSelect = () => {};
    this.overlay = document.createElement("div");
    this.overlay.className = "placeholder";
  }

  async init(bases) {
    this.host.replaceChildren(this.overlay);
    this.overlay.classList.add("loading");
    this.message("");
    const got = await loadMonaco(bases || []);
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
      this.ed.onDidChangeModelContent(() => {
        if (this._switching) return;
        const cur = this.tabs.get(this.activeKey);
        if (cur) cur.text = this.ed.getValue();
        this.onChange();
      });
      const anchor = () => this.onSelect(this.selectionAnchor());
      this.ed.onDidChangeCursorSelection(anchor);
      this.ed.onDidScrollChange(anchor);
      this.ed.onDidBlurEditorWidget(() => setTimeout(() => { if (!this.ed.hasTextFocus()) this.onSelect(null); }, 150));
      this._theme();
      const cdn = CDN_BASES.some((b) => got.base.startsWith(b));
      console.info(`[TTL] Monaco ${MONACO_VERSION}（${cdn ? "CDN" : "手元"}）: ${got.base}`);
    } else {
      this.kind = "textarea";
      this.ta = document.createElement("textarea");
      this.ta.className = "fallback";
      this.ta.spellcheck = false;
      this.ta.readOnly = true;
      this.ta.addEventListener("input", () => {
        const cur = this.tabs.get(this.activeKey);
        if (cur) cur.text = this.ta.value;
        this.onChange();
      });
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
          const cur = this.tabs.get(this.activeKey);
          if (cur) cur.text = this.ta.value;
          this.onChange();
        }
      });
      this.host.prepend(this.ta);
      this.note.textContent = "簡易エディタ";
      this.note.title = "Monaco を読めなかった（ネットか、手元の Monaco が要る）";
    }
    this.overlay.classList.remove("loading");
    // init 完了前に開かれたタブがあれば反映
    if (this.activeKey && this.tabs.has(this.activeKey)) {
      this._activate(this.activeKey, true);
    } else {
      this.message("");
    }
  }

  setSkin(c) {
    this.skinColors = c || null;
    this._theme();
  }

  // 文字の配色（syntax.js）。null なら今までどおりトーク画面の形に合わせる。配色を選んでいたらそっちが勝つ
  setSyntax(p) {
    this.syntaxPalette = p || null;
    this._theme();
  }

  _theme() {
    if (this.kind !== "monaco") return;
    const m = this.monaco.editor;
    if (this.syntaxPalette && typeof monacoSyntaxTheme === "function") {
      m.defineTheme("ttl-syntax", monacoSyntaxTheme(this.syntaxPalette));
      m.setTheme("ttl-syntax");
      return;
    }
    const c = this.skinColors;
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

  value(key) {
    const k = key || this.activeKey;
    const tab = k ? this.tabs.get(k) : null;
    if (!tab) return "";
    if (k === this.activeKey) {
      if (this.kind === "monaco" && tab.model) return tab.model.getValue();
      if (this.kind === "textarea" && this.ta) return this.ta.value;
    }
    return tab.model ? tab.model.getValue() : (tab.text || "");
  }

  isDirty(key) {
    const k = key || this.activeKey;
    const tab = k ? this.tabs.get(k) : null;
    return !!tab && this.value(k) !== tab.clean;
  }

  anyDirty() {
    for (const k of this.tabs.keys()) if (this.isDirty(k)) return true;
    return false;
  }

  dirtyTabs() {
    return [...this.tabs.values()].filter((t) => this.isDirty(t.key));
  }

  hasTab(path, ws) {
    return this.tabs.has(tabKey(ws, path));
  }

  tabList() {
    return [...this.tabs.values()].map((t) => ({
      key: t.key,
      path: t.path,
      ws: t.ws,
      dirty: this.isDirty(t.key),
      active: t.key === this.activeKey,
    }));
  }

  _saveViewState() {
    const cur = this.tabs.get(this.activeKey);
    if (!cur) return;
    if (this.kind === "monaco" && this.ed) cur.viewState = this.ed.saveViewState();
    else if (this.kind === "textarea" && this.ta) {
      cur.text = this.ta.value;
      cur.viewState = { s: this.ta.selectionStart, e: this.ta.selectionEnd, top: this.ta.scrollTop };
    }
  }

  _activate(key, force) {
    const tab = this.tabs.get(key);
    if (!tab) return;
    if (this.activeKey && this.activeKey !== key) this._saveViewState();
    if (!force && this.activeKey === key && this.path === tab.path) return;
    this.activeKey = key;
    this.path = tab.path;
    this.ws = tab.ws;
    this.clean = tab.clean;
    this.overlay.hidden = true;
    this._switching = true;
    try {
      if (this.kind === "monaco" && this.ed) {
        if (!tab.model) tab.model = this.monaco.editor.createModel(tab.text || "", languageOf(tab.path));
        this.ed.setModel(tab.model);
        this.ed.updateOptions({ readOnly: false });
        if (tab.viewState) this.ed.restoreViewState(tab.viewState);
        this.decos = [];
      } else if (this.kind === "textarea" && this.ta) {
        this.ta.value = tab.text || "";
        this.ta.readOnly = false;
        if (tab.viewState) {
          this.ta.setSelectionRange(tab.viewState.s || 0, tab.viewState.e || 0);
          this.ta.scrollTop = tab.viewState.top || 0;
        } else {
          this.ta.scrollTop = 0;
        }
      }
    } finally {
      this._switching = false;
    }
    this.onChange();
  }

  open(path, text, ws) {
    const key = tabKey(ws, path);
    if (this.tabs.has(key)) {
      const tab = this.tabs.get(key);
      // 未編集なら最新テキストで同期
      if (!this.isDirty(key) && text != null && text !== tab.clean) {
        tab.clean = text;
        tab.text = text;
        if (tab.model) tab.model.setValue(text);
      }
      this._activate(key, true);
      return;
    }
    const model = this.kind === "monaco" && this.monaco
      ? this.monaco.editor.createModel(text, languageOf(path))
      : null;
    this.tabs.set(key, { key, path, ws: ws || null, model, text, clean: text, viewState: null });
    this._activate(key, true);
  }

  switchTab(key) {
    if (this.tabs.has(key)) this._activate(key, false);
  }

  closeTab(key) {
    const k = key || this.activeKey;
    const tab = this.tabs.get(k);
    if (!tab) return;
    const keys = [...this.tabs.keys()];
    const idx = keys.indexOf(k);
    this.tabs.delete(k);
    if (tab.model) tab.model.dispose();
    if (this.activeKey === k) {
      const nextKey = keys[idx + 1] || keys[idx - 1] || null;
      if (nextKey && this.tabs.has(nextKey)) {
        this._activate(nextKey, true);
      } else {
        this.close("");
      }
    } else {
      this.onChange();
    }
  }

  renameTab(oldPath, newPath, ws) {
    const oldKey = tabKey(ws, oldPath);
    const tab = this.tabs.get(oldKey);
    if (!tab) return;
    const newKey = tabKey(ws, newPath);
    const entries = [...this.tabs.entries()];
    this.tabs.clear();
    for (const [k, v] of entries) {
      if (k === oldKey) {
        v.key = newKey;
        v.path = newPath;
        if (v.model && this.monaco) this.monaco.editor.setModelLanguage(v.model, languageOf(newPath));
        this.tabs.set(newKey, v);
      } else {
        this.tabs.set(k, v);
      }
    }
    if (this.activeKey === oldKey) {
      this.activeKey = newKey;
      this.path = newPath;
    }
    this.onChange();
  }

  close(reason) {
    this.activeKey = null;
    this.path = null;
    this.ws = null;
    this.clean = "";
    this._switching = true;
    try {
      if (this.kind === "monaco" && this.ed) {
        const blank = this.monaco.editor.createModel("", "plaintext");
        const prev = this.ed.getModel();
        this.ed.setModel(blank);
        if (prev && ![...this.tabs.values()].some((t) => t.model === prev)) prev.dispose();
        this.ed.updateOptions({ readOnly: true });
      }
      if (this.kind === "textarea" && this.ta) { this.ta.value = ""; this.ta.readOnly = true; }
    } finally {
      this._switching = false;
    }
    this.message(reason || "");
    this.onChange();
  }

  replace(text) {
    const tab = this.tabs.get(this.activeKey);
    this.clean = text;
    if (tab) { tab.clean = text; tab.text = text; }
    this._switching = true;
    try {
      if (this.kind === "monaco" && this.ed && this.ed.getModel()) {
        const view = this.ed.saveViewState();
        this.ed.getModel().setValue(text);
        if (view) this.ed.restoreViewState(view);
      } else if (this.kind === "textarea" && this.ta) {
        const { selectionStart: s, selectionEnd: e, scrollTop } = this.ta;
        this.ta.value = text;
        this.ta.setSelectionRange(s, e);
        this.ta.scrollTop = scrollTop;
      }
    } finally {
      this._switching = false;
    }
    this.onChange();
  }

  markClean(key) {
    const k = key || this.activeKey;
    const tab = k ? this.tabs.get(k) : null;
    const v = this.value(k);
    if (tab) { tab.clean = v; tab.text = v; }
    if (k === this.activeKey) this.clean = v;
    this.onChange();
  }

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
      if (end > sel.startLineNumber && sel.endColumn === 1) end -= 1;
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

  selectionAnchor() {
    if (this.path == null) return null;
    if (this.kind === "monaco") {
      const sel = this.ed.getSelection();
      if (!sel || sel.isEmpty()) return null;
      const p = this.ed.getScrolledVisiblePosition(sel.getEndPosition());
      if (!p) return null;
      const lay = this.ed.getLayoutInfo();
      if (p.top < 0 || p.top > lay.height - p.height) return null;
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
