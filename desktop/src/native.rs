use crate::worker::{Worker, log_directory, write_log};
use rfd::{FileDialog, MessageButtons, MessageDialog, MessageLevel};
use serde::Deserialize;
use serde_json::{Value, json};
use std::{
    fs,
    path::{Path, PathBuf},
    process::Command,
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
    },
    thread,
    time::Duration,
};
use tao::{
    dpi::LogicalSize,
    event::{Event, WindowEvent},
    event_loop::{ControlFlow, EventLoopBuilder, EventLoopProxy},
    platform::run_return::EventLoopExtRunReturn,
    window::WindowBuilder,
};
use url::Url;
use wry::{NewWindowResponse, WebContext, WebViewBuilder};

#[cfg(windows)]
use std::os::windows::process::CommandExt;

const TITLE: &str = "VideoRepair · 素材替换工作台";
const REPOSITORY_URL: &str = "https://github.com/n4na41/VideoRepair";

#[cfg(windows)]
#[link(name = "shell32")]
unsafe extern "system" {
    #[link_name = "ShellExecuteW"]
    fn shell_execute_w(
        window: *mut std::ffi::c_void,
        operation: *const u16,
        file: *const u16,
        parameters: *const u16,
        directory: *const u16,
        show_command: i32,
    ) -> *mut std::ffi::c_void;
}

pub fn error_dialog(message: &str) {
    MessageDialog::new()
        .set_title("VideoRepair · 启动失败")
        .set_description(message)
        .set_level(MessageLevel::Error)
        .set_buttons(MessageButtons::Ok)
        .show();
}

fn allowed_origin(value: &str, port: u16) -> bool {
    Url::parse(value).is_ok_and(|url| {
        url.scheme() == "http"
            && url.host_str() == Some("127.0.0.1")
            && url.port() == Some(port)
            && url.username().is_empty()
            && url.password().is_none()
    })
}

fn canonical_release_tag(segment: &str) -> bool {
    if segment.is_empty() || segment.len() > 768 {
        return false;
    }
    let encoded = segment.as_bytes();
    let mut decoded = Vec::with_capacity(encoded.len());
    let mut position = 0;
    while position < encoded.len() {
        if encoded[position] == b'%' {
            let Some(escape) = encoded.get(position + 1..position + 3) else {
                return false;
            };
            let Ok(hex) = std::str::from_utf8(escape) else {
                return false;
            };
            let Ok(byte) = u8::from_str_radix(hex, 16) else {
                return false;
            };
            decoded.push(byte);
            position += 3;
        } else {
            decoded.push(encoded[position]);
            position += 1;
        }
    }
    let Ok(tag) = std::str::from_utf8(&decoded) else {
        return false;
    };
    // A release tag is exactly one nonempty path segment. Restrict its
    // decoded alphabet too: reject escaped separators, controls, whitespace,
    // double encoding and URL/shell metacharacters before any OS handoff.
    if tag == "."
        || tag == ".."
        || !tag.chars().all(|character| {
            character.is_alphanumeric() || matches!(character, '-' | '_' | '.' | '~' | '+')
        })
    {
        return false;
    }
    let mut canonical = String::with_capacity(segment.len());
    for byte in decoded {
        if byte.is_ascii_alphanumeric() || matches!(byte, b'-' | b'_' | b'.' | b'~') {
            canonical.push(char::from(byte));
        } else {
            use std::fmt::Write;
            let _ = write!(canonical, "%{byte:02X}");
        }
    }
    segment == canonical
}

fn allowed_external_url(value: &str) -> bool {
    if value.len() > 2048
        || value.chars().any(|character| {
            character.is_control() || character.is_whitespace() || character == '\\'
        })
    {
        return false;
    }
    // Check the original spelling, before Url can normalize dot segments,
    // escaped characters, default ports or malformed authority separators.
    let Some(suffix) = value.strip_prefix(REPOSITORY_URL) else {
        return false;
    };
    let allowed_path = matches!(suffix, "" | "/releases")
        || suffix
            .strip_prefix("/releases/tag/")
            .is_some_and(canonical_release_tag);
    if !allowed_path {
        return false;
    }
    Url::parse(value).is_ok_and(|url| {
        url.scheme() == "https"
            && url.host_str() == Some("github.com")
            && url.port().is_none()
            && url.username().is_empty()
            && url.password().is_none()
            && url.query().is_none()
            && url.fragment().is_none()
            && url.as_str() == value
    })
}

