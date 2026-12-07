//! Diagnostic & CI helper CLI for the Charoite Windows shell.
//!
//! Subcommands:
//!   charoite-win-diag devices
//!   charoite-win-diag synthetic-stream <data_root> [duration_ms] [sample_rate]

use charoite_windows_lib::pcm_stream::run_synthetic_stream;
use charoite_windows_lib::wasapi_capture::list_audio_devices;
use std::path::PathBuf;
use std::time::Duration;

fn main() {
    let args: Vec<String> = std::env::args().collect();
    match args.get(1).map(String::as_str) {
        Some("devices") => {
            let inv = list_audio_devices();
            println!(
                "{}",
                serde_json::to_string_pretty(&inv).expect("serialize AudioInventory")
            );
        }
        Some("synthetic-stream") => {
            let Some(root_str) = args.get(2) else {
                eprintln!("usage: charoite-win-diag synthetic-stream <data_root> [duration_ms] [sample_rate]");
                std::process::exit(2);
            };
            let duration_ms: u64 = args
                .get(3)
                .and_then(|s| s.parse().ok())
                .unwrap_or(2000);
            let sample_rate: u32 = args
                .get(4)
                .and_then(|s| s.parse().ok())
                .unwrap_or(16000);
            let root = PathBuf::from(root_str);
            let res = run_synthetic_stream(
                &root,
                Duration::from_millis(duration_ms),
                sample_rate,
                |manifest| {
                    println!(
                        "READY {}",
                        serde_json::to_string(manifest).expect("serialize manifest")
                    );
                },
            );
            match res {
                Ok(bytes) => println!("DONE {bytes}"),
                Err(err) => {
                    eprintln!("synthetic-stream failed: {err}");
                    std::process::exit(1);
                }
            }
        }
        _ => {
            eprintln!("usage: charoite-win-diag <devices|synthetic-stream>");
            std::process::exit(2);
        }
    }
}
