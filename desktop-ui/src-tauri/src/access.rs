use crate::model::{AccessDiagnostic, AccessStatus, FetchedMedia};
use rand::{distr::Alphanumeric, Rng};
use serde::Deserialize;
use serde_json::json;
use std::fs::{self, File};
use std::io::{self, Read, Write};
use std::net::{TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};
use url::Url;

const MAX_METADATA_BYTES: usize = 64 * 1024;
pub const BRIDGE_PROTOCOL_VERSION: u32 = 2;
const MAX_CHUNK_BYTES: usize = 8 * 1024 * 1024;
const MAX_MEDIA_BYTES: u64 = 1024 * 1024 * 1024;
const MAX_CAPTURE_ITEMS: usize = 24;
const MAX_TOTAL_CAPTURE_BYTES: u64 = 2 * 1024 * 1024 * 1024;
const MAX_HEADER_BYTES: usize = 16 * 1024;
const HEADER_READ_DEADLINE: Duration = Duration::from_secs(5);
const REQUEST_READ_DEADLINE: Duration = Duration::from_secs(45);
const BRIDGE_HEADER: &str = "x-janeconverter-bridge";
const CAPTURE_ID_HEADER: &str = "x-janeconverter-capture-id";
const CAPTURE_OFFSET_HEADER: &str = "x-janeconverter-capture-offset";

fn capture_extension(mime: &str) -> Result<&'static str, String> {
    match mime {
        "image/jpeg" => Ok("jpg"),
        "image/png" => Ok("png"),
        "image/webp" => Ok("webp"),
        "image/gif" => Ok("gif"),
        "image/bmp" => Ok("bmp"),
        "image/tiff" => Ok("tiff"),
        "image/x-icon" | "image/vnd.microsoft.icon" => Ok("ico"),
        "image/x-tga" => Ok("tga"),
        "image/x-portable-pixmap" => Ok("ppm"),
        "image/x-portable-graymap" => Ok("pgm"),
        "image/x-portable-bitmap" => Ok("pbm"),
        "video/mp4" => Ok("mp4"),
        "audio/mp4" => Ok("m4a"),
        "video/webm" => Ok("webm"),
        "audio/webm" => Ok("weba"),
        "video/x-matroska" | "audio/x-matroska" => Ok("mkv"),
        "video/avi" => Ok("avi"),
        "video/flv" => Ok("flv"),
        "video/mpegts" => Ok("ts"),
        "video/mpeg" => Ok("mpeg"),
        "audio/mpeg" => Ok("mp3"),
        "audio/wav" => Ok("wav"),
        "audio/flac" => Ok("flac"),
        "audio/ogg" | "video/ogg" => Ok("ogg"),
        "audio/aac" => Ok("aac"),
        "audio/aiff" => Ok("aiff"),
        "audio/ac3" => Ok("ac3"),
        "audio/asf" => Ok("wma"),
        "video/asf" => Ok("wmv"),
        "audio/caf" => Ok("caf"),
        "audio/au" => Ok("au"),
        "application/vnd.apple.mpegurl" | "application/x-mpegurl" | "audio/x-mpegurl" => Ok("m3u8"),
        "application/dash+xml" => Ok("mpd"),
        "model/gltf-binary" => Ok("glb"),
        "model/gltf+json" => Ok("gltf"),
        "model/obj" => Ok("obj"),
        "application/x-gaussian-splat" => Ok("splat"),
        "application/x-ply" => Ok("ply"),
        _ => Err("The captured container is readable but unsupported by the local library.".into()),
    }
}

pub struct AccessServer {
    pub link: String,
    port: u16,
    source: Arc<Mutex<Option<String>>>,
    browser: Arc<Mutex<Option<String>>>,
    capture_state: Arc<Mutex<CaptureState>>,
    capture_root: PathBuf,
    stop: Arc<AtomicBool>,
    thread: Option<thread::JoinHandle<()>>,
}

#[derive(Debug, Deserialize)]
#[serde(rename_all = "camelCase")]
struct CaptureMetadata {
    file_name: String,
    media_kind: String,
    mime_type: String,
    capture_mode: String,
    page_url: String,
    expected_bytes: Option<u64>,
    title: String,
    #[serde(default)]
    capture_method: String,
}

#[derive(Debug, Deserialize)]
#[serde(rename_all = "camelCase")]
struct DiagnosticPayload {
    event: String,
    platform: Option<String>,
    host: Option<String>,
    media_kind: Option<String>,
    status: Option<u16>,
    bytes: Option<u64>,
    reason: Option<String>,
}

struct PendingCapture {
    id: String,
    path: PathBuf,
    file: File,
    bytes_written: u64,
    expected_bytes: Option<u64>,
    file_name: String,
    media_kind: String,
    capture_mode: String,
    title: String,
    page_url: String,
    started_at: Instant,
    capture_method: String,
}

struct CaptureState {
    pending: Option<PendingCapture>,
    paths: Vec<PathBuf>,
    fetched: Vec<FetchedMedia>,
    total_bytes: u64,
    diagnostics: Vec<AccessDiagnostic>,
    next_diagnostic_id: u64,
}

fn media_descriptor(path: &Path) -> Option<(&'static str, &'static str)> {
    match path
        .extension()
        .and_then(|value| value.to_str())
        .unwrap_or_default()
        .to_ascii_lowercase()
        .as_str()
    {
        "mp4" => Some(("video", "video/mp4")),
        "mkv" => Some(("video", "video/x-matroska")),
        "webm" => Some(("video", "video/webm")),
        "mov" => Some(("video", "video/quicktime")),
        "avi" => Some(("video", "video/x-msvideo")),
        "flv" => Some(("video", "video/x-flv")),
        "m4v" => Some(("video", "video/x-m4v")),
        "ts" | "m2ts" => Some(("video", "video/mp2t")),
        "mpeg" | "mpg" | "vob" => Some(("video", "video/mpeg")),
        "3gp" => Some(("video", "video/3gpp")),
        "wmv" | "asf" => Some(("video", "video/x-ms-asf")),
        "gif" => Some(("image", "image/gif")),
        "mp3" => Some(("audio", "audio/mpeg")),
        "m4a" => Some(("audio", "audio/mp4")),
        "aac" => Some(("audio", "audio/aac")),
        "flac" => Some(("audio", "audio/flac")),
        "wav" => Some(("audio", "audio/wav")),
        "ogg" => Some(("audio", "audio/ogg")),
        "opus" => Some(("audio", "audio/opus")),
        "aiff" | "aif" => Some(("audio", "audio/aiff")),
        "alac" => Some(("audio", "audio/mp4")),
        "ac3" => Some(("audio", "audio/ac3")),
        "mp2" => Some(("audio", "audio/mpeg")),
        "wma" => Some(("audio", "audio/x-ms-wma")),
        "caf" => Some(("audio", "audio/x-caf")),
        "au" => Some(("audio", "audio/basic")),
        "jpg" | "jpeg" | "jfif" => Some(("image", "image/jpeg")),
        "png" => Some(("image", "image/png")),
        "webp" => Some(("image", "image/webp")),
        "bmp" => Some(("image", "image/bmp")),
        "tif" | "tiff" => Some(("image", "image/tiff")),
        "ico" => Some(("image", "image/x-icon")),
        "tga" => Some(("image", "image/x-tga")),
        "ppm" => Some(("image", "image/x-portable-pixmap")),
        "pgm" => Some(("image", "image/x-portable-graymap")),
        "pbm" => Some(("image", "image/x-portable-bitmap")),
        "m3u8" => Some(("stream", "application/vnd.apple.mpegurl")),
        "mpd" => Some(("stream", "application/dash+xml")),
        "glb" => Some(("model", "model/gltf-binary")),
        "gltf" => Some(("model", "model/gltf+json")),
        "obj" => Some(("model", "model/obj")),
        "splat" => Some(("model", "application/x-gaussian-splat")),
        "ply" => Some(("model", "application/x-ply")),
        "fbx" => Some(("model", "application/octet-stream")),
        _ => None,
    }
}

#[cfg(test)]
pub fn scan_fetched_media(root: &Path) -> Vec<FetchedMedia> {
    let saved = crate::catalog::captures(&root.join("capture-catalog.json")).ok();
    scan_fetched_media_with_catalog(root, saved)
}

