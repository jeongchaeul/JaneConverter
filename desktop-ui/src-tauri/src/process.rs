use crate::model::{
    ConversionRequest, ConverterEvent, FacebookPhotoManifest, PlaylistCatalog, PlaylistItem,
    SocialPhotoManifest,
};
use crate::paths::{find_python, packaged_engine, prepare_command, project_root};
use std::io::{BufRead, BufReader, Read, Write};
use std::path::PathBuf;
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::sync::Mutex;
use std::thread;
use std::time::{Duration, Instant};
use tauri::Emitter;

pub type FacebookRefreshHandler =
    Arc<dyn Fn(&str, &str) -> Result<Vec<String>, String> + Send + Sync>;

const FACEBOOK_REFRESH_PREFIX: &str = "__JANE_FB_REFRESH__";

fn parse_facebook_refresh_request(line: &str) -> Option<(String, String)> {
    let request = line.strip_prefix(FACEBOOK_REFRESH_PREFIX)?;
    let (request_id, photo_id) = request.split_once('\t')?;
    if request_id.len() != 32
        || !request_id.bytes().all(|byte| byte.is_ascii_hexdigit())
        || !(5..=30).contains(&photo_id.len())
        || !photo_id.bytes().all(|byte| byte.is_ascii_digit())
    {
        return None;
    }
    Some((request_id.to_owned(), photo_id.to_owned()))
}

pub fn progress_from_line(line: &str) -> Option<f32> {
    let start = line.find('[')?;
    let end = line[start + 1..].find('%')? + start + 1;
    line[start + 1..end]
        .trim()
        .parse::<f32>()
        .ok()
        .map(|value| (value / 100.0).clamp(0.0, 1.0))
}

fn should_emit_progress(
    last_emit: Option<Instant>,
    now: Instant,
    progress: Option<f32>,
    min_interval: Duration,
) -> bool {
    if progress.is_some_and(|value| value >= 1.0) {
        return true;
    }
    match last_emit {
        None => true,
        Some(last) => now.saturating_duration_since(last) >= min_interval,
    }
}

#[cfg(target_os = "windows")]
fn flash_windows_taskbar(window: &tauri::WebviewWindow) {
    #[repr(C)]
    struct FlashwInfo {
        cb_size: u32,
        hwnd: isize,
        dw_flags: u32,
        u_count: u32,
        dw_timeout: u32,
    }
    extern "system" {
        fn FlashWindowEx(pfwi: *const FlashwInfo) -> i32;
        fn GetForegroundWindow() -> isize;
    }
    const FLASHW_ALL: u32 = 0x0000_0003;
    const FLASHW_TIMERNOFG: u32 = 0x0000_000C;

    if let Ok(hwnd) = window.hwnd() {
        let raw_hwnd = hwnd.0 as isize;
        if raw_hwnd != 0 {
            // SAFETY: FlashWindowEx and GetForegroundWindow are standard Win32 user32 functions;
            // raw_hwnd is a valid top-level window handle owned by Tauri.
            unsafe {
                let is_foreground = GetForegroundWindow() == raw_hwnd;
                let info = FlashwInfo {
                    cb_size: std::mem::size_of::<FlashwInfo>() as u32,
                    hwnd: raw_hwnd,
                    dw_flags: if is_foreground {
                        FLASHW_ALL
                    } else {
                        FLASHW_ALL | FLASHW_TIMERNOFG
                    },
                    u_count: if is_foreground { 3 } else { u32::MAX },
                    dw_timeout: 0,
                };
                let _ = FlashWindowEx(&info);
            }
        }
    }
}

#[cfg(target_os = "windows")]
mod win_job {
    use std::os::windows::io::{AsRawHandle, RawHandle};
    use std::sync::OnceLock;

    #[repr(C)]
    struct IoCounters {
        read_operation_count: u64,
        write_operation_count: u64,
        other_operation_count: u64,
        read_transfer_count: u64,
        write_transfer_count: u64,
        other_transfer_count: u64,
    }

    #[repr(C)]
    struct JobobjectBasicLimitInformation {
        per_process_user_time_limit: i64,
        per_job_user_time_limit: i64,
        limit_flags: u32,
        minimum_working_set_size: usize,
        maximum_working_set_size: usize,
        active_process_limit: u32,
        affinity: usize,
        priority_class: u32,
        scheduling_class: u32,
    }

    #[repr(C)]
    struct JobobjectExtendedLimitInformation {
        basic_limit_information: JobobjectBasicLimitInformation,
        io_info: IoCounters,
        process_memory_limit: usize,
        job_memory_limit: usize,
        peak_process_memory_used: usize,
        peak_job_memory_used: usize,
    }

    const JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE: u32 = 0x0000_2000;
    const JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS: i32 = 9;

    extern "system" {
        fn CreateJobObjectW(
            lp_job_attributes: *mut std::ffi::c_void,
            lp_name: *const u16,
        ) -> RawHandle;
        fn SetInformationJobObject(
            h_job: RawHandle,
            job_object_info_class: i32,
            lp_job_object_info: *const std::ffi::c_void,
            cb_job_object_info_length: u32,
        ) -> i32;
        fn AssignProcessToJobObject(h_job: RawHandle, h_process: RawHandle) -> i32;
        fn CloseHandle(h_object: RawHandle) -> i32;
    }

    struct JobHandle(RawHandle);
    unsafe impl Send for JobHandle {}
    unsafe impl Sync for JobHandle {}

    impl Drop for JobHandle {
        fn drop(&mut self) {
            if !self.0.is_null() {
                unsafe {
                    let _ = CloseHandle(self.0);
                }
            }
        }
    }

    fn get_global_job() -> Option<RawHandle> {
        static GLOBAL_JOB: OnceLock<Option<JobHandle>> = OnceLock::new();
        GLOBAL_JOB
            .get_or_init(|| unsafe {
                let job = CreateJobObjectW(std::ptr::null_mut(), std::ptr::null());
                if job.is_null() {
                    return None;
                }
                let mut info: JobobjectExtendedLimitInformation = std::mem::zeroed();
                info.basic_limit_information.limit_flags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
                let ret = SetInformationJobObject(
                    job,
                    JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
                    &info as *const _ as *const std::ffi::c_void,
                    std::mem::size_of::<JobobjectExtendedLimitInformation>() as u32,
                );
                if ret == 0 {
                    let _ = CloseHandle(job);
                    return None;
                }
                Some(JobHandle(job))
            })
            .as_ref()
            .map(|jh| jh.0)
    }

    pub fn assign_child_to_job(child: &std::process::Child) {
        if let Some(job) = get_global_job() {
            unsafe {
                let handle = child.as_raw_handle();
                let _ = AssignProcessToJobObject(job, handle);
            }
        }
    }
}

pub fn register_child_process(child: &std::process::Child) {
    #[cfg(target_os = "windows")]
    {
        win_job::assign_child_to_job(child);
    }
    #[cfg(not(target_os = "windows"))]
    {
        let _ = child;
    }
}

pub fn notify_user_attention(app: &tauri::AppHandle) {
    use tauri::Manager;
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.request_user_attention(Some(tauri::UserAttentionType::Critical));
        #[cfg(target_os = "windows")]
        flash_windows_taskbar(&window);
    }
}

pub fn emit_event(app: &tauri::AppHandle, event: ConverterEvent) {
    let should_notify = matches!(event.kind.as_str(), "finished" | "failed" | "partial");
    let _ = app.emit("converter-event", event);
    if should_notify {
        notify_user_attention(app);
    }
}

fn failure_detail_from_line(line: &str) -> Option<String> {
    let (label, detail) = line.trim().split_once(':')?;
    let label = label.trim();
    let detail = detail.trim();
    if detail.is_empty()
        || !(label.ends_with("Error")
            || label.ends_with("Exception")
            || label.eq_ignore_ascii_case("error"))
    {
        return None;
    }
    Some(detail.chars().take(500).collect())
}

fn partial_summary_from_line(line: &str) -> Option<String> {
    let trimmed = line.trim();
    if let Some(rest) = trimmed.strip_prefix("PARTIAL_COMPLETION:") {
        let text = rest.trim();
        if !text.is_empty() {
            return Some(text.to_owned());
        }
    }
    if let Some(rest) = trimmed.strip_prefix("[*] Partial completion:") {
        let text = rest.trim();
        if !text.is_empty() {
            return Some(text.to_owned());
        }
    }
    None
}

fn has_converted_media_files(path: &std::path::Path) -> bool {
    if path.is_file() {
        return true;
    }
    if !path.is_dir() {
        return false;
    }
    if let Ok(entries) = std::fs::read_dir(path) {
        for entry in entries.flatten() {
            let p = entry.path();
            if p.is_file() {
                if let Some(name) = p.file_name().and_then(|s| s.to_str()) {
                    if name.eq_ignore_ascii_case("cover.jpg")
                        || name.eq_ignore_ascii_case("folder.jpg")
                    {
                        continue;
                    }
                }
                if crate::library::library_file_extension(&p)
                    && !crate::library::is_metadata_path(&p)
                {
                    return true;
                }
            }
        }
    }
    false
}

fn exported_path_from_line(line: &str) -> Option<String> {
    let trimmed = line.trim();
    let raw = trimmed
        .strip_prefix("DONE! Exported:")
        .or_else(|| trimmed.strip_prefix("Export Directory:"))
        .or_else(|| trimmed.strip_prefix("Target Directory:"))?
        .trim();
    if raw.is_empty() {
        return None;
    }
    Some(raw.to_owned())
}