fn open_external(value: &str) -> Result<(), String> {
    if !allowed_external_url(value) {
        return Err("仅允许打开 VideoRepair 官方仓库和发布页面。".to_owned());
    }
    #[cfg(windows)]
    {
        let operation: Vec<u16> = "open\0".encode_utf16().collect();
        let file: Vec<u16> = value.encode_utf16().chain(Some(0)).collect();
        // ShellExecute receives a validated HTTPS URL as lpFile with no
        // parameters. No shell command text, executable or arguments come
        // from the frontend, and the WebView stays on its local origin.
        let result = unsafe {
            shell_execute_w(
                std::ptr::null_mut(),
                operation.as_ptr(),
                file.as_ptr(),
                std::ptr::null(),
                std::ptr::null(),
                1, // SW_SHOWNORMAL: the requested browser is intentionally visible.
            )
        } as isize;
        if result <= 32 {
            return Err(format!("无法打开默认浏览器（系统错误 {result}）。"));
        }
        Ok(())
    }
    #[cfg(not(windows))]
    Err("当前平台不支持此桌面浏览器操作。".to_owned())
}

#[derive(Debug, Deserialize)]
struct NativeRequest {
    id: Value,
    action: String,
    #[serde(default)]
    path: Option<String>,
}

#[derive(Debug)]
enum HostEvent {
    Request(NativeRequest),
    IpcError(Value),
    Shutdown(Result<u16, String>),
    BackendLost(String),
}

fn response_script(detail: &Value) -> String {
    // JSON (rather than string interpolation of user paths) handles quotes,
    // backslashes and arbitrary non-ASCII characters in chosen filenames.
    let serialized = serde_json::to_string(detail)
        .unwrap_or_else(|_| "{}".to_owned())
        .replace('\u{2028}', "\\u2028")
        .replace('\u{2029}', "\\u2029");
    format!("window.dispatchEvent(new CustomEvent('video-repair-native',{{detail:{serialized}}}));")
}

fn explorer_path(path: &Path) -> PathBuf {
    #[cfg(windows)]
    {
        use std::{
            ffi::OsString,
            os::windows::ffi::{OsStrExt, OsStringExt},
        };
        let wide: Vec<u16> = path.as_os_str().encode_wide().collect();
        let prefix: Vec<u16> = r"\\?\".encode_utf16().collect();
        let unc_prefix: Vec<u16> = r"\\?\UNC\".encode_utf16().collect();
        if wide.starts_with(&unc_prefix) {
            let mut normal: Vec<u16> = r"\\".encode_utf16().collect();
            normal.extend_from_slice(&wide[unc_prefix.len()..]);
            return PathBuf::from(OsString::from_wide(&normal));
        }
        if wide.starts_with(&prefix) {
            return PathBuf::from(OsString::from_wide(&wide[prefix.len()..]));
        }
    }
    path.to_owned()
}

fn reveal_path(value: &str) -> Result<(), String> {
    let supplied = Path::new(value);
    if !supplied.is_absolute() {
        return Err("只能打开本机的绝对路径。".to_owned());
    }
    let path = supplied
        .canonicalize()
        .map_err(|err| format!("该路径无法打开：{err}"))?;
    let mut command = Command::new("explorer.exe");
    if path.is_file() {
        command.arg("/select,");
    }
    command.arg(explorer_path(&path));
    #[cfg(windows)]
    command.creation_flags(0x0800_0000);
    command
        .spawn()
        .map_err(|err| format!("打开资源管理器失败：{err}"))?;
    Ok(())
}

fn dialog_directory(value: Option<&str>) -> Option<&Path> {
    let path = Path::new(value?);
    if path.is_dir() {
        Some(path)
    } else {
        path.parent().filter(|parent| parent.is_dir())
    }
}