pub(crate) fn scan_fetched_media_with_catalog(
    root: &Path,
    saved: Option<Vec<FetchedMedia>>,
) -> Vec<FetchedMedia> {
    let Ok(entries) = fs::read_dir(root) else {
        return Vec::new();
    };
    let mut items = entries
        .flatten()
        .filter_map(|entry| {
            let path = entry.path();
            if !entry.file_type().ok()?.is_file() {
                return None;
            }
            let (media_kind, mime_type) = media_descriptor(&path)?;
            let size = entry.metadata().ok()?.len();
            let name = path.file_name()?.to_string_lossy().into_owned();
            let title = path.file_stem()?.to_string_lossy().into_owned();
            Some(FetchedMedia {
                path: path.to_string_lossy().into_owned(),
                name,
                media_kind: media_kind.into(),
                mime_type: mime_type.into(),
                capture_mode: "saved".into(),
                title,
                size,
                source_url: String::new(),
                captured_at: 0,
                capture_method: "unknown".into(),
            })
        })
        .collect::<Vec<_>>();
    items.sort_by(|left, right| {
        left.name
            .to_ascii_lowercase()
            .cmp(&right.name.to_ascii_lowercase())
    });
    if let Some(mut saved) = saved {
        let before_count = saved.len();
        saved.retain(|record| {
            Path::new(&record.path).is_file()
                || Path::new(&record.path)
                    .file_name()
                    .is_some_and(|name| root.join(name).is_file())
        });
        if saved.len() != before_count {
            let _ = crate::catalog::save_captures(&root.join("capture-catalog.json"), &saved);
        }
        for item in &mut items {
            if let Some(record) = saved.iter().find(|record| {
                Path::new(&record.path).file_name() == Path::new(&item.path).file_name()
            }) {
                let path = item.path.clone();
                *item = record.clone();
                item.path = path;
            }
        }
    }
    items
}

impl Drop for AccessServer {
    fn drop(&mut self) {
        self.stop.store(true, Ordering::Relaxed);
        let addr = std::net::SocketAddr::from(([127, 0, 0, 1], self.port));
        let _ = TcpStream::connect_timeout(&addr, Duration::from_millis(100));
        if let Some(handle) = self.thread.take() {
            let _ = handle.join();
        }
        if let Ok(mut state) = self.capture_state.lock() {
            if let Some(pending) = state.pending.take() {
                drop(pending.file);
                let _ = fs::remove_file(pending.path);
            }
        }
    }
}

impl AccessServer {
    pub fn status(&self) -> AccessStatus {
        let (bridge_connected, capture_count, captured_media_kind) = self
            .capture_state
            .lock()
            .map(|value| {
                (
                    !value.paths.is_empty(),
                    value.fetched.len(),
                    value.fetched.last().map(|item| item.media_kind.clone()),
                )
            })
            .unwrap_or((false, 0, None));
        AccessStatus {
            active: true,
            link: self.link.clone(),
            browser: self
                .browser
                .lock()
                .ok()
                .and_then(|value| value.clone())
                .unwrap_or_default(),
            source: self.source.lock().ok().and_then(|value| value.clone()),
            bridge_connected,
            capture_count,
            captured_media_kind,
        }
    }

    pub fn fetched_media_with_catalog(&self, saved: Vec<FetchedMedia>) -> Vec<FetchedMedia> {
        let mut items = scan_fetched_media_with_catalog(&self.capture_root, Some(saved));
        if let Ok(state) = self.capture_state.lock() {
            for captured in &state.fetched {
                if let Some(item) = items.iter_mut().find(|item| item.path == captured.path) {
                    *item = captured.clone();
                }
            }
        }
        items
    }

    pub fn diagnostics(&self) -> Vec<AccessDiagnostic> {
        self.capture_state
            .lock()
            .map(|value| value.diagnostics.clone())
            .unwrap_or_default()
    }

    fn validated_capture_path(&self, requested: &str) -> Result<PathBuf, String> {
        let root = fs::canonicalize(&self.capture_root)
            .map_err(|error| format!("The capture workspace is unavailable: {error}"))?;
        let target = fs::canonicalize(requested.trim())
            .map_err(|error| format!("That captured media file no longer exists: {error}"))?;
        if !target.starts_with(&root) || !target.is_file() {
            return Err("That captured media file is outside the active capture session.".into());
        }
        Ok(target)
    }

    pub fn capture_root_path(&self) -> PathBuf {
        self.capture_root.clone()
    }

    pub fn discard_fetched_media(&self, path: &str) -> Result<(), String> {
        let target = self.validated_capture_path(path)?;
        let target_canonical = fs::canonicalize(&target).ok();
        let target_name = target.file_name().map(|n| n.to_os_string());
        match fs::remove_file(&target) {
            Ok(()) => {}
            Err(error) if error.kind() == io::ErrorKind::NotFound => {}
            Err(error) => return Err(format!("Could not discard the captured media: {error}")),
        }
        let _ = crate::catalog::remove_capture(
            &self.capture_root.join("capture-catalog.json"),
            &target,
        );
        let mut state = self
            .capture_state
            .lock()
            .map_err(|_| "The capture registry is unavailable.".to_owned())?;
        state.paths.retain(|candidate| {
            if candidate == &target || candidate.file_name() == target_name.as_deref() {
                return false;
            }
            if let (Some(tc), Ok(cc)) = (&target_canonical, fs::canonicalize(candidate)) {
                if &cc == tc {
                    return false;
                }
            }
            true
        });
        if let Some(item_index) = state
            .fetched
            .iter()
            .position(|item| item.path == path.trim() || item.path == target.to_string_lossy())
        {
            let item = state.fetched.remove(item_index);
            state.total_bytes = state.total_bytes.saturating_sub(item.size);
        }
        Ok(())
    }
    pub fn captured_media_path(
        &self,
        source: &str,
        requested_path: Option<&str>,
    ) -> Option<PathBuf> {
        if let Ok(bound_source) = self.source.lock() {
            if let Some(bound_source) = bound_source.as_deref() {
                if !source.trim().is_empty() && bound_source.trim() != source.trim() {
                    return None;
                }
            }
        }
        self.capture_state
            .lock()
            .ok()
            .and_then(|value| match requested_path {
                Some(requested) => value
                    .paths
                    .iter()
                    .find(|path| path.to_string_lossy() == requested)
                    .cloned(),
                None => value.paths.last().cloned(),
            })
            .filter(|path| path.is_file())
    }
}

fn html_escape(value: &str) -> String {
    value
        .replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
        .replace('"', "&quot;")
        .replace(char::from(39), "&#39;")
}

fn browser_label_from_signal(signal: &str) -> String {
    let value = signal.to_ascii_lowercase();
    if value.contains("vivaldi") {
        "Vivaldi".into()
    } else if value.contains("brave") {
        "Brave".into()
    } else if value.contains("edg/") {
        "Edge".into()
    } else if value.contains("firefox/") {
        "Firefox".into()
    } else if value.contains("chrome/") {
        "Chrome".into()
    } else if value.contains("safari/") {
        "Safari".into()
    } else {
        "Unknown browser".into()
    }
}

fn http_response(
    status: u16,
    reason: &str,
    content_type: &str,
    body: &str,
    cors_origin: Option<&str>,
) -> String {
    let cors_headers = cors_origin
        .map(|origin| {
            format!(
                "Access-Control-Allow-Origin: {origin}\r\nVary: Origin\r\nAccess-Control-Allow-Headers: content-type, {BRIDGE_HEADER}, {CAPTURE_ID_HEADER}, {CAPTURE_OFFSET_HEADER}\r\nAccess-Control-Allow-Methods: GET, POST, OPTIONS\r\n"
            )
        })
        .unwrap_or_default();
    format!(
        "HTTP/1.1 {status} {reason}\r\nContent-Type: {content_type}\r\nCache-Control: no-store\r\nContent-Security-Policy: default-src 'none'; style-src 'unsafe-inline'\r\nX-Content-Type-Options: nosniff\r\nX-Frame-Options: DENY\r\nReferrer-Policy: no-referrer\r\n{cors_headers}Content-Length: {}\r\nConnection: close\r\n\r\n{}",
        body.len(),
        body,
    )
}

fn access_page(title: &str, content: &str) -> String {
    format!(
        r#"<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="referrer" content="no-referrer"><title>{title}</title><style>body{{background:#080711;color:#ededed;font:16px/1.6 Segoe UI,Arial,sans-serif;max-width:720px;margin:8vh auto;padding:0 24px}}.eyebrow{{color:#d54b86;font-size:12px;font-weight:700;letter-spacing:.12em;text-transform:uppercase}}h1{{font-size:32px;line-height:1.15;margin:10px 0 12px}}h2{{font-size:17px;margin:0 0 8px}}p{{margin:0 0 14px}}.lead{{color:#d4d0da;font-size:17px;max-width:650px}}.card{{background:#110d1a;border:1px solid #2a2031;border-radius:14px;padding:20px;margin:22px 0}}.steps{{margin:12px 0 0;padding-left:22px;color:#d4d0da}}.steps li{{padding:4px 0}}.privacy{{border-left:3px solid #b3265f;padding:2px 0 2px 14px;color:#aaa3b3;font-size:14px}}a{{color:#b9d9ff}}.actions{{display:flex;flex-wrap:wrap;gap:10px;margin-top:22px}}.primary,.confirm{{display:inline-block;padding:11px 16px;border-radius:8px;color:#fff;text-decoration:none}}.primary{{background:#1f5fae}}.confirm{{background:#b3265f}}.primary:hover,.confirm:hover{{filter:brightness(1.12)}}.note{{color:#9ca3af;font-size:13px;margin-top:18px}}</style></head><body>{content}</body></html>"#
    )
}

