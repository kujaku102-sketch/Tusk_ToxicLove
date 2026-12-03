//! 配布物の `ttl-core(.exe)`。単体で動く1個の exe。
//!
//! 中に core（Windows 用 Python ＋ `lib/` の ttl と依存 ＋ characters など）を zip で抱えていて、
//! 初回だけ `%LOCALAPPDATA%\Tusk_ToxicLove\core\<中身のハッシュ>\` に展開し、そこの Python で
//! `python -s -m ttl <引数>` を呼ぶ。2回目からは展開済みをそのまま使う。中身が変わればハッシュが変わるので
//! 作り直し、古い版は消す。
//!
//! 中身なしでビルドした時（`TTL_CORE_PAYLOAD` なし）は、前と同じく隣の `core/` を使う。
//!
//! 殻（tusk-toxiclove.exe）が自分を止めた時に Python も止まるよう、Windows では Job Object に入る。
//!
//! ランチャー自身の引数（ttl の引数とぶつからないように `--ttl-` で始める）:
//!   --ttl-unpack        展開だけして置き場を出す（インストーラーが入れた直後に呼ぶ）
//!   --ttl-path add|remove   この exe のフォルダをユーザーの PATH に足す／外す（Windows）

use std::ffi::OsString;
use std::io::Cursor;
use std::path::{Path, PathBuf};
use std::process::{exit, Command};

mod payload {
    include!(concat!(env!("OUT_DIR"), "/payload.rs"));
}

const APP: &str = "Tusk_ToxicLove";
const MARK: &str = ".ttl-ok";

fn main() {
    let args: Vec<OsString> = std::env::args_os().skip(1).collect();
    match args.first().and_then(|a| a.to_str()) {
        Some("--ttl-unpack") => {
            let core = core_dir().unwrap_or_else(|e| fail(&e));
            println!("{}", core.display());
            return;
        }
        Some("--ttl-path") => {
            let add = match args.get(1).and_then(|a| a.to_str()) {
                Some("add") => true,
                Some("remove") => false,
                _ => fail("--ttl-path add か --ttl-path remove"),
            };
            let dir = exe_dir();
            if let Err(e) = os::edit_user_path(&dir, add) {
                fail(&e);
            }
            return;
        }
        _ => {}
    }

    let core = core_dir().unwrap_or_else(|e| fail(&e));
    let python = python_in(&core);
    let mut cmd = Command::new(&python);
    cmd.env("PYTHONPATH", core.join("lib"))
        .env("PYTHONNOUSERSITE", "1")
        .env("PYTHONUTF8", "1")
        .env("TTL_CORE_EXE", std::env::current_exe().unwrap_or_default()) // 隣のデスクトップアプリを探す目印（ttl setup）
        .args(["-s", "-m", "ttl"])
        .args(&args);
    os::prepare(&mut cmd);
    match cmd.status() {
        Ok(s) => exit(s.code().unwrap_or(1)),
        Err(e) => fail(&format!("python を起動できない（{e}）: {}", python.display())),
    }
}

/// ランチャー自身の失敗。2 は argparse の使い方エラー（ttl が返す）と区別がつかないので使わない。
const EXIT_LAUNCHER_FAILED: i32 = 3;

fn fail(msg: &str) -> ! {
    eprintln!("ttl-core: {msg}");
    exit(EXIT_LAUNCHER_FAILED);
}

fn exe_dir() -> PathBuf {
    std::env::current_exe()
        .ok()
        .and_then(|p| p.parent().map(Path::to_path_buf))
        .unwrap_or_else(|| PathBuf::from("."))
}

fn python_in(core: &Path) -> PathBuf {
    core.join("python").join(if cfg!(windows) { "python.exe" } else { "bin/python3" })
}

/// 使う core の置き場。中身入りなら展開先、中身なしなら隣の core/。
fn core_dir() -> Result<PathBuf, String> {
    let core = match payload::PAYLOAD {
        Some((id, bytes)) => unpack(&cache_root()?, id, bytes)?,
        None => exe_dir().join("core"),
    };
    if !python_in(&core).is_file() {
        return Err(format!("{} が無い。zip を丸ごと展開して", python_in(&core).display()));
    }
    Ok(core)
}