#[allow(clippy::too_many_arguments)]
pub fn forward_output<R: Read + Send + 'static>(
    reader: R,
    app: tauri::AppHandle,
    job_id: String,
    failure_detail: Option<Arc<Mutex<Option<String>>>>,
    exported_output: Option<Arc<Mutex<Option<String>>>>,
    partial_summary: Option<Arc<Mutex<Option<String>>>>,
    facebook_stdin: Option<Arc<Mutex<ChildStdin>>>,
    facebook_refresh: Option<FacebookRefreshHandler>,
) -> thread::JoinHandle<()> {
    thread::spawn(move || {
        let mut buf_reader = BufReader::new(reader);
        let mut line_buf = Vec::new();
        const MAX_LINE_BYTES: usize = 64 * 1024;
        const PROGRESS_THROTTLE: Duration = Duration::from_millis(120);
        let mut last_progress_emit: Option<Instant> = None;

        loop {
            line_buf.clear();
            match buf_reader
                .by_ref()
                .take((MAX_LINE_BYTES + 1) as u64)
                .read_until(b'\n', &mut line_buf)
            {
                Ok(0) => break,
                Ok(_) => {
                    let hit_newline = line_buf.last() == Some(&b'\n');
                    if !hit_newline && line_buf.len() > MAX_LINE_BYTES {
                        // Drain remainder of an oversized line without allocating.
                        let mut discard = [0u8; 4096];
                        loop {
                            match buf_reader.read(&mut discard) {
                                Ok(0) => break,
                                Ok(n) => {
                                    if discard[..n].contains(&b'\n') {
                                        break;
                                    }
                                }
                                Err(ref err) if err.kind() == std::io::ErrorKind::Interrupted => {
                                    continue
                                }
                                Err(_) => break,
                            }
                        }
                    }
                    while line_buf.last() == Some(&b'\n') || line_buf.last() == Some(&b'\r') {
                        line_buf.pop();
                    }
                    if line_buf.is_empty() {
                        continue;
                    }
                    if line_buf.len() > MAX_LINE_BYTES {
                        line_buf.truncate(MAX_LINE_BYTES);
                    }
                    line_buf.retain(|&b| b != 0);
                    if line_buf.is_empty() {
                        continue;
                    }
                }
                Err(ref err) if err.kind() == std::io::ErrorKind::Interrupted => continue,
                Err(_) => break,
            }

            let message = String::from_utf8_lossy(&line_buf).trim().to_owned();
            if message.is_empty() {
                continue;
            }
            if message.starts_with(FACEBOOK_REFRESH_PREFIX) {
                if let (Some((request_id, photo_id)), Some(stdin), Some(refresh)) = (
                    parse_facebook_refresh_request(&message),
                    facebook_stdin.as_ref(),
                    facebook_refresh.as_ref(),
                ) {
                    let urls = refresh(&request_id, &photo_id).unwrap_or_default();
                    if let Ok(mut input) = stdin.lock() {
                        let response = serde_json::json!({
                            "requestId": request_id,
                            "urls": urls.into_iter().take(4).collect::<Vec<_>>(),
                        });
                        if serde_json::to_writer(&mut *input, &response).is_ok() {
                            let _ = input.write_all(b"\n");
                            let _ = input.flush();
                        }
                    }
                    emit_event(
                        &app,
                        ConverterEvent {
                            job_id: job_id.clone(),
                            kind: "log".into(),
                            message: "Refreshing an expired Facebook photo rendition in the active guest session.".into(),
                            progress: None,
                            output: None,
                        },
                    );
                }
                continue;
            }
            if let Some(detail) = failure_detail_from_line(&message) {
                if let Some(failure_detail) = &failure_detail {
                    if let Ok(mut current) = failure_detail.lock() {
                        *current = Some(detail);
                    }
                }
            }
            if let Some(exported) = exported_path_from_line(&message) {
                if let Some(exported_output) = &exported_output {
                    if let Ok(mut current) = exported_output.lock() {
                        *current = Some(exported);
                    }
                }
            }
            if let Some(partial) = partial_summary_from_line(&message) {
                if let Some(partial_summary) = &partial_summary {
                    if let Ok(mut current) = partial_summary.lock() {
                        *current = Some(partial);
                    }
                }
            }

            let progress = progress_from_line(&message);
            let is_progress = message.starts_with("[download]")
                || message.contains("Downloading stream:")
                || message.starts_with("Transcoding ")
                || message.contains("Transcoding ");
            if is_progress {
                let now = Instant::now();
                if !should_emit_progress(last_progress_emit, now, progress, PROGRESS_THROTTLE) {
                    continue;
                }
                last_progress_emit = Some(now);
            }
            emit_event(
                &app,
                ConverterEvent {
                    job_id: job_id.clone(),
                    kind: if is_progress { "progress" } else { "log" }.into(),
                    message,
                    progress,
                    output: None,
                },
            );
        }
    })
}

#[cfg(target_os = "windows")]
mod win_suspend {
    use std::collections::{HashSet, VecDeque};
    use std::ffi::c_void;

    const TH32CS_SNAPPROCESS: u32 = 0x0000_0002;
    const PROCESS_SUSPEND_RESUME: u32 = 0x0800;
    const INVALID_HANDLE_VALUE: *mut c_void = -1isize as *mut c_void;

    #[repr(C)]
    struct PROCESSENTRY32W {
        dw_size: u32,
        cnt_usage: u32,
        th32_process_id: u32,
        th32_default_heap_id: usize,
        th32_module_id: u32,
        cnt_threads: u32,
        th32_parent_process_id: u32,
        pc_pri_class_base: i32,
        dw_flags: u32,
        sz_exe_file: [u16; 260],
    }

    #[link(name = "kernel32")]
    extern "system" {
        fn CreateToolhelp32Snapshot(dw_flags: u32, th32_process_id: u32) -> *mut c_void;
        fn Process32FirstW(h_snapshot: *mut c_void, lppe: *mut PROCESSENTRY32W) -> i32;
        fn Process32NextW(h_snapshot: *mut c_void, lppe: *mut PROCESSENTRY32W) -> i32;
        fn OpenProcess(
            dw_desired_access: u32,
            b_inherit_handle: i32,
            dw_process_id: u32,
        ) -> *mut c_void;
        fn CloseHandle(h_object: *mut c_void) -> i32;
    }

    #[link(name = "ntdll")]
    extern "system" {
        fn NtSuspendProcess(process_handle: *mut c_void) -> i32;
        fn NtResumeProcess(process_handle: *mut c_void) -> i32;
    }

    fn collect_process_tree(root_pid: u32) -> Vec<u32> {
        let mut relations = Vec::new();
        unsafe {
            let snapshot = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
            if snapshot != INVALID_HANDLE_VALUE && !snapshot.is_null() {
                let mut entry: PROCESSENTRY32W = std::mem::zeroed();
                entry.dw_size = std::mem::size_of::<PROCESSENTRY32W>() as u32;
                if Process32FirstW(snapshot, &mut entry) != 0 {
                    loop {
                        relations.push((entry.th32_process_id, entry.th32_parent_process_id));
                        if Process32NextW(snapshot, &mut entry) == 0 {
                            break;
                        }
                    }
                }
                CloseHandle(snapshot);
            }
        }
        let mut result = Vec::new();
        let mut seen = HashSet::new();
        let mut queue = VecDeque::new();
        seen.insert(root_pid);
        queue.push_back(root_pid);
        while let Some(pid) = queue.pop_front() {
            result.push(pid);
            for &(child_pid, parent_pid) in &relations {
                if parent_pid == pid && seen.insert(child_pid) {
                    queue.push_back(child_pid);
                }
            }
        }
        result
    }

    pub fn set_process_tree_paused(root_pid: u32, paused: bool) -> Result<(), String> {
        let mut pids = collect_process_tree(root_pid);
        if !paused {
            pids.reverse();
        }
        let mut any_succeeded = false;
        for pid in pids {
            unsafe {
                let handle = OpenProcess(PROCESS_SUSPEND_RESUME, 0, pid);
                if !handle.is_null() {
                    let status = if paused {
                        NtSuspendProcess(handle)
                    } else {
                        NtResumeProcess(handle)
                    };
                    if status >= 0 {
                        any_succeeded = true;
                    }
                    CloseHandle(handle);
                }
            }
        }
        if any_succeeded {
            Ok(())
        } else {
            Err("Could not update the conversion process state.".into())
        }
    }
}

pub fn set_child_paused(child: &mut Child, paused: bool) -> Result<(), String> {
    #[cfg(target_os = "windows")]
    {
        win_suspend::set_process_tree_paused(child.id(), paused)
    }
    #[cfg(unix)]
    {
        let process_group = format!("-{}", child.id());
        let signal = if paused { "-STOP" } else { "-CONT" };
        let status = Command::new("kill")
            .args([signal, "--", &process_group])
            .status()
            .map_err(|error| format!("Could not signal conversion process: {error}"))?;
        if status.success() {
            Ok(())
        } else {
            Err("Could not update the conversion process state.".into())
        }
    }
}

pub fn terminate_child(child: &mut Child) {
    if let Ok(Some(_)) = child.try_wait() {
        return;
    }
    let _ = set_child_paused(child, false);
    #[cfg(target_os = "windows")]
    {
        use std::os::windows::process::CommandExt;
        let pid_text = child.id().to_string();
        let mut cmd = Command::new("taskkill");
        cmd.args(["/PID", &pid_text, "/T", "/F"]);
        cmd.creation_flags(crate::paths::CREATE_NO_WINDOW);
        let _ = cmd.status();
    }
    #[cfg(unix)]
    {
        let process_group = format!("-{}", child.id());
        let _ = Command::new("kill")
            .args(["-TERM", "--", &process_group])
            .status();
        let deadline = Instant::now() + Duration::from_secs(2);
        while Instant::now() < deadline {
            if let Ok(Some(_)) = child.try_wait() {
                return;
            }
            thread::sleep(Duration::from_millis(50));
        }
        let _ = Command::new("kill")
            .args(["-KILL", "--", &process_group])
            .status();
    }
    let _ = child.kill();
    let _ = child.wait();
}

const VIDEO_CODEC_CHOICES: [&str; 8] = [
    "auto", "h264", "hevc", "av1", "vp9", "prores", "dnxhr", "ffv1",
];
const COLOR_DEPTH_CHOICES: [&str; 3] = ["auto", "8bit", "10bit"];
const HDR_MODE_CHOICES: [&str; 3] = ["auto", "preserve", "tonemap-sdr"];
const AUDIO_CHANNELS_CHOICES: [&str; 3] = ["preserve", "stereo", "mono"];
const SUBTITLE_MODE_CHOICES: [&str; 6] = ["auto", "copy", "convert", "burn", "extract", "strip"];
const ROTATE_CHOICES: [&str; 6] = ["none", "90", "180", "270", "hflip", "vflip"];
const DEINTERLACE_CHOICES: [&str; 3] = ["off", "yadif", "bwdif"];
const IMAGE_FORMAT_CHOICES: [&str; 19] = [
    "jpg", "jpeg", "jfif", "png", "webp", "bmp", "tif", "tiff", "gif", "ico", "tga", "ppm", "pgm",
    "pbm", "avif", "heic", "heif", "jxl", "pdf",
];

/// Validates a strict allowlist option for the Python CLI. Empty and `auto`
/// both mean "use the engine default" and are omitted from the command line,
/// keeping existing snapshots unchanged.
fn pro_video_option_value(
    label: &str,
    value: &str,
    allowed: &[&str],
) -> Result<Option<String>, String> {
    let normalized = value.trim().to_ascii_lowercase();
    if normalized.is_empty() || normalized == "auto" {
        return Ok(None);
    }
    if allowed.contains(&normalized.as_str()) {
        return Ok(Some(normalized));
    }
    Err(format!("Unsupported {label} value."))
}

