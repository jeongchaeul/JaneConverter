//! Native startup logging.
//!
//! The desktop shell shipped with no logging at all, so a broken runtime
//! produced nothing but GTK warnings on stderr. Every launch now writes the
//! resolved runtime paths to `<data root>/logs/native.log`, which is the single
//! most useful thing to ask for when someone reports "it doesn't work".

use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::PathBuf;

use crate::paths;

const MAX_LOG_BYTES: u64 = 2 * 1024 * 1024;

pub fn log_directory() -> PathBuf {
    paths::data_root().join("logs")
}

pub fn log_path() -> PathBuf {
    log_directory().join("native.log")
}

fn trim_if_large(path: &PathBuf) {
    let Ok(metadata) = fs::metadata(path) else {
        return;
    };
    if metadata.len() <= MAX_LOG_BYTES {
        return;
    }
    // Keep the newest half so the file never grows without bound, and the most
    // recent launch is always the one that survives.
    let Ok(content) = fs::read_to_string(path) else {
        return;
    };
    let keep_from = content.len().saturating_sub((MAX_LOG_BYTES / 2) as usize);
    let trimmed = match content[keep_from..].find('\n') {
        Some(offset) => &content[keep_from + offset + 1..],
        None => &content[keep_from..],
    };
    let _ = fs::write(path, trimmed);
}

/// Appends multiple lines to the native log in a single open-write-close cycle.
/// Never panics and never propagates an error.
pub fn write_lines(lines: &[String]) {
    if lines.is_empty() {
        return;
    }
    let directory = log_directory();
    if fs::create_dir_all(&directory).is_err() {
        return;
    }
    let path = directory.join("native.log");
    trim_if_large(&path);
    let Ok(mut file) = OpenOptions::new().create(true).append(true).open(&path) else {
        return;
    };
    let stamp = paths::now_stamp();
    for line in lines {
        let _ = writeln!(file, "[{stamp}] {line}");
    }
}

fn platform_label() -> &'static str {
    if cfg!(target_os = "windows") {
        "windows"
    } else if cfg!(target_os = "macos") {
        "macos"
    } else if cfg!(target_os = "linux") {
        "linux"
    } else {
        "unknown"
    }
}

fn build_self_check_report() -> (String, bool, bool) {
    let root = paths::project_root();
    let executable = std::env::current_exe()
        .map(|value| value.display().to_string())
        .unwrap_or_else(|_| "unresolved".to_owned());
    let appdir = std::env::var("APPDIR").unwrap_or_else(|_| "unset".to_owned());
    let engine = paths::find_python();
    let ffmpeg = paths::find_ffmpeg();
    let (gpu_available, gpu_label) = paths::detect_gpu();
    let python_ready = engine_ready(&engine);
    let ffmpeg_ready = paths::is_ffmpeg_ready(&ffmpeg);
    let runtime_root_env =
        std::env::var("JANECONVERTER_RUNTIME_ROOT").unwrap_or_else(|_| "unset".to_owned());

    let report = format!(
        concat!(
            "platform={platform}\n",
            "executable={executable}\n",
            "appdir={appdir}\n",
            "runtime_root_env={runtime_root_env}\n",
            "project_root={project_root}\n",
            "data_root={data_root}\n",
            "python_path={python_path}\n",
            "python_ready={python_ready}\n",
            "ffmpeg_path={ffmpeg_path}\n",
            "ffmpeg_ready={ffmpeg_ready}\n",
            "gpu_available={gpu_available}\n",
            "gpu_label={gpu_label}\n"
        ),
        platform = platform_label(),
        executable = executable,
        appdir = appdir,
        runtime_root_env = runtime_root_env,
        project_root = root.display(),
        data_root = paths::data_root().display(),
        python_path = engine.display(),
        python_ready = python_ready,
        ffmpeg_path = ffmpeg.display(),
        ffmpeg_ready = ffmpeg_ready,
        gpu_available = gpu_available,
        gpu_label = gpu_label,
    );
    (report, python_ready, ffmpeg_ready)
}

/// The diagnostic payload printed by `--self-check` and written at startup.
pub fn self_check_report() -> String {
    build_self_check_report().0
}

/// Writes the startup banner. Called once from the Tauri setup hook.
pub fn log_startup() {
    let (report, _, _) = build_self_check_report();
    let mut lines = Vec::with_capacity(16);
    lines.push(format!(
        "launch janeconverter-desktop {} ({})",
        env!("CARGO_PKG_VERSION"),
        platform_label()
    ));
    for line in report.lines() {
        lines.push(format!("  {line}"));
    }
    let root = paths::project_root();
    if !paths::is_runtime_root_public(&root) {
        lines.push(
            "  warning: resolved project root does not contain an engine or bundled ffmpeg".into(),
        );
    }
    write_lines(&lines);
}

/// Whether the engine can actually be launched. `find_python` returns a bare
/// `uv` in a source checkout, so a bare name has to be probed on PATH rather
/// than treated as a missing file.
fn engine_ready(engine: &std::path::Path) -> bool {
    engine.is_file() || paths::command_available(engine.to_str().unwrap_or("janeconverter"))
}

/// Returns the report and whether the runtime looks usable.
pub fn self_check() -> (String, bool) {
    let (report, python_ok, ffmpeg_ok) = build_self_check_report();
    (report, python_ok && ffmpeg_ok)
}
