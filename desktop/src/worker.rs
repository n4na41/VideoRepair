use serde_json::Value;
use std::{
    env,
    fs::{self, File, OpenOptions},
    io::{Read, Write},
    net::{Ipv4Addr, SocketAddr, TcpListener, TcpStream},
    path::{Path, PathBuf},
    process::{Child, Command, Stdio},
    thread,
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};

#[cfg(windows)]
use std::os::windows::process::CommandExt;

const MAX_RESPONSE_BYTES: u64 = 8 * 1024 * 1024;

fn stamp() -> u128 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_millis()
}

pub fn log_directory() -> PathBuf {
    let base = env::var_os("LOCALAPPDATA")
        .map(PathBuf::from)
        .unwrap_or_else(env::temp_dir);
    base.join("LocalVideoRepair").join("logs")
}

pub fn write_log(message: &str) {
    let folder = log_directory();
    let _ = fs::create_dir_all(&folder);
    if let Ok(mut file) = OpenOptions::new()
        .create(true)
        .append(true)
        .open(folder.join("desktop.log"))
    {
        let _ = writeln!(file, "[{}] {}", stamp(), message);
    }
}

#[derive(Debug)]
pub struct HttpResponse {
    pub status: u16,
    pub body: String,
}

fn response_from_bytes(bytes: &[u8]) -> Result<HttpResponse, String> {
    let boundary = bytes
        .windows(4)
        .position(|part| part == b"\r\n\r\n")
        .ok_or("Backend returned an invalid HTTP response")?;
    let header = String::from_utf8_lossy(&bytes[..boundary]);
    let mut lines = header.lines();
    let status = lines
        .next()
        .and_then(|line| line.split_whitespace().nth(1))
        .and_then(|value| value.parse::<u16>().ok())
        .ok_or("Backend HTTP status was invalid")?;
    let chunked = lines.any(|line| {
        line.split_once(':').is_some_and(|(key, value)| {
            key.eq_ignore_ascii_case("transfer-encoding")
                && value.trim().eq_ignore_ascii_case("chunked")
        })
    });
    let body_bytes = if chunked {
        decode_chunks(&bytes[boundary + 4..])?
    } else {
        bytes[boundary + 4..].to_vec()
    };
    let body =
        String::from_utf8(body_bytes).map_err(|_| "Backend response was not UTF-8".to_owned())?;
    Ok(HttpResponse { status, body })
}

fn decode_chunks(mut encoded: &[u8]) -> Result<Vec<u8>, String> {
    let mut result = Vec::new();
    loop {
        let end = encoded
            .windows(2)
            .position(|part| part == b"\r\n")
            .ok_or("Invalid chunked response")?;
        let length_text =
            std::str::from_utf8(&encoded[..end]).map_err(|_| "Invalid HTTP chunk length")?;
        let length = usize::from_str_radix(length_text.split(';').next().unwrap_or(""), 16)
            .map_err(|_| "Invalid HTTP chunk length")?;
        encoded = &encoded[end + 2..];
        if length == 0 {
            return Ok(result);
        }
        if length > encoded.len().saturating_sub(2) || &encoded[length..length + 2] != b"\r\n" {
            return Err("Incomplete chunked response".to_owned());
        }
        result.extend_from_slice(&encoded[..length]);
        if result.len() > MAX_RESPONSE_BYTES as usize {
            return Err("Backend response was too large".to_owned());
        }
        encoded = &encoded[length + 2..];
    }
}

pub fn request(
    port: u16,
    method: &str,
    path: &str,
    timeout: Duration,
) -> Result<HttpResponse, String> {
    let address = SocketAddr::from((Ipv4Addr::LOCALHOST, port));
    let mut stream = TcpStream::connect_timeout(&address, timeout)
        .map_err(|err| format!("Connect to own backend: {err}"))?;
    stream
        .set_read_timeout(Some(timeout))
        .map_err(|err| err.to_string())?;
    stream
        .set_write_timeout(Some(timeout))
        .map_err(|err| err.to_string())?;
    write!(stream, "{method} {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\nContent-Length: 0\r\nAccept: application/json, text/html\r\n\r\n")
        .map_err(|err| format!("Send backend request: {err}"))?;
    let mut bytes = Vec::new();
    stream
        .take(MAX_RESPONSE_BYTES + 1)
        .read_to_end(&mut bytes)
        .map_err(|err| format!("Read backend response: {err}"))?;
    if bytes.len() > MAX_RESPONSE_BYTES as usize {
        return Err("Backend response was too large".to_owned());
    }
    response_from_bytes(&bytes)
}

pub fn shutdown_own_backend(port: u16, pid: u32) -> Result<HttpResponse, String> {
    let health = request(port, "GET", "/api/info", Duration::from_secs(2))?;
    let info: Value = serde_json::from_str(&health.body)
        .map_err(|err| format!("Verify backend ownership: {err}"))?;
    if health.status != 200 || info.get("pid").and_then(Value::as_u64) != Some(u64::from(pid)) {
        return Err("处理服务进程已改变，拒绝向其他实例发送关闭请求。".to_owned());
    }
    request(port, "POST", "/api/shutdown", Duration::from_secs(3))
}

