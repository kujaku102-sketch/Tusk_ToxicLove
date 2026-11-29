// ttl-core との接続。コマンドは {id, cmd, args} を送って {id, ok, result} を待つ。イベントは {event, data} で来る。
//
// ポートの探し方：
// 1. ?port=8800（手で指定）
// 2. Tauri の殻の中なら、殻に聞く（殻がカーネルを立てるか、もう動いているものにつなぐ）
// 3. ttl-core から配られている（http://127.0.0.1:8765/gui/）ならそのホスト
// 4. ファイルを直接開いた時は 8765〜8774 を順に探す（カーネルは Origin null を既定で断る。server.allowed_origins に "null" が要る）
"use strict";

const Core = {
  ws: null,
  host: null,
  base: "",
  token: "",
  nextId: 1,
  pending: new Map(),
  error: "",
  onOpen: () => {},
  onClose: () => {},
  onEvent: () => {},

  inTauri() { return !!(window.__TAURI__ && window.__TAURI__.core); },

  async loadToken() {
    const q = new URLSearchParams(location.search).get("token");
    if (q) { this.token = q.trim(); return this.token; }
    const meta = document.querySelector('meta[name="ttl-token"]');
    if (meta && meta.content) { this.token = meta.content.trim(); return this.token; }
    if (this.inTauri()) {
      try {
        const tok = await window.__TAURI__.core.invoke("core_token");
        if (tok) this.token = String(tok).trim();
      } catch (_) { /* 古い殻 */ }
    }
    return this.token;
  },

  async hosts(recheck) {
    const q = new URLSearchParams(location.search).get("port");
    if (q) return [`127.0.0.1:${Number(q)}`];
    if (this.inTauri()) {
      const port = await window.__TAURI__.core.invoke("core_port", { recheck: !!recheck });
      return [`127.0.0.1:${port}`];
    }
    const out = [];
    for (let p = 8765; p < 8775; p++) out.push(`127.0.0.1:${p}`);
    // ttl-core から配られている時はそのホスト。立て直したカーネルが別のポートに移っていたら探す
    if (location.protocol.startsWith("http") && location.pathname.startsWith("/gui")) {
      return recheck ? [location.host, ...out.filter((h) => h !== location.host)] : [location.host];
    }
    return out;
  },

  async connect(recheck) {
    let hosts;
    try {
      hosts = await this.hosts(recheck);
      await this.loadToken();
    } catch (e) {
      // 殻がカーネルを立てられなかった（理由は接続の点に乗せる）
      this.fail(String(e && e.message ? e.message : e));
      setTimeout(() => this.connect(true), 5000);
      return;
    }
    this.tryHosts(hosts);
  },

  tryHosts(hosts) {
    if (!hosts.length) {
      this.fail("");
      setTimeout(() => this.connect(true), 3000);
      return;
    }
    const host = hosts[0];
    const qs = this.token ? `?token=${encodeURIComponent(this.token)}` : "";
    const ws = new WebSocket(`ws://${host}/ws${qs}`);
    let opened = false;
    ws.onopen = () => {
      opened = true;
      this.ws = ws;
      this.host = host;
      this.base = `http://${host}`;
      this.error = "";
      this.onOpen();
    };
    ws.onmessage = (ev) => this.receive(JSON.parse(ev.data));
    ws.onerror = () => {};
    ws.onclose = () => {
      if (!opened) { this.tryHosts(hosts.slice(1)); return; }
      this.ws = null;
      for (const p of this.pending.values()) p.reject(new Error("closed"));
      this.pending.clear();
      this.fail("");
      // カーネルが落ちたかもしれないので、殻にもう一度確かめてもらう
      setTimeout(() => this.connect(true), 1500);
    };
  },

  fail(why) {
    this.error = why;
    this.onClose(why);
  },

  call(cmd, args = {}) {
    return new Promise((resolve, reject) => {
      if (!this.ws) return reject(new Error("offline"));
      const id = this.nextId++;
      this.pending.set(id, { resolve, reject });
      this.ws.send(JSON.stringify({ id, cmd, args }));
    });
  },

  receive(msg) {
    if ("id" in msg && msg.id != null) {
      const p = this.pending.get(msg.id);
      if (!p) return;
      this.pending.delete(msg.id);
      if (msg.ok) p.resolve(msg.result);
      else p.reject(new Error(`${msg.error}${msg.detail ? " " + msg.detail : ""}${msg.marker ? " " + msg.marker : ""}`));
      return;
    }
    if (msg.event) this.onEvent(msg.event, msg.data || {});
  },

  url(path) {
    const full = this.base + path;
    if (!this.token || !String(path).startsWith("/api/")) return full;
    return full + (full.includes("?") ? "&" : "?") + "token=" + encodeURIComponent(this.token);
  },
};