struct HttpRequest {
    method: String,
    path: String,
    headers: String,
    body: Vec<u8>,
}

fn read_request(
    stream: &mut std::net::TcpStream,
    stop: &AtomicBool,
) -> Result<HttpRequest, String> {
    read_request_with_deadlines(stream, stop, HEADER_READ_DEADLINE, REQUEST_READ_DEADLINE)
}

fn read_request_with_deadlines(
    stream: &mut std::net::TcpStream,
    stop: &AtomicBool,
    header_timeout: Duration,
    request_timeout: Duration,
) -> Result<HttpRequest, String> {
    let started = Instant::now();
    let mut header_buf = Vec::new();
    let (headers, method, path, content_length, mut body) = loop {
        if stop.load(Ordering::Relaxed) {
            return Err("The browser bridge request was stopped.".into());
        }
        let deadline = started + header_timeout;
        let remaining = deadline.saturating_duration_since(Instant::now());
        if remaining.is_zero() {
            return Err("The browser bridge request timed out.".into());
        }
        stream
            .set_read_timeout(Some(remaining.min(Duration::from_millis(100))))
            .map_err(|error| error.to_string())?;
        let mut chunk = [0u8; 8192];
        let read = match stream.read(&mut chunk) {
            Ok(read) => read,
            Err(error)
                if matches!(
                    error.kind(),
                    io::ErrorKind::WouldBlock | io::ErrorKind::TimedOut
                ) && Instant::now() < deadline =>
            {
                continue;
            }
            Err(error)
                if matches!(
                    error.kind(),
                    io::ErrorKind::WouldBlock | io::ErrorKind::TimedOut
                ) =>
            {
                return Err("The browser bridge request timed out.".into());
            }
            Err(error) => return Err(error.to_string()),
        };
        if read == 0 {
            return Err("The browser bridge request was incomplete.".into());
        }
        header_buf.extend_from_slice(&chunk[..read]);
        if let Some(position) = header_buf
            .windows(4)
            .position(|window| window == b"\r\n\r\n")
        {
            if position + 4 > MAX_HEADER_BYTES {
                return Err("The browser bridge request headers are too large.".into());
            }
            let end = position + 4;
            let headers = String::from_utf8_lossy(&header_buf[..position]).into_owned();
            let lengths = headers
                .lines()
                .filter_map(|line| {
                    let (name, value) = line.split_once(':')?;
                    name.trim()
                        .eq_ignore_ascii_case("content-length")
                        .then_some(value.trim())
                })
                .collect::<Vec<_>>();
            if lengths.len() > 1 {
                return Err("The browser bridge request has ambiguous content length.".into());
            }
            let content_length = lengths
                .first()
                .map(|value| value.parse::<usize>())
                .transpose()
                .map_err(|_| "The browser bridge request has an invalid content length.")?
                .unwrap_or(0);
            if headers.lines().any(|line| {
                line.split_once(':').is_some_and(|(name, value)| {
                    name.trim().eq_ignore_ascii_case("transfer-encoding")
                        && !value.trim().eq_ignore_ascii_case("identity")
                })
            }) {
                return Err(
                    "The browser bridge request uses an unsupported transfer encoding.".into(),
                );
            }
            if content_length > MAX_CHUNK_BYTES {
                return Err("The browser bridge request is too large.".into());
            }
            let request_line = headers.lines().next().unwrap_or_default();
            let mut fields = request_line.split_whitespace();
            let method = fields.next().unwrap_or_default().to_owned();
            let path = fields.next().unwrap_or_default().to_owned();
            let mut body = Vec::with_capacity(content_length.min(MAX_CHUNK_BYTES));
            let tail = &header_buf[end..];
            let copy_len = tail.len().min(content_length);
            body.extend_from_slice(&tail[..copy_len]);
            drop(header_buf);
            break (headers, method, path, content_length, body);
        }
        if header_buf.len() > MAX_HEADER_BYTES {
            return Err("The browser bridge request headers are too large.".into());
        }
    };

    while body.len() < content_length {
        if stop.load(Ordering::Relaxed) {
            return Err("The browser bridge request was stopped.".into());
        }
        let deadline = started + request_timeout;
        let remaining = deadline.saturating_duration_since(Instant::now());
        if remaining.is_zero() {
            return Err("The browser bridge request timed out.".into());
        }
        stream
            .set_read_timeout(Some(remaining.min(Duration::from_millis(100))))
            .map_err(|error| error.to_string())?;
        let mut chunk = [0u8; 8192];
        let to_read = (content_length - body.len()).min(chunk.len());
        let read = match stream.read(&mut chunk[..to_read]) {
            Ok(read) => read,
            Err(error)
                if matches!(
                    error.kind(),
                    io::ErrorKind::WouldBlock | io::ErrorKind::TimedOut
                ) && Instant::now() < deadline =>
            {
                continue;
            }
            Err(error)
                if matches!(
                    error.kind(),
                    io::ErrorKind::WouldBlock | io::ErrorKind::TimedOut
                ) =>
            {
                return Err("The browser bridge request timed out.".into());
            }
            Err(error) => return Err(error.to_string()),
        };
        if read == 0 {
            return Err("The browser bridge request was incomplete.".into());
        }
        body.extend_from_slice(&chunk[..read]);
    }

    Ok(HttpRequest {
        method,
        path,
        headers,
        body,
    })
}

fn send_html(stream: &mut std::net::TcpStream, status: u16, reason: &str, body: &str) {
    let _ = stream.write_all(
        http_response(status, reason, "text/html; charset=utf-8", body, None).as_bytes(),
    );
}

fn send_json(stream: &mut std::net::TcpStream, status: u16, reason: &str, body: &str) {
    let _ = stream.write_all(
        http_response(
            status,
            reason,
            "application/json; charset=utf-8",
            body,
            None,
        )
        .as_bytes(),
    );
}

fn send_json_cors(
    stream: &mut std::net::TcpStream,
    status: u16,
    reason: &str,
    origin: &str,
    body: &str,
) {
    let _ = stream.write_all(
        http_response(
            status,
            reason,
            "application/json; charset=utf-8",
            body,
            Some(origin),
        )
        .as_bytes(),
    );
}

fn diagnostic_value(value: Option<&str>, label: &str, max_len: usize) -> Result<String, String> {
    let value = value.unwrap_or_default().trim().to_ascii_lowercase();
    if value.is_empty()
        || value.len() > max_len
        || !value.chars().all(|character| {
            character.is_ascii_lowercase()
                || character.is_ascii_digit()
                || matches!(character, '.' | '-')
        })
    {
        return Err(format!("The browser diagnostic {label} was invalid."));
    }
    Ok(value)
}

fn diagnostic_reason(value: Option<&str>) -> Result<String, String> {
    let value = value.unwrap_or_default().trim().to_ascii_lowercase();
    if value.is_empty()
        || value.len() > 64
        || !value.chars().all(|character| {
            character.is_ascii_lowercase()
                || character.is_ascii_digit()
                || matches!(character, ' ' | '.' | '-')
        })
    {
        return Err("The browser diagnostic reason was invalid.".into());
    }
    Ok(value)
}

fn diagnostic_message(payload: &DiagnosticPayload) -> Result<String, String> {
    let host = || diagnostic_value(payload.host.as_deref(), "host", 253);
    let kind = || {
        let value = diagnostic_value(payload.media_kind.as_deref(), "media type", 12)?;
        matches!(value.as_str(), "video" | "audio" | "image")
            .then_some(value)
            .ok_or_else(|| "The browser diagnostic media type was invalid.".to_owned())
    };
    let bytes = || {
        payload
            .bytes
            .filter(|value| *value <= MAX_MEDIA_BYTES)
            .ok_or_else(|| "The browser diagnostic size was invalid.".to_owned())
    };
    let byte_label = |value: u64| {
        if value < 1024 * 1024 {
            format!("{} KB", value / 1024)
        } else {
            format!("{:.1} MB", value as f64 / (1024.0 * 1024.0))
        }
    };
    match payload.event.as_str() {
        "session_fetch_started" => {
            let platform = diagnostic_value(payload.platform.as_deref(), "platform", 32)?;
            if !matches!(platform.as_str(), "facebook" | "instagram" | "x" | "tiktok" | "youtube" | "reddit" | "vimeo" | "twitch" | "dailymotion" | "soundcloud" | "rumble") {
                return Err("The browser diagnostic platform was invalid.".into());
            }
            Ok(format!("Browser session fetch started: {platform} via {} ({}).", host()?, kind()?))
        }
        "media_response" => {
            let status = payload.status.filter(|value| (100..=599).contains(value)).ok_or_else(|| "The browser diagnostic status was invalid.".to_owned())?;
            let size = payload.bytes.map(byte_label).unwrap_or_else(|| "unknown size".into());
            Ok(format!("Media response accepted: {} returned HTTP {status} ({size}).", host()?))
        }
        "candidate_rejected" => Ok(format!("Media candidate rejected: {} was not the requested {} response.", host()?, kind()?)),
        "upload_progress" => Ok(format!("Temporary media upload progress: {} received.", byte_label(bytes()?))),
        "upload_complete" => Ok(format!("Temporary media upload complete: {} received.", byte_label(bytes()?))),
        "session_fetch_failed" => Ok(format!("Browser session fetch failed for {} ({}); JaneConverter will use its safe rendered fallback if available.", host()?, kind()?)),
        "network_mode_enabled" => {
            let platform = diagnostic_value(payload.platform.as_deref(), "platform", 32)?;
            Ok(format!("Network Compatibility Mode attached to {} for {}.", host()?, platform))
        }
        "network_probe" => {
            let status = payload.status.filter(|value| (100..=599).contains(value)).ok_or_else(|| "The browser diagnostic status was invalid.".to_owned())?;
            let size = payload.bytes.map(byte_label).unwrap_or_else(|| "unknown size".into());
            Ok(format!("Network media probe: {} returned HTTP {status} ({size}).", host()?))
        }
        "network_body_ready" => Ok(format!("Network media body accepted from {} ({}).", host()?, byte_label(bytes()?))),
        "network_discarded" => {
            let reason = diagnostic_reason(payload.reason.as_deref())?;
            Ok(format!("Network media discarded from {}: {reason}.", host()?))
        }
        "network_capture_failed" => {
            let reason = diagnostic_reason(payload.reason.as_deref())?;
            Ok(format!("Network media capture failed for {}: {reason}.", host()?))
        }
        _ => Err("The browser diagnostic event was not allowed.".into()),
    }
}

