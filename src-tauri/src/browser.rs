//! 内蔵ブラウザ（feature "browser"。既定で入る。スマホ Lite 版などでは `--no-default-features` で外す）。
//!
//! キャラが見て操作する窓（docs/spec/12_browser.md）。窓は TTL の殻が持ち、判断は全部 ttl-core がする：
//! キャラのツール → ttl-core → 画面（browser.cmd）→ ここ（browser_exec）→ ページの中の操作の口（browser_bridge.js）。
//!
//! - 1つの窓に、上の URL バー（同梱の browser.html。ローカル）と、下のページ（外のサイト）の2枚の Webview。
//!   x.com などは iframe を断るので、iframe は使わない。
//! - ページは TTL 専用のプロファイル（アプリのデータの browser_profile/）。一度ログインすれば残る。
//! - 外のページには IPC を渡さない（capabilities は main と browser-bar だけ。Tauri は外の Origin の呼び出しを断る）。
//!   殻からページへは eval だけ。答えはページの中の __ttlb.take() を殻から取りに行く。
//! - 開けるのは http / https と about:blank だけ。TTL 自身（ttl-core のポート・tauri.localhost）は開かない。
//! - 本物のマウス・キーボードには触らない。ユーザーの入力を横取りしないよう、キャラが開く時は前に出さない。

use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{mpsc, Arc, Condvar, Mutex};
use std::time::{Duration, Instant};

use serde_json::{json, Value};
use tauri::webview::{NewWindowResponse, PageLoadEvent, WebviewBuilder};
use tauri::window::WindowBuilder;
use tauri::{AppHandle, Emitter, LogicalPosition, LogicalSize, Manager, Url, Webview, WebviewUrl, WindowEvent};

use crate::kernel::Kernel;

const WIN: &str = "browser";
const BAR: &str = "browser-bar";
const PAGE: &str = "browser-page";
const BAR_H: f64 = 44.0;
const BRIDGE: &str = include_str!("browser_bridge.js");
const OP_TIMEOUT: Duration = Duration::from_secs(30);

#[derive(Clone)]
pub struct Browser {
    inner: Arc<Inner>,
}

struct Inner {
    kernel: Kernel,
    loads: Mutex<Loads>,
    changed: Condvar,
    hands_off: AtomicBool,
    seq: AtomicU64,
    opening: Mutex<()>,
    page: Mutex<PageState>,
}

#[derive(Default, Clone, Copy)]
struct Loads {
    started: u64,
    finished: u64,
}

#[derive(Default, Clone)]
struct PageState {
    url: String,
    title: String,
    loading: bool,
}

fn err(e: impl std::fmt::Display) -> String {
    e.to_string()
}

/// 開いていい URL か。http / https と about:blank だけ。TTL 自身は開かない。
fn allowed(url: &Url, kernel_port: Option<u16>) -> bool {
    match url.scheme() {
        "about" => url.as_str() == "about:blank",
        "http" | "https" => {
            let host = url.host_str().unwrap_or("").to_ascii_lowercase();
            let host = host.trim_start_matches('[').trim_end_matches(']');
            if host == "tauri.localhost" || host == "ipc.localhost" || host.ends_with(".tauri.localhost") {
                return false;
            }
            let loopback = host == "localhost" || host == "::1" || host.starts_with("127.") || host.ends_with(".localhost");
            !(loopback && kernel_port.is_some() && url.port_or_known_default() == kernel_port)
        }
        _ => false,
    }
}

impl Browser {
    pub fn new(kernel: Kernel) -> Self {
        Browser {
            inner: Arc::new(Inner {
                kernel,
                loads: Mutex::new(Loads::default()),
                changed: Condvar::new(),
                hands_off: AtomicBool::new(false),
                seq: AtomicU64::new(0),
                opening: Mutex::new(()),
                page: Mutex::new(PageState::default()),
            }),
        }
    }

    fn loads(&self) -> Loads {
        *self.inner.loads.lock().unwrap()
    }

    fn on_load(&self, app: &AppHandle, url: &Url, ev: PageLoadEvent) {
        {
            let mut l = self.inner.loads.lock().unwrap();
            match ev {
                PageLoadEvent::Started => l.started += 1,
                PageLoadEvent::Finished => l.finished = l.started.max(l.finished + 1),
            }
        }
        self.inner.changed.notify_all();
        {
            let mut p = self.inner.page.lock().unwrap();
            p.url = if url.as_str() == "about:blank" { String::new() } else { url.to_string() };
            p.loading = matches!(ev, PageLoadEvent::Started);
        }
        self.emit(app);
    }