fn compatible_version(value: &str) -> bool {
    // The native host and bundled backend are released together. In the
    // initial 0.x releases, compatibility with other versions is not assumed.
    value == env!("CARGO_PKG_VERSION")
}

#[derive(Debug)]
struct BackendCommand {
    executable: PathBuf,
    args: Vec<String>,
    cwd: PathBuf,
    kind: &'static str,
}

fn backend_command() -> Result<BackendCommand, String> {
    let executable = env::current_exe().map_err(|err| err.to_string())?;
    let executable_dir = executable
        .parent()
        .ok_or("Desktop executable has no parent folder")?;
    let packaged = executable_dir.join("backend").join("RepairBackend.exe");
    if packaged.is_file() {
        return Ok(BackendCommand {
            executable: packaged,
            args: vec![],
            cwd: executable_dir.to_owned(),
            kind: "packaged",
        });
    }
    // Only the development source tree is searched. A copied release cannot
    // accidentally attach to another installed backend or an existing port.
    let mut roots = Vec::new();
    roots.extend(executable_dir.ancestors().take(6).map(Path::to_path_buf));
    if let Ok(current) = env::current_dir() {
        roots.extend(current.ancestors().take(3).map(Path::to_path_buf));
    }
    for root in roots {
        let launcher = root.join("launcher.py");
        if launcher.is_file() && root.join("app.py").is_file() {
            return Ok(BackendCommand {
                executable: PathBuf::from("python"),
                args: vec![launcher.to_string_lossy().into_owned()],
                cwd: root,
                kind: "python-development",
            });
        }
    }
    Err("未找到 backend/RepairBackend.exe。请保留完整的软件目录后再启动。".to_owned())
}

pub struct Worker {
    child: Child,
    port: u16,
    log: PathBuf,
    backend_kind: &'static str,
    ready: bool,
}

impl Worker {
    pub fn start() -> Result<Self, String> {
        let specification = backend_command()?;
        let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0))
            .map_err(|err| format!("Reserve local backend port: {err}"))?;
        let port = listener.local_addr().map_err(|err| err.to_string())?.port();
        let folder = log_directory();
        fs::create_dir_all(&folder).map_err(|err| format!("Create local desktop logs: {err}"))?;
        let log = folder.join(format!("backend-{}-{}.log", std::process::id(), stamp()));
        let stdout = File::create(&log).map_err(|err| format!("Create backend log: {err}"))?;
        let stderr = stdout.try_clone().map_err(|err| err.to_string())?;
        let mut command = Command::new(specification.executable);
        command
            .args(&specification.args)
            .arg("--port")
            .arg(port.to_string())
            .args(["--no-browser", "--strict-port"])
            .current_dir(specification.cwd)
            .stdin(Stdio::null())
            .stdout(Stdio::from(stdout))
            .stderr(Stdio::from(stderr));
        #[cfg(windows)]
        command.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
        // VIDEO_REPAIR_DATA and all configured environment variables are
        // inherited. The backend owns the default data-directory decision.
        drop(listener);
        let child = command
            .spawn()
            .map_err(|err| format!("启动视频处理服务失败：{err}\n日志：{}", log.display()))?;
        write_log(&format!(
            "Spawned own {} backend pid={} port={} log={}",
            specification.kind,
            child.id(),
            port,
            log.display()
        ));
        Ok(Self {
            child,
            port,
            log,
            backend_kind: specification.kind,
            ready: false,
        })
    }

    pub fn pid(&self) -> u32 {
        self.child.id()
    }
    pub fn kind(&self) -> &'static str {
        self.backend_kind
    }
    pub fn port(&self) -> u16 {
        self.port
    }
    pub fn base_url(&self) -> String {
        format!("http://127.0.0.1:{}", self.port)
    }
    pub fn log_path(&self) -> &Path {
        &self.log
    }

    pub fn wait_ready(&mut self) -> Result<Value, String> {
        let deadline = Instant::now() + Duration::from_secs(60);
        let mut last = "等待视频处理服务启动".to_owned();
        while Instant::now() < deadline {
            if let Some(status) = self.child.try_wait().map_err(|err| err.to_string())? {
                return Err(format!(
                    "视频处理服务启动后退出（{status}）。\n日志：{}\n{}",
                    self.log.display(),
                    self.log_tail()
                ));
            }
            match request(self.port, "GET", "/api/info", Duration::from_millis(750)) {
                Ok(response) if response.status == 200 => {
                    let info: Value = serde_json::from_str(&response.body)
                        .map_err(|err| format!("Backend health JSON is invalid: {err}"))?;
                    let version = info.get("version").and_then(Value::as_str).unwrap_or("");
                    if !compatible_version(version) {
                        let expected = env!("CARGO_PKG_VERSION");
                        return Err(format!(
                            "处理服务版本不匹配（{version}），当前桌面版需要同版本的处理服务（{expected}）。\n日志：{}",
                            self.log.display()
                        ));
                    }
                    if info.get("pid").and_then(Value::as_u64) != Some(u64::from(self.child.id())) {
                        return Err(format!(
                            "处理服务进程与本次启动不匹配，拒绝接管其他实例。\n日志：{}",
                            self.log.display()
                        ));
                    }
                    // A second child check catches strict-port bind failures
                    // rather than adopting the process that occupied the port.
                    thread::sleep(Duration::from_millis(100));
                    if self
                        .child
                        .try_wait()
                        .map_err(|err| err.to_string())?
                        .is_some()
                    {
                        return Err("本次启动的处理服务已退出，拒绝连接其他实例。".to_owned());
                    }
                    self.ready = true;
                    return Ok(info);
                }
                Ok(response) => last = format!("Backend health returned HTTP {}", response.status),
                Err(error) => last = error,
            }
            thread::sleep(Duration::from_millis(120));
        }
        Err(format!(
            "处理服务未能在 60 秒内就绪。{last}\n日志：{}\n{}",
            self.log.display(),
            self.log_tail()
        ))
    }

    pub fn check_homepage(&self) -> Result<HttpResponse, String> {
        let response = request(self.port, "GET", "/", Duration::from_secs(5))?;
        if response.status != 200 || !response.body.to_ascii_lowercase().contains("<html") {
            return Err(format!("本地界面未能加载（HTTP {}）。", response.status));
        }
        Ok(response)
    }

    pub fn shutdown(&self) -> Result<HttpResponse, String> {
        if !self.ready {
            return Err("Backend health was not confirmed; refusing shutdown request".to_owned());
        }
        shutdown_own_backend(self.port, self.child.id())
    }

    pub fn wait_for_exit(&mut self, timeout: Duration) -> bool {
        let deadline = Instant::now() + timeout;
        while Instant::now() < deadline {
            match self.child.try_wait() {
                Ok(Some(_)) => return true,
                Err(_) => return false,
                Ok(None) => thread::sleep(Duration::from_millis(50)),
            }
        }
        false
    }

    fn log_tail(&self) -> String {
        fs::read(&self.log)
            .map(|bytes| {
                let start = bytes.len().saturating_sub(3500);
                String::from_utf8_lossy(&bytes[start..]).into_owned()
            })
            .unwrap_or_default()
    }
}