fn record_diagnostic(
    capture_state: &Arc<Mutex<CaptureState>>,
    payload: DiagnosticPayload,
) -> Result<(), String> {
    let message = diagnostic_message(&payload)?;
    let mut state = capture_state
        .lock()
        .map_err(|_| "The capture registry is unavailable.".to_owned())?;
    let id = state.next_diagnostic_id;
    state.next_diagnostic_id = state.next_diagnostic_id.saturating_add(1);
    if state.diagnostics.len() >= 256 {
        state.diagnostics.remove(0);
    }
    state.diagnostics.push(AccessDiagnostic { id, message });
    Ok(())
}

#[derive(Clone)]
struct ServeState {
    source: Arc<Mutex<Option<String>>>,
    default_browser: Option<String>,
    browser: Arc<Mutex<Option<String>>>,
    confirmed: Arc<AtomicBool>,
    bridge_nonce: String,
    capture_state: Arc<Mutex<CaptureState>>,
    capture_root: PathBuf,
    stop: Arc<AtomicBool>,
}

struct ConnectionGuard(Arc<std::sync::atomic::AtomicUsize>);
impl Drop for ConnectionGuard {
    fn drop(&mut self) {
        self.0.fetch_sub(1, Ordering::Relaxed);
    }
}

fn handle_connection(mut stream: TcpStream, token: &str, state: &ServeState) {
    let ServeState {
        source,
        default_browser,
        browser,
        confirmed,
        bridge_nonce,
        capture_state,
        capture_root,
        stop,
    } = state;

    let request = match read_request(&mut stream, stop) {
        Ok(request) => request,
        Err(_) if stop.load(Ordering::Relaxed) => return,
        Err(error) => {
            let (status, reason) = if error.contains("timed out") {
                (408, "Request Timeout")
            } else if error.contains("headers are too large") {
                (431, "Request Header Fields Too Large")
            } else if error.contains("content length") || error.contains("transfer encoding") {
                (400, "Bad Request")
            } else {
                (413, "Payload Too Large")
            };
            send_json(
                &mut stream,
                status,
                reason,
                &json!({"error": error}).to_string(),
            );
            return;
        }
    };
    let base = format!("/access/{token}");
    if let Some(host_hdr) = header_value(&request.headers, "host") {
        let host_only = if host_hdr.starts_with('[') {
            host_hdr
                .split(']')
                .next()
                .map(|part| format!("{part}]"))
                .unwrap_or_default()
        } else {
            host_hdr
                .split(':')
                .next()
                .unwrap_or_default()
                .trim()
                .to_ascii_lowercase()
        };
        if !host_only.is_empty()
            && !matches!(host_only.as_str(), "127.0.0.1" | "localhost" | "[::1]")
        {
            send_json(
                &mut stream,
                403,
                "Forbidden",
                &json!({"error": "The loopback bridge rejected an untrusted Host header."})
                    .to_string(),
            );
            return;
        }
    }
    if request.method == "OPTIONS" && request.path.starts_with(&base) {
        match bridge_origin(&request.headers) {
            Ok(Some(origin)) => send_json_cors(&mut stream, 200, "OK", &origin, "{}"),
            Ok(None) => send_json(&mut stream, 200, "OK", "{}"),
            Err(error) => send_json(
                &mut stream,
                403,
                "Forbidden",
                &json!({"error": error}).to_string(),
            ),
        }
        return;
    }
    if (request.method == "GET" || request.method == "POST")
        && request.path == format!("{base}/ready")
    {
        let is_prefetch = header_value(&request.headers, "purpose")
            .or_else(|| header_value(&request.headers, "sec-purpose"))
            .or_else(|| header_value(&request.headers, "x-moz"))
            .is_some_and(|val| {
                let lower = val.to_ascii_lowercase();
                lower.contains("prefetch") || lower.contains("preview")
            });
        if is_prefetch {
            send_json(&mut stream, 204, "No Content", "{}");
            return;
        }
        let signal = browser_signal_from_headers(&request.headers);
        let label = resolve_browser_label(&signal, default_browser.as_deref());
        if let Ok(mut value) = browser.lock() {
            *value = Some(label.clone());
        }
        confirmed.store(true, Ordering::Release);
        send_html(&mut stream, 200, "OK", &access_page("Access confirmed", &format!("<p>Browser detected: <strong>{}</strong>.</p><p>Return to JaneConverter, open the Browser Capture extension, and choose <strong>Capture current media</strong> or <strong>Capture story sequence</strong>.</p><p class=\"note\">Only selected media bytes are sent to this app. No password, cookie, cache, or browser profile data is read or uploaded.</p>", html_escape(&label))));
        return;
    }
    if request.method == "GET" && request.path == format!("{base}/bridge/challenge") {
        let origin = match bridge_origin(&request.headers) {
            Ok(origin) => origin,
            Err(error) => {
                send_json(
                    &mut stream,
                    403,
                    "Forbidden",
                    &json!({"error": error}).to_string(),
                );
                return;
            }
        };
        if !confirmed.load(Ordering::Acquire) {
            send_json_cors_or_plain(
                &mut stream,
                409,
                "Conflict",
                origin.as_deref(),
                &json!({"error": "Confirm account access in the browser first."}).to_string(),
            );
        } else {
            let count = capture_state
                .lock()
                .map(|value| value.paths.len())
                .unwrap_or(0);
            let source_url = source
                .lock()
                .ok()
                .and_then(|value| value.clone())
                .unwrap_or_default();
            let response = json!({
                "sourceUrl": source_url,
                "confirmed": true,
                "connected": count > 0,
                "captureCount": count,
                "bridgeToken": bridge_nonce.clone(),
                "protocolVersion": BRIDGE_PROTOCOL_VERSION
            });
            send_json_cors_or_plain(
                &mut stream,
                200,
                "OK",
                origin.as_deref(),
                &response.to_string(),
            );
        }
        return;
    }
    if request.method == "POST" && request.path == format!("{base}/bridge/diagnostic") {
        let origin = match bridge_ready(&request.headers, bridge_nonce, confirmed) {
            Ok(origin) => origin,
            Err((status, error, origin)) => {
                send_json_cors_or_plain(
                    &mut stream,
                    status,
                    "Request rejected",
                    origin.as_deref(),
                    &json!({"error": error}).to_string(),
                );
                return;
            }
        };
        if request.body.is_empty() || request.body.len() > MAX_METADATA_BYTES {
            send_json_cors_or_plain(
                &mut stream,
                413,
                "Payload Too Large",
                origin.as_deref(),
                &json!({"error": "The browser diagnostic was empty or too large."}).to_string(),
            );
            return;
        }
        let payload = match serde_json::from_slice::<DiagnosticPayload>(&request.body) {
            Ok(payload) => payload,
            Err(_) => {
                send_json_cors_or_plain(
                    &mut stream,
                    400,
                    "Bad Request",
                    origin.as_deref(),
                    &json!({"error": "The browser diagnostic was not valid JSON."}).to_string(),
                );
                return;
            }
        };
        match record_diagnostic(capture_state, payload) {
            Ok(()) => {
                send_json_cors_or_plain(&mut stream, 200, "OK", origin.as_deref(), "{\"ok\":true}")
            }
            Err(error) => send_json_cors_or_plain(
                &mut stream,
                400,
                "Bad Request",
                origin.as_deref(),
                &json!({"error": error}).to_string(),
            ),
        }
        return;
    }
    if request.method == "POST" && request.path == format!("{base}/bridge/capture/start") {
        let origin = match bridge_ready(&request.headers, bridge_nonce, confirmed) {
            Ok(origin) => origin,
            Err((status, error, origin)) => {
                send_json_cors_or_plain(
                    &mut stream,
                    status,
                    "Request rejected",
                    origin.as_deref(),
                    &json!({"error": error}).to_string(),
                );
                return;
            }
        };
        if request.body.len() > MAX_METADATA_BYTES {
            send_json_cors_or_plain(
                &mut stream,
                413,
                "Payload Too Large",
                origin.as_deref(),
                &json!({"error": "The browser capture metadata is too large."}).to_string(),
            );
            return;
        }
        let current_source = source.lock().ok().and_then(|value| value.clone());
        let metadata = match validate_capture_metadata(&request.body, current_source.as_deref()) {
            Ok(metadata) => metadata,
            Err(error) => {
                send_json_cors_or_plain(
                    &mut stream,
                    400,
                    "Bad Request",
                    origin.as_deref(),
                    &json!({"error": error}).to_string(),
                );
                return;
            }
        };
        if current_source.is_none() {
            if let Ok(mut bound_source) = source.lock() {
                if bound_source.is_none() {
                    *bound_source = Some(metadata.page_url.clone());
                }
            }
        }
        let mut state = match capture_state.lock() {
            Ok(state) => state,
            Err(_) => {
                send_json_cors_or_plain(
                    &mut stream,
                    500,
                    "Internal Server Error",
                    origin.as_deref(),
                    &json!({"error": "The capture registry is unavailable."}).to_string(),
                );
                return;
            }
        };
        if state.paths.len() + usize::from(state.pending.is_some()) >= MAX_CAPTURE_ITEMS
            || state.pending.is_some()
        {
            send_json_cors_or_plain(&mut stream, 409, "Conflict", origin.as_deref(), &json!({"error": "Another browser capture is already uploading or the session is full."}).to_string());
            return;
        }
        let id: String = rand::rng()
            .sample_iter(&Alphanumeric)
            .take(24)
            .map(char::from)
            .collect();
        let file_name = PathBuf::from(&metadata.file_name);
        let suffix = file_name
            .extension()
            .and_then(|value| value.to_str())
            .unwrap_or("bin");
        let path = capture_root.join(format!("{id}.{suffix}.part"));
        let file = match File::create(&path) {
            Ok(file) => file,
            Err(error) => {
                send_json_cors_or_plain(
                    &mut stream,
                    500,
                    "Internal Server Error",
                    origin.as_deref(),
                    &json!({"error": format!("Could not create the captured media file: {error}")})
                        .to_string(),
                );
                return;
            }
        };
        state.pending = Some(PendingCapture {
            id: id.clone(),
            path,
            file,
            bytes_written: 0,
            expected_bytes: metadata.expected_bytes,
            file_name: metadata.file_name.clone(),
            media_kind: metadata.media_kind.clone(),
            capture_mode: metadata.capture_mode.clone(),
            title: metadata.title.clone(),
            page_url: crate::catalog::source_url(&metadata.page_url),
            started_at: Instant::now(),
            capture_method: metadata.capture_method.clone(),
        });
        send_json_cors_or_plain(
            &mut stream,
            200,
            "OK",
            origin.as_deref(),
            &json!({"captureId": id}).to_string(),
        );
        return;
    }
    if request.method == "POST" && request.path == format!("{base}/bridge/capture/abort") {
        let origin = match bridge_ready(&request.headers, bridge_nonce, confirmed) {
            Ok(origin) => origin,
            Err((status, error, origin)) => {
                send_json_cors_or_plain(
                    &mut stream,
                    status,
                    "Request rejected",
                    origin.as_deref(),
                    &json!({"error":error}).to_string(),
                );
                return;
            }
        };
        let id = serde_json::from_slice::<serde_json::Value>(&request.body)
            .ok()
            .and_then(|value| {
                value
                    .get("captureId")
                    .and_then(|id| id.as_str())
                    .map(str::to_owned)
            });
        if let Ok(mut captures) = capture_state.lock() {
            if captures
                .pending
                .as_ref()
                .is_some_and(|pending| Some(pending.id.as_str()) == id.as_deref())
            {
                if let Some(pending) = captures.pending.take() {
                    drop(pending.file);
                    let _ = fs::remove_file(pending.path);
                }
            }
        }
        send_json_cors_or_plain(
            &mut stream,
            200,
            "OK",
            origin.as_deref(),
            &json!({"ok":true}).to_string(),
        );
        return;
    }
    if request.method == "POST" && request.path == format!("{base}/bridge/capture/chunk") {
        let origin = match bridge_ready(&request.headers, bridge_nonce, confirmed) {
            Ok(origin) => origin,
            Err((status, error, origin)) => {
                send_json_cors_or_plain(
                    &mut stream,
                    status,
                    "Request rejected",
                    origin.as_deref(),
                    &json!({"error": error}).to_string(),
                );
                return;
            }
        };
        let capture_id = header_value(&request.headers, CAPTURE_ID_HEADER).unwrap_or_default();
        let offset = header_value(&request.headers, CAPTURE_OFFSET_HEADER)
            .and_then(|value| value.parse::<u64>().ok());
        let mut state = match capture_state.lock() {
            Ok(state) => state,
            Err(_) => {
                send_json_cors_or_plain(
                    &mut stream,
                    500,
                    "Internal Server Error",
                    origin.as_deref(),
                    &json!({"error": "The capture registry is unavailable."}).to_string(),
                );
                return;
            }
        };
        let total_bytes = state.total_bytes;
        let Some(current) = state.pending.as_mut() else {
            send_json_cors_or_plain(
                &mut stream,
                400,
                "Bad Request",
                origin.as_deref(),
                &json!({"error": "The browser capture upload is not active."}).to_string(),
            );
            return;
        };
        let next_size = current
            .bytes_written
            .saturating_add(request.body.len() as u64);
        if capture_id != current.id || offset != Some(current.bytes_written) {
            send_json_cors_or_plain(
                &mut stream,
                400,
                "Bad Request",
                origin.as_deref(),
                &json!({"error": "The browser capture chunk offset was out of order."}).to_string(),
            );
            return;
        }
        if request.body.is_empty()
            || request.body.len() > MAX_CHUNK_BYTES
            || next_size > MAX_MEDIA_BYTES
            || total_bytes.saturating_add(next_size) > MAX_TOTAL_CAPTURE_BYTES
        {
            send_json_cors_or_plain(
                &mut stream,
                413,
                "Payload Too Large",
                origin.as_deref(),
                &json!({"error": "The browser capture is too large or empty."}).to_string(),
            );
            return;
        }
        if let Err(error) = current.file.write_all(&request.body) {
            send_json_cors_or_plain(
                &mut stream,
                500,
                "Internal Server Error",
                origin.as_deref(),
                &json!({"error": format!("Could not store the browser capture: {error}")})
                    .to_string(),
            );
            return;
        }
        current.bytes_written = next_size;
        current.started_at = Instant::now();
        send_json_cors_or_plain(
            &mut stream,
            200,
            "OK",
            origin.as_deref(),
            &json!({"ok": true, "offset": next_size}).to_string(),
        );
        return;
    }
    if request.method == "POST" && request.path == format!("{base}/bridge/capture/finish") {
        let origin = match bridge_ready(&request.headers, bridge_nonce, confirmed) {
            Ok(origin) => origin,
            Err((status, error, origin)) => {
                send_json_cors_or_plain(
                    &mut stream,
                    status,
                    "Request rejected",
                    origin.as_deref(),
                    &json!({"error": error}).to_string(),
                );
                return;
            }
        };
        let requested_id = serde_json::from_slice::<serde_json::Value>(&request.body)
            .ok()
            .and_then(|value| {
                value
                    .get("captureId")
                    .and_then(|value| value.as_str())
                    .map(str::to_owned)
            })
            .or_else(|| header_value(&request.headers, CAPTURE_ID_HEADER).map(str::to_owned));
        let mut state = match capture_state.lock() {
            Ok(state) => state,
            Err(_) => {
                send_json_cors_or_plain(
                    &mut stream,
                    500,
                    "Internal Server Error",
                    origin.as_deref(),
                    &json!({"error": "The capture registry is unavailable."}).to_string(),
                );
                return;
            }
        };
        if state
            .pending
            .as_ref()
            .is_some_and(|pending| requested_id.as_deref() != Some(pending.id.as_str()))
        {
            send_json_cors_or_plain(
                &mut stream,
                400,
                "Bad Request",
                origin.as_deref(),
                &json!({"error":"The capture id does not match the active upload."}).to_string(),
            );
            return;
        }
        let Some(mut current) = state.pending.take() else {
            send_json_cors_or_plain(
                &mut stream,
                400,
                "Bad Request",
                origin.as_deref(),
                &json!({"error": "The browser capture upload is not active."}).to_string(),
            );
            return;
        };
        if requested_id.as_deref() != Some(current.id.as_str())
            || current.bytes_written == 0
            || current
                .expected_bytes
                .map(|expected| expected != current.bytes_written)
                .unwrap_or(false)
        {
            drop(current.file);
            let _ = fs::remove_file(&current.path);
            send_json_cors_or_plain(
                &mut stream,
                400,
                "Bad Request",
                origin.as_deref(),
                &json!({"error": "The browser capture id or size was invalid."}).to_string(),
            );
            return;
        }
        drop(state);
        let stored = current.file.flush().and_then(|_| current.file.sync_all());
        drop(current.file);
        let validation = stored
            .map_err(|error| format!("Could not store the capture: {error}"))
            .and_then(|_| {
                crate::process::validate_capture(&current.path, &current.media_kind, stop)
            });
        let mime = match validation {
            Ok(mime) => mime,
            Err(error) => {
                let _ = fs::remove_file(&current.path);
                send_json_cors_or_plain(
                    &mut stream,
                    400,
                    "Bad Request",
                    origin.as_deref(),
                    &json!({"error": error}).to_string(),
                );
                return;
            }
        };
        let extension = match capture_extension(&mime) {
            Ok(extension) => extension,
            Err(error) => {
                let _ = fs::remove_file(&current.path);
                send_json_cors_or_plain(
                    &mut stream,
                    400,
                    "Bad Request",
                    origin.as_deref(),
                    &json!({"error": error}).to_string(),
                );
                return;
            }
        };
        // The detected container owns the suffix; page-supplied names are untrusted.
        let path = capture_root.join(format!("{}.{}", current.id, extension));
        let file_name = PathBuf::from(&current.file_name)
            .with_extension(extension)
            .to_string_lossy()
            .into_owned();
        if let Err(error) = fs::rename(&current.path, &path) {
            let _ = fs::remove_file(&current.path);
            send_json_cors_or_plain(
                &mut stream,
                500,
                "Internal Server Error",
                origin.as_deref(),
                &json!({"error": format!("Could not publish the validated capture: {error}")})
                    .to_string(),
            );
            return;
        }
        let capture_id = current.id.clone();
        let record = FetchedMedia {
            path: path.to_string_lossy().into_owned(),
            name: file_name,
            media_kind: current.media_kind,
            mime_type: mime,
            capture_mode: current.capture_mode,
            capture_method: current.capture_method,
            title: current.title,
            size: current.bytes_written,
            source_url: current.page_url,
            captured_at: std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap_or_default()
                .as_secs(),
        };
        {
            let state = match capture_state.lock() {
                Ok(state) => state,
                Err(_) => {
                    send_json_cors_or_plain(
                        &mut stream,
                        500,
                        "Internal Server Error",
                        origin.as_deref(),
                        &json!({"error": "The capture registry is unavailable."}).to_string(),
                    );
                    return;
                }
            };
            if state.paths.len() >= MAX_CAPTURE_ITEMS {
                drop(state);
                let _ = fs::remove_file(&path);
                send_json_cors_or_plain(
                    &mut stream,
                    409,
                    "Conflict",
                    origin.as_deref(),
                    &json!({"error": "The browser capture session is full."}).to_string(),
                );
                return;
            }
        }
        if let Err(error) =
            crate::catalog::capture(&capture_root.join("capture-catalog.json"), record.clone())
        {
            // Keep validated bytes quarantined so a storage failure cannot lose them.
            let _ = fs::rename(&path, &current.path);
            send_json_cors_or_plain(
                &mut stream,
                500,
                "Internal Server Error",
                origin.as_deref(),
                &json!({"error": error}).to_string(),
            );
            return;
        }
        let mut state = match capture_state.lock() {
            Ok(state) => state,
            Err(_) => {
                send_json_cors_or_plain(
                    &mut stream,
                    500,
                    "Internal Server Error",
                    origin.as_deref(),
                    &json!({"error": "The capture registry is unavailable."}).to_string(),
                );
                return;
            }
        };
        if state.paths.len() >= MAX_CAPTURE_ITEMS {
            drop(state);
            let _ = fs::remove_file(&path);
            let _ = crate::catalog::remove_capture(
                &capture_root.join("capture-catalog.json"),
                Path::new(&record.path),
            );
            send_json_cors_or_plain(
                &mut stream,
                409,
                "Conflict",
                origin.as_deref(),
                &json!({"error": "The browser capture session is full."}).to_string(),
            );
            return;
        }
        state.fetched.push(record);
        state.total_bytes = state.total_bytes.saturating_add(current.bytes_written);
        state.paths.push(path);
        let count = state.paths.len();
        drop(state);
        send_json_cors_or_plain(
            &mut stream,
            200,
            "OK",
            origin.as_deref(),
            &json!({"ok": true, "captureId": capture_id, "captureCount": count}).to_string(),
        );
        return;
    }
    if request.method == "GET" && (request.path == base || request.path == format!("{base}/")) {
        let signal = browser_signal_from_headers(&request.headers);
        let detection = resolve_browser_label(&signal, default_browser.as_deref());
        if let Ok(mut value) = browser.lock() {
            *value = Some(detection.clone());
        }
        let source_url = source
            .lock()
            .ok()
            .and_then(|value| value.clone())
            .filter(|url| url.starts_with("http://") || url.starts_with("https://"));
        let content = if let Some(source_url) = source_url {
            format!(
                r#"<div class="eyebrow">Temporary browser access</div><h1>JaneConverter account access</h1><p class="lead">Use this temporary page in the browser where the media session is already signed in. Browser Capture lets you send only the media you choose back to JaneConverter.</p><div class="card"><h2>How Browser Capture works</h2><ol class="steps"><li>Open the source page below and sign in normally if the site asks.</li><li>Return here and select <strong>Confirm Access</strong>.</li><li>On the media page, open the JaneConverter Browser Capture extension and choose <strong>Capture current media</strong> for one item or <strong>Capture story sequence</strong> for a sequence.</li><li>Return to JaneConverter. The selected media appears in <strong>Media Capturer</strong>, ready to convert.</li></ol></div><p class="privacy">Only media you explicitly capture is sent to JaneConverter. The extension does not read or store passwords, cookies, cache, or browser profile data. This temporary access ends when JaneConverter closes or access is cleared.</p><p class="actions"><a class="primary" href="{}" target="_blank" rel="noreferrer">Open source page</a><a class="confirm" href="/access/{token}/ready">Confirm Access</a></p><p class="note">Browser Capture is optional and is intended for private or browser-only media. Public URLs and local files can continue through the normal conversion flow.</p>"#,
                html_escape(&source_url)
            )
        } else {
            format!(
                r#"<div class="eyebrow">Temporary browser access</div><h1>JaneConverter account access</h1><p class="lead">Use this temporary page in the browser where the media session is already signed in. Browser Capture lets you send only the media you choose back to JaneConverter.</p><div class="card"><h2>How Browser Capture works</h2><ol class="steps"><li>Open the media page you want to capture and sign in normally if the site asks.</li><li>Return here and select <strong>Confirm Access</strong>.</li><li>On the media page, open the JaneConverter Browser Capture extension and choose <strong>Capture current media</strong> for one item or <strong>Capture story sequence</strong> for a sequence.</li><li>Return to JaneConverter. The selected media appears in <strong>Media Capturer</strong>, ready to convert.</li></ol></div><p class="privacy">Only media you explicitly capture is sent to JaneConverter. The extension does not read or store passwords, cookies, cache, or browser profile data. This temporary access ends when JaneConverter closes or access is cleared.</p><p class="actions"><a class="confirm" href="/access/{token}/ready">Confirm Access</a></p><p class="note">Browser Capture is optional and is intended for private or browser-only media. The first capture binds this temporary session to the media page's site.</p>"#
            )
        };
        send_html(
            &mut stream,
            200,
            "OK",
            &access_page("JaneConverter account access", &content),
        );
        return;
    }
    send_html(
        &mut stream,
        404,
        "Not Found",
        &access_page("Link unavailable", "<p>This access link is not valid.</p>"),
    );
}

