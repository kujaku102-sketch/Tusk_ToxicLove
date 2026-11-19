//! 配布物の `ttl-core(.exe)`。自分の隣の `core/python` と `core/lib` を使って `python -s -m ttl <引数>` を呼ぶだけ。
//! ターミナルから `ttl-core chat` や `ttl-core setup` を打つ用。GUI（tusk-toxiclove.exe）は core/ を直に使う。

use std::path::PathBuf;
use std::process::{exit, Command};

fn main() {
    let dir: PathBuf = std::env::current_exe()
        .ok()
        .and_then(|p| p.parent().map(|d| d.to_path_buf()))
        .unwrap_or_else(|| PathBuf::from("."));
    let core = dir.join("core");
    let python = core.join("python").join(if cfg!(windows) { "python.exe" } else { "bin/python3" });
    if !python.is_file() {
        eprintln!("ttl-core: {} が無い。zip を丸ごと展開して", python.display());
        exit(2);
    }
    let status = Command::new(&python)
        .env("PYTHONPATH", core.join("lib"))
        .env("PYTHONNOUSERSITE", "1")
        .env("PYTHONUTF8", "1")
        .args(["-s", "-m", "ttl"])
        .args(std::env::args_os().skip(1))
        .status();
    match status {
        Ok(s) => exit(s.code().unwrap_or(1)),
        Err(e) => {
            eprintln!("ttl-core: python を起動できない（{e}）");
            exit(2);
        }
    }
}