/// Validates a strict allowlist option with an explicit default choice.
/// Empty and the default choice are omitted from the command line.
fn choice_option_value(
    label: &str,
    value: &str,
    default_choice: &str,
    allowed: &[&str],
) -> Result<Option<String>, String> {
    let normalized = value.trim().to_ascii_lowercase();
    if normalized.is_empty() || normalized == default_choice {
        return Ok(None);
    }
    if allowed.contains(&normalized.as_str()) {
        return Ok(Some(normalized));
    }
    Err(format!("Unsupported {label} value."))
}

fn audio_tracks_option_value(value: &str) -> Result<Option<String>, String> {
    let normalized = value.trim().to_ascii_lowercase();
    if normalized.is_empty() || normalized == "default" {
        return Ok(None);
    }
    if normalized == "all" {
        return Ok(Some(normalized));
    }
    let parts: Vec<&str> = normalized.split(',').collect();
    if parts.is_empty()
        || parts
            .iter()
            .any(|part| part.is_empty() || !part.bytes().all(|byte| byte.is_ascii_digit()))
    {
        return Err("Unsupported audio_tracks value.".into());
    }
    Ok(Some(normalized))
}

fn fps_option_value(value: &str) -> Result<Option<String>, String> {
    let trimmed = value.trim();
    if trimmed.is_empty() {
        return Ok(None);
    }
    if trimmed.starts_with('-') {
        return Err("Unsupported fps value.".into());
    }
    let parsed: f64 = trimmed
        .parse()
        .map_err(|_| "Unsupported fps value.".to_string())?;
    if !parsed.is_finite() || parsed <= 0.0 {
        return Err("Unsupported fps value.".into());
    }
    Ok(Some(trimmed.to_owned()))
}

fn crop_option_value(value: &str) -> Result<Option<String>, String> {
    let normalized = value.trim().to_ascii_lowercase();
    if normalized.is_empty() {
        return Ok(None);
    }
    if normalized == "auto" {
        return Ok(Some(normalized));
    }
    if normalized.starts_with('-') {
        return Err("Unsupported crop value.".into());
    }
    let parts: Vec<&str> = normalized.split(':').collect();
    if parts.len() != 4
        || parts
            .iter()
            .any(|part| part.is_empty() || !part.bytes().all(|byte| byte.is_ascii_digit()))
    {
        return Err("Unsupported crop value.".into());
    }
    let width: u32 = parts[0]
        .parse()
        .map_err(|_| "Unsupported crop value.".to_string())?;
    let height: u32 = parts[1]
        .parse()
        .map_err(|_| "Unsupported crop value.".to_string())?;
    if width == 0 || height == 0 {
        return Err("Unsupported crop value.".into());
    }
    Ok(Some(normalized))
}

fn image_resize_option_value(value: &str) -> Result<Option<String>, String> {
    let trimmed = value.trim();
    if trimmed.is_empty() {
        return Ok(None);
    }
    if trimmed.starts_with('-') {
        return Err("Unsupported image_resize value.".into());
    }
    let mut segments = trimmed.split(':');
    let dims = segments.next().unwrap_or_default();
    let mode = segments.next();
    if segments.next().is_some() {
        return Err("Unsupported image_resize value.".into());
    }
    let mode = match mode.map(|value| value.to_ascii_lowercase()) {
        None => None,
        Some(mode) if matches!(mode.as_str(), "fit" | "fill" | "exact") => Some(mode),
        Some(_) => return Err("Unsupported image_resize value.".into()),
    };
    let dim_parts: Vec<&str> = dims.split(['x', 'X']).collect();
    if dim_parts.len() != 2
        || dim_parts
            .iter()
            .any(|part| part.is_empty() || !part.bytes().all(|byte| byte.is_ascii_digit()))
    {
        return Err("Unsupported image_resize value.".into());
    }
    let width: u32 = dim_parts[0]
        .parse()
        .map_err(|_| "Unsupported image_resize value.".to_string())?;
    let height: u32 = dim_parts[1]
        .parse()
        .map_err(|_| "Unsupported image_resize value.".to_string())?;
    if width == 0 || height == 0 {
        return Err("Unsupported image_resize value.".into());
    }
    Ok(Some(match mode {
        Some(mode) => format!("{width}x{height}:{mode}"),
        None => format!("{width}x{height}"),
    }))
}

pub fn build_conversion_args_with_capture(
    request: &ConversionRequest,
    browser: Option<String>,
    browser_media_path: Option<PathBuf>,
    has_facebook_manifest: bool,
) -> Result<Vec<String>, String> {
    if request.source.trim().is_empty() && browser_media_path.is_none() {
        return Err("Paste a media URL or choose a local file first.".into());
    }
    if request.source.trim().starts_with('-') {
        return Err("Source URL or path cannot begin with '-'.".into());
    }
    if request.output_dir.trim().is_empty() {
        return Err("Choose an export folder first.".into());
    }
    if ![0, 44100, 48000, 96000, 192000].contains(&request.sample_rate) {
        return Err("Unsupported sample rate.".into());
    }
    for (label, value) in [
        ("output folder", request.output_dir.trim()),
        ("format", request.format.trim()),
        ("bitrate", request.bitrate.trim()),
        ("resolution", request.resolution.trim()),
        ("category", request.category.trim()),
    ] {
        if value.starts_with('-') {
            return Err(format!("Unsupported {label} value."));
        }
    }
    let engine = find_python();
    let mut args = Vec::new();
    if !packaged_engine(&engine) {
        args.extend(["run".into(), "--locked".into(), "janeconverter".into()]);
    }
    args.extend([
        "--source".into(),
        request.source.trim().into(),
        "--format".into(),
        request.format.trim().into(),
        "--output".into(),
        request.output_dir.trim().into(),
        "--bitrate".into(),
        request.bitrate.trim().into(),
    ]);
    args.extend([
        "--sample-rate".into(),
        if request.sample_rate == 0 {
            "original".into()
        } else {
            request.sample_rate.to_string()
        },
    ]);
    args.extend([
        "--resolution".into(),
        request.resolution.trim().into(),
        "--category".into(),
        request.category.trim().into(),
        "--retries".into(),
        request.retries.min(5).to_string(),
        "--no-update".into(),
    ]);
    if let Some(ref a_br) = request.audio_bitrate {
        let trimmed = a_br.trim();
        if trimmed.starts_with('-') {
            return Err("Unsupported audio_bitrate value.".into());
        }
        if !trimmed.is_empty() {
            args.extend(["--audio-bitrate".into(), trimmed.into()]);
        }
    }
    for (flag, label, raw, allowed) in [
        (
            "--video-codec",
            "video_codec",
            request.video_codec.as_deref(),
            &VIDEO_CODEC_CHOICES[..],
        ),
        (
            "--color-depth",
            "color_depth",
            request.color_depth.as_deref(),
            &COLOR_DEPTH_CHOICES[..],
        ),
        (
            "--hdr-mode",
            "hdr_mode",
            request.hdr_mode.as_deref(),
            &HDR_MODE_CHOICES[..],
        ),
        (
            "--subtitle-mode",
            "subtitle_mode",
            request.subtitle_mode.as_deref(),
            &SUBTITLE_MODE_CHOICES[..],
        ),
    ] {
        if let Some(value) = raw {
            if let Some(normalized) = pro_video_option_value(label, value, allowed)? {
                args.extend([flag.into(), normalized]);
            }
        }
    }
    if let Some(value) = request.audio_tracks.as_deref() {
        if let Some(normalized) = audio_tracks_option_value(value)? {
            args.extend(["--audio-tracks".into(), normalized]);
        }
    }
    if let Some(value) = request.audio_channels.as_deref() {
        if let Some(normalized) = choice_option_value(
            "audio_channels",
            value,
            "preserve",
            &AUDIO_CHANNELS_CHOICES[..],
        )? {
            args.extend(["--audio-channels".into(), normalized]);
        }
    }
    if let Some(value) = request.fps.as_deref() {
        if let Some(normalized) = fps_option_value(value)? {
            args.extend(["--fps".into(), normalized]);
        }
    }
    if let Some(value) = request.rotate.as_deref() {
        if let Some(normalized) = choice_option_value("rotate", value, "none", &ROTATE_CHOICES[..])?
        {
            args.extend(["--rotate".into(), normalized]);
        }
    }
    if let Some(value) = request.deinterlace.as_deref() {
        if let Some(normalized) =
            choice_option_value("deinterlace", value, "off", &DEINTERLACE_CHOICES[..])?
        {
            args.extend(["--deinterlace".into(), normalized]);
        }
    }
    if let Some(value) = request.crop.as_deref() {
        if let Some(normalized) = crop_option_value(value)? {
            args.extend(["--crop".into(), normalized]);
        }
    }
    if request.image_lossless {
        let format_lower = request.format.trim().to_ascii_lowercase();
        if request.category.trim() == "Image"
            || IMAGE_FORMAT_CHOICES.contains(&format_lower.as_str())
        {
            args.push("--image-lossless".into());
        }
    }
    if let Some(value) = request.image_resize.as_deref() {
        if let Some(normalized) = image_resize_option_value(value)? {
            args.extend(["--image-resize".into(), normalized]);
        }
    }
    if request.strip_metadata {
        args.push("--strip-metadata".into());
    }
    if !request.use_gpu {
        args.push("--no-gpu".into());
    }
    if !request.save_cover {
        args.push("--no-cover-art".into());
    }
    if !request.save_metadata {
        args.push("--no-metadata".into());
    }
    if request.normalize {
        args.push("--normalize".into());
    }
    if request.reconstruct_frequency_loss {
        args.push("--reconstruct-frequency-loss".into());
    }
    if request.allow_png_fallback && request.format == "source" && request.category == "Image" {
        args.push("--allow-lossless-png-recovery".into());
    }
    if request.archival_fallback {
        args.push("--archival-fallback".into());
    }
    let explicit_browser = browser.or_else(|| request.browser_session.clone());
    let browser_enabled = request.read_browser_cookies
        || explicit_browser
            .as_ref()
            .is_some_and(|b| !b.trim().is_empty() && b.trim().to_lowercase() != "none");

    if browser_enabled {
        let selected_browser = explicit_browser
            .filter(|value| !value.trim().is_empty() && value.trim().to_lowercase() != "none")
            .unwrap_or_else(|| "auto".into());
        args.extend([
            "--browser-session".into(),
            normalize_browser_session_arg(&selected_browser)?,
            "--browser-cookies".into(),
        ]);
    } else {
        args.push("--no-browser-cookies".into());
    }
    if let Some(path) = browser_media_path {
        if !path.is_file() {
            return Err(
                "The browser capture file is no longer available. Capture the media again.".into(),
            );
        }
        args.extend(["--browser-media-path".into(), path.display().to_string()]);
    }
    if has_facebook_manifest {
        args.push("--facebook-photo-manifest-stdin".into());
        if let Some(capture_id) = request.facebook_capture_id.as_ref() {
            if capture_id.trim().starts_with('-') {
                return Err("Invalid Facebook capture ID.".into());
            }
            args.extend(["--facebook-capture-id".into(), capture_id.clone()]);
        }
    }
    if request.social_capture_id.is_some() {
        args.push("--social-photo-manifest-stdin".into());
    }
    if let Some(indexes) = &request.playlist_indexes {
        if !indexes.trim().is_empty() {
            if indexes.trim().starts_with('-') {
                return Err("Playlist selection cannot begin with '-'.".into());
            }
            args.extend([
                "--playlist".into(),
                "--playlist-indexes".into(),
                indexes.trim().into(),
            ]);
        }
    }
    if let Some(start) = &request.start_time {
        if !start.trim().is_empty() {
            if start.trim().starts_with('-') {
                return Err("Start time cannot be negative.".into());
            }
            args.extend(["--start-time".into(), start.trim().into()]);
        }
    }
    if let Some(end) = &request.end_time {
        if !end.trim().is_empty() {
            if end.trim().starts_with('-') {
                return Err("End time cannot be negative.".into());
            }
            args.extend(["--end-time".into(), end.trim().into()]);
        }
    }
    if request.allow_story_extraction {
        args.push("--allow-ephemeral-stories".into());
    }
    let effective_concurrency = if let Some(workers) = request.concurrency {
        workers.clamp(1, 16)
    } else if let Some(mode) = &request.playlist_mode {
        if mode == "concurrent" {
            4
        } else {
            1
        }
    } else if request.category == "Image" {
        4
    } else {
        1
    };
    args.extend(["--concurrency".into(), effective_concurrency.to_string()]);
    Ok(args)
}