fn serve(listener: TcpListener, token: String, state: ServeState) {
    const MAX_CONCURRENT_CLIENTS: usize = 16;
    let active_connections = Arc::new(std::sync::atomic::AtomicUsize::new(0));
    let stop = Arc::clone(&state.stop);
    let capture_state = Arc::clone(&state.capture_state);

    while !stop.load(Ordering::Relaxed) {
        let (mut stream, _) = match listener.accept() {
            Ok(accepted) => accepted,
            Err(_) if stop.load(Ordering::Relaxed) => break,
            Err(_) => break,
        };
        if stop.load(Ordering::Relaxed) {
            break;
        }
        if let Ok(mut captures) = capture_state.lock() {
            if captures
                .pending
                .as_ref()
                .is_some_and(|pending| pending.started_at.elapsed() > Duration::from_secs(120))
            {
                if let Some(pending) = captures.pending.take() {
                    drop(pending.file);
                    let _ = fs::remove_file(pending.path);
                }
            }
        }
        if active_connections.load(Ordering::Relaxed) >= MAX_CONCURRENT_CLIENTS {
            send_json(
                &mut stream,
                503,
                "Service Unavailable",
                &json!({"error": "JaneConverter access server is busy."}).to_string(),
            );
            continue;
        }
        active_connections.fetch_add(1, Ordering::Relaxed);
        let conn_guard = ConnectionGuard(Arc::clone(&active_connections));
        let conn_token = token.clone();
        let conn_state = state.clone();
        let _ = std::thread::Builder::new()
            .name("jane-access-conn".into())
            .spawn(move || {
                let _guard = conn_guard;
                handle_connection(stream, &conn_token, &conn_state);
            });
    }
}

