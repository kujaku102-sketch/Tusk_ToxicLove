//! Tusk_ToxicLove の GUI の殻（Tauri v2）。
//!
//! 「CUI が本体、GUI は殻」：画面（../src、素の HTML/CSS/JS）は ttl-core の WebSocket に
//! コマンドを投げてイベントを描くだけ。この Rust 側はカーネルを立てて、ポートを画面に渡すだけ。

#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

#[cfg(feature = "browser")]
mod browser;
mod kernel;

use std::time::Duration;

use tauri::Manager;

/// 画面が最初に呼ぶ。カーネルのポートが分かるまで待って返す。
/// 接続が切れた時は `recheck: true` で呼ばれる（カーネルが落ちていたら立て直す）。
/// 待ちが長めなのは、配布物の ttl-core が初回だけ中身を展開するため。
#[tauri::command]
async fn core_port(kernel: tauri::State<'_, kernel::Kernel>, recheck: Option<bool>) -> Result<u16, String> {
    let kernel = kernel.inner().clone();
    let recheck = recheck.unwrap_or(false);
    tauri::async_runtime::spawn_blocking(move || kernel.port(recheck, Duration::from_secs(90)))
        .await
        .map_err(|e| e.to_string())?
}

/// 起動の引数で開く画面（`ttl setup` が `--settings keys` で立てる）。無ければ None。
#[tauri::command]
fn start_view() -> Option<serde_json::Value> {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let tab = args.iter().enumerate().find_map(|(i, a)| {
        if a == "--settings" {
            Some(args.get(i + 1).cloned().unwrap_or_else(|| "keys".into()))
        } else {
            a.strip_prefix("--settings=").map(str::to_string)
        }
    })?;
    Some(serde_json::json!({ "view": "settings", "tab": tab }))
}

fn main() {
    let kernel = kernel::Kernel::default();
    let builder = tauri::Builder::default().manage(kernel.clone());
    // 内蔵ブラウザは feature "browser"（既定で入る）。外した殻では browser_* のコマンドが無く、画面もボタンを出さない
    #[cfg(feature = "browser")]
    let builder = builder.manage(browser::Browser::new(kernel.clone())).invoke_handler(tauri::generate_handler![
        core_port,
        start_view,
        browser::browser_exec,
        browser::browser_show,
        browser::browser_bar
    ]);
    #[cfg(not(feature = "browser"))]
    let builder = builder.invoke_handler(tauri::generate_handler![core_port, start_view]);
    builder
        .setup(|app| {
            let kernel = app.state::<kernel::Kernel>().inner().clone();
            std::thread::spawn(move || kernel.start());
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("Tauri を起動できなかった")
        .run(|app, event| {
            if let tauri::RunEvent::Exit = event {
                app.state::<kernel::Kernel>().stop();
            }
        });
}