    pub fn state(&self, app: &AppHandle) -> Value {
        let p = self.inner.page.lock().unwrap().clone();
        json!({
            "open": app.get_webview(PAGE).is_some(),
            "url": p.url, "title": p.title, "loading": p.loading,
            "hands_off": self.inner.hands_off.load(Ordering::SeqCst),
        })
    }

    fn emit(&self, app: &AppHandle) {
        let _ = app.emit("browser-state", self.state(app));
    }

    /// 窓が無ければ作る。`focus` はユーザーが開いた時だけ（キャラが開く時は前に出さない）。
    fn ensure(&self, app: &AppHandle, focus: bool) -> Result<Webview, String> {
        let _guard = self.inner.opening.lock().unwrap();
        if let Some(page) = app.get_webview(PAGE) {
            if focus {
                if let Some(win) = app.get_window(WIN) {
                    let _ = win.unminimize();
                    let _ = win.show();
                    let _ = win.set_focus();
                }
            }
            return Ok(page);
        }
        let win = WindowBuilder::new(app, WIN)
            .title("Tusk_ToxicLove")
            .inner_size(1120.0, 820.0)
            .min_inner_size(480.0, 360.0)
            .focused(focus)
            .build()
            .map_err(err)?;
        let size = win.inner_size().map_err(err)?.to_logical::<f64>(win.scale_factor().map_err(err)?);
        let bar = win
            .add_child(
                WebviewBuilder::new(BAR, WebviewUrl::App("browser.html".into())).focused(false),
                LogicalPosition::new(0.0, 0.0),
                LogicalSize::new(size.width, BAR_H),
            )
            .map_err(err)?;
        fix_bar_linux(&bar);

        let (me, me2) = (self.clone(), self.clone());
        let (k1, k2) = (self.inner.kernel.clone(), self.inner.kernel.clone());
        let app_nw = app.clone();
        let mut page = WebviewBuilder::new(PAGE, WebviewUrl::External("about:blank".parse().unwrap()))
            .initialization_script(BRIDGE)
            .focused(focus)
            .on_navigation(move |url| allowed(url, k1.known_port()))
            // 新しい窓（target=_blank・window.open）は作らず、同じページで開く
            .on_new_window(move |url, _features| {
                if allowed(&url, k2.known_port()) {
                    let app = app_nw.clone();
                    std::thread::spawn(move || {
                        if let Some(p) = app.get_webview(PAGE) {
                            let _ = p.navigate(url);
                        }
                    });
                }
                NewWindowResponse::Deny
            })
            .on_page_load(move |wv, payload| me.on_load(wv.app_handle(), payload.url(), payload.event()))
            .on_document_title_changed(move |wv, title| {
                me2.inner.page.lock().unwrap().title = title.clone();
                if let Some(win) = wv.app_handle().get_window(WIN) {
                    let _ = win.set_title(if title.is_empty() { "Tusk_ToxicLove" } else { &title });
                }
                me2.emit(wv.app_handle());
            });
        if let Some(dir) = profile_dir(app) {
            page = page.data_directory(dir);
        }
        let page = win
            .add_child(page, LogicalPosition::new(0.0, BAR_H), LogicalSize::new(size.width, (size.height - BAR_H).max(100.0)))
            .map_err(err)?;

        let (app_ev, me3) = (app.clone(), self.clone());
        win.on_window_event(move |ev| match ev {
            WindowEvent::Resized(_) | WindowEvent::ScaleFactorChanged { .. } => layout(&app_ev),
            WindowEvent::Destroyed => {
                *me3.inner.page.lock().unwrap() = PageState::default();
                let _ = app_ev.emit("browser-state", json!({ "open": false }));
            }
            _ => {}
        });
        self.emit(app);
        Ok(page)
    }

    /// ナビゲーションが始まって終わるまで待つ。`must_start` でなければ、始まらなければすぐ戻る（SPA の戻るなど）。
    fn wait_nav(&self, before: Loads, timeout: Duration, must_start: bool) {
        let start_by = Instant::now() + if must_start { timeout } else { Duration::from_millis(1200) };
        let end_by = Instant::now() + timeout;
        let mut l = self.inner.loads.lock().unwrap();
        loop {
            let started = l.started > before.started;
            if started && l.finished >= l.started {
                return;
            }
            let now = Instant::now();
            let until = if started { end_by } else { start_by };
            if now >= until {
                return;
            }
            l = self.inner.changed.wait_timeout(l, until - now).unwrap().0;
        }
    }

