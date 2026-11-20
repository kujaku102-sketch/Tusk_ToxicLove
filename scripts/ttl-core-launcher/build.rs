//! `TTL_CORE_PAYLOAD`（core/ を固めた zip）と `TTL_CORE_PAYLOAD_ID`（中身のハッシュ）が来たら exe の中に入れる。
//! 無ければ中身なしの exe（隣の core/ を使う。開発・旧 zip 用）。scripts/build_windows.py が両方渡す。

use std::path::PathBuf;

fn main() {
    println!("cargo:rerun-if-env-changed=TTL_CORE_PAYLOAD");
    println!("cargo:rerun-if-env-changed=TTL_CORE_PAYLOAD_ID");
    let out = PathBuf::from(std::env::var("OUT_DIR").unwrap()).join("payload.rs");
    let code = match std::env::var("TTL_CORE_PAYLOAD") {
        Ok(path) if !path.is_empty() => {
            let path = std::fs::canonicalize(&path).expect("TTL_CORE_PAYLOAD のファイルが無い");
            println!("cargo:rerun-if-changed={}", path.display());
            let id = std::env::var("TTL_CORE_PAYLOAD_ID").expect("TTL_CORE_PAYLOAD_ID も渡して");
            assert!(
                !id.is_empty() && id.chars().all(|c| c.is_ascii_alphanumeric()),
                "TTL_CORE_PAYLOAD_ID は英数字だけ"
            );
            format!(
                "pub const PAYLOAD: Option<(&str, &[u8])> = Some(({id:?}, include_bytes!({:?})));\n",
                path.display().to_string()
            )
        }
        _ => "pub const PAYLOAD: Option<(&str, &[u8])> = None;\n".to_string(),
    };
    std::fs::write(out, code).unwrap();
}