fn normalize_browser_session_arg(value: &str) -> Result<String, String> {
    let normalized = value.trim().to_ascii_lowercase();
    if matches!(
        normalized.as_str(),
        "none"
            | "auto"
            | "default"
            | "chrome"
            | "edge"
            | "firefox"
            | "brave"
            | "vivaldi"
            | "opera"
            | "chromium"
            | "safari"
    ) {
        return Ok(normalized);
    }
    Err(format!(
        "Unsupported browser session '{value}'. Choose Chrome, Edge, Firefox, Brave, Vivaldi, Opera, Chromium, Safari, or Public only."
    ))
}

pub type SharedChildStdinSlot = Arc<Mutex<Option<Arc<Mutex<ChildStdin>>>>>;

pub struct ConversionSlots {
    pub child: Arc<Mutex<Option<Arc<Mutex<Child>>>>>,
    pub cancel: Arc<Mutex<Option<Arc<AtomicBool>>>>,
    pub facebook_refresh: Option<FacebookRefreshHandler>,
    pub stdin: Option<SharedChildStdinSlot>,
}

#[allow(clippy::too_many_arguments)]
pub fn start_conversion(
    app: tauri::AppHandle,
    job_id: String,
    request: ConversionRequest,
    browser: Option<String>,
    browser_media_path: Option<PathBuf>,
    facebook_manifest: Option<FacebookPhotoManifest>,
    social_manifest: Option<SocialPhotoManifest>,
    slots: ConversionSlots,
    output: impl FnOnce(i32, bool) + Send + 'static,
) -> Result<(), String> {
    let has_facebook_manifest = facebook_manifest.is_some();
    let manifest_json = if let Some(manifest) = social_manifest.as_ref() {
        Some(serde_json::to_vec(manifest))
            .transpose()
            .map_err(|error| format!("Could not prepare the social photo list: {error}"))?
    } else {
        facebook_manifest
            .as_ref()
            .map(serde_json::to_vec)
            .transpose()
            .map_err(|error| format!("Could not prepare the Facebook photo list: {error}"))?
    };
    let args = build_conversion_args_with_capture(
        &request,
        browser,
        browser_media_path,
        has_facebook_manifest,
    )?;
    std::fs::create_dir_all(&request.output_dir)
        .map_err(|error| format!("Could not use the export folder: {error}"))?;
    let mut command = Command::new(find_python());
    command
        .args(&args)
        .current_dir(project_root())
        .env("PYTHONUNBUFFERED", "1")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    #[cfg(unix)]
    {
        use std::os::unix::process::CommandExt;
        command.process_group(0);
    }
    prepare_command(&mut command);
    if let Some(req_temp) = &request.temp_dir {
        if !req_temp.trim().is_empty() {
            let p = std::path::PathBuf::from(req_temp.trim());
            let _ = std::fs::create_dir_all(&p);
            command.env("JANECONVERTER_TEMP_DIR", p);
        }
    }
    let mut child = command
        .spawn()
        .map_err(|error| format!("Could not start the Python engine: {error}"))?;
    register_child_process(&child);
    let mut stdin_writer = child.stdin.take();
    let mut facebook_stdin = None;
    if let Some(manifest_json) = manifest_json {
        let mut input = stdin_writer.take().ok_or_else(|| {
            "The Python engine did not accept the captured photo list.".to_string()
        })?;
        if let Err(error) = input
            .write_all(&manifest_json)
            .and_then(|()| input.write_all(b"\n"))
        {
            terminate_child(&mut child);
            return Err(format!(
                "Could not pass the captured photo list to the local engine: {error}"
            ));
        }
        stdin_writer = Some(input);
    }
    let child_stdin_arc = stdin_writer.map(|s| Arc::new(Mutex::new(s)));
    if let Some(stdin_ref) = &child_stdin_arc {
        if has_facebook_manifest {
            facebook_stdin = Some(Arc::clone(stdin_ref));
        }
        if let Some(stdin_slot) = &slots.stdin {
            if let Ok(mut lock) = stdin_slot.lock() {
                *lock = Some(Arc::clone(stdin_ref));
            }
        }
    }
    let stdout = child.stdout.take();
    let stderr = child.stderr.take();
    let child = Arc::new(Mutex::new(child));
    let cancel = Arc::new(AtomicBool::new(false));
    *slots
        .child
        .lock()
        .map_err(|_| "The conversion process slot is unavailable.")? = Some(Arc::clone(&child));
    *slots
        .cancel
        .lock()
        .map_err(|_| "The cancellation slot is unavailable.")? = Some(Arc::clone(&cancel));
    let started_at = Instant::now();
    let failure_detail = Arc::new(Mutex::new(None));
    let exported_output = Arc::new(Mutex::new(None));
    let partial_summary = Arc::new(Mutex::new(None));
    let stdout_thread = stdout.map(|reader| {
        forward_output(
            reader,
            app.clone(),
            job_id.clone(),
            None,
            Some(Arc::clone(&exported_output)),
            Some(Arc::clone(&partial_summary)),
            facebook_stdin,
            slots.facebook_refresh.clone(),
        )
    });
    let stderr_thread = stderr.map(|reader| {
        forward_output(
            reader,
            app.clone(),
            job_id.clone(),
            Some(Arc::clone(&failure_detail)),
            None,
            None,
            None,
            None,
        )
    });
    emit_event(
        &app,
        ConverterEvent {
            job_id: job_id.clone(),
            kind: "started".into(),
            message: "The local conversion engine is working.".into(),
            progress: Some(0.02),
            output: None,
        },
    );
    let app_for_thread = app.clone();
    thread::spawn(move || {
        let status = loop {
            let result = child
                .lock()
                .ok()
                .and_then(|mut value| value.try_wait().ok())
                .flatten();
            if let Some(status) = result {
                break status;
            }
            thread::sleep(Duration::from_millis(80));
        };
        let elapsed_ms = started_at.elapsed().as_millis().min(u64::MAX as u128) as u64;
        let cancelled = cancel.load(Ordering::Relaxed);
        let code = status.code().unwrap_or(1);
        output(code, cancelled);
        if let Some(thread) = stdout_thread {
            let _ = thread.join();
        }
        if let Some(thread) = stderr_thread {
            let _ = thread.join();
        }
        let mut resolved_output = None;
        if !cancelled {
            if let Some(raw_path) = exported_output.lock().ok().and_then(|value| value.clone()) {
                let (record_target, display_output) =
                    crate::library::resolve_exported_output(&raw_path);
                let target_path = std::path::Path::new(&record_target);
                let has_content = has_converted_media_files(target_path);
                if has_content {
                    crate::library::record_conversion_timing(&record_target, elapsed_ms);
                }
                if target_path.exists() || !display_output.is_empty() {
                    resolved_output = Some(display_output);
                }
            }
        }
        let partial_msg = partial_summary.lock().ok().and_then(|value| value.clone());
        let failure_msg = failure_detail.lock().ok().and_then(|value| value.clone());

        let (kind, message, progress) = if cancelled {
            ("cancelled", "Conversion cancelled.".to_string(), None)
        } else if let Some(summary) = partial_msg {
            let msg = if let Some(detail) = failure_msg {
                format!("{summary} ({detail})")
            } else {
                summary
            };
            ("partial", msg, Some(1.0))
        } else if status.success() {
            (
                "finished",
                "Conversion finished. Your media is ready.".to_string(),
                Some(1.0),
            )
        } else {
            (
                "failed",
                failure_msg
                    .map(|value| format!("Conversion failed: {value}"))
                    .unwrap_or_else(|| "The Python engine reported a conversion failure. Review Console for details.".to_string()),
                None,
            )
        };
        let output_payload = if cancelled {
            exported_output.lock().ok().and_then(|value| value.clone())
        } else {
            resolved_output
        };
        emit_event(
            &app_for_thread,
            ConverterEvent {
                job_id,
                kind: kind.into(),
                message,
                progress,
                output: output_payload,
            },
        );
    });
    Ok(())
}