    /// 画面（main.js → browser.js）から。キャラのツール1回分。
    pub fn exec(&self, app: &AppHandle, op: &str, args: &Value, who: &Value) -> Result<Value, String> {
        if self.inner.hands_off.load(Ordering::SeqCst) {
            return Err("hands_off".into());
        }
        match op {
            "open" => {
                let url: Url = args["url"].as_str().unwrap_or("").parse().map_err(|_| "blocked_url".to_string())?;
                if url.scheme() == "about" || !allowed(&url, self.inner.kernel.known_port()) {
                    return Err("blocked_url".into());
                }
                let page = self.ensure(app, false)?;
                let before = self.loads();
                page.navigate(url).map_err(err)?;
                self.wait_nav(before, Duration::from_secs(20), true);
                self.run(&page, "info", &json!({}), who)
            }
            "back" | "forward" | "reload" => {
                let page = app.get_webview(PAGE).ok_or("closed")?;
                let before = self.loads();
                page.eval(match op {
                    "back" => "history.back()",
                    "forward" => "history.forward()",
                    _ => "location.reload()",
                })
                .map_err(err)?;
                self.wait_nav(before, Duration::from_secs(15), false);
                self.run(&page, "info", &json!({}), who)
            }
            _ => {
                let page = app.get_webview(PAGE).ok_or("closed")?;
                self.run(&page, op, args, who)
            }
        }
    }

    /// ページの中の __ttlb.start で始めて、take で答えを取りに行く。
    /// 途中でページが変わった（リンクを押した等）ら、答えは前のページと一緒に消えるので、移った先を返す。
    fn run(&self, page: &Webview, op: &str, args: &Value, who: &Value) -> Result<Value, String> {
        let id = self.inner.seq.fetch_add(1, Ordering::SeqCst) + 1;
        let before = self.loads();
        page.eval(format!("{BRIDGE}\n;window.__ttlb.start({id},{},{},{});", json!(op), args, who))
            .map_err(err)?;
        let deadline = Instant::now() + OP_TIMEOUT;
        loop {
            std::thread::sleep(Duration::from_millis(90));
            if let Some(raw) = eval_get(page, format!("window.__ttlb ? window.__ttlb.take({id}) : null"))? {
                let v: Value = serde_json::from_str(&raw).map_err(err)?;
                return if v["ok"] == Value::Bool(true) {
                    Ok(v["result"].clone())
                } else {
                    Err(v["error"].as_str().unwrap_or("failed").to_string())
                };
            }
            if self.loads().started > before.started {
                if op != "click" && op != "type" {
                    return Err("stale".into());
                }
                self.wait_nav(before, Duration::from_secs(20), true);
                let mut info = self.run(page, "info", &json!({}), who)?;
                info["navigated"] = Value::Bool(true);
                return Ok(info);
            }
            if Instant::now() >= deadline {
                return Err("timeout".into());
            }
        }
    }

    /// URL バー（browser.html）から。ユーザーの操作。
    pub fn bar(&self, app: &AppHandle, action: &str, url: Option<String>) -> Result<Value, String> {
        match action {
            "hands_off" => {
                let now = !self.inner.hands_off.load(Ordering::SeqCst);
                self.inner.hands_off.store(now, Ordering::SeqCst);
            }
            "go" => {
                let url: Url = url.unwrap_or_default().parse().map_err(|_| "blocked_url".to_string())?;
                if url.scheme() == "about" || !allowed(&url, self.inner.kernel.known_port()) {
                    return Err("blocked_url".into());
                }
                self.ensure(app, false)?.navigate(url).map_err(err)?;
            }
            "back" | "forward" | "reload" | "stop" => {
                let page = app.get_webview(PAGE).ok_or("closed")?;
                page.eval(match action {
                    "back" => "history.back()",
                    "forward" => "history.forward()",
                    "stop" => "window.stop()",
                    _ => "location.reload()",
                })
                .map_err(err)?;
            }
            "state" => {}
            _ => return Err(format!("unknown: {action}")),
        }
        self.emit(app);
        Ok(self.state(app))
    }
}

