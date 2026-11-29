//! ttl-core（Python カーネル）の起動・接続・終了。
//!
//! 殻は判断をしない。やるのは「カーネルを立てる（もう動いていればそれにつなぐ）」「ポートを画面に渡す」
//! 「自分で立てたカーネルを閉じる時に止める」の3つだけ。
//!
//! 起動するコマンドの探し方：
//! 1. 環境変数 `TTL_CORE`（例: `python -m ttl`）
//! 2. このアプリの隣にある `ttl-core(.exe)`（配布物。Python ごと入った単体 exe。`scripts/build_windows.py` が作る）
//!    ttl-core は Windows では Job Object に入るので、ここで ttl-core を止めると中の Python も止まる
//! 3. PATH の `ttl`（開発時。`pip install -e .` 済み）
//!
//! どれも `serve --attach` を付けて呼ぶ。もう動いていればポートを1行出してすぐ終わる。

use std::io::{BufRead, BufReader};
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::{Arc, Condvar, Mutex};
use std::time::Duration;

#[derive(Clone, Default)]
pub struct Kernel {
    inner: Arc<Inner>,
}

#[derive(Default)]
struct Inner {
    port: Mutex<Option<Result<u16, String>>>,
    ready: Condvar,
    child: Mutex<Option<Child>>,
}

impl Kernel {
    /// 別スレッドで呼ぶ。ポートが分かるか失敗するまで戻らない。
    pub fn start(&self) {
        let result = self.launch();
        if let Err(e) = &result {
            eprintln!("[ttl-shell] {e}");
        }
        *self.inner.port.lock().unwrap() = Some(result);
        self.inner.ready.notify_all();
    }

    /// 画面から聞かれた時に、ポートが分かるまで待つ。
    ///
    /// `recheck`（画面の接続が切れた時）か前回の起動が失敗していた時は、立て直す。
    /// 自分で立てたカーネルがまだ動いていれば同じポートを返すだけ。つないだだけのカーネルや
    /// 落ちたカーネルは `serve --attach` からやり直す（別のが動いていればそれにつなぐ）。
    pub fn port(&self, recheck: bool, timeout: Duration) -> Result<u16, String> {
        {
            let mut port = self.inner.port.lock().unwrap();
            let failed = matches!(*port, Some(Err(_)));
            let settled = port.is_some();  // None は起動中
            if settled && (failed || (recheck && !self.child_alive())) {
                *port = None;
                let me = self.clone();
                std::thread::spawn(move || me.start());
            }
        }
        self.wait_port(timeout)
    }

    /// 分かっているポート（待たない）。内蔵ブラウザが TTL 自身を開かないように使う。
    #[allow(dead_code)]
    pub fn known_port(&self) -> Option<u16> {
        self.inner.port.lock().unwrap().clone().and_then(|r| r.ok())
    }

    fn child_alive(&self) -> bool {
        let mut child = self.inner.child.lock().unwrap();
        match child.as_mut().map(|c| c.try_wait()) {
            Some(Ok(None)) => true,
            Some(_) => {
                *child = None;  // 終わっていた
                false
            }
            None => false,
        }
    }

    fn wait_port(&self, timeout: Duration) -> Result<u16, String> {
        let guard = self.inner.port.lock().unwrap();
        let (guard, _) = self
            .inner
            .ready
            .wait_timeout_while(guard, timeout, |p| p.is_none())
            .unwrap();
        guard
            .clone()
            .unwrap_or_else(|| Err("ttl-core の起動が時間内に終わらなかった".into()))
    }

    /// 自分で立てたカーネルだけ止める（つないだだけのカーネルはもう終わっているので何もしない）。
    pub fn stop(&self) {
        if let Some(mut child) = self.inner.child.lock().unwrap().take() {
            let _ = child.kill();
            let _ = child.wait();
        }
    }