fn handle_request(request: NativeRequest, window: &tao::window::Window) -> Value {
    let mut dialog = FileDialog::new().set_parent(window);
    if let Some(directory) = dialog_directory(request.path.as_deref()) {
        dialog = dialog.set_directory(directory);
    }
    match request.action.as_str() {
        "pick_directory" => {
            let selected = dialog.set_title("选择导出文件夹").pick_folder();
            json!({"id": request.id, "path": selected.as_ref().map(|path| path.to_string_lossy().into_owned()),
                   "cancelled": selected.is_none(), "error": null})
        }
        "pick_video" => {
            let selected = dialog
                .set_title("选择视频素材")
                .add_filter(
                    "视频文件",
                    &["mp4", "mov", "mkv", "avi", "webm", "m4v", "mts", "m2ts"],
                )
                .add_filter("所有文件", &["*"])
                .pick_file();
            json!({"id": request.id, "path": selected.as_ref().map(|path| path.to_string_lossy().into_owned()),
                   "cancelled": selected.is_none(), "error": null})
        }
        "reveal_path" => match request
            .path
            .as_deref()
            .ok_or("缺少要打开的路径。".to_owned())
            .and_then(reveal_path)
        {
            Ok(()) => {
                json!({"id": request.id, "path": request.path, "cancelled": false, "error": null})
            }
            Err(error) => {
                json!({"id": request.id, "path": null, "cancelled": false, "error": error})
            }
        },
        "open_external" => match request
            .path
            .as_deref()
            .ok_or("缺少官方页面链接。".to_owned())
            .and_then(open_external)
        {
            Ok(()) => {
                json!({"id": request.id, "path": request.path, "cancelled": false, "error": null})
            }
            Err(error) => {
                json!({"id": request.id, "path": null, "cancelled": false, "error": error})
            }
        },
        _ => {
            json!({"id": request.id, "path": null, "cancelled": false, "error": "不支持的桌面操作。"})
        }
    }
}

fn start_shutdown(
    port: u16,
    own_pid: u32,
    window: &tao::window::Window,
    proxy: &EventLoopProxy<HostEvent>,
    closing: &mut bool,
    closing_flag: &AtomicBool,
) {
    if *closing {
        return;
    }
    *closing = true;
    closing_flag.store(true, Ordering::Relaxed);
    window.set_title("VideoRepair · 正在关闭处理服务…");
    let proxy = proxy.clone();
    // Both the caption close button and frontend close_window IPC use this
    // ownership-checked, asynchronous request. A 409 keeps the window open.
    thread::spawn(move || {
        let result =
            crate::worker::shutdown_own_backend(port, own_pid).map(|response| response.status);
        let _ = proxy.send_event(HostEvent::Shutdown(result));
    });
}

fn close_response(id: Value, error: Option<&str>) -> Value {
    json!({"id": id, "path": if error.is_none() { Some("closing") } else { None },
           "cancelled": false, "error": error})
}

