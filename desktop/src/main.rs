#![cfg_attr(all(windows, not(debug_assertions)), windows_subsystem = "windows")]

mod native;
mod worker;

use serde_json::{Value, json};
use std::{env, fs, path::PathBuf, process::ExitCode};
use worker::{Worker, write_log};

#[derive(Debug, Default)]
struct Options {
    smoke_test: bool,
    report: Option<PathBuf>,
}

fn options() -> Result<Options, String> {
    let mut result = Options::default();
    let mut args = env::args().skip(1);
    while let Some(arg) = args.next() {
        match arg.as_str() {
            "--smoke-test" => result.smoke_test = true,
            "--report" => {
                result.report = Some(PathBuf::from(
                    args.next().ok_or("--report requires a file path")?,
                ));
            }
            _ => return Err(format!("Unknown argument: {arg}")),
        }
    }
    Ok(result)
}

fn save_report(path: Option<&PathBuf>, value: &Value) -> Result<(), String> {
    let text = serde_json::to_string_pretty(value).map_err(|err| err.to_string())?;
    if let Some(path) = path {
        if let Some(parent) = path
            .parent()
            .filter(|parent| !parent.as_os_str().is_empty())
        {
            fs::create_dir_all(parent).map_err(|err| format!("Create report folder: {err}"))?;
        }
        fs::write(path, &text).map_err(|err| format!("Write smoke-test report: {err}"))?;
    }
    println!("{text}");
    Ok(())
}

fn run(options: &Options) -> Result<(), String> {
    let mut worker = Worker::start()?;
    let info = worker.wait_ready()?;
    let homepage = worker.check_homepage()?;
    if options.smoke_test {
        let shutdown = worker.shutdown()?;
        if shutdown.status != 200 {
            return Err(format!(
                "Smoke-test shutdown returned HTTP {}: {}",
                shutdown.status, shutdown.body
            ));
        }
        let graceful = worker.wait_for_exit(std::time::Duration::from_secs(8));
        if !graceful {
            return Err(
                "The backend accepted shutdown but did not exit within 8 seconds".to_owned(),
            );
        }
        return save_report(
            options.report.as_ref(),
            &json!({
                "ok": true,
                "host_version": env!("CARGO_PKG_VERSION"),
                "host": "rust-wry-webview2",
                "backend_url": worker.base_url(),
                "backend_pid": worker.pid(),
                "backend_kind": worker.kind(),
                "backend_info": info,
                "homepage_status": homepage.status,
                "homepage_bytes": homepage.body.len(),
                "shutdown_status": shutdown.status,
                "backend_exited": graceful,
                "backend_log": worker.log_path().to_string_lossy(),
            }),
        );
    }
    native::run(worker)
}

fn main() -> ExitCode {
    let options = match options() {
        Ok(options) => options,
        Err(error) => {
            write_log(&error);
            native::error_dialog(&error);
            return ExitCode::FAILURE;
        }
    };
    match run(&options) {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            write_log(&error);
            if options.smoke_test {
                let _ = save_report(
                    options.report.as_ref(),
                    &json!({
                        "ok": false, "host_version": env!("CARGO_PKG_VERSION"), "error": error,
                    }),
                );
            } else {
                native::error_dialog(&error);
            }
            ExitCode::FAILURE
        }
    }
}
