# VideoRepair desktop host

The native Windows entry point, `VideoRepair.exe`, embeds the project's existing local web interface using tao, wry and Microsoft Edge WebView2. The desktop package version is **0.0.1**. Its source and dependency versions are recorded in `Cargo.toml` and `Cargo.lock`.

## Requirements

- Windows x64 with Microsoft Edge WebView2 Evergreen Runtime.
- Rust 1.92 or newer, with the `x86_64-pc-windows-msvc` toolchain.
- Visual Studio Build Tools or Visual Studio with the Desktop development with C++ workload and a Windows SDK.
- For development, Python on `PATH` and the backend dependencies installed as described in the repository README.

## Build and test

Run from the repository root:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\desktop\build.ps1 -Test
```

The script runs `cargo build --release --locked` and, with `-Test`, `cargo test --locked`. The executable is written to `desktop/target/release/VideoRepair.exe`, or the equivalent location under `CARGO_TARGET_DIR` if configured. Use the root packaging script described in the repository README to assemble the executable and backend into a distribution.

The build script first uses an already configured MSVC x64 environment, then checks the installed Visual Studio tools. A trusted portable SDK setup script can be selected with the `-SdkScript` argument or `VIDEO_REPAIR_SDK_SCRIPT` environment variable. If the installed SDK is unavailable, the script also checks `desktop/tools/Use-PortableWindowsSdk.ps1` and workspace `_runtime/*/Use-PortableWindowsSdk.ps1` locations. Build environment changes are confined to the build process.

## Run and package layout

For development, run the executable from the source tree. It finds `launcher.py` and starts the backend with `python` when no bundled backend exists. A packaged distribution uses this layout:

```text
VideoRepair.exe
backend/
  RepairBackend.exe
  _internal/...
```

The host starts its own hidden backend on a random `127.0.0.1` port with `--port N --no-browser --strict-port`. Before loading the interface, it requires `/api/info` to return the **same version as the desktop host** and the PID of the child it started. The host and backend should always be packaged together from the same release.

`VIDEO_REPAIR_DATA` is inherited when configured; the backend chooses its default data location. Desktop and worker logs are written below `%LOCALAPPDATA%/LocalVideoRepair/logs`, and WebView2 profile data is stored below `%LOCALAPPDATA%/LocalVideoRepair/webview2`.

Run a startup/shutdown check without opening a GUI:

```powershell
$desktopExe = (Resolve-Path '.\desktop\target\release\VideoRepair.exe').Path
$smokeReport = Join-Path $env:TEMP 'videorepair-smoke.json'
$smokeProcess = Start-Process -FilePath $desktopExe -ArgumentList "--smoke-test --report `"$smokeReport`"" -WindowStyle Hidden -PassThru -Wait
$smokeProcess.ExitCode
Get-Content -LiteralPath $smokeReport
```

The check starts the actual worker, validates its PID and version, fetches the homepage, requests shutdown, and confirms worker exit. It returns a nonzero exit code and an error report if a step fails. Interactive dialogs and GUI actions require separate manual verification.

## Frontend IPC

Before page scripts run, the host sets `window.__LOCAL_VIDEO_REPAIR_NATIVE__` to `true`. Submit requests as JSON strings, with a unique string or numeric `id`:

```javascript
window.addEventListener('video-repair-native', ({ detail }) => {
  // Match detail.id to the request.
  // detail: { id, path, cancelled, error }
});

window.chrome.webview.postMessage(JSON.stringify({
  id: 'choose-reference-1',
  action: 'pick_video'
}));
```

| Action | Behavior | Optional or required input |
| --- | --- | --- |
| `pick_video` | Opens a native video file dialog. | Optional `path` sets the initial folder. |
| `pick_directory` | Opens a native folder dialog. | Optional `path` sets the initial folder. |
| `reveal_path` | Opens a folder or selects a file in Explorer. | Requires an existing absolute `path`. |
| `open_external` | Opens the official repository or a release page in the default browser. | Requires an allowed absolute HTTPS URL in `path`. |
| `close_window` | Requests the same shutdown flow as the native close button. | No path required. |

Picker cancellation returns `cancelled: true`. Errors return an `error` string. Accepted close requests return `path: "closing"`; rejected requests keep their original ID and return an error. On Windows, both `window.chrome.webview.postMessage` and wry's `window.ipc.postMessage` reach the same handler. Replies serialize paths as JSON, and Explorer receives paths as individual process arguments.

`open_external` accepts only `https://github.com/n4na41/VideoRepair`, that URL followed by `/releases`, or `/releases/tag/<tag>`. A tag must be one nonempty segment containing letters, numbers, `-`, `_`, `.`, `~` or `+`; non-ASCII characters and `+` must use canonical UTF-8 percent encoding with uppercase hex digits. Dot-only tags, encoded separators, double encoding, whitespace, controls, credentials, explicit ports, query strings, fragments, other repositories and other hosts are rejected. The action does not support direct downloads or arbitrary external links.

For example, the frontend's request helper can use `nativeRequest('open_external', 'https://github.com/n4na41/VideoRepair/releases')`. A successful reply preserves the request ID and returns the URL in `path`, with `cancelled: false` and `error: null`. Windows opens it through the fixed `ShellExecuteW` `open` operation, with the validated URL as the file argument and no command parameters. The existing WebView stays on its local page.

## Window and lifecycle

The default window is 1440×960 logical pixels, with a 900×640 minimum. Navigation is restricted to the exact backend HTTP origin and new windows are denied. Both native close and `close_window` verify worker identity and call `/api/shutdown`. HTTP 409 preserves the window and asks the user to finish or cancel active exports. Three consecutive failed health checks show a service-disconnection message. Cleanup can terminate only the child started by the current host.

Remote debugging is disabled by default. For local diagnostics, WebView2's standard `WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS` environment variable can be set before launching the host.