pub fn create_with_root(source: &str, capture_root: PathBuf) -> Result<AccessServer, String> {
    let source = source.trim().to_owned();
    if !source.is_empty() {
        let parsed_source =
            Url::parse(&source).map_err(|_| "The source URL is invalid.".to_owned())?;
        if !matches!(parsed_source.scheme(), "http" | "https") || parsed_source.host_str().is_none()
        {
            return Err("Account access requires a valid HTTP or HTTPS source URL.".into());
        }
    }
    let source = Arc::new(Mutex::new((!source.is_empty()).then_some(source)));
    let listener = TcpListener::bind("127.0.0.1:0")
        .map_err(|error| format!("Could not create a local access link: {error}"))?;
    let port = listener
        .local_addr()
        .map_err(|error| error.to_string())?
        .port();
    let token: String = rand::rng()
        .sample_iter(&Alphanumeric)
        .take(48)
        .map(char::from)
        .collect();
    let default_browser = registered_default_browser();
    let browser = Arc::new(Mutex::new(None));
    let confirmed = Arc::new(AtomicBool::new(false));
    let bridge_nonce: String = rand::rng()
        .sample_iter(&Alphanumeric)
        .take(32)
        .map(char::from)
        .collect();
    fs::create_dir_all(&capture_root)
        .map_err(|error| format!("Could not create the capture workspace: {error}"))?;
    let capture_state = Arc::new(Mutex::new(CaptureState {
        pending: None,
        paths: Vec::new(),
        fetched: Vec::new(),
        total_bytes: 0,
        diagnostics: Vec::new(),
        next_diagnostic_id: 1,
    }));
    let stop = Arc::new(AtomicBool::new(false));
    let thread_browser = Arc::clone(&browser);
    let thread_confirmed = Arc::clone(&confirmed);
    let thread_capture_state = Arc::clone(&capture_state);
    let thread_capture_root = capture_root.clone();
    let thread_stop = Arc::clone(&stop);
    let worker = thread::spawn({
        let source_for_thread = Arc::clone(&source);
        let token = token.clone();
        let bridge_nonce = bridge_nonce.clone();
        move || {
            serve(
                listener,
                token,
                ServeState {
                    source: source_for_thread,
                    default_browser,
                    browser: thread_browser,
                    confirmed: thread_confirmed,
                    bridge_nonce,
                    capture_state: thread_capture_state,
                    capture_root: thread_capture_root,
                    stop: thread_stop,
                },
            )
        }
    });
    Ok(AccessServer {
        link: format!("http://127.0.0.1:{port}/access/{token}"),
        port,
        source,
        browser,
        capture_state,
        capture_root,
        stop,
        thread: Some(worker),
    })
}