    fn launch(&self) -> Result<u16, String> {
        let mut cmd = core_command();
        cmd.args(["serve", "--attach"])
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::inherit());
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            const CREATE_NO_WINDOW: u32 = 0x0800_0000;
            cmd.creation_flags(CREATE_NO_WINDOW);
        }
        let mut child = cmd
            .spawn()
            .map_err(|e| format!("ttl-core を起動できない（{e}）。`pip install -e .` 済みか、TTL_CORE を確かめて"))?;
        let stdout = child.stdout.take().ok_or("ttl-core の出力が読めない")?;
        let mut reader = BufReader::new(stdout);
        let mut buf = Vec::new();
        loop {
            buf.clear();
            let n = reader
                .read_until(b'\n', &mut buf)
                .map_err(|e| format!("ttl-core の出力が読めない: {e}"))?;
            if n == 0 {
                let status = child.wait().map(|s| s.to_string()).unwrap_or_default();
                return Err(format!("ttl-core がポートを出さずに終わった（{status}）"));
            }
            let line = String::from_utf8_lossy(&buf);
            if let Some(port) = parse_port(&line) {
                // 残りの出力は読み捨てる（パイプが詰まってカーネルが止まらないように）
                std::thread::spawn(move || {
                    let mut sink = Vec::new();
                    while reader.read_until(b'\n', &mut sink).map(|n| n > 0).unwrap_or(false) {
                        sink.clear();
                    }
                });
                *self.inner.child.lock().unwrap() = Some(child);
                return Ok(port);
            }
        }
    }
}

fn core_command() -> Command {
    if let Ok(spec) = std::env::var("TTL_CORE") {
        let mut parts = spec.split_whitespace();
        if let Some(program) = parts.next() {
            let mut cmd = Command::new(program);
            cmd.args(parts);
            return cmd;
        }
    }
    if let Some(sidecar) = sibling_core() {
        return Command::new(sidecar);
    }
    Command::new("ttl")
}

fn sibling_core() -> Option<PathBuf> {
    let dir = std::env::current_exe().ok()?.parent()?.to_path_buf();
    let name = if cfg!(windows) { "ttl-core.exe" } else { "ttl-core" };
    let p = dir.join(name);
    p.is_file().then_some(p)
}

/// ttl-core が起動時に書いたローカル認証トークン（runtime/core.token）を読む。無ければ None。
pub fn read_token() -> Option<String> {
    let base = if let Ok(home) = std::env::var("TTL_HOME") {
        PathBuf::from(home)
    } else {
        #[cfg(windows)]
        {
            let appdata = std::env::var("APPDATA").ok()?;
            PathBuf::from(appdata).join("Tusk_ToxicLove")
        }
        #[cfg(target_os = "macos")]
        {
            let home = std::env::var("HOME").ok()?;
            PathBuf::from(home)
                .join("Library")
                .join("Application Support")
                .join("Tusk_ToxicLove")
        }
        #[cfg(all(unix, not(target_os = "macos")))]
        {
            let data = std::env::var("XDG_DATA_HOME")
                .map(PathBuf::from)
                .unwrap_or_else(|_| PathBuf::from(std::env::var("HOME").unwrap_or_default()).join(".local/share"));
            data.join("Tusk_ToxicLove")
        }
    };
    let raw = std::fs::read_to_string(base.join("runtime").join("core.token")).ok()?;
    let tok = raw.trim().to_string();
    if tok.is_empty() { None } else { Some(tok) }
}

/// `ttl-core: http://127.0.0.1:8765  (ws: /ws)` からポートを取り出す。
fn parse_port(line: &str) -> Option<u16> {
    let rest = line.trim().strip_prefix("ttl-core: http://127.0.0.1:")?;
    let digits: String = rest.chars().take_while(|c| c.is_ascii_digit()).collect();
    digits.parse().ok()
}

#[cfg(test)]
mod tests {
    use super::parse_port;

    #[test]
    fn reads_port_from_banner() {
        assert_eq!(parse_port("ttl-core: http://127.0.0.1:8765  (ws: /ws)\n"), Some(8765));
        assert_eq!(parse_port("ttl-core: http://127.0.0.1:8766  (attached)"), Some(8766));
        assert_eq!(parse_port("GUI（仮）: http://127.0.0.1:8765/gui/"), None);
    }
}