/// Linux の Tauri は子の Webview を縦の箱に「広がる」で詰めるので、位置と大きさの指定が効かない。
/// URL バーだけ広がらない・高さ固定にして、残りをページに回す（Windows・macOS は指定どおりに置かれる）。
#[cfg(target_os = "linux")]
fn fix_bar_linux(bar: &Webview) {
    let _ = bar.with_webview(|pv| {
        use gtk::prelude::*;
        let w = pv.inner();
        w.set_size_request(-1, BAR_H as i32);
        if let Some(parent) = w.parent().and_then(|p| p.downcast::<gtk::Box>().ok()) {
            parent.set_child_packing(&w, false, false, 0, gtk::PackType::Start);
        }
    });
}

#[cfg(not(target_os = "linux"))]
fn fix_bar_linux(_bar: &Webview) {}

fn profile_dir(app: &AppHandle) -> Option<PathBuf> {
    app.path().app_local_data_dir().ok().map(|d| d.join("browser_profile"))
}

fn layout(app: &AppHandle) {
    let Some(win) = app.get_window(WIN) else { return };
    let (Ok(size), Ok(scale)) = (win.inner_size(), win.scale_factor()) else { return };
    let size = size.to_logical::<f64>(scale);
    if let Some(bar) = app.get_webview(BAR) {
        let _ = bar.set_position(LogicalPosition::new(0.0, 0.0));
        let _ = bar.set_size(LogicalSize::new(size.width, BAR_H));
    }
    if let Some(page) = app.get_webview(PAGE) {
        let _ = page.set_position(LogicalPosition::new(0.0, BAR_H));
        let _ = page.set_size(LogicalSize::new(size.width, (size.height - BAR_H).max(100.0)));
    }
}

/// eval して戻り値（文字列だけ）を取る。値が無い・時間切れは None。
fn eval_get(page: &Webview, js: String) -> Result<Option<String>, String> {
    let (tx, rx) = mpsc::channel();
    page.eval_with_callback(js, move |raw| {
        let _ = tx.send(raw);
    })
    .map_err(err)?;
    Ok(match rx.recv_timeout(Duration::from_secs(3)) {
        Ok(raw) => serde_json::from_str::<Value>(&raw).ok().and_then(|v| v.as_str().map(str::to_string)),
        Err(_) => None,
    })
}

// ---------------------------------------------------------------------- 画面から呼ぶコマンド

#[tauri::command]
pub async fn browser_exec(
    app: AppHandle,
    browser: tauri::State<'_, Browser>,
    op: String,
    args: Option<Value>,
    who: Option<Value>,
) -> Result<Value, String> {
    let b = browser.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        b.exec(&app, &op, &args.unwrap_or_else(|| json!({})), &who.unwrap_or(Value::Null))
    })
    .await
    .map_err(err)?
}

/// 開く（前に出す）。ユーザーがボタンを押した時。
#[tauri::command]
pub async fn browser_show(app: AppHandle, browser: tauri::State<'_, Browser>) -> Result<Value, String> {
    let b = browser.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        b.ensure(&app, true)?;
        Ok(b.state(&app))
    })
    .await
    .map_err(err)?
}

#[tauri::command]
pub async fn browser_bar(
    app: AppHandle,
    browser: tauri::State<'_, Browser>,
    action: String,
    url: Option<String>,
) -> Result<Value, String> {
    let b = browser.inner().clone();
    tauri::async_runtime::spawn_blocking(move || b.bar(&app, &action, url)).await.map_err(err)?
}

#[cfg(test)]
mod tests {
    use super::allowed;
    use tauri::Url;

    fn ok(u: &str, port: Option<u16>) -> bool {
        allowed(&Url::parse(u).unwrap(), port)
    }

    #[test]
    fn opens_only_the_web() {
        assert!(ok("https://x.com/home", Some(8765)));
        assert!(ok("http://example.com/", Some(8765)));
        assert!(ok("about:blank", None));
        assert!(!ok("file:///C:/Users/x/.ssh/id_rsa", None));
        assert!(!ok("data:text/html,hi", None));
        assert!(!ok("tauri://localhost/index.html", None));
        assert!(!ok("http://tauri.localhost/", None));
        assert!(!ok("http://ipc.localhost/core_port", None));
    }

    #[test]
    fn never_opens_ttl_core_itself() {
        assert!(!ok("http://127.0.0.1:8765/gui/", Some(8765)));
        assert!(!ok("http://localhost:8765/ws", Some(8765)));
        assert!(!ok("http://[::1]:8765/", Some(8765)));
        assert!(ok("http://127.0.0.1:3000/", Some(8765)));  // 手元の開発サーバーは開ける
    }
}