fn send_json_cors_or_plain(
    stream: &mut std::net::TcpStream,
    status: u16,
    reason: &str,
    origin: Option<&str>,
    body: &str,
) {
    if let Some(origin) = origin {
        send_json_cors(stream, status, reason, origin, body);
    } else {
        send_json(stream, status, reason, body);
    }
}

fn header_value<'a>(headers: &'a str, name: &str) -> Option<&'a str> {
    headers.lines().find_map(|line| {
        let (key, value) = line.split_once(':')?;
        key.trim()
            .eq_ignore_ascii_case(name)
            .then_some(value.trim())
    })
}

fn bridge_origin(headers: &str) -> Result<Option<String>, String> {
    let Some(origin) = header_value(headers, "origin") else {
        return Ok(None);
    };
    let parsed =
        Url::parse(origin).map_err(|_| "The browser bridge origin was invalid.".to_owned())?;
    let Some(host) = parsed.host_str() else {
        return Err("The browser bridge origin was not allowed.".into());
    };
    if !matches!(
        parsed.scheme(),
        "chrome-extension" | "edge-extension" | "moz-extension" | "safari-web-extension"
    ) || (!parsed.path().is_empty() && parsed.path() != "/")
        || parsed.query().is_some()
        || parsed.fragment().is_some()
    {
        return Err("The browser bridge origin was not allowed.".into());
    }
    let canonical = match parsed.port() {
        Some(port) => format!("{}://{host}:{port}", parsed.scheme()),
        None => format!("{}://{host}", parsed.scheme()),
    };
    Ok(Some(canonical))
}

fn bridge_ready(
    headers: &str,
    bridge_nonce: &str,
    confirmed: &AtomicBool,
) -> Result<Option<String>, (u16, String, Option<String>)> {
    let origin = bridge_origin(headers).map_err(|error| (403, error, None))?;
    if !confirmed.load(Ordering::Acquire) {
        return Err((
            409,
            "Confirm account access in the browser first.".into(),
            origin,
        ));
    }
    if header_value(headers, BRIDGE_HEADER) != Some(bridge_nonce) {
        return Err((
            403,
            "The browser capture challenge was invalid or expired.".into(),
            origin,
        ));
    }
    Ok(origin)
}

fn validate_capture_metadata(body: &[u8], source: Option<&str>) -> Result<CaptureMetadata, String> {
    if body.is_empty() || body.len() > MAX_METADATA_BYTES {
        return Err("The browser capture metadata is empty or too large.".into());
    }
    let metadata: CaptureMetadata = serde_json::from_slice(body)
        .map_err(|_| "The browser capture metadata was not valid JSON.".to_owned())?;
    let page_url = Url::parse(metadata.page_url.trim())
        .map_err(|_| "The captured page URL is invalid.".to_owned())?;
    let page_host = page_url.host_str().unwrap_or_default().to_ascii_lowercase();
    if !matches!(page_url.scheme(), "http" | "https") || page_url.host_str().is_none() {
        return Err("The captured page is not part of the confirmed source site.".into());
    }
    if let Some(source) = source {
        let source_url = Url::parse(source.trim())
            .map_err(|_| "The confirmed source URL is invalid.".to_owned())?;
        let source_host = source_url
            .host_str()
            .unwrap_or_default()
            .to_ascii_lowercase();
        if !matches!(source_url.scheme(), "http" | "https") || !same_site(&source_host, &page_host)
        {
            return Err("The captured page is not part of the confirmed source site.".into());
        }
    }
    if metadata.file_name.is_empty()
        || metadata.file_name.len() > 512
        || metadata.file_name == "."
        || metadata.file_name == ".."
        || metadata
            .file_name
            .chars()
            .any(|value| matches!(value, '/' | '\\' | ':'))
        || metadata.file_name.chars().any(|value| value.is_control())
    {
        return Err("The browser capture returned an unsafe file name.".into());
    }
    if !matches!(
        metadata.media_kind.as_str(),
        "video" | "audio" | "image" | "stream" | "model"
    ) || !matches!(
        metadata.capture_mode.as_str(),
        "current" | "sequence" | "network" | "collect"
    ) || !metadata.mime_type.contains('/')
        || metadata.title.is_empty()
    {
        return Err("The browser capture metadata was invalid.".into());
    }
    if !matches!(
        metadata.capture_method.as_str(),
        "" | "session-fetch" | "direct-fetch" | "page-fetch" | "rendered" | "network"
    ) {
        return Err(
            "The capture method was not recognized. Reload the matching Browser Bridge extension."
                .into(),
        );
    }
    if let Some(expected) = metadata.expected_bytes {
        if expected == 0 || expected > MAX_MEDIA_BYTES {
            return Err("The expected media size is outside the allowed range.".into());
        }
    }
    Ok(metadata)
}

fn same_site(left: &str, right: &str) -> bool {
    left == right || left.ends_with(&format!(".{right}")) || right.ends_with(&format!(".{left}"))
}

#[cfg(test)]
fn browser_label_from_headers(request: &str) -> String {
    browser_label_from_signal(&browser_signal_from_headers(request))
}

fn browser_signal_from_headers(request: &str) -> String {
    request
        .lines()
        .filter_map(|line| {
            let (name, value) = line.split_once(':')?;
            let name = name.trim().to_ascii_lowercase();
            matches!(
                name.as_str(),
                "user-agent" | "sec-ch-ua" | "sec-ch-ua-full-version-list"
            )
            .then_some(value.trim())
        })
        .collect::<Vec<_>>()
        .join(" ")
}