/// 展開先の親（…/Tusk_ToxicLove/core）。`TTL_CORE_CACHE` で変えられる。
fn cache_root() -> Result<PathBuf, String> {
    if let Some(dir) = std::env::var_os("TTL_CORE_CACHE").filter(|v| !v.is_empty()) {
        return Ok(PathBuf::from(dir));
    }
    let env = |k: &str| std::env::var_os(k).filter(|v| !v.is_empty()).map(PathBuf::from);
    let base = if cfg!(windows) {
        env("LOCALAPPDATA").ok_or("LOCALAPPDATA が無い")?
    } else if cfg!(target_os = "macos") {
        env("HOME").ok_or("HOME が無い")?.join("Library/Caches")
    } else {
        env("XDG_CACHE_HOME")
            .or_else(|| env("HOME").map(|h| h.join(".cache")))
            .ok_or("HOME が無い")?
    };
    Ok(base.join(APP).join("core"))
}

/// `root/<id>/` に展開する（済んでいれば何もしない）。途中で落ちても半端な物を使わないよう、
/// 一時フォルダに展開して印を置いてから名前を変える。同時に2つ起動しても先に終わった方を使う。
fn unpack(root: &Path, id: &str, bytes: &[u8]) -> Result<PathBuf, String> {
    let dest = root.join(id);
    if dest.join(MARK).is_file() {
        return Ok(dest);
    }
    std::fs::create_dir_all(root).map_err(|e| format!("{} を作れない（{e}）", root.display()))?;
    eprintln!("ttl-core: 初回の展開中（{}）", dest.display());
    let tmp = root.join(format!(".{id}.{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&tmp);
    let result = (|| {
        let mut zip = zip::ZipArchive::new(Cursor::new(bytes)).map_err(|e| format!("中身が壊れている（{e}）"))?;
        zip.extract(&tmp).map_err(|e| format!("展開できない（{e}）"))?;
        std::fs::write(tmp.join(MARK), id).map_err(|e| format!("展開できない（{e}）"))?;
        if dest.exists() && !dest.join(MARK).is_file() {
            let _ = std::fs::remove_dir_all(&dest); // 印の無い半端な残り
        }
        match std::fs::rename(&tmp, &dest) {
            Ok(()) => Ok(()),
            Err(_) if dest.join(MARK).is_file() => Ok(()), // ほかの起動が先に置いた
            Err(e) => Err(format!("{} に置けない（{e}）", dest.display())),
        }
    })();
    let _ = std::fs::remove_dir_all(&tmp);
    result?;
    // 古い版を片付ける（使用中なら消えないので、そのまま次の機会に）
    if let Ok(entries) = std::fs::read_dir(root) {
        for entry in entries.flatten() {
            let name = entry.file_name();
            let name = name.to_string_lossy();
            if name != id && !name.starts_with('.') && entry.path().join(MARK).is_file() {
                let _ = std::fs::remove_dir_all(entry.path());
            }
        }
    }
    Ok(dest)
}

#[cfg(windows)]
mod os {
    use std::os::windows::ffi::OsStrExt;
    use std::os::windows::process::CommandExt;
    use std::path::Path;
    use std::process::Command;

    use windows_sys::Win32::Foundation::{ERROR_FILE_NOT_FOUND, ERROR_SUCCESS, HWND, TRUE};
    use windows_sys::Win32::System::Console::{GetConsoleWindow, SetConsoleCtrlHandler};
    use windows_sys::Win32::System::JobObjects::{
        AssignProcessToJobObject, CreateJobObjectW, JobObjectExtendedLimitInformation, SetInformationJobObject,
        JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JOB_OBJECT_LIMIT_BREAKAWAY_OK, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
    };
    use windows_sys::Win32::System::Registry::{
        RegCloseKey, RegOpenKeyExW, RegQueryValueExW, RegSetValueExW, HKEY, HKEY_CURRENT_USER, KEY_READ,
        KEY_WRITE, REG_EXPAND_SZ, REG_SZ,
    };
    use windows_sys::Win32::System::Threading::GetCurrentProcess;
    use windows_sys::Win32::UI::WindowsAndMessaging::{SendMessageTimeoutW, SMTO_ABORTIFHUNG, WM_SETTINGCHANGE};

    const CREATE_NO_WINDOW: u32 = 0x0800_0000;

    fn wide(s: &str) -> Vec<u16> {
        s.encode_utf16().chain(Some(0)).collect()
    }

    /// 自分（とこれから立てる Python）を「最後のハンドルが閉じたら全部止める」Job に入れる。
    /// 殻が ttl-core.exe を止めると、Python とその子も一緒に止まる。
    /// Ctrl+C は Python に任せる（ランチャーが先に死ぬと Python も即死して後始末ができない）。
    /// 自分から抜けると言った子（`ttl setup` が立てるデスクトップアプリ）だけは抜けられる。言わない子は今までどおり一緒に止まる。
    pub fn prepare(cmd: &mut Command) {
        unsafe {
            let job = CreateJobObjectW(std::ptr::null(), std::ptr::null());
            if !job.is_null() {
                let mut info: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = std::mem::zeroed();
                info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_BREAKAWAY_OK;
                SetInformationJobObject(
                    job,
                    JobObjectExtendedLimitInformation,
                    &info as *const _ as *const _,
                    std::mem::size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
                );
                AssignProcessToJobObject(job, GetCurrentProcess());
                // job は閉じない（プロセスが終わる時に閉じて、残った子を止める）
            }
            SetConsoleCtrlHandler(None, TRUE);
            if GetConsoleWindow().is_null() {
                cmd.creation_flags(CREATE_NO_WINDOW); // 殻から窓なしで呼ばれた時に黒い窓を出さない
            }
        }
    }

    /// HKCU\Environment の Path に dir を足す／外す。長い PATH でも切れないようにここでやる
    /// （NSIS の文字列は 1024 字で切れる）。
    pub fn edit_user_path(dir: &Path, add: bool) -> Result<(), String> {
        let dir = dir.to_string_lossy().trim_end_matches('\\').to_string();
        unsafe {
            let mut key: HKEY = std::ptr::null_mut();
            let sub = wide("Environment");
            if RegOpenKeyExW(HKEY_CURRENT_USER, sub.as_ptr(), 0, KEY_READ | KEY_WRITE, &mut key) != ERROR_SUCCESS {
                return Err("HKCU\\Environment を開けない".into());
            }
            let name = wide("Path");
            let mut kind = REG_EXPAND_SZ;
            let mut size = 0u32;
            let mut current = String::new();
            let rc = RegQueryValueExW(key, name.as_ptr(), std::ptr::null(), &mut kind, std::ptr::null_mut(), &mut size);
            if rc == ERROR_SUCCESS && size > 0 {
                let mut buf = vec![0u16; (size as usize).div_ceil(2)];
                RegQueryValueExW(key, name.as_ptr(), std::ptr::null(), &mut kind, buf.as_mut_ptr().cast(), &mut size);
                let end = buf.iter().position(|&c| c == 0).unwrap_or(buf.len());
                current = String::from_utf16_lossy(&buf[..end]);
            } else if rc != ERROR_FILE_NOT_FOUND && rc != ERROR_SUCCESS {
                RegCloseKey(key);
                return Err("PATH を読めない".into());
            }
            if kind != REG_SZ && kind != REG_EXPAND_SZ {
                kind = REG_EXPAND_SZ;
            }
            let same = |p: &str| p.trim().trim_end_matches('\\').eq_ignore_ascii_case(&dir);
            let mut parts: Vec<&str> = current.split(';').filter(|p| !p.trim().is_empty()).collect();
            let had = parts.iter().any(|p| same(p));
            if add == had {
                RegCloseKey(key);
                return Ok(());
            }
            if add {
                parts.push(&dir);
            } else {
                parts.retain(|p| !same(p));
            }
            let value: Vec<u16> = parts.join(";").encode_utf16().chain(Some(0)).collect();
            let rc = RegSetValueExW(key, name.as_ptr(), 0, kind, value.as_ptr().cast(), (value.len() * 2) as u32);
            RegCloseKey(key);
            if rc != ERROR_SUCCESS {
                return Err("PATH を書けない".into());
            }
            let env: Vec<u16> = std::ffi::OsStr::new("Environment").encode_wide().chain(Some(0)).collect();
            SendMessageTimeoutW(
                0xffff as HWND, // HWND_BROADCAST
                WM_SETTINGCHANGE,
                0,
                env.as_ptr() as isize,
                SMTO_ABORTIFHUNG,
                5000,
                std::ptr::null_mut(),
            );
        }
        Ok(())
    }
}

#[cfg(not(windows))]
mod os {
    use std::path::Path;
    use std::process::Command;

    pub fn prepare(_cmd: &mut Command) {}

    pub fn edit_user_path(_dir: &Path, _add: bool) -> Result<(), String> {
        Err("--ttl-path は Windows だけ".into())
    }
}
