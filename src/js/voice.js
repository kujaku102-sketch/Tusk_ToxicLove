// 入力欄の 🎤（話す）と、画像の貼り付け・落とし込み、ファイル一覧からの落とし込み。
// 声はブラウザの MediaRecorder で録って、文字にせずそのまま送る（kind: audio の添付）。
// 聞けるモデル（Gemini）は声をそのまま聞く。聞けないモデルの分だけ ttl-core が文字にする。
// もう一度押すと送る。録っている間の Esc は捨てる。
"use strict";

const mic = { rec: null, chunks: [], stream: null, ctx: null, raf: 0, started: 0, drop: false };
const MAX_REC_MS = 120000;
const MAX_IMAGE_BYTES = 5_000_000;

async function toggleMic() {
  if (mic.rec) { mic.rec.stop(); return; }
  if (!navigator.mediaDevices || !window.MediaRecorder) { micState("error", "録音できない"); return; }
  try {
    mic.stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
  } catch (e) {
    micState("error", e.message);
    return;
  }
  const type = ["audio/webm;codecs=opus", "audio/ogg;codecs=opus", "audio/webm", "audio/mp4"]
    .find((t) => MediaRecorder.isTypeSupported(t)) || "";
  mic.rec = new MediaRecorder(mic.stream, type ? { mimeType: type } : undefined);
  mic.chunks = [];
  mic.drop = false;
  mic.rec.ondataavailable = (e) => { if (e.data.size) mic.chunks.push(e.data); };
  mic.rec.onstop = finishMic;
  mic.rec.start();
  mic.started = Date.now();
  micState("rec");
  meter(mic.stream);
  setTimeout(() => { if (mic.rec && Date.now() - mic.started >= MAX_REC_MS - 50) mic.rec.stop(); }, MAX_REC_MS);
}

function dropMic() {
  if (!mic.rec) return false;
  mic.drop = true;
  mic.rec.stop();
  return true;
}

// 声の大きさで丸を膨らませる（録れているのが見て分かるように）
function meter(stream) {
  try {
    mic.ctx = new (window.AudioContext || window.webkitAudioContext)();
    const an = mic.ctx.createAnalyser();
    an.fftSize = 256;
    mic.ctx.createMediaStreamSource(stream).connect(an);
    const buf = new Uint8Array(an.fftSize);
    const lv = $("btn-mic").querySelector(".level");
    const tick = () => {
      an.getByteTimeDomainData(buf);
      let peak = 0;
      for (const v of buf) peak = Math.max(peak, Math.abs(v - 128));
      lv.style.transform = `scale(${1 + Math.min(peak / 64, 1) * 0.6})`;
      mic.raf = requestAnimationFrame(tick);
    };
    tick();
  } catch (_) { /* 無くても録れる */ }
}

async function finishMic() {
  const rec = mic.rec;
  mic.rec = null;
  cancelAnimationFrame(mic.raf);
  if (mic.ctx) mic.ctx.close().catch(() => {});
  for (const t of mic.stream ? mic.stream.getTracks() : []) t.stop();
  const seconds = (Date.now() - mic.started) / 1000;
  const blob = new Blob(mic.chunks, { type: rec.mimeType || "audio/webm" });
  if (mic.drop || !blob.size || seconds < 0.4) { micState(""); return; }
  if (!state.current || !Core.ws) { micState("error", "offline"); return; }
  micState("");
  const data = await blobToDataUrl(blob);
  state.attachments.push({ kind: "audio", mime: blob.type, data, seconds, url: URL.createObjectURL(blob) });
  await send();  // 入力欄の文字・ほかの添付も一緒に送る
}

function micState(kind, why) {
  const b = $("btn-mic");
  b.classList.remove("rec", "busy", "error");
  if (kind) b.classList.add(kind);
  b.title = why || (kind === "rec" ? "止める" : "話す");
  if (kind === "error") setTimeout(() => b.classList.remove("error"), 2500);
}

function blobToDataUrl(blob) {
  return new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(r.result);
    r.onerror = () => reject(r.error);
    r.readAsDataURL(blob);
  });
}

// ------------------------------------------------------------ 画像・ファイルの添付

async function addImageFile(file) {
  if (!/^image\/(png|jpeg|gif|webp)$/.test(file.type)) return false;
  if (file.size > MAX_IMAGE_BYTES) { addSys(state.current, "alert", `${file.name || "画像"} > 5MB`, "error"); return true; }
  const data = await blobToDataUrl(file);
  const ext = file.type.split("/")[1].replace("jpeg", "jpg");
  state.attachments.push({ kind: "image", name: file.name || `paste-${Date.now().toString(36)}.${ext}`, mime: file.type, data });
  renderChips();
  return true;
}

function setupAttachInput() {
  $("btn-mic").onclick = toggleMic;
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && dropMic()) { e.preventDefault(); e.stopPropagation(); } }, true);
  const t = $("text");
  t.addEventListener("paste", async (e) => {
    const files = [...(e.clipboardData ? e.clipboardData.files : [])];
    if (!files.length) return;
    e.preventDefault();
    for (const f of files) await addImageFile(f);
  });
  const talk = document.querySelector(".talk");
  let depth = 0;
  const wanted = (e) => e.dataTransfer && [...e.dataTransfer.types].some((x) => x === "Files" || x === "application/x-ttl-file");
  talk.addEventListener("dragenter", (e) => { if (!wanted(e)) return; depth++; talk.classList.add("dropping"); });
  talk.addEventListener("dragleave", () => { depth = Math.max(0, depth - 1); if (!depth) talk.classList.remove("dropping"); });
  talk.addEventListener("dragover", (e) => { if (wanted(e)) { e.preventDefault(); e.dataTransfer.dropEffect = "copy"; } });
  talk.addEventListener("drop", async (e) => {
    if (!wanted(e)) return;
    e.preventDefault();
    depth = 0;
    talk.classList.remove("dropping");
    const entries = droppedEntries(e.dataTransfer);  // フォルダならキャラ・拡張などの取り込み
    if (entries.some((x) => x.isDirectory)) {
      await importBundle(await readEntries(entries));
      return;
    }
    const ttl = e.dataTransfer.getData("application/x-ttl-file");
    if (ttl) {
      const f = JSON.parse(ttl);
      const kind = /\.(png|jpe?g|gif|webp)$/i.test(f.path) ? "image" : "file";
      if (!state.attachments.some((a) => a.kind === kind && a.path === f.path)) {
        const att = { kind, path: f.path };
        if (kind === "image") {
          try { att.preview = (await Core.call("workspace.read", { path: f.path, workspace: f.workspace })).data_url; }
          catch (_) { /* 絵が無くても送れる */ }
        }
        state.attachments.push(att);
      }
      renderChips();
      $("text").focus();
      return;
    }
    for (const f of e.dataTransfer.files) await addImageFile(f);
    $("text").focus();
  });
}

setupAttachInput();