pub fn parse_playlist_output(output: &str) -> Result<PlaylistCatalog, String> {
    let mut title = None;
    let mut items = Vec::new();
    for line in output.lines() {
        let mut fields = line.splitn(6, '\t');
        match fields.next() {
            Some("PLAYLIST") => title = fields.next().map(str::to_owned),
            Some("ENTRY") => {
                let index = fields
                    .next()
                    .and_then(|value| value.parse().ok())
                    .ok_or("Playlist item index was invalid.")?;
                let item_title = fields.next().unwrap_or_default().to_owned();
                let artist = fields.next().unwrap_or_default().to_owned();
                let duration = fields.next().unwrap_or_default().to_owned();
                let url = fields.next().unwrap_or_default().to_owned();
                items.push(PlaylistItem {
                    index,
                    title: item_title,
                    artist,
                    duration,
                    url,
                });
            }
            _ => {}
        }
    }
    let title =
        title.ok_or_else(|| "The playlist loader returned no playlist title.".to_owned())?;
    if items.is_empty() {
        return Err("The source contained no usable tracks.".into());
    }
    Ok(PlaylistCatalog { title, items })
}

pub fn bounded_output(
    command: &mut Command,
    timeout: Duration,
    cancel: &AtomicBool,
) -> Result<std::process::Output, String> {
    if cancel.load(Ordering::Relaxed) {
        return Err("Operation cancelled.".into());
    }
    command
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    prepare_command(command);
    #[cfg(unix)]
    {
        use std::os::unix::process::CommandExt;
        command.process_group(0);
    }
    let mut child = command
        .spawn()
        .map_err(|error| format!("Could not start operation: {error}"))?;
    register_child_process(&child);
    fn drain(mut pipe: impl Read + Send + 'static) -> std::sync::mpsc::Receiver<Vec<u8>> {
        let (sender, receiver) = std::sync::mpsc::channel();
        thread::spawn(move || {
            let mut result = Vec::new();
            let mut buffer = [0u8; 8192];
            while let Ok(size) = pipe.read(&mut buffer) {
                if size == 0 {
                    break;
                }
                let keep = size.min((2 * 1024 * 1024usize).saturating_sub(result.len()));
                result.extend_from_slice(&buffer[..keep]);
            }
            let _ = sender.send(result);
        });
        receiver
    }
    let stdout_pipe = child
        .stdout
        .take()
        .ok_or_else(|| "Could not capture process standard output pipe.".to_string())?;
    let stderr_pipe = child
        .stderr
        .take()
        .ok_or_else(|| "Could not capture process standard error pipe.".to_string())?;
    let stdout = drain(stdout_pipe);
    let stderr = drain(stderr_pipe);
    let started = Instant::now();
    let status =
        loop {
            if cancel.load(Ordering::Relaxed) || started.elapsed() >= timeout {
                terminate_child(&mut child);
                let _ = stdout.recv_timeout(Duration::from_millis(100));
                let _ = stderr.recv_timeout(Duration::from_millis(100));
                return Err(if cancel.load(Ordering::Relaxed) { "Operation cancelled." } else {
                "Operation timed out. Check the connection, keep the source available, and retry."
            }.into());
            }
            match child.try_wait() {
                Ok(Some(status)) => break status,
                Ok(None) => thread::sleep(Duration::from_millis(20)),
                Err(error) => {
                    terminate_child(&mut child);
                    let _ = stdout.recv_timeout(Duration::from_millis(100));
                    let _ = stderr.recv_timeout(Duration::from_millis(100));
                    return Err(format!("Could not wait for operation: {error}"));
                }
            }
        };
    let output = (|| {
        let stdout = stdout
            .recv_timeout(Duration::from_secs(1))
            .map_err(|_| "The operation left its output stream open.")?;
        let stderr = stderr
            .recv_timeout(Duration::from_secs(1))
            .map_err(|_| "The operation left its error stream open.")?;
        Ok(std::process::Output {
            status,
            stdout,
            stderr,
        })
    })();
    if output.is_err() {
        terminate_child(&mut child);
    }
    output
}

pub fn validate_capture(
    path: &std::path::Path,
    kind: &str,
    cancel: &AtomicBool,
) -> Result<String, String> {
    let engine = find_python();
    let mut command = Command::new(&engine);
    if !packaged_engine(&engine) {
        command.args(["run", "--locked", "janeconverter"]);
    }
    command
        .arg("--validate-browser-capture")
        .arg(path)
        .args(["--capture-kind", kind]);
    command.current_dir(project_root());
    let output = bounded_output(&mut command, Duration::from_secs(40), cancel)?;
    if !output.status.success() {
        return Err("The browser returned unreadable or mismatched media. Keep the original item open and retry.".into());
    }
    let report: serde_json::Value = serde_json::from_slice(&output.stdout)
        .map_err(|_| "The media validator returned an invalid result.")?;
    report
        .get("mimeType")
        .and_then(|value| value.as_str())
        .filter(|value| {
            if kind == "stream" {
                value.contains("mpegurl") || value.contains("dash")
            } else if kind == "model" {
                value.starts_with("model/") || value.starts_with("application/")
            } else {
                value.starts_with(&format!("{kind}/"))
            }
        })
        .map(str::to_owned)
        .ok_or_else(|| "The capture does not contain the requested media kind.".into())
}

