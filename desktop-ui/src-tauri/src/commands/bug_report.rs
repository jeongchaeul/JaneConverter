use crate::{native_log, paths, BUILD_COMMIT};
use reqwest::multipart::{Form, Part};
use rfd::FileDialog;
use serde::{Deserialize, Serialize};
use std::fs;
use std::path::{Path, PathBuf};
use std::time::Duration;

pub const DEFAULT_BUG_REPORT_ENDPOINT: &str =
    "https://janeconverter-bug-reports.kotomiaru.workers.dev/api/report";

const MAX_ATTACHMENTS: usize = 5;
const MAX_FILE_BYTES: u64 = 3 * 1024 * 1024;
const MAX_TOTAL_BYTES: u64 = 8 * 1024 * 1024;
const MAX_DIAGNOSTICS_BYTES: usize = 100_000;
const ALLOWED_EXTENSIONS: &[&str] = &[
    "png", "jpg", "jpeg", "webp", "gif", "txt", "log", "json", "md",
];
const ALLOWED_CATEGORIES: &[&str] = &["converter", "capturer", "daw", "renderware", "ui", "other"];
const SENSITIVE_QUERY_KEYS: &[&str] = &[
    "token",
    "access_token",
    "auth",
    "key",
    "api_key",
    "cookie",
    "sig",
    "signature",
    "session",
    "password",
];

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct BugReportAttachmentInfo {
    pub path: String,
    pub name: String,
    pub size_bytes: u64,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct BugReportDiagnostics {
    pub app_version: String,
    pub build_commit: String,
    pub platform: String,
    pub packaged: bool,
    pub self_check_report: String,
    pub native_log_tail: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct BugReportSubmission {
    pub title: String,
    pub category: String,
    pub description: String,
    pub reporter: Option<String>,
    pub diagnostics: Option<String>,
    #[serde(default)]
    pub attachment_paths: Vec<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct BugReportReceipt {
    pub report_id: String,
    pub issue_number: u64,
    pub issue_url: String,
}

#[derive(Debug, Deserialize)]
#[serde(rename_all = "camelCase")]
struct WorkerSuccessResponse {
    report_id: String,
    issue_number: u64,
    issue_url: String,
}

#[derive(Debug, Deserialize)]
struct WorkerErrorResponse {
    error: Option<String>,
}

fn redact_path_segment(line: &str, marker: &str, sep: char) -> String {
    let mut out = String::with_capacity(line.len());
    let lower = line.to_ascii_lowercase();
    let marker_lower = marker.to_ascii_lowercase();
    let mut cursor = 0;

    while let Some(rel_idx) = lower[cursor..].find(&marker_lower) {
        let start = cursor + rel_idx;
        let name_start = start + marker.len();
        out.push_str(&line[cursor..name_start]);

        let rest = &line[name_start..];
        let seg_end = rest
            .find(|c: char| {
                c == sep || c == '\\' || c == '/' || c.is_whitespace() || c == '"' || c == '\''
            })
            .unwrap_or(rest.len());

        if seg_end > 0 {
            out.push_str("<redacted>");
            cursor = name_start + seg_end;
        } else {
            cursor = name_start;
        }
    }
    out.push_str(&line[cursor..]);
    out
}

fn redact_query_secrets(input: &str) -> String {
    let mut out = String::with_capacity(input.len());
    let bytes = input.as_bytes();
    let mut i = 0;

    while i < bytes.len() {
        if bytes[i] == b'?' || bytes[i] == b'&' {
            out.push(bytes[i] as char);
            i += 1;
            let key_start = i;
            while i < bytes.len()
                && bytes[i] != b'='
                && bytes[i] != b'&'
                && !bytes[i].is_ascii_whitespace()
            {
                i += 1;
            }
            let key = &input[key_start..i];
            out.push_str(key);
            if i < bytes.len() && bytes[i] == b'=' {
                out.push('=');
                i += 1;
                let val_start = i;
                while i < bytes.len()
                    && bytes[i] != b'&'
                    && bytes[i] != b'#'
                    && !bytes[i].is_ascii_whitespace()
                    && bytes[i] != b'"'
                    && bytes[i] != b'\''
                {
                    i += 1;
                }
                let key_lower = key.to_ascii_lowercase();
                if SENSITIVE_QUERY_KEYS.contains(&key_lower.as_str()) {
                    out.push_str("<redacted>");
                } else {
                    out.push_str(&input[val_start..i]);
                }
            }
        } else {
            let ch = input[i..].chars().next().unwrap();
            out.push(ch);
            i += ch.len_utf8();
        }
    }
    out
}

pub fn redact_sensitive_text(input: &str) -> String {
    let step1 = redact_path_segment(input, "\\Users\\", '\\');
    let step2 = redact_path_segment(&step1, "/Users/", '/');
    let step3 = redact_path_segment(&step2, "/home/", '/');
    redact_query_secrets(&step3)
}

fn extension_lower(path: &Path) -> String {
    path.extension()
        .and_then(|e| e.to_str())
        .map(|s| s.to_ascii_lowercase())
        .unwrap_or_default()
}

pub fn validate_attachments(paths: &[String]) -> Result<Vec<(PathBuf, String, u64)>, String> {
    if paths.len() > MAX_ATTACHMENTS {
        return Err(format!(
            "You can attach up to {MAX_ATTACHMENTS} files per report."
        ));
    }

    let mut validated = Vec::with_capacity(paths.len());
    let mut total_bytes: u64 = 0;

    for raw in paths {
        let trimmed = raw.trim();
        if trimmed.is_empty() {
            continue;
        }
        let path = PathBuf::from(trimmed);
        let sym_meta = fs::symlink_metadata(&path)
            .map_err(|_| format!("Attachment could not be accessed: {trimmed}"))?;
        if sym_meta.file_type().is_symlink() {
            return Err("Symbolic links cannot be attached to bug reports.".into());
        }
        if !sym_meta.is_file() {
            return Err(format!("Attachment is not a regular file: {trimmed}"));
        }

        let ext = extension_lower(&path);
        if !ALLOWED_EXTENSIONS.contains(&ext.as_str()) {
            return Err(format!(
                "Unsupported attachment type (.{ext}). Allowed: PNG, JPG, WebP, GIF, TXT, LOG, JSON, MD."
            ));
        }

        let size = sym_meta.len();
        if size > MAX_FILE_BYTES {
            let name = path
                .file_name()
                .and_then(|n| n.to_str())
                .unwrap_or("attachment");
            return Err(format!("{name} exceeds the 3 MB per-file limit."));
        }
        total_bytes = total_bytes.saturating_add(size);
        if total_bytes > MAX_TOTAL_BYTES {
            return Err("Total attachment size exceeds the 8 MB limit.".into());
        }

        let name = path
            .file_name()
            .and_then(|n| n.to_str())
            .unwrap_or("attachment.bin")
            .to_owned();
        validated.push((path, name, size));
    }

    Ok(validated)
}

fn bug_report_endpoint() -> String {
    std::env::var("JANECONVERTER_BUG_REPORT_URL")
        .ok()
        .map(|s| s.trim().to_owned())
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| DEFAULT_BUG_REPORT_ENDPOINT.to_owned())
}

fn read_native_log_tail(max_lines: usize) -> String {
    let path = native_log::log_path();
    let Ok(content) = fs::read_to_string(&path) else {
        return String::new();
    };
    let lines: Vec<&str> = content.lines().collect();
    let start = lines.len().saturating_sub(max_lines);
    redact_sensitive_text(&lines[start..].join("\n"))
}

#[tauri::command]
pub async fn choose_bug_report_attachments() -> Vec<BugReportAttachmentInfo> {
    tauri::async_runtime::spawn_blocking(|| {
        FileDialog::new()
            .set_title("Attach screenshots or logs")
            .add_filter("Images & Logs", ALLOWED_EXTENSIONS)
            .pick_files()
            .map(|paths| {
                paths
                    .into_iter()
                    .filter_map(|path| {
                        let meta = fs::symlink_metadata(&path).ok()?;
                        if meta.file_type().is_symlink() || !meta.is_file() {
                            return None;
                        }
                        let name = path.file_name()?.to_str()?.to_owned();
                        Some(BugReportAttachmentInfo {
                            path: path.display().to_string(),
                            name,
                            size_bytes: meta.len(),
                        })
                    })
                    .take(MAX_ATTACHMENTS)
                    .collect()
            })
            .unwrap_or_default()
    })
    .await
    .unwrap_or_default()
}

#[tauri::command]
pub async fn collect_bug_report_diagnostics() -> Result<BugReportDiagnostics, String> {
    tauri::async_runtime::spawn_blocking(|| {
        let python = paths::find_python();
        let packaged = paths::packaged_engine(&python);
        let platform = format!("{}-{}", std::env::consts::OS, std::env::consts::ARCH);
        let self_check_report = redact_sensitive_text(&native_log::self_check_report());
        let native_log_tail = read_native_log_tail(100);

        BugReportDiagnostics {
            app_version: env!("CARGO_PKG_VERSION").to_owned(),
            build_commit: BUILD_COMMIT.to_owned(),
            platform,
            packaged,
            self_check_report,
            native_log_tail,
        }
    })
    .await
    .map_err(|error| format!("Could not collect diagnostics: {error}"))
}

#[tauri::command]
pub async fn submit_bug_report(request: BugReportSubmission) -> Result<BugReportReceipt, String> {
    let title = request.title.trim().to_owned();
    if title.len() < 3 || title.len() > 140 {
        return Err("Summary must be between 3 and 140 characters.".into());
    }
    let category = request.category.trim().to_ascii_lowercase();
    if !ALLOWED_CATEGORIES.contains(&category.as_str()) {
        return Err("Choose a valid bug category.".into());
    }
    let description = request.description.trim().to_owned();
    if description.len() < 5 || description.len() > 8000 {
        return Err("Description must be between 5 and 8000 characters.".into());
    }
    let reporter = request
        .reporter
        .as_deref()
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(|s| s.chars().take(60).collect::<String>())
        .unwrap_or_else(|| "Anonymous".to_owned());

    let diagnostics = request.diagnostics.and_then(|raw| {
        let redacted = redact_sensitive_text(raw.trim());
        if redacted.is_empty() {
            None
        } else if redacted.len() > MAX_DIAGNOSTICS_BYTES {
            Some(redacted.chars().take(MAX_DIAGNOSTICS_BYTES).collect())
        } else {
            Some(redacted)
        }
    });

    let attachments = validate_attachments(&request.attachment_paths)?;
    let app_version = env!("CARGO_PKG_VERSION");
    let platform = format!("{}-{}", std::env::consts::OS, std::env::consts::ARCH);
    let endpoint = bug_report_endpoint();

    let mut form = Form::new()
        .text("title", title)
        .text("category", category)
        .text("description", description)
        .text("reporter", reporter)
        .text("appVersion", app_version.to_owned())
        .text("buildCommit", BUILD_COMMIT.to_owned())
        .text("platform", platform);

    if let Some(diag) = diagnostics {
        form = form.text("diagnostics", diag);
    }

    for (path, name, _) in attachments {
        let bytes = fs::read(&path)
            .map_err(|error| format!("Could not read attachment {name}: {error}"))?;
        let part = Part::bytes(bytes).file_name(name);
        form = form.part("attachments", part);
    }

    let client = reqwest::Client::builder()
        .timeout(Duration::from_secs(30))
        .user_agent(format!("JaneConverter/{app_version}"))
        .build()
        .map_err(|error| format!("Could not initialize network client: {error}"))?;

    let response = client
        .post(&endpoint)
        .multipart(form)
        .send()
        .await
        .map_err(|error| {
            if error.is_timeout() {
                "The bug report service timed out. Please try again.".to_owned()
            } else {
                format!("Could not reach the bug report service: {error}")
            }
        })?;

    let status = response.status();
    let body_text = response
        .text()
        .await
        .map_err(|error| format!("Could not read bug report response: {error}"))?;

    if !status.is_success() {
        let friendly = serde_json::from_str::<WorkerErrorResponse>(&body_text)
            .ok()
            .and_then(|e| e.error)
            .filter(|s| !s.trim().is_empty())
            .unwrap_or_else(|| format!("Server returned HTTP {}.", status.as_u16()));
        return Err(friendly);
    }

    let parsed = serde_json::from_str::<WorkerSuccessResponse>(&body_text)
        .map_err(|error| format!("Unexpected response from bug report service: {error}"))?;

    Ok(BugReportReceipt {
        report_id: parsed.report_id,
        issue_number: parsed.issue_number,
        issue_url: parsed.issue_url,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{SystemTime, UNIX_EPOCH};

    #[test]
    fn redact_masks_windows_macos_and_linux_usernames() {
        let raw = "C:\\Users\\JaneCerys\\AppData\\Local\\file.txt\nC:/Users/Alice/Desktop/a.png\n/Users/kotomi/Music/track.flac\n/home/bob/videos/out.mp4";
        let redacted = redact_sensitive_text(raw);
        assert!(!redacted.contains("JaneCerys"));
        assert!(!redacted.contains("Alice"));
        assert!(!redacted.contains("kotomi"));
        assert!(!redacted.contains("bob"));
        assert!(redacted.contains("C:\\Users\\<redacted>\\AppData\\Local\\file.txt"));
        assert!(redacted.contains("C:/Users/<redacted>/Desktop/a.png"));
        assert!(redacted.contains("/Users/<redacted>/Music/track.flac"));
        assert!(redacted.contains("/home/<redacted>/videos/out.mp4"));
    }

    #[test]
    fn redact_masks_sensitive_query_params_and_preserves_harmless_ones() {
        let raw =
            "https://cdn.example.com/v?id=42&token=supersecret&sig=abc123&quality=hd&api_key=xyz";
        let redacted = redact_sensitive_text(raw);
        assert!(redacted.contains("id=42"));
        assert!(redacted.contains("quality=hd"));
        assert!(!redacted.contains("supersecret"));
        assert!(!redacted.contains("abc123"));
        assert!(!redacted.contains("xyz"));
        assert!(redacted.contains("token=<redacted>"));
        assert!(redacted.contains("sig=<redacted>"));
        assert!(redacted.contains("api_key=<redacted>"));
    }

    #[test]
    fn validate_attachments_accepts_valid_files_and_rejects_bad_extensions() {
        let stamp = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let dir = std::env::temp_dir().join(format!("jc_bug_test_{stamp}"));
        fs::create_dir_all(&dir).unwrap();
        let ok_file = dir.join("note.txt");
        let bad_file = dir.join("script.exe");
        fs::write(&ok_file, b"hello").unwrap();
        fs::write(&bad_file, b"nope").unwrap();

        let ok = validate_attachments(&[ok_file.display().to_string()]);
        assert!(ok.is_ok());
        assert_eq!(ok.unwrap().len(), 1);

        let bad = validate_attachments(&[bad_file.display().to_string()]);
        assert!(bad.is_err());

        let too_many: Vec<String> = (0..6).map(|_| ok_file.display().to_string()).collect();
        assert!(validate_attachments(&too_many).is_err());

        let _ = fs::remove_dir_all(&dir);
    }
}