impl Drop for Worker {
    fn drop(&mut self) {
        // Never enumerate or terminate processes by name/port. Only the child
        // handle this desktop process created is eligible for fallback kill.
        if matches!(self.child.try_wait(), Ok(None)) {
            let _ = self.child.kill();
            let _ = self.child.wait();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn requires_the_same_backend_release_as_the_host() {
        assert!(compatible_version(env!("CARGO_PKG_VERSION")));
        for version in [
            "0.0.0",
            "0.0.2",
            "0.1.0",
            "1.1.0",
            "1.2.0",
            "2.0.0",
            "",
            "beta",
            "0",
            "0.0",
            "00.0.1",
            "0.0.1.0",
            "0.0.1-beta",
            "0.0.1+local",
            " 0.0.1",
            "0.0.1 ",
        ] {
            assert!(
                !compatible_version(version),
                "unexpectedly accepted {version}"
            );
        }
    }

    #[test]
    fn parses_json_and_chunked_responses() {
        let response =
            response_from_bytes(b"HTTP/1.1 409 Conflict\r\nContent-Length: 2\r\n\r\n{}").unwrap();
        assert_eq!(response.status, 409);
        assert_eq!(response.body, "{}");
        let response = response_from_bytes(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n3\r\nabc\r\n2\r\nde\r\n0\r\n\r\n").unwrap();
        assert_eq!(response.body, "abcde");
        assert!(response_from_bytes(b"not http").is_err());
        assert!(decode_chunks(b"8\r\ntoo short").is_err());
    }

    #[test]
    fn http_client_uses_requested_loopback_port_and_method() {
        let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
        let port = listener.local_addr().unwrap().port();
        let server = thread::spawn(move || {
            let (mut socket, peer) = listener.accept().unwrap();
            assert!(peer.ip().is_loopback());
            let mut buffer = Vec::new();
            while !buffer.windows(4).any(|part| part == b"\r\n\r\n") {
                let mut chunk = [0u8; 1024];
                let size = socket.read(&mut chunk).unwrap();
                assert!(size > 0);
                buffer.extend_from_slice(&chunk[..size]);
            }
            let request = String::from_utf8_lossy(&buffer);
            assert!(request.starts_with("POST /api/shutdown HTTP/1.1\r\n"));
            socket
                .write_all(
                    b"HTTP/1.1 409 Conflict\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}",
                )
                .unwrap();
        });
        assert_eq!(
            request(port, "POST", "/api/shutdown", Duration::from_secs(2))
                .unwrap()
                .status,
            409
        );
        server.join().unwrap();
    }
}