pub fn load_playlist(
    source: &str,
    browser: Option<String>,
    allow_story_extraction: bool,
    cancel: &AtomicBool,
) -> Result<PlaylistCatalog, String> {
    let trimmed = source.trim();
    if trimmed.is_empty() {
        return Err("Paste a media URL or choose a local file first.".into());
    }
    if trimmed.starts_with('-') {
        return Err("Source URL or path cannot begin with '-'.".into());
    }
    let engine = find_python();
    let mut command = Command::new(&engine);
    if !packaged_engine(&engine) {
        command.args(["run", "--locked", "janeconverter"]);
    }
    command.args(["--source", trimmed, "--list-playlist", "--no-update"]);
    if allow_story_extraction {
        command.arg("--allow-ephemeral-stories");
    }
    if let Some(browser) = browser.filter(|value| !value.trim().is_empty()) {
        let browser = normalize_browser_session_arg(&browser)?;
        command.args(["--browser-session", browser.as_str()]);
    }
    command
        .current_dir(project_root())
        .env("PYTHONUNBUFFERED", "1")
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    let output = bounded_output(&mut command, Duration::from_secs(60), cancel)?;
    if !output.status.success() {
        let detail = String::from_utf8_lossy(&output.stderr).trim().to_owned();
        return Err(if detail.is_empty() {
            "Playlist loading failed. Review Console for details.".into()
        } else {
            detail
        });
    }
    let mut catalog = parse_playlist_output(&String::from_utf8_lossy(&output.stdout))?;
    catalog.items.shrink_to_fit();
    Ok(catalog)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bounded_operations_honour_cancellation_and_deadlines() {
        #[cfg(target_os = "windows")]
        let mut command = {
            let mut c = Command::new("powershell.exe");
            c.args(["-NoProfile", "-Command", "Start-Sleep -Seconds 5"]);
            c
        };
        #[cfg(not(target_os = "windows"))]
        let mut command = {
            let mut c = Command::new("sh");
            c.args(["-c", "sleep 5"]);
            c
        };
        assert!(
            bounded_output(&mut command, Duration::from_secs(5), &AtomicBool::new(true))
                .unwrap_err()
                .contains("cancelled")
        );
        let started = Instant::now();
        assert!(bounded_output(
            &mut command,
            Duration::from_millis(100),
            &AtomicBool::new(false)
        )
        .unwrap_err()
        .contains("timed out"));
        assert!(started.elapsed() < Duration::from_secs(5));
    }

    #[test]
    fn progress_parser_is_bounded() {
        assert_eq!(progress_from_line("[105%] done"), Some(1.0));
        assert_eq!(progress_from_line("plain output"), None);
    }

    #[test]
    fn progress_throttle_allows_first_elapsed_and_completion_events() {
        let min_interval = Duration::from_millis(120);
        let start = Instant::now();

        // First progress event always emits immediately.
        assert!(should_emit_progress(None, start, Some(0.1), min_interval));
        assert!(should_emit_progress(None, start, None, min_interval));

        // Rapid progress inside the interval is throttled.
        assert!(!should_emit_progress(
            Some(start),
            start + Duration::from_millis(60),
            Some(0.2),
            min_interval
        ));
        assert!(!should_emit_progress(
            Some(start),
            start + Duration::from_millis(119),
            None,
            min_interval
        ));

        // Completion bypasses throttling immediately.
        assert!(should_emit_progress(
            Some(start),
            start + Duration::from_millis(10),
            Some(1.0),
            min_interval
        ));
        assert!(should_emit_progress(
            Some(start),
            start + Duration::from_millis(10),
            Some(1.5),
            min_interval
        ));

        // Once the interval has elapsed, ordinary progress emits again.
        assert!(should_emit_progress(
            Some(start),
            start + Duration::from_millis(120),
            Some(0.3),
            min_interval
        ));
        assert!(should_emit_progress(
            Some(start),
            start + Duration::from_millis(500),
            None,
            min_interval
        ));
    }

    #[test]
    fn facebook_refresh_protocol_accepts_only_bounded_ids() {
        assert_eq!(
            parse_facebook_refresh_request(
                "__JANE_FB_REFRESH__0123456789abcdef0123456789abcdef\t123456789"
            ),
            Some((
                "0123456789abcdef0123456789abcdef".into(),
                "123456789".into()
            ))
        );
        assert!(
            parse_facebook_refresh_request("__JANE_FB_REFRESH__not-a-request\t123456789").is_none()
        );
        assert!(parse_facebook_refresh_request(
            "__JANE_FB_REFRESH__0123456789abcdef0123456789abcdef\tbad"
        )
        .is_none());
    }

    #[test]
    fn extracts_engine_failure_without_traceback_noise() {
        assert_eq!(
            failure_detail_from_line(
                "RuntimeError: Facebook returned an unsupported image type for photo 21."
            ),
            Some("Facebook returned an unsupported image type for photo 21.".into())
        );
        assert_eq!(failure_detail_from_line("File \"cli.py\", line 279"), None);
        assert_eq!(failure_detail_from_line("[download] 86%"), None);
    }

    #[test]
    fn parses_playlist_output_with_unicode_fields() {
        let catalog = parse_playlist_output(
            "PLAYLIST\tSongs\nENTRY\t1\tBeyonce\tArtist\t03:20\thttps://example.test/1\n",
        )
        .unwrap();
        assert_eq!(catalog.title, "Songs");
        assert_eq!(catalog.items[0].duration, "03:20");
    }

    #[test]
    fn forwards_audio_bitrate_when_specified() {
        let request = ConversionRequest {
            source: "https://example.com/video.mp4".into(),
            output_dir: "out".into(),
            temp_dir: None,
            category: "Video".into(),
            format: "mp4".into(),
            bitrate: "original".into(),
            sample_rate: 48000,
            resolution: "original".into(),
            normalize: false,
            use_gpu: false,
            save_cover: true,
            save_metadata: true,
            allow_png_fallback: false,
            reconstruct_frequency_loss: false,
            retries: 2,
            playlist_indexes: None,
            read_browser_cookies: false,
            browser_session: None,
            browser_capture_path: None,
            facebook_capture_id: None,
            social_capture_id: None,
            start_time: None,
            end_time: None,
            allow_story_extraction: false,
            archival_fallback: false,
            playlist_mode: None,
            concurrency: None,
            audio_bitrate: Some("320k".into()),
            video_codec: None,
            color_depth: None,
            hdr_mode: None,
            audio_tracks: None,
            audio_channels: None,
            subtitle_mode: None,
            fps: None,
            rotate: None,
            deinterlace: None,
            crop: None,
            image_lossless: false,
            image_resize: None,
            strip_metadata: false,
        };
        let args = build_conversion_args_with_capture(&request, None, None, false).unwrap();
        let idx = args
            .iter()
            .position(|v| v == "--audio-bitrate")
            .expect("audio bitrate flag should be present");
        assert_eq!(args[idx + 1], "320k");
    }

    #[test]
    fn normalizes_display_browser_label_for_python_cli() {
        let mut request = ConversionRequest {
            source: "https://example.com/private-media".into(),
            output_dir: "out".into(),
            temp_dir: None,
            category: "Video".into(),
            format: "mp4".into(),
            bitrate: "original".into(),
            sample_rate: 48000,
            resolution: "original".into(),
            normalize: false,
            use_gpu: false,
            save_cover: true,
            save_metadata: true,
            allow_png_fallback: false,
            reconstruct_frequency_loss: false,
            retries: 2,
            playlist_indexes: None,
            read_browser_cookies: false,
            browser_session: Some("Chrome".into()),
            browser_capture_path: None,
            facebook_capture_id: None,
            social_capture_id: None,
            start_time: None,
            end_time: None,
            allow_story_extraction: false,
            archival_fallback: false,
            playlist_mode: None,
            concurrency: None,
            audio_bitrate: None,
            video_codec: None,
            color_depth: None,
            hdr_mode: None,
            audio_tracks: None,
            audio_channels: None,
            subtitle_mode: None,
            fps: None,
            rotate: None,
            deinterlace: None,
            crop: None,
            image_lossless: false,
            image_resize: None,
            strip_metadata: false,
        };
        let args = build_conversion_args_with_capture(&request, None, None, false)
            .expect("display labels should be accepted");
        let flag = args
            .iter()
            .position(|value| value == "--browser-session")
            .expect("browser session flag should be forwarded");
        assert_eq!(args[flag + 1], "chrome");
        assert!(args.contains(&"--browser-cookies".into()));
        request.category = "Image".into();
        request.format = "source".into();
        request.allow_png_fallback = true;
        let args = build_conversion_args_with_capture(&request, None, None, false).unwrap();
        assert!(args.contains(&"--allow-lossless-png-recovery".to_string()));
    }

    #[test]
    fn facebook_manifest_forwards_its_session_id_to_the_engine() {
        let request = ConversionRequest {
            source: "https://www.facebook.com/groups/42/permalink/123456/".into(),
            output_dir: "out".into(),
            temp_dir: None,
            category: "Image".into(),
            format: "source".into(),
            bitrate: "original".into(),
            sample_rate: 48000,
            resolution: "original".into(),
            normalize: false,
            use_gpu: false,
            save_cover: true,
            save_metadata: true,
            allow_png_fallback: false,
            reconstruct_frequency_loss: false,
            retries: 2,
            playlist_indexes: None,
            read_browser_cookies: false,
            browser_session: None,
            browser_capture_path: None,
            facebook_capture_id: Some("01234567-89ab-cdef-0123-456789abcdef".into()),
            social_capture_id: None,
            start_time: None,
            end_time: None,
            allow_story_extraction: false,
            archival_fallback: false,
            playlist_mode: None,
            concurrency: None,
            audio_bitrate: None,
            video_codec: None,
            color_depth: None,
            hdr_mode: None,
            audio_tracks: None,
            audio_channels: None,
            subtitle_mode: None,
            fps: None,
            rotate: None,
            deinterlace: None,
            crop: None,
            image_lossless: false,
            image_resize: None,
            strip_metadata: false,
        };
        let args = build_conversion_args_with_capture(&request, None, None, true).unwrap();

        let flag = args
            .iter()
            .position(|value| value == "--facebook-capture-id")
            .expect("the refresh callback needs the active capture id");
        assert_eq!(args[flag + 1], "01234567-89ab-cdef-0123-456789abcdef");
        assert!(args.contains(&"--facebook-photo-manifest-stdin".into()));
    }

    #[test]
    fn browser_capture_allows_empty_source_when_capture_file_exists() {
        let capture_path = std::env::temp_dir().join(format!(
            "janeconverter-capture-test-{}.webm",
            std::process::id()
        ));
        std::fs::write(&capture_path, b"captured").expect("test capture should be writable");
        let request = ConversionRequest {
            source: "".into(),
            output_dir: "out".into(),
            temp_dir: None,
            category: "Video".into(),
            format: "mp4".into(),
            bitrate: "original".into(),
            sample_rate: 48000,
            resolution: "original".into(),
            normalize: false,
            use_gpu: false,
            save_cover: true,
            save_metadata: true,
            allow_png_fallback: false,
            reconstruct_frequency_loss: false,
            retries: 2,
            playlist_indexes: None,
            read_browser_cookies: false,
            browser_session: None,
            browser_capture_path: None,
            facebook_capture_id: None,
            social_capture_id: None,
            start_time: None,
            end_time: None,
            allow_story_extraction: false,
            archival_fallback: false,
            playlist_mode: None,
            concurrency: None,
            audio_bitrate: None,
            video_codec: None,
            color_depth: None,
            hdr_mode: None,
            audio_tracks: None,
            audio_channels: None,
            subtitle_mode: None,
            fps: None,
            rotate: None,
            deinterlace: None,
            crop: None,
            image_lossless: false,
            image_resize: None,
            strip_metadata: false,
        };

        let args =
            build_conversion_args_with_capture(&request, None, Some(capture_path.clone()), false)
                .expect("a valid browser capture should satisfy source validation");
        let flag = args
            .iter()
            .position(|value| value == "--browser-media-path")
            .expect("browser capture path should be forwarded");
        assert_eq!(args[flag + 1], capture_path.display().to_string());
        let _ = std::fs::remove_file(capture_path);
    }

    #[test]
    fn public_conversion_does_not_add_browser_session_flag() {
        let request = ConversionRequest {
            source: "https://soundcloud.com/example/track".into(),
            output_dir: "out".into(),
            temp_dir: None,
            category: "Music".into(),
            format: "mp3".into(),
            bitrate: "320k".into(),
            sample_rate: 48000,
            resolution: "original".into(),
            normalize: false,
            use_gpu: false,
            save_cover: true,
            save_metadata: true,
            allow_png_fallback: false,
            reconstruct_frequency_loss: false,
            retries: 2,
            playlist_indexes: None,
            read_browser_cookies: false,
            browser_session: None,
            browser_capture_path: None,
            facebook_capture_id: None,
            social_capture_id: None,
            start_time: None,
            end_time: None,
            allow_story_extraction: false,
            archival_fallback: false,
            playlist_mode: None,
            concurrency: None,
            audio_bitrate: None,
            video_codec: None,
            color_depth: None,
            hdr_mode: None,
            audio_tracks: None,
            audio_channels: None,
            subtitle_mode: None,
            fps: None,
            rotate: None,
            deinterlace: None,
            crop: None,
            image_lossless: false,
            image_resize: None,
            strip_metadata: false,
        };
        let args = build_conversion_args_with_capture(&request, None, None, false)
            .expect("public conversion should be valid");
        assert!(!args.iter().any(|value| value == "--browser-session"));
        assert!(args.contains(&"--no-browser-cookies".into()));
    }

    #[test]
    fn conversion_forwards_trim_range_offsets() {
        let request = ConversionRequest {
            source: "https://example.com/stream.mp4".into(),
            output_dir: "out".into(),
            temp_dir: None,
            category: "Video".into(),
            format: "mp4".into(),
            bitrate: "balanced".into(),
            sample_rate: 48000,
            resolution: "1080p".into(),
            normalize: false,
            use_gpu: true,
            save_cover: false,
            save_metadata: false,
            allow_png_fallback: false,
            reconstruct_frequency_loss: false,
            retries: 2,
            playlist_indexes: None,
            read_browser_cookies: false,
            browser_session: None,
            browser_capture_path: None,
            facebook_capture_id: None,
            social_capture_id: None,
            start_time: Some("00:01:15".into()),
            end_time: Some("00:03:45".into()),
            allow_story_extraction: false,
            archival_fallback: false,
            playlist_mode: None,
            concurrency: None,
            audio_bitrate: None,
            video_codec: None,
            color_depth: None,
            hdr_mode: None,
            audio_tracks: None,
            audio_channels: None,
            subtitle_mode: None,
            fps: None,
            rotate: None,
            deinterlace: None,
            crop: None,
            image_lossless: false,
            image_resize: None,
            strip_metadata: false,
        };
        let args = build_conversion_args_with_capture(&request, None, None, false).unwrap();
        let s_pos = args
            .iter()
            .position(|a| a == "--start-time")
            .expect("start-time present");
        assert_eq!(args[s_pos + 1], "00:01:15");
        let e_pos = args
            .iter()
            .position(|a| a == "--end-time")
            .expect("end-time present");
        assert_eq!(args[e_pos + 1], "00:03:45");
    }

    #[test]
    fn read_browser_cookies_enables_auto_session_and_browser_cookies_flag() {
        let request = ConversionRequest {
            source: "https://www.facebook.com/reel/123456789".into(),
            output_dir: "out".into(),
            temp_dir: None,
            category: "Video".into(),
            format: "mp4".into(),
            bitrate: "original".into(),
            sample_rate: 48000,
            resolution: "original".into(),
            normalize: false,
            use_gpu: false,
            save_cover: true,
            save_metadata: true,
            allow_png_fallback: false,
            reconstruct_frequency_loss: false,
            retries: 2,
            playlist_indexes: None,
            read_browser_cookies: true,
            browser_session: None,
            browser_capture_path: None,
            facebook_capture_id: None,
            social_capture_id: None,
            start_time: None,
            end_time: None,
            allow_story_extraction: false,
            archival_fallback: false,
            playlist_mode: None,
            concurrency: None,
            audio_bitrate: None,
            video_codec: None,
            color_depth: None,
            hdr_mode: None,
            audio_tracks: None,
            audio_channels: None,
            subtitle_mode: None,
            fps: None,
            rotate: None,
            deinterlace: None,
            crop: None,
            image_lossless: false,
            image_resize: None,
            strip_metadata: false,
        };
        let args = build_conversion_args_with_capture(&request, None, None, false).unwrap();
        let session_pos = args
            .iter()
            .position(|a| a == "--browser-session")
            .expect("browser session present");
        assert_eq!(
            session_pos,
            args.iter().position(|a| a == "--browser-session").unwrap()
        );
        assert_eq!(args[session_pos + 1], "auto");
        assert!(args.contains(&"--browser-cookies".into()));
        assert!(!args.contains(&"--no-browser-cookies".into()));
    }

    #[test]
    fn reconstruct_frequency_loss_adds_cli_flag() {
        let mut request = ConversionRequest {
            source: "https://example.com/track.mp3".into(),
            output_dir: "out".into(),
            temp_dir: None,
            category: "Music".into(),
            format: "wav".into(),
            bitrate: "32-bit".into(),
            sample_rate: 48000,
            resolution: "original".into(),
            normalize: false,
            use_gpu: false,
            save_cover: false,
            save_metadata: false,
            allow_png_fallback: false,
            reconstruct_frequency_loss: true,
            retries: 2,
            playlist_indexes: None,
            read_browser_cookies: false,
            browser_session: None,
            browser_capture_path: None,
            facebook_capture_id: None,
            social_capture_id: None,
            start_time: None,
            end_time: None,
            allow_story_extraction: false,
            archival_fallback: false,
            playlist_mode: None,
            concurrency: None,
            audio_bitrate: None,
            video_codec: None,
            color_depth: None,
            hdr_mode: None,
            audio_tracks: None,
            audio_channels: None,
            subtitle_mode: None,
            fps: None,
            rotate: None,
            deinterlace: None,
            crop: None,
            image_lossless: false,
            image_resize: None,
            strip_metadata: false,
        };
        let args = build_conversion_args_with_capture(&request, None, None, false).unwrap();
        assert!(args.contains(&"--reconstruct-frequency-loss".into()));

        request.reconstruct_frequency_loss = false;
        let args = build_conversion_args_with_capture(&request, None, None, false).unwrap();
        assert!(!args.contains(&"--reconstruct-frequency-loss".into()));
    }

    #[test]
    fn allow_story_extraction_adds_cli_flag() {
        let mut request = ConversionRequest {
            source: "https://www.instagram.com/stories/test/123/".into(),
            output_dir: "out".into(),
            temp_dir: None,
            category: "Video".into(),
            format: "mp4".into(),
            bitrate: "original".into(),
            sample_rate: 48000,
            resolution: "original".into(),
            normalize: false,
            use_gpu: false,
            save_cover: false,
            save_metadata: false,
            allow_png_fallback: false,
            reconstruct_frequency_loss: false,
            retries: 2,
            playlist_indexes: None,
            read_browser_cookies: false,
            browser_session: None,
            browser_capture_path: None,
            facebook_capture_id: None,
            social_capture_id: None,
            start_time: None,
            end_time: None,
            allow_story_extraction: true,
            archival_fallback: false,
            playlist_mode: None,
            concurrency: None,
            audio_bitrate: None,
            video_codec: None,
            color_depth: None,
            hdr_mode: None,
            audio_tracks: None,
            audio_channels: None,
            subtitle_mode: None,
            fps: None,
            rotate: None,
            deinterlace: None,
            crop: None,
            image_lossless: false,
            image_resize: None,
            strip_metadata: false,
        };
        let args = build_conversion_args_with_capture(&request, None, None, false).unwrap();
        assert!(args.contains(&"--allow-ephemeral-stories".into()));

        request.allow_story_extraction = false;
        let args = build_conversion_args_with_capture(&request, None, None, false).unwrap();
        assert!(!args.contains(&"--allow-ephemeral-stories".into()));
    }

    #[test]
    fn archival_fallback_adds_cli_flag() {
        let mut request = ConversionRequest {
            source: "https://www.youtube.com/watch?v=dQw4w9WgXcQ".into(),
            output_dir: "out".into(),
            temp_dir: None,
            category: "Video".into(),
            format: "mp4".into(),
            bitrate: "original".into(),
            sample_rate: 48000,
            resolution: "original".into(),
            normalize: false,
            use_gpu: false,
            save_cover: false,
            save_metadata: false,
            allow_png_fallback: false,
            reconstruct_frequency_loss: false,
            retries: 2,
            playlist_indexes: None,
            read_browser_cookies: false,
            browser_session: None,
            browser_capture_path: None,
            facebook_capture_id: None,
            social_capture_id: None,
            start_time: None,
            end_time: None,
            allow_story_extraction: false,
            archival_fallback: true,
            playlist_mode: None,
            concurrency: None,
            audio_bitrate: None,
            video_codec: None,
            color_depth: None,
            hdr_mode: None,
            audio_tracks: None,
            audio_channels: None,
            subtitle_mode: None,
            fps: None,
            rotate: None,
            deinterlace: None,
            crop: None,
            image_lossless: false,
            image_resize: None,
            strip_metadata: false,
        };
        let args = build_conversion_args_with_capture(&request, None, None, false).unwrap();
        assert!(args.contains(&"--archival-fallback".into()));

        request.archival_fallback = false;
        let args = build_conversion_args_with_capture(&request, None, None, false).unwrap();
        assert!(!args.contains(&"--archival-fallback".into()));
    }

    #[test]
    fn concurrency_routing_defaults_to_linear_for_music_and_concurrent_for_images() {
        let mut request = ConversionRequest {
            source: "https://www.youtube.com/watch?v=dQw4w9WgXcQ".into(),
            output_dir: "out".into(),
            temp_dir: None,
            category: "Music".into(),
            format: "mp3".into(),
            bitrate: "320k".into(),
            sample_rate: 48000,
            resolution: "original".into(),
            normalize: false,
            use_gpu: false,
            save_cover: false,
            save_metadata: false,
            allow_png_fallback: false,
            reconstruct_frequency_loss: false,
            retries: 2,
            playlist_indexes: None,
            read_browser_cookies: false,
            browser_session: None,
            browser_capture_path: None,
            facebook_capture_id: None,
            social_capture_id: None,
            start_time: None,
            end_time: None,
            allow_story_extraction: false,
            archival_fallback: false,
            playlist_mode: None,
            concurrency: None,
            audio_bitrate: None,
            video_codec: None,
            color_depth: None,
            hdr_mode: None,
            audio_tracks: None,
            audio_channels: None,
            subtitle_mode: None,
            fps: None,
            rotate: None,
            deinterlace: None,
            crop: None,
            image_lossless: false,
            image_resize: None,
            strip_metadata: false,
        };
        // Default music category: linear concurrency 1
        let args = build_conversion_args_with_capture(&request, None, None, false).unwrap();
        let idx = args.iter().position(|a| a == "--concurrency").unwrap();
        assert_eq!(args[idx + 1], "1");

        // Explicit concurrent mode: 4
        request.playlist_mode = Some("concurrent".into());
        let args = build_conversion_args_with_capture(&request, None, None, false).unwrap();
        let idx = args.iter().position(|a| a == "--concurrency").unwrap();
        assert_eq!(args[idx + 1], "4");

        // Default image category: 4
        request.playlist_mode = None;
        request.category = "Image".into();
        let args = build_conversion_args_with_capture(&request, None, None, false).unwrap();
        let idx = args.iter().position(|a| a == "--concurrency").unwrap();
        assert_eq!(args[idx + 1], "4");

        // Explicit concurrency overrides mode
        request.concurrency = Some(8);
        let args = build_conversion_args_with_capture(&request, None, None, false).unwrap();
        let idx = args.iter().position(|a| a == "--concurrency").unwrap();
        assert_eq!(args[idx + 1], "8");
    }

    #[test]
    fn has_converted_media_files_ignores_metadata_and_covers() {
        let temp_path =
            std::env::temp_dir().join(format!("jane-media-test-{}", rand::random::<u64>()));
        std::fs::create_dir_all(&temp_path).unwrap();
        assert!(!has_converted_media_files(&temp_path));

        // Adding cover.jpg and metadata does not count as converted media
        std::fs::write(temp_path.join("cover.jpg"), b"fake_jpeg").unwrap();
        std::fs::create_dir(temp_path.join("metadata")).unwrap();
        std::fs::write(temp_path.join("metadata").join("credits.txt"), b"credits").unwrap();
        assert!(!has_converted_media_files(&temp_path));

        // Adding an actual audio file counts
        std::fs::write(temp_path.join("1. Song.mp3"), b"mp3_data").unwrap();
        assert!(has_converted_media_files(&temp_path));

        let _ = std::fs::remove_dir_all(&temp_path);
    }

    fn pro_video_request() -> ConversionRequest {
        ConversionRequest {
            source: "https://example.com/clip.mov".into(),
            output_dir: "out".into(),
            temp_dir: None,
            category: "Video".into(),
            format: "mp4".into(),
            bitrate: "high".into(),
            sample_rate: 48000,
            resolution: "original".into(),
            normalize: false,
            use_gpu: true,
            save_cover: false,
            save_metadata: false,
            allow_png_fallback: false,
            reconstruct_frequency_loss: false,
            retries: 2,
            playlist_indexes: None,
            read_browser_cookies: false,
            browser_session: None,
            browser_capture_path: None,
            facebook_capture_id: None,
            social_capture_id: None,
            start_time: None,
            end_time: None,
            allow_story_extraction: false,
            archival_fallback: false,
            playlist_mode: None,
            concurrency: None,
            audio_bitrate: None,
            video_codec: None,
            color_depth: None,
            hdr_mode: None,
            audio_tracks: None,
            audio_channels: None,
            subtitle_mode: None,
            fps: None,
            rotate: None,
            deinterlace: None,
            crop: None,
            image_lossless: false,
            image_resize: None,
            strip_metadata: false,
        }
    }

    #[test]
    fn pro_video_flags_are_emitted_when_set() {
        let mut request = pro_video_request();
        request.video_codec = Some("hevc".into());
        request.color_depth = Some("10bit".into());
        request.hdr_mode = Some("preserve".into());
        let args = build_conversion_args_with_capture(&request, None, None, false).unwrap();
        for (flag, expected) in [
            ("--video-codec", "hevc"),
            ("--color-depth", "10bit"),
            ("--hdr-mode", "preserve"),
        ] {
            let idx = args
                .iter()
                .position(|value| value == flag)
                .unwrap_or_else(|| panic!("{flag} should be present"));
            assert_eq!(args[idx + 1], expected);
        }

        // Every supported codec choice is accepted and forwarded.
        for codec in ["h264", "hevc", "av1", "vp9", "prores", "dnxhr", "ffv1"] {
            request.video_codec = Some(codec.into());
            request.color_depth = Some("8bit".into());
            request.hdr_mode = Some("tonemap-sdr".into());
            let args = build_conversion_args_with_capture(&request, None, None, false).unwrap();
            let idx = args
                .iter()
                .position(|value| value == "--video-codec")
                .expect("video codec flag");
            assert_eq!(args[idx + 1], codec);
        }
    }

    #[test]
    fn pro_video_auto_and_empty_values_are_omitted() {
        let mut request = pro_video_request();
        for value in [
            None,
            Some(String::new()),
            Some("auto".into()),
            Some(" AUTO ".into()),
        ] {
            request.video_codec = value.clone();
            request.color_depth = value.clone();
            request.hdr_mode = value;
            let args = build_conversion_args_with_capture(&request, None, None, false).unwrap();
            assert!(!args.iter().any(|value| value == "--video-codec"));
            assert!(!args.iter().any(|value| value == "--color-depth"));
            assert!(!args.iter().any(|value| value == "--hdr-mode"));
        }
    }

    #[test]
    fn pro_video_rejects_invalid_and_injected_values() {
        for bad in ["--no-gpu", "-vf", "hevc --evil", "prores_ks", "10-bit"] {
            let mut request = pro_video_request();
            request.video_codec = Some(bad.into());
            assert!(
                build_conversion_args_with_capture(&request, None, None, false)
                    .unwrap_err()
                    .contains("Unsupported video_codec value"),
                "video_codec {bad} must be rejected"
            );

            let mut request = pro_video_request();
            request.color_depth = Some(bad.into());
            assert!(
                build_conversion_args_with_capture(&request, None, None, false)
                    .unwrap_err()
                    .contains("Unsupported color_depth value"),
                "color_depth {bad} must be rejected"
            );

            let mut request = pro_video_request();
            request.hdr_mode = Some(bad.into());
            assert!(
                build_conversion_args_with_capture(&request, None, None, false)
                    .unwrap_err()
                    .contains("Unsupported hdr_mode value"),
                "hdr_mode {bad} must be rejected"
            );
        }

        let mut request = pro_video_request();
        request.color_depth = Some("12bit".into());
        assert!(build_conversion_args_with_capture(&request, None, None, false).is_err());
        request.color_depth = None;
        request.hdr_mode = Some("force-hdr".into());
        assert!(build_conversion_args_with_capture(&request, None, None, false).is_err());
    }

    #[test]
    fn mxf_container_is_forwarded_as_format() {
        let mut request = pro_video_request();
        request.format = "mxf".into();
        request.video_codec = Some("dnxhr".into());
        let args = build_conversion_args_with_capture(&request, None, None, false).unwrap();
        let format_idx = args
            .iter()
            .position(|value| value == "--format")
            .expect("format flag");
        assert_eq!(args[format_idx + 1], "mxf");
    }

    #[test]
    fn sample_rate_original_and_192k_are_forwarded() {
        let mut request = pro_video_request();
        request.sample_rate = 0;
        let args = build_conversion_args_with_capture(&request, None, None, false).unwrap();
        let idx = args
            .iter()
            .position(|value| value == "--sample-rate")
            .expect("sample rate flag");
        assert_eq!(args[idx + 1], "original");

        request.sample_rate = 192000;
        let args = build_conversion_args_with_capture(&request, None, None, false).unwrap();
        let idx = args
            .iter()
            .position(|value| value == "--sample-rate")
            .expect("sample rate flag");
        assert_eq!(args[idx + 1], "192000");

        request.sample_rate = 12345;
        assert!(
            build_conversion_args_with_capture(&request, None, None, false)
                .unwrap_err()
                .contains("Unsupported sample rate")
        );
    }

    #[test]
    fn phase_two_stream_and_transform_flags_are_emitted_only_when_non_default() {
        let mut request = pro_video_request();
        request.audio_tracks = Some("default".into());
        request.audio_channels = Some("preserve".into());
        request.subtitle_mode = Some("auto".into());
        request.fps = Some(String::new());
        request.rotate = Some("none".into());
        request.deinterlace = Some("off".into());
        request.crop = Some(String::new());
        let args = build_conversion_args_with_capture(&request, None, None, false).unwrap();
        for flag in [
            "--audio-tracks",
            "--audio-channels",
            "--subtitle-mode",
            "--fps",
            "--rotate",
            "--deinterlace",
            "--crop",
        ] {
            assert!(
                !args.iter().any(|value| value == flag),
                "{flag} should be omitted for default settings"
            );
        }

        request.audio_tracks = Some("all".into());
        request.audio_channels = Some("stereo".into());
        request.subtitle_mode = Some("burn".into());
        request.fps = Some("29.97".into());
        request.rotate = Some("90".into());
        request.deinterlace = Some("yadif".into());
        request.crop = Some("1920:1080:0:0".into());
        let args = build_conversion_args_with_capture(&request, None, None, false).unwrap();
        for (flag, expected) in [
            ("--audio-tracks", "all"),
            ("--audio-channels", "stereo"),
            ("--subtitle-mode", "burn"),
            ("--fps", "29.97"),
            ("--rotate", "90"),
            ("--deinterlace", "yadif"),
            ("--crop", "1920:1080:0:0"),
        ] {
            let idx = args
                .iter()
                .position(|value| value == flag)
                .unwrap_or_else(|| panic!("{flag} should be present"));
            assert_eq!(args[idx + 1], expected);
        }

        request.audio_tracks = Some("0,1".into());
        let args = build_conversion_args_with_capture(&request, None, None, false).unwrap();
        let idx = args
            .iter()
            .position(|value| value == "--audio-tracks")
            .expect("audio tracks flag");
        assert_eq!(args[idx + 1], "0,1");
    }

    #[test]
    fn phase_three_image_flags_are_emitted_only_for_image_output_and_non_defaults() {
        let mut request = pro_video_request();
        request.category = "Image".into();
        request.format = "webp".into();
        request.image_lossless = true;
        request.image_resize = Some("1920x1080:fit".into());
        request.strip_metadata = true;
        let args = build_conversion_args_with_capture(&request, None, None, false).unwrap();
        assert!(args.contains(&"--image-lossless".into()));
        assert!(args.contains(&"--strip-metadata".into()));
        let idx = args
            .iter()
            .position(|value| value == "--image-resize")
            .expect("image resize flag");
        assert_eq!(args[idx + 1], "1920x1080:fit");

        let mut request = pro_video_request();
        request.category = "Image".into();
        request.format = "webp".into();
        request.image_lossless = false;
        request.image_resize = Some(String::new());
        request.strip_metadata = false;
        let args = build_conversion_args_with_capture(&request, None, None, false).unwrap();
        assert!(!args.iter().any(|value| value == "--image-lossless"));
        assert!(!args.iter().any(|value| value == "--image-resize"));
        assert!(!args.iter().any(|value| value == "--strip-metadata"));

        let mut request = pro_video_request();
        request.image_lossless = true;
        let args = build_conversion_args_with_capture(&request, None, None, false).unwrap();
        assert!(
            !args.iter().any(|value| value == "--image-lossless"),
            "image lossless must not be emitted for non-image output"
        );
    }

    #[test]
    fn rejects_invalid_and_injected_phase_two_and_three_values() {
        for bad in ["--evil", "-1", "default,all", "abc", "0,", ",1"] {
            let mut request = pro_video_request();
            request.audio_tracks = Some(bad.into());
            assert!(
                build_conversion_args_with_capture(&request, None, None, false)
                    .unwrap_err()
                    .contains("Unsupported audio_tracks value"),
                "audio_tracks {bad} must be rejected"
            );
        }
        for bad in ["quad", "5.1", "--stereo", "mono --evil"] {
            let mut request = pro_video_request();
            request.audio_channels = Some(bad.into());
            assert!(
                build_conversion_args_with_capture(&request, None, None, false)
                    .unwrap_err()
                    .contains("Unsupported audio_channels value"),
                "audio_channels {bad} must be rejected"
            );
        }
        for bad in ["embed", "soft", "--strip", "copy --evil"] {
            let mut request = pro_video_request();
            request.subtitle_mode = Some(bad.into());
            assert!(
                build_conversion_args_with_capture(&request, None, None, false)
                    .unwrap_err()
                    .contains("Unsupported subtitle_mode value"),
                "subtitle_mode {bad} must be rejected"
            );
        }
        for bad in ["0", "-30", "abc", "30 --evil", "inf", "nan"] {
            let mut request = pro_video_request();
            request.fps = Some(bad.into());
            assert!(
                build_conversion_args_with_capture(&request, None, None, false)
                    .unwrap_err()
                    .contains("Unsupported fps value"),
                "fps {bad} must be rejected"
            );
        }
        for bad in ["45", "--flip", "90deg", "cw"] {
            let mut request = pro_video_request();
            request.rotate = Some(bad.into());
            assert!(
                build_conversion_args_with_capture(&request, None, None, false)
                    .unwrap_err()
                    .contains("Unsupported rotate value"),
                "rotate {bad} must be rejected"
            );
        }
        for bad in ["bob", "on", "--deinterlace", "yadif --evil"] {
            let mut request = pro_video_request();
            request.deinterlace = Some(bad.into());
            assert!(
                build_conversion_args_with_capture(&request, None, None, false)
                    .unwrap_err()
                    .contains("Unsupported deinterlace value"),
                "deinterlace {bad} must be rejected"
            );
        }
        for bad in [
            "100:100",
            "100:100:0",
            "100:100:-1:0",
            "--auto",
            "0:100:0:0",
            "auto:1",
            "abc:def:0:0",
        ] {
            let mut request = pro_video_request();
            request.crop = Some(bad.into());
            assert!(
                build_conversion_args_with_capture(&request, None, None, false)
                    .unwrap_err()
                    .contains("Unsupported crop value"),
                "crop {bad} must be rejected"
            );
        }
        for bad in [
            "1920",
            "1920x1080:stretch",
            "-10x20",
            "0x100",
            "1920x1080:fit:extra",
            "abcx100",
        ] {
            let mut request = pro_video_request();
            request.image_resize = Some(bad.into());
            assert!(
                build_conversion_args_with_capture(&request, None, None, false)
                    .unwrap_err()
                    .contains("Unsupported image_resize value"),
                "image_resize {bad} must be rejected"
            );
        }
    }
}