pub fn run(mut worker: Worker) -> Result<(), String> {
    let port = worker.port();
    let url = format!("{}/", worker.base_url());
    let mut event_loop = EventLoopBuilder::<HostEvent>::with_user_event().build();
    let proxy = event_loop.create_proxy();
    let window = Arc::new(
        WindowBuilder::new()
            .with_title(TITLE)
            .with_inner_size(LogicalSize::new(1440., 960.))
            .with_min_inner_size(LogicalSize::new(900., 640.))
            .with_visible(false)
            .build(&event_loop)
            .map_err(|err| format!("创建桌面窗口失败：{err}"))?,
    );
    let profile = log_directory()
        .parent()
        .unwrap_or_else(|| Path::new("."))
        .join("webview2");
    fs::create_dir_all(&profile).map_err(|err| format!("创建 WebView2 本地目录失败：{err}"))?;
    let mut context = WebContext::new(Some(profile));
    let webview = WebViewBuilder::new_with_web_context(&mut context)
        .with_url(url)
        .with_initialization_script("Object.defineProperty(window,'__LOCAL_VIDEO_REPAIR_NATIVE__',{value:true,writable:false,configurable:false});")
        .with_devtools(cfg!(debug_assertions))
        .with_navigation_handler(move |url| allowed_origin(&url, port))
        .with_new_window_req_handler(|_, _| NewWindowResponse::Deny)
        .with_ipc_handler(move |message| {
            if !allowed_origin(&message.uri().to_string(), port) {
                write_log("Rejected IPC message from another origin");
                return;
            }
            if message.body().len() > 64 * 1024 {
                write_log("Rejected oversized native IPC message");
                return;
            }
            let event = match serde_json::from_str::<NativeRequest>(message.body()) {
                Ok(request) if request.id.is_string() || request.id.is_number() => HostEvent::Request(request),
                Ok(request) => HostEvent::IpcError(json!({"id": request.id, "path": null, "cancelled": false, "error": "桌面请求标识无效。"})),
                Err(error) => {
                    write_log(&format!("Invalid native IPC JSON: {error}"));
                    HostEvent::IpcError(json!({"id": null, "path": null, "cancelled": false, "error": "桌面请求格式错误。"}))
                }
            };
            let _ = proxy.send_event(event);
        })
        .build(window.as_ref())
        .map_err(|err| format!("无法创建 WebView2 界面：{err}\n请安装 Microsoft Edge WebView2 Evergreen Runtime。"))?;
    window.set_visible(true);
    window.set_focus();
    let alive = Arc::new(AtomicBool::new(true));
    let closing_flag = Arc::new(AtomicBool::new(false));
    let watcher_alive = Arc::clone(&alive);
    let watcher_closing = Arc::clone(&closing_flag);
    let watcher_proxy = event_loop.create_proxy();
    let own_pid = worker.pid();
    thread::spawn(move || {
        let mut failures = 0;
        while watcher_alive.load(Ordering::Relaxed) {
            thread::sleep(Duration::from_secs(3));
            if !watcher_alive.load(Ordering::Relaxed) {
                break;
            }
            if watcher_closing.load(Ordering::Relaxed) {
                continue;
            }
            let healthy = crate::worker::request(port, "GET", "/api/info", Duration::from_secs(2))
                .ok()
                .filter(|response| response.status == 200)
                .and_then(|response| serde_json::from_str::<Value>(&response.body).ok())
                .is_some_and(|info| {
                    info.get("pid").and_then(Value::as_u64) == Some(u64::from(own_pid))
                });
            if healthy {
                failures = 0;
            } else {
                failures += 1;
            }
            if failures >= 3 {
                let _ = watcher_proxy.send_event(HostEvent::BackendLost("视频处理服务已停止响应。请关闭窗口后重新启动软件；已导出的文件仍保存在原位置。".to_owned()));
                break;
            }
        }
    });
    let mut closing = false;
    let mut pending_close_ids = Vec::new();
    let mut exit_failure: Option<String> = None;
    let close_proxy = event_loop.create_proxy();
    event_loop.run_return(|event, _, control_flow| {
        *control_flow = ControlFlow::Wait;
        match event {
            Event::WindowEvent {
                event: WindowEvent::CloseRequested,
                ..
            } => {
                start_shutdown(
                    port,
                    own_pid,
                    window.as_ref(),
                    &close_proxy,
                    &mut closing,
                    &closing_flag,
                );
            }
            Event::UserEvent(HostEvent::Shutdown(Ok(200))) => {
                for id in pending_close_ids.drain(..) {
                    let _ = webview.evaluate_script(&response_script(&close_response(id, None)));
                }
                if !worker.wait_for_exit(Duration::from_secs(5)) {
                    write_log("Backend shutdown accepted; own-child kill fallback may be needed");
                }
                *control_flow = ControlFlow::Exit;
            }
            Event::UserEvent(HostEvent::Shutdown(Ok(409))) => {
                closing = false;
                closing_flag.store(false, Ordering::Relaxed);
                window.set_title(TITLE);
                for id in pending_close_ids.drain(..) {
                    let _ = webview.evaluate_script(&response_script(&close_response(
                        id,
                        Some("导出仍在进行，请等待完成或取消后再关闭。"),
                    )));
                }
                MessageDialog::new()
                    .set_parent(window.as_ref())
                    .set_title("导出仍在进行")
                    .set_description("请等待当前导出完成，或在任务列表中取消导出，然后再关闭窗口。")
                    .set_level(MessageLevel::Info)
                    .set_buttons(MessageButtons::Ok)
                    .show();
            }
            Event::UserEvent(HostEvent::Shutdown(result)) => {
                closing = false;
                closing_flag.store(false, Ordering::Relaxed);
                window.set_title(TITLE);
                let reason = match result {
                    Ok(status) => format!("HTTP {status}"),
                    Err(error) => error,
                };
                write_log(&format!("Shutdown request failed: {reason}"));
                for id in pending_close_ids.drain(..) {
                    let _ = webview
                        .evaluate_script(&response_script(&close_response(id, Some(&reason))));
                }
                // Do not lose a running export after a transient network error.
                MessageDialog::new()
                    .set_parent(window.as_ref())
                    .set_title("暂时无法关闭")
                    .set_description(format!("处理服务未确认关闭，请稍后重试。\n{reason}"))
                    .set_level(MessageLevel::Warning)
                    .set_buttons(MessageButtons::Ok)
                    .show();
            }
            Event::UserEvent(HostEvent::Request(request)) if request.action == "close_window" => {
                pending_close_ids.push(request.id);
                start_shutdown(
                    port,
                    own_pid,
                    window.as_ref(),
                    &close_proxy,
                    &mut closing,
                    &closing_flag,
                );
            }
            Event::UserEvent(HostEvent::Request(request)) => {
                let result = handle_request(request, window.as_ref());
                if let Err(error) = webview.evaluate_script(&response_script(&result)) {
                    write_log(&format!("Send native dialog result to frontend: {error}"));
                }
            }
            Event::UserEvent(HostEvent::IpcError(result)) => {
                let _ = webview.evaluate_script(&response_script(&result));
            }
            Event::UserEvent(HostEvent::BackendLost(reason)) => {
                write_log(&reason);
                MessageDialog::new()
                    .set_parent(window.as_ref())
                    .set_title("处理服务已断开")
                    .set_description(&reason)
                    .set_level(MessageLevel::Error)
                    .set_buttons(MessageButtons::Ok)
                    .show();
                *control_flow = ControlFlow::Exit;
            }
            Event::WindowEvent {
                event: WindowEvent::Destroyed,
                ..
            } => {
                exit_failure = Some("桌面窗口意外关闭。".to_owned());
                *control_flow = ControlFlow::Exit;
            }
            _ => {}
        }
    });
    alive.store(false, Ordering::Relaxed);
    // run_return makes worker cleanup deterministic (tao::run terminates the
    // process directly and would skip Rust destructors on Windows).
    drop(webview);
    drop(window);
    drop(worker);
    if let Some(error) = exit_failure {
        return Err(error);
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn external_links_only_allow_the_official_repo_and_canonical_release_tags() {
        for value in [
            REPOSITORY_URL,
            "https://github.com/n4na41/VideoRepair/releases",
            "https://github.com/n4na41/VideoRepair/releases/tag/v0.0.1",
            "https://github.com/n4na41/VideoRepair/releases/tag/0.0.2-rc.1",
            "https://github.com/n4na41/VideoRepair/releases/tag/v0.0.1%2Bbuild.7",
            "https://github.com/n4na41/VideoRepair/releases/tag/%E6%B5%8B%E8%AF%95",
        ] {
            assert!(allowed_external_url(value), "unexpectedly rejected {value}");
        }
    }

    #[test]
    fn external_links_reject_other_authorities_and_url_normalization_tricks() {
        for value in [
            "http://github.com/n4na41/VideoRepair",
            "https://example.com/n4na41/VideoRepair",
            "https://github.com.evil.example/n4na41/VideoRepair",
            "https://github.com@evil.example/n4na41/VideoRepair",
            "https://user@github.com/n4na41/VideoRepair",
            "https://user:password@github.com/n4na41/VideoRepair",
            "https://github.com:443/n4na41/VideoRepair",
            "https://github.com:8443/n4na41/VideoRepair",
            "https://github.com./n4na41/VideoRepair",
            "https://GITHUB.com/n4na41/VideoRepair",
            "https:////github.com/n4na41/VideoRepair",
            "//github.com/n4na41/VideoRepair",
            "https://github.com/n4na41/OtherRepo/releases",
            "https://github.com/n4na41/VideoRepairOther/releases",
            "https://github.com/n4na41/VideoRepair?redirect=https://evil.example",
            "https://github.com/n4na41/VideoRepair#fragment",
            "https://github.com/n4na41/VideoRepair/releases/../issues",
            "https://github.com/n4na41/VideoRepair/releases/%2e%2e/issues",
            "https://github.com/n4na41/VideoRepair//releases",
            "https://github.com/n4na41/VideoRepair/releases/latest",
            "https://github.com/n4na41/VideoRepair/releases/download/v0.0.1/app.exe",
            "https://github.com/n4na41/VideoRepair/releases/tag/",
            "https://github.com/n4na41/VideoRepair/releases/tag/.",
            "https://github.com/n4na41/VideoRepair/releases/tag/..",
            "https://github.com/n4na41/VideoRepair/releases/tag/%2E%2E",
            "https://github.com/n4na41/VideoRepair/releases/tag/v1/extra",
            "https://github.com/n4na41/VideoRepair/releases/tag/v1%2Fextra",
            "https://github.com/n4na41/VideoRepair/releases/tag/v1%5Cextra",
            "https://github.com/n4na41/VideoRepair/releases/tag/v1\\extra",
            "https://github.com\\evil.example/n4na41/VideoRepair",
            "https://github.com/n4na41/VideoRepair/releases/tag/v1%252Fextra",
            "https://github.com/n4na41/VideoRepair/releases/tag/%76%31",
            "https://github.com/n4na41/VideoRepair/releases/tag/v1+build",
            "https://github.com/n4na41/VideoRepair/releases/tag/v1%2bbuild",
            "https://github.com/n4na41/VideoRepair/releases/tag/测试",
            "https://github.com/n4na41/VideoRepair/releases/tag/v1%0Aevil",
            "https://github.com/n4na41/VideoRepair/releases/tag/v1%0Devil",
            "https://github.com/n4na41/VideoRepair/releases/tag/v1%00evil",
            "https://github.com/n4na41/VideoRepair/releases/tag/v1%20evil",
            "https://github.com/n4na41/VideoRepair/releases/tag/v1%3Fquery",
            "https://github.com/n4na41/VideoRepair/releases/tag/v1%23fragment",
            "https://github.com/n4na41/VideoRepair/releases/tag/v1%FF",
            "https://github.com/n4na41/VideoRepair/releases/tag/v1%",
            "https://github.com/n4na41/VideoRepair/releases/tag/v1%GG",
            "https://github.com/n4na41/VideoRepair/releases/tag/v1\nevil",
            "https://github.com/n4na41/VideoRepair/releases/tag/v1\revil",
            "https://github.com/n4na41/VideoRepair/releases/tag/v1\tevil",
            "https://github.com/n4na41/VideoRepair ",
            " https://github.com/n4na41/VideoRepair",
            "javascript:alert(1)",
            "file:///C:/Windows/System32/cmd.exe",
            "ms-settings:windowsupdate",
        ] {
            assert!(!allowed_external_url(value), "unexpectedly allowed {value}");
        }
    }

    #[test]
    fn external_links_reject_invisible_tag_characters_and_excessive_lengths() {
        for tag in ["v1%E2%80%AEexe", "v1%E2%80%8B", "v1%EF%BB%BF", "%2", "%"] {
            assert!(!allowed_external_url(&format!(
                "{REPOSITORY_URL}/releases/tag/{tag}"
            )));
        }
        assert!(!allowed_external_url(&format!(
            "{REPOSITORY_URL}/releases/tag/{}",
            "v".repeat(769)
        )));
    }

    #[test]
    fn navigation_is_restricted_to_the_exact_backend_origin() {
        assert!(allowed_origin("http://127.0.0.1:54321/path?a=1", 54321));
        for value in [
            "https://127.0.0.1:54321/",
            "http://localhost:54321/",
            "http://127.0.0.1:54322/",
            "http://127.0.0.1:54321@example.com/",
            "file:///C:/test.html",
            "javascript:alert(1)",
            "https://example.com/",
        ] {
            assert!(
                !allowed_origin(value, 54321),
                "unexpectedly allowed {value}"
            );
        }
    }

    #[test]
    fn native_results_escape_paths_as_json_without_code_interpolation() {
        let detail = json!({"id": "request-1", "path": "C:\\中文\\a\";alert(1);//.mp4", "cancelled": false, "error": null});
        let script = response_script(&detail);
        let prefix = "window.dispatchEvent(new CustomEvent('video-repair-native',{detail:";
        let encoded = script
            .strip_prefix(prefix)
            .unwrap()
            .strip_suffix("}));")
            .unwrap();
        let roundtrip: Value = serde_json::from_str(encoded).unwrap();
        assert_eq!(roundtrip, detail);
    }

    #[test]
    fn close_response_keeps_request_id_and_reports_active_jobs() {
        let success = close_response(json!(42), None);
        assert_eq!(success["id"], 42);
        assert_eq!(success["path"], "closing");
        assert!(success["error"].is_null());
        let rejected = close_response(json!("close-request"), Some("active exports"));
        assert_eq!(rejected["id"], "close-request");
        assert!(rejected["path"].is_null());
        assert_eq!(rejected["error"], "active exports");
    }

    #[cfg(windows)]
    #[test]
    fn explorer_accepts_normalized_drive_and_unc_paths() {
        assert_eq!(
            explorer_path(Path::new(r"\\?\C:\Videos\中文.mp4")),
            PathBuf::from(r"C:\Videos\中文.mp4")
        );
        assert_eq!(
            explorer_path(Path::new(r"\\?\UNC\server\share\clip.mp4")),
            PathBuf::from(r"\\server\share\clip.mp4")
        );
    }
}