fn resolve_browser_label(signal: &str, default_browser: Option<&str>) -> String {
    let detected = browser_label_from_signal(signal);
    if matches!(detected.as_str(), "Chrome" | "Unknown browser")
        && default_browser == Some("Vivaldi")
    {
        return "Vivaldi".into();
    }
    detected
}

fn browser_association_label(signal: &str) -> Option<&'static str> {
    let value = signal.to_ascii_lowercase();
    if value.contains("vivaldi") {
        Some("Vivaldi")
    } else if value.contains("brave") {
        Some("Brave")
    } else if value.contains("edge") || value.contains("msedge") {
        Some("Edge")
    } else if value.contains("firefox") {
        Some("Firefox")
    } else if value.contains("chrome") {
        Some("Chrome")
    } else if value.contains("opera") {
        Some("Opera")
    } else {
        None
    }
}

#[cfg(target_os = "windows")]
fn registered_default_browser() -> Option<String> {
    use winreg::enums::HKEY_CURRENT_USER;
    use winreg::RegKey;

    let current_user = RegKey::predef(HKEY_CURRENT_USER);
    for scheme in ["https", "http"] {
        let path = format!(
            r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\{scheme}\UserChoice"
        );
        let Ok(key) = current_user.open_subkey(path) else {
            continue;
        };
        let Ok(prog_id) = key.get_value::<String, _>("ProgId") else {
            continue;
        };
        if let Some(label) = browser_association_label(&prog_id) {
            return Some(label.to_owned());
        }
    }
    None
}

#[cfg(not(target_os = "windows"))]
fn registered_default_browser() -> Option<String> {
    None
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::net::{TcpListener, TcpStream};

    fn connected_tcp_pair() -> (TcpStream, TcpStream) {
        let listener = TcpListener::bind("127.0.0.1:0").expect("test listener should bind");
        let client = TcpStream::connect(listener.local_addr().expect("test address should exist"))
            .expect("test client should connect");
        let (server, _) = listener.accept().expect("test server should accept");
        (server, client)
    }

    #[test]
    fn http_response_uses_valid_line_endings() {
        let response = http_response(
            200,
            "OK",
            "text/html; charset=utf-8",
            &access_page("JaneConverter account access", "<p>Ready.</p>"),
            None,
        );

        assert!(response.starts_with("HTTP/1.1 200 OK\r\n"));
        assert!(response.contains("\r\n\r\n"));
        assert!(!response.contains(r"\r\n"));
        assert!(response.contains("JaneConverter account access"));
    }

    #[test]
    fn slow_request_headers_obey_an_absolute_deadline() {
        let (mut server, mut client) = connected_tcp_pair();
        let writer = thread::spawn(move || {
            for byte in b"GET /slow" {
                if client.write_all(&[*byte]).is_err() {
                    break;
                }
                thread::sleep(Duration::from_millis(30));
            }
        });
        let stop = AtomicBool::new(false);
        let started = Instant::now();
        let error = read_request_with_deadlines(
            &mut server,
            &stop,
            Duration::from_millis(120),
            Duration::from_millis(300),
        )
        .err()
        .expect("an incomplete slow header should time out");

        assert!(error.contains("timed out"));
        assert!(started.elapsed() < Duration::from_millis(500));
        drop(server);
        let _ = writer.join();
    }

    #[test]
    fn slow_request_body_obeys_an_absolute_deadline() {
        let (mut server, mut client) = connected_tcp_pair();
        client
            .write_all(b"POST /slow HTTP/1.1\r\nContent-Length: 8\r\n\r\nx")
            .expect("test request header should be sent");
        let writer = thread::spawn(move || {
            for byte in b"1234567" {
                if client.write_all(&[*byte]).is_err() {
                    break;
                }
                thread::sleep(Duration::from_millis(30));
            }
        });
        let stop = AtomicBool::new(false);
        let started = Instant::now();
        let error = read_request_with_deadlines(
            &mut server,
            &stop,
            Duration::from_millis(300),
            Duration::from_millis(120),
        )
        .err()
        .expect("an incomplete slow body should time out");

        assert!(error.contains("timed out"));
        assert!(started.elapsed() < Duration::from_millis(500));
        drop(server);
        let _ = writer.join();
    }

    #[test]
    fn clearing_access_stops_a_slow_incomplete_request_promptly() {
        let root =
            std::env::temp_dir().join(format!("janec-slow-access-{}", crate::paths::now_stamp()));
        let server = create_with_root("", root.clone()).expect("local access server should start");
        let address = Url::parse(&server.link).expect("access link should be a URL");
        let mut client = TcpStream::connect((address.host_str().unwrap(), address.port().unwrap()))
            .expect("test client should connect");
        client
            .write_all(b"GET /access/slow HTTP/1.1\r\n")
            .expect("partial request should be sent");
        thread::sleep(Duration::from_millis(100));

        let started = Instant::now();
        drop(server);

        assert!(started.elapsed() < Duration::from_millis(500));
        drop(client);
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn browser_label_detects_vivaldi_before_chrome_marker() {
        assert_eq!(
            browser_label_from_signal("Mozilla/5.0 Chrome/140.0.0.0 Safari/537.36 Vivaldi/7.0"),
            "Vivaldi"
        );
    }

    #[test]
    fn browser_label_uses_vivaldi_client_hint_when_user_agent_is_chromium_only() {
        let request = concat!(
            "GET /access/test/ready HTTP/1.1\r\n",
            "Sec-CH-UA: \"Chromium\";v=\"140\", \"Vivaldi\";v=\"7\"\r\n",
            "User-Agent: Mozilla/5.0 Chrome/140.0.0.0 Safari/537.36\r\n",
            "\r\n"
        );
        assert_eq!(browser_label_from_headers(request), "Vivaldi");
    }

    #[test]
    fn browser_label_falls_back_to_registered_vivaldi_for_masked_chromium_headers() {
        assert_eq!(
            resolve_browser_label(
                "Mozilla/5.0 Chrome/140.0.0.0 Safari/537.36",
                Some("Vivaldi")
            ),
            "Vivaldi"
        );
    }

    #[test]
    fn browser_association_maps_vivaldi_progids() {
        assert_eq!(browser_association_label("VivaldiHTM"), Some("Vivaldi"));
        assert_eq!(browser_association_label("ChromeHTML"), Some("Chrome"));
    }

    #[test]
    fn scans_saved_fetched_media_without_an_active_session() {
        let root =
            std::env::temp_dir().join(format!("janec-fetched-scan-{}", crate::paths::now_stamp()));
        fs::create_dir_all(&root).expect("scan root should be writable");
        fs::write(root.join("saved.jpg"), b"image").expect("saved image should be writable");
        fs::write(root.join("ignored.txt"), b"text").expect("ignored file should be writable");

        let items = scan_fetched_media(&root);
        assert_eq!(items.len(), 1);
        assert_eq!(items[0].media_kind, "image");
        assert_eq!(items[0].capture_mode, "saved");

        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn diagnostic_schema_only_accepts_redacted_known_events() {
        let valid = DiagnosticPayload {
            event: "media_response".into(),
            platform: None,
            host: Some("scontent.fhan2-4.fna.fbcdn.net".into()),
            media_kind: Some("video".into()),
            status: Some(200),
            bytes: Some(1_048_576),
            reason: None,
        };
        assert!(diagnostic_message(&valid)
            .expect("known diagnostic should be accepted")
            .contains("HTTP 200"));

        let unsafe_host = DiagnosticPayload {
            event: "session_fetch_started".into(),
            platform: Some("facebook".into()),
            host: Some("https://example.invalid/?token=secret".into()),
            media_kind: Some("video".into()),
            status: None,
            bytes: None,
            reason: None,
        };
        assert!(diagnostic_message(&unsafe_host).is_err());
    }

    #[test]
    fn collect_metadata_requires_a_recognized_capture_method() {
        let mut payload = json!({"fileName":"capture.png","mediaKind":"image","mimeType":"image/png","captureMode":"collect","captureMethod":"rendered","pageUrl":"https://example.test/post","title":"Post","expectedBytes":100});
        assert!(validate_capture_metadata(&serde_json::to_vec(&payload).unwrap(), None).is_ok());
        payload["captureMethod"] = json!("unknown-strategy");
        assert!(validate_capture_metadata(&serde_json::to_vec(&payload).unwrap(), None).is_err());
    }

    #[test]
    fn capture_suffix_follows_decoded_container_not_the_page_filename() {
        assert_eq!(capture_extension("image/png").unwrap(), "png");
        assert_eq!(capture_extension("audio/mp4").unwrap(), "m4a");
        assert_eq!(
            capture_extension("application/vnd.apple.mpegurl").unwrap(),
            "m3u8"
        );
        assert_eq!(capture_extension("model/gltf-binary").unwrap(), "glb");
        assert!(capture_extension("text/html").is_err());
    }
}
