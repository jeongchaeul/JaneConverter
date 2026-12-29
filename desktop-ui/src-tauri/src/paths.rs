use crate::model::ConverterSettings;
use std::collections::HashMap;
use std::fs;
use std::io;
use std::path::{Path, PathBuf};
use std::process::{Command, Output};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Mutex, OnceLock};
use std::time::SystemTime;

#[cfg(target_os = "windows")]
use std::os::windows::process::CommandExt;

pub const CREATE_NO_WINDOW: u32 = 0x08000000;

pub fn project_root() -> PathBuf {
    static ROOT: OnceLock<PathBuf> = OnceLock::new();
    ROOT.get_or_init(|| {
        if let Ok(executable) = std::env::current_exe() {
            if let Some(directory) = executable.parent() {
                let candidates = project_root_candidates(directory);
                for candidate in candidates {
                    if is_runtime_root(&candidate) {
                        return candidate;
                    }
                }
            }
        }
        // A release build must never report the machine that compiled it. If
        // nothing resolves, fall back to the executable's own directory so the
        // UI shows a path the user can act on instead of a CI runner path.
        #[cfg(debug_assertions)]
        {
            PathBuf::from(env!("CARGO_MANIFEST_DIR"))
                .parent()
                .and_then(Path::parent)
                .map(Path::to_path_buf)
                .unwrap_or_else(|| PathBuf::from("."))
        }
        #[cfg(not(debug_assertions))]
        {
            std::env::current_exe()
                .ok()
                .and_then(|executable| executable.parent().map(Path::to_path_buf))
                .unwrap_or_else(|| PathBuf::from("."))
        }
    })
    .clone()
}

pub(crate) fn project_root_candidates(directory: &Path) -> Vec<PathBuf> {
    let mut candidates = Vec::with_capacity(8);
    if let Some(runtime) = macos_bundle_runtime(directory) {
        candidates.push(runtime);
    }
    candidates.extend(appimage_resource_candidates(directory));
    candidates.extend([
        directory.join("resources").join("runtime"),
        directory.join("runtime"),
        directory.join("resources"),
        directory.to_path_buf(),
    ]);
    candidates
}

/// Tauri maps `bundle.resources` to `${exe_dir}/../lib/${product_name}` on
/// Linux and to `${APPDIR}/usr/lib/${product_name}` inside an AppImage
/// (`tauri-utils::platform::resource_dir`). The AppImage binary lives in
/// `usr/bin`, so none of the relative candidates above ever see the payload.
fn appimage_resource_candidates(executable_directory: &Path) -> Vec<PathBuf> {
    #[cfg(not(target_os = "linux"))]
    {
        let _ = executable_directory;
        Vec::new()
    }
    #[cfg(target_os = "linux")]
    {
        let mut candidates = Vec::new();
        // `productName` in the generated tauri.conf.json.
        const PRODUCT_NAMES: [&str; 2] = ["JaneConverter", "janeconverter-desktop"];

        if let Some(parent) = executable_directory.parent() {
            for name in PRODUCT_NAMES {
                candidates.push(parent.join("lib").join(name).join("runtime"));
            }
        }
        if let Some(appdir) = std::env::var_os("APPDIR") {
            let appdir = PathBuf::from(appdir);
            for name in PRODUCT_NAMES {
                candidates.push(appdir.join("usr").join("lib").join(name).join("runtime"));
            }
        }
        // Tauri keeps the resources root one level above `runtime`, so allow
        // the root itself to be a candidate too.
        candidates
    }
}

fn macos_bundle_runtime(executable_directory: &Path) -> Option<PathBuf> {
    if executable_directory.file_name()?.to_str()? != "MacOS" {
        return None;
    }
    let contents = executable_directory.parent()?;
    if contents.file_name()?.to_str()? != "Contents" {
        return None;
    }
    Some(contents.join("Resources").join("runtime"))
}

#[cfg(any(target_os = "macos", test))]
fn macos_user_data_root(home: &Path) -> PathBuf {
    home.join("Library")
        .join("Application Support")
        .join("JaneConverter")
}

fn is_runtime_root(directory: &Path) -> bool {
    is_source_checkout(directory)
        || directory
            .join("engine")
            .join(packaged_engine_name())
            .is_file()
        || directory.join("bin").join(ffmpeg_name()).is_file()
}

/// Same predicate as `is_runtime_root`, exposed for the startup banner.
pub fn is_runtime_root_public(directory: &Path) -> bool {
    is_runtime_root(directory)
}

fn is_source_checkout(directory: &Path) -> bool {
    directory.join("pyproject.toml").is_file()
        && directory.join("uv.lock").is_file()
        && directory
            .join("src")
            .join("janeconverter")
            .join("cli.py")
            .is_file()
}

fn packaged_engine_name() -> &'static str {
    if cfg!(target_os = "windows") {
        "JaneConverterEngine.exe"
    } else {
        "JaneConverterEngine"
    }
}

fn ffmpeg_name() -> &'static str {
    if cfg!(target_os = "windows") {
        "ffmpeg.exe"
    } else {
        "ffmpeg"
    }
}

#[cfg(target_os = "windows")]
fn copy_dir_all(source: &Path, destination: &Path) -> io::Result<()> {
    copy_dir_all_bounded(source, destination, 0, false)
}

pub(crate) fn copy_dir_all_bounded(
    source: &Path,
    destination: &Path,
    depth: usize,
    strict: bool,
) -> io::Result<()> {
    if depth > 32 {
        return if strict {
            Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "folder nesting exceeds maximum depth for a library move",
            ))
        } else {
            Ok(())
        };
    }
    if strict {
        fs::create_dir(destination)?;
    } else {
        fs::create_dir_all(destination)?;
    }
    for entry in fs::read_dir(source)? {
        let entry = entry?;
        let file_type = entry.file_type()?;
        if file_type.is_symlink() {
            if strict {
                return Err(io::Error::new(
                    io::ErrorKind::InvalidInput,
                    "symbolic links are not supported in a library move",
                ));
            }
            continue;
        }
        let dest_path = destination.join(entry.file_name());
        if file_type.is_dir() {
            copy_dir_all_bounded(&entry.path(), &dest_path, depth + 1, strict)?;
        } else if file_type.is_file() {
            if strict {
                fs::copy(entry.path(), dest_path)?;
            } else if !dest_path.exists() {
                let _ = fs::copy(entry.path(), dest_path);
            }
        }
    }
    Ok(())
}

#[cfg(target_os = "windows")]
fn migrate_legacy_local_appdata(target: &Path) {
    static MIGRATED: std::sync::OnceLock<()> = std::sync::OnceLock::new();
    MIGRATED.get_or_init(|| {
        if let Some(local) = std::env::var_os("LOCALAPPDATA") {
            let legacy = PathBuf::from(local).join("JaneConverter");
            if legacy.is_dir() && legacy != target {
                let user_entries = [
                    "settings.ini",
                    "config.json",
                    "converted",
                    "fetched",
                    "logs",
                    "JaneConverter.data-root",
                ];
                for entry_name in user_entries {
                    let source = legacy.join(entry_name);
                    let dest = target.join(entry_name);
                    if source.exists() && !dest.exists() {
                        let _ = fs::create_dir_all(target);
                        if source.is_dir() {
                            let _ = copy_dir_all(&source, &dest);
                        } else {
                            let _ = fs::copy(&source, &dest);
                        }
                    }
                }
            }
        }
    });
}

fn user_data_root() -> PathBuf {
    #[cfg(target_os = "windows")]
    if let Some(root) = std::env::var_os("APPDATA").or_else(|| std::env::var_os("LOCALAPPDATA")) {
        let path = PathBuf::from(root).join("JaneConverter");
        migrate_legacy_local_appdata(&path);
        return path;
    }

    #[cfg(target_os = "macos")]
    if let Some(home) = std::env::var_os("HOME") {
        return macos_user_data_root(&PathBuf::from(home));
    }

    #[cfg(all(not(target_os = "windows"), not(target_os = "macos")))]
    {
        if let Some(root) = std::env::var_os("XDG_DATA_HOME") {
            return PathBuf::from(root).join("JaneConverter");
        }
        if let Some(home) = std::env::var_os("HOME") {
            return PathBuf::from(home)
                .join(".local")
                .join("share")
                .join("JaneConverter");
        }
    }

    std::env::temp_dir().join("JaneConverter")
}

fn data_root_override_path() -> PathBuf {
    user_data_root()
        .parent()
        .unwrap_or_else(|| Path::new("."))
        .join("JaneConverter.data-root")
}

pub fn data_root() -> PathBuf {
    if let Some(configured) = std::env::var_os("JANECONVERTER_DATA_DIR") {
        if !configured.is_empty() {
            let cleaned = crate::library::clean_windows_path(&configured.to_string_lossy());
            if !cleaned.is_empty() {
                return PathBuf::from(cleaned);
            }
        }
    }
    if let Ok(configured) = fs::read_to_string(data_root_override_path()) {
        let configured = crate::library::clean_windows_path(configured.trim());
        if !configured.is_empty() {
            return PathBuf::from(configured);
        }
    }
    let root = project_root();
    if is_source_checkout(&root) {
        root
    } else {
        user_data_root()
    }
}

pub fn set_data_root(path: &Path) -> io::Result<PathBuf> {
    let canonical = fs::canonicalize(path)?;
    if !canonical.is_dir() {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "The data root must be a folder.",
        ));
    }
    let current_settings = settings_path();
    let cleaned = crate::library::clean_windows_path(&canonical.display().to_string());
    let target = PathBuf::from(&cleaned);
    let target_settings = target.join("native.settings");
    if current_settings.is_file() && !target_settings.exists() {
        let _ = fs::copy(&current_settings, &target_settings);
    }
    if let Some(parent) = data_root_override_path().parent() {
        fs::create_dir_all(parent)?;
    }
    fs::write(data_root_override_path(), cleaned.as_bytes())?;
    invalidate_kv_cache();
    Ok(target)
}

pub fn settings_path() -> PathBuf {
    data_root().join("native.settings")
}

fn settings_backup_path() -> Option<PathBuf> {
    if cfg!(test) || std::env::var_os("JANECONVERTER_DATA_DIR").is_some() {
        return None;
    }
    let backup = user_data_root().join("native.settings.backup");
    if backup == settings_path() {
        None
    } else {
        Some(backup)
    }
}

pub fn default_output_dir() -> PathBuf {
    data_root().join("converted")
}

pub fn default_fetched_dir() -> PathBuf {
    data_root().join("fetched")
}

pub fn default_temp_dir() -> PathBuf {
    data_root().join("temp")
}

pub fn now_stamp() -> u128 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|value| value.as_millis())
        .unwrap_or_default()
}

pub fn prepare_command(command: &mut Command) {
    let runtime_bins = runtime_bin_candidates()
        .iter()
        .filter(|path| path.is_dir())
        .cloned()
        .collect::<Vec<_>>();
    if !runtime_bins.is_empty() {
        let mut paths = runtime_bins;
        if let Some(existing) = std::env::var_os("PATH") {
            paths.extend(std::env::split_paths(&existing));
        }
        if let Ok(path) = std::env::join_paths(paths) {
            command.env("PATH", path);
        }
    }
    command.env("JANECONVERTER_DATA_DIR", data_root());
    let kv = read_kv();
    let active_temp = kv
        .get("temp_dir")
        .map(|s| s.trim())
        .filter(|s| !s.is_empty())
        .map(PathBuf::from)
        .unwrap_or_else(default_temp_dir);
    let _ = std::fs::create_dir_all(&active_temp);
    command.env("JANECONVERTER_TEMP_DIR", &active_temp);
    command.env("PYTHONUTF8", "1");
    command.env("PYTHONIOENCODING", "utf-8");
    #[cfg(target_os = "windows")]
    command.creation_flags(CREATE_NO_WINDOW);
}

fn runtime_bin_candidates() -> &'static [PathBuf] {
    static CANDIDATES: OnceLock<Vec<PathBuf>> = OnceLock::new();
    CANDIDATES.get_or_init(|| {
        let mut candidates = Vec::with_capacity(8);
        candidates.push(project_root().join("bin"));
        if let Ok(executable) = std::env::current_exe() {
            if let Some(directory) = executable.parent() {
                candidates.extend(
                    project_root_candidates(directory)
                        .into_iter()
                        .map(|root| root.join("bin")),
                );
                if let Some(runtime) = macos_bundle_runtime(directory) {
                    candidates.push(runtime.join("bin"));
                }
            }
        }
        candidates
    })
}

pub(crate) fn executable_candidates(name: &str) -> Vec<String> {
    let mut candidates = vec![name.to_owned()];
    #[cfg(target_os = "windows")]
    if Path::new(name).extension().is_none() {
        for ext in ["exe", "cmd", "bat"] {
            candidates.push(format!("{name}.{ext}"));
        }
    }
    candidates
}

pub(crate) fn find_executable_in_path(name: &str) -> Option<PathBuf> {
    let mut directories = Vec::new();
    #[cfg(target_os = "windows")]
    if let Some(local_app_data) = std::env::var_os("LOCALAPPDATA") {
        directories.push(
            PathBuf::from(local_app_data)
                .join("Microsoft")
                .join("WinGet")
                .join("Links"),
        );
    }
    if let Some(path) = std::env::var_os("PATH") {
        directories.extend(std::env::split_paths(&path));
    }
    let candidates = executable_candidates(name);
    for directory in directories {
        if directory.as_os_str().is_empty() {
            continue;
        }
        for candidate_name in &candidates {
            let candidate = directory.join(candidate_name);
            if candidate.is_file() {
                return Some(candidate);
            }
        }
    }
    None
}
pub fn run_command(program: &str, args: &[&str]) -> io::Result<Output> {
    let mut command = Command::new(program);
    command.args(args);
    prepare_command(&mut command);
    command.output()
}

pub fn command_available(program: &str) -> bool {
    let lower = program.to_ascii_lowercase();
    let flags: [&str; 2] = if lower.contains("ffmpeg") || lower.contains("ffprobe") {
        ["-version", "--version"]
    } else {
        ["--version", "-version"]
    };
    flags.iter().any(|flag| {
        run_command(program, &[flag])
            .map(|output| output.status.success())
            .unwrap_or(false)
    })
}

pub fn find_ffmpeg() -> PathBuf {
    static FFMPEG: OnceLock<PathBuf> = OnceLock::new();
    FFMPEG
        .get_or_init(|| {
            let root = project_root();
            let mut candidates = vec![
                root.join("bin").join(ffmpeg_name()),
                root.join(ffmpeg_name()),
            ];
            if let Ok(executable) = std::env::current_exe() {
                if let Some(directory) = executable.parent() {
                    candidates.push(directory.join(ffmpeg_name()));
                    candidates.extend(
                        project_root_candidates(directory)
                            .into_iter()
                            .map(|root| root.join("bin").join(ffmpeg_name())),
                    );
                    if let Some(runtime) = macos_bundle_runtime(directory) {
                        candidates.push(runtime.join("bin").join(ffmpeg_name()));
                    }
                }
            }
            for candidate in candidates {
                if candidate.is_file() {
                    return candidate;
                }
            }
            if let Some(candidate) = find_executable_in_path(ffmpeg_name()) {
                return candidate;
            }
            PathBuf::from(ffmpeg_name())
        })
        .clone()
}

pub fn find_python() -> PathBuf {
    let root = project_root();
    if is_source_checkout(&root) {
        #[cfg(target_os = "windows")]
        return PathBuf::from("uv.exe");
        #[cfg(not(target_os = "windows"))]
        return PathBuf::from("uv");
    }
    root.join("engine").join(packaged_engine_name())
}

pub fn packaged_engine(path: &Path) -> bool {
    path.file_name()
        .and_then(|value| value.to_str())
        .map(|value| {
            value.eq_ignore_ascii_case("JaneConverterEngine.exe") || value == "JaneConverterEngine"
        })
        .unwrap_or(false)
}

fn parse_kv_str(content: &str) -> HashMap<String, String> {
    let mut values = HashMap::new();
    for line in content.lines() {
        if let Some((key, value)) = line.split_once('=') {
            let trimmed_key = key.trim();
            if !trimmed_key.is_empty() {
                values.insert(trimmed_key.to_owned(), value.trim().to_owned());
            }
        }
    }
    values
}

struct CachedKv {
    path: PathBuf,
    modified: Option<SystemTime>,
    len: u64,
    values: HashMap<String, String>,
}

static KV_CACHE: OnceLock<Mutex<Option<CachedKv>>> = OnceLock::new();

fn kv_cache() -> &'static Mutex<Option<CachedKv>> {
    KV_CACHE.get_or_init(|| Mutex::new(None))
}

fn invalidate_kv_cache() {
    if let Ok(mut guard) = kv_cache().lock() {
        *guard = None;
    }
}

fn kv_metadata(path: &Path) -> Option<(Option<SystemTime>, u64)> {
    let metadata = fs::metadata(path).ok()?;
    Some((metadata.modified().ok(), metadata.len()))
}

pub fn read_kv() -> HashMap<String, String> {
    let primary = settings_path();
    let primary_meta = kv_metadata(&primary);
    if let Some((modified, len)) = primary_meta {
        if let Ok(guard) = kv_cache().lock() {
            if let Some(cached) = guard.as_ref() {
                if cached.path == primary && cached.modified == modified && cached.len == len {
                    return cached.values.clone();
                }
            }
        }
        if let Ok(content) = fs::read_to_string(&primary) {
            let values = parse_kv_str(&content);
            if !values.is_empty() {
                if let Ok(mut guard) = kv_cache().lock() {
                    *guard = Some(CachedKv {
                        path: primary,
                        modified,
                        len,
                        values: values.clone(),
                    });
                }
                return values;
            }
        }
    }
    if let Some(backup) = settings_backup_path() {
        if let Some((modified, len)) = kv_metadata(&backup) {
            if let Ok(guard) = kv_cache().lock() {
                if let Some(cached) = guard.as_ref() {
                    if cached.path == backup && cached.modified == modified && cached.len == len {
                        return cached.values.clone();
                    }
                }
            }
            if let Ok(content) = fs::read_to_string(&backup) {
                let values = parse_kv_str(&content);
                if !values.is_empty() {
                    if let Ok(mut guard) = kv_cache().lock() {
                        *guard = Some(CachedKv {
                            path: backup,
                            modified,
                            len,
                            values: values.clone(),
                        });
                    }
                    return values;
                }
            }
        }
    }
    HashMap::new()
}

pub fn performance_monitor_enabled_setting() -> bool {
    parse_bool(&read_kv(), "enable_performance_monitor", false)
}

fn parse_bool(values: &HashMap<String, String>, key: &str, default: bool) -> bool {
    values
        .get(key)
        .and_then(|value| value.parse().ok())
        .unwrap_or(default)
}

static GPU_CACHE: std::sync::OnceLock<(bool, String, bool)> = std::sync::OnceLock::new();

/// `ffmpeg -encoders` reports every encoder the binary was compiled with, so an
/// encoder name alone is not proof the host has the hardware. The static Linux
/// FFmpeg we bundle lists `h264_nvenc` on every machine, which is why a CI
/// runner with no GPU used to report "NVIDIA NVENC". Each vendor now has to
/// show a driver surface before we claim it.
#[cfg(target_os = "linux")]
fn vaapi_device_available() -> bool {
    let Ok(entries) = fs::read_dir("/dev/dri") else {
        return false;
    };
    entries.flatten().any(|entry| {
        entry
            .file_name()
            .to_str()
            .map(|name| name.starts_with("renderD"))
            .unwrap_or(false)
    })
}

fn gpu_cache_entry() -> &'static (bool, String, bool) {
    GPU_CACHE.get_or_init(|| {
        let ffmpeg = find_ffmpeg();
        let output = run_command(
            ffmpeg.to_str().unwrap_or("ffmpeg"),
            &["-hide_banner", "-encoders"],
        );
        let ffmpeg_ready = output
            .as_ref()
            .map(|value| value.status.success())
            .unwrap_or(false);
        let text = output
            .ok()
            .map(|value| String::from_utf8_lossy(&value.stdout).to_ascii_lowercase())
            .unwrap_or_default();

        // Windows and macOS expose one encoder per vendor driver, so the
        // encoder name is a reliable signal there.
        #[cfg(not(target_os = "linux"))]
        {
            if text.contains("h264_nvenc") {
                return (true, "NVIDIA NVENC".into(), ffmpeg_ready);
            }
            if text.contains("h264_amf") {
                return (true, "AMD AMF".into(), ffmpeg_ready);
            }
            if text.contains("h264_qsv") {
                return (true, "Intel Quick Sync".into(), ffmpeg_ready);
            }
            if text.contains("h264_videotoolbox") {
                return (true, "Apple VideoToolbox".into(), ffmpeg_ready);
            }
            return (false, "CPU mode".into(), ffmpeg_ready);
        }

        // On Linux every vendor path (NVIDIA, AMD, Intel) runs through
        // VAAPI, and the bundled static FFmpeg advertises all the vendor
        // encoders on every machine. A render node is the only honest test,
        // so the label is deliberately vendor-neutral.
        #[cfg(target_os = "linux")]
        {
            if text.contains("h264_vaapi") && vaapi_device_available() {
                return (true, "VAAPI".into(), ffmpeg_ready);
            }
            return (false, "CPU mode".into(), ffmpeg_ready);
        }
    })
}

pub fn detect_gpu() -> (bool, String) {
    let entry = gpu_cache_entry();
    (entry.0, entry.1.clone())
}

pub fn is_ffmpeg_ready(ffmpeg: &Path) -> bool {
    if GPU_CACHE.get().is_some_and(|entry| entry.2) {
        return true;
    }
    command_available(ffmpeg.to_str().unwrap_or("ffmpeg"))
}

pub fn settings_get_internal() -> ConverterSettings {
    settings_from_map(&read_kv())
}

fn settings_from_map(values: &std::collections::HashMap<String, String>) -> ConverterSettings {
    let output_dir = values
        .get("output_dir")
        .map(|value| crate::library::clean_windows_path(value))
        .filter(|value| !value.is_empty())
        .unwrap_or_else(|| {
            crate::library::clean_windows_path(&default_output_dir().display().to_string())
        });
    let fetched_dir = values
        .get("fetched_dir")
        .map(|value| crate::library::clean_windows_path(value))
        .filter(|value| !value.is_empty())
        .unwrap_or_else(|| {
            crate::library::clean_windows_path(&default_fetched_dir().display().to_string())
        });
    let temp_dir = values
        .get("temp_dir")
        .map(|value| crate::library::clean_windows_path(value))
        .unwrap_or_default();
    let category = match values.get("category").map(String::as_str) {
        Some("Video") => "Video",
        Some("Image") => "Image",
        Some("Audio") => "Audio",
        Some("Miscellaneous") => "Miscellaneous",
        _ => "Music",
    };
    let use_gpu = values
        .get("use_gpu")
        .and_then(|value| match value.as_str() {
            "true" | "1" => Some(true),
            "false" | "0" => Some(false),
            _ => None,
        })
        .unwrap_or_else(|| detect_gpu().0);
    ConverterSettings {
        output_dir,
        fetched_dir,
        temp_dir,
        category: category.into(),
        format: values
            .get("format")
            .cloned()
            .unwrap_or_else(|| "mp3".into()),
        bitrate: values
            .get("bitrate")
            .cloned()
            .unwrap_or_else(|| "320k".into()),
        sample_rate: values
            .get("sample_rate")
            .and_then(|value| value.trim().parse::<u32>().ok())
            .filter(|rate| [0, 44100, 48000, 96000, 192000].contains(rate))
            .unwrap_or(48000),
        resolution: values
            .get("resolution")
            .cloned()
            .unwrap_or_else(|| "original".into()),
        normalize: parse_bool(&values, "normalize", false),
        use_gpu,
        save_cover: parse_bool(&values, "save_cover", true),
        save_metadata: parse_bool(&values, "save_metadata", true),
        allow_png_fallback: parse_bool(&values, "allow_png_fallback", false),
        reconstruct_frequency_loss: parse_bool(&values, "reconstruct_frequency_loss", false),
        open_in_browser: parse_bool(&values, "open_in_browser", false),
        read_browser_cookies: parse_bool(&values, "read_browser_cookies", true),
        allow_story_extraction: parse_bool(&values, "allow_story_extraction", false),
        archival_fallback: parse_bool(&values, "archival_fallback", true),
        retries: values
            .get("retries")
            .and_then(|value| value.parse().ok())
            .unwrap_or(2)
            .min(5),
        start_time: Some(String::new()),
        end_time: Some(String::new()),
        browser_session: values.get("browser_session").cloned(),
        playlist_mode: values
            .get("playlist_mode")
            .cloned()
            .or_else(|| Some("linear".into())),
        concurrency: values
            .get("concurrency")
            .and_then(|value| value.parse().ok())
            .or(Some(1)),
        audio_bitrate: values
            .get("audio_bitrate")
            .cloned()
            .or_else(|| Some("original".into())),
        video_codec: Some(
            values
                .get("video_codec")
                .map(|value| value.trim().to_owned())
                .filter(|value| !value.is_empty())
                .unwrap_or_else(|| "auto".into()),
        ),
        color_depth: Some(
            values
                .get("color_depth")
                .map(|value| value.trim().to_owned())
                .filter(|value| !value.is_empty())
                .unwrap_or_else(|| "auto".into()),
        ),
        hdr_mode: Some(
            values
                .get("hdr_mode")
                .map(|value| value.trim().to_owned())
                .filter(|value| !value.is_empty())
                .unwrap_or_else(|| "auto".into()),
        ),
        advanced_mode: parse_bool(values, "advanced_mode", false),
        enable_performance_monitor: parse_bool(values, "enable_performance_monitor", false),
        audio_tracks: Some(
            values
                .get("audio_tracks")
                .map(|value| value.trim().to_owned())
                .filter(|value| !value.is_empty())
                .unwrap_or_else(|| "default".into()),
        ),
        audio_channels: Some(
            values
                .get("audio_channels")
                .map(|value| value.trim().to_owned())
                .filter(|value| !value.is_empty())
                .unwrap_or_else(|| "preserve".into()),
        ),
        subtitle_mode: Some(
            values
                .get("subtitle_mode")
                .map(|value| value.trim().to_owned())
                .filter(|value| !value.is_empty())
                .unwrap_or_else(|| "auto".into()),
        ),
        fps: Some(
            values
                .get("fps")
                .map(|value| value.trim().to_owned())
                .unwrap_or_default(),
        ),
        rotate: Some(
            values
                .get("rotate")
                .map(|value| value.trim().to_owned())
                .filter(|value| !value.is_empty())
                .unwrap_or_else(|| "none".into()),
        ),
        deinterlace: Some(
            values
                .get("deinterlace")
                .map(|value| value.trim().to_owned())
                .filter(|value| !value.is_empty())
                .unwrap_or_else(|| "off".into()),
        ),
        crop: Some(
            values
                .get("crop")
                .map(|value| value.trim().to_owned())
                .unwrap_or_default(),
        ),
        image_lossless: parse_bool(values, "image_lossless", false),
        image_resize: Some(
            values
                .get("image_resize")
                .map(|value| value.trim().to_owned())
                .unwrap_or_default(),
        ),
        strip_metadata: parse_bool(values, "strip_metadata", false),
    }
}

static WRITE_ATOMIC_SEQUENCE: AtomicU64 = AtomicU64::new(1);

fn write_atomic(path: &Path, body: &str) -> io::Result<()> {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent)?;
    }
    let sequence = WRITE_ATOMIC_SEQUENCE.fetch_add(1, Ordering::Relaxed);
    let tmp_name = format!(
        ".{}.tmp.{}.{}",
        path.file_name()
            .and_then(|name| name.to_str())
            .unwrap_or("native.settings"),
        std::process::id(),
        sequence
    );
    let tmp_path = path.with_file_name(tmp_name);
    if fs::write(&tmp_path, body).is_ok() {
        if fs::rename(&tmp_path, path).is_ok() {
            return Ok(());
        }
        let _ = fs::remove_file(&tmp_path);
    }
    fs::write(path, body)
}

fn serialize_settings_body(settings: &ConverterSettings) -> String {
    let clean = |v: &str| v.replace(['\r', '\n'], "");
    let output_dir = clean(&crate::library::clean_windows_path(&settings.output_dir));
    let fetched_dir = clean(&crate::library::clean_windows_path(&settings.fetched_dir));
    let temp_dir = clean(&crate::library::clean_windows_path(&settings.temp_dir));
    let category = clean(&settings.category);
    let format = clean(&settings.format);
    let bitrate = clean(&settings.bitrate);
    let resolution = clean(&settings.resolution);
    let sample_rate = settings.sample_rate.to_string();
    let retries = settings.retries.min(5).to_string();
    let browser_session = clean(
        &settings
            .browser_session
            .clone()
            .unwrap_or_else(|| "auto".into()),
    );
    let playlist_mode = clean(
        &settings
            .playlist_mode
            .clone()
            .unwrap_or_else(|| "linear".into()),
    );
    let concurrency = settings.concurrency.unwrap_or(1).clamp(1, 16).to_string();
    let audio_bitrate = clean(
        &settings
            .audio_bitrate
            .clone()
            .unwrap_or_else(|| "original".into()),
    );
    let video_codec = clean(
        &settings
            .video_codec
            .clone()
            .filter(|value| !value.trim().is_empty())
            .unwrap_or_else(|| "auto".into()),
    );
    let color_depth = clean(
        &settings
            .color_depth
            .clone()
            .filter(|value| !value.trim().is_empty())
            .unwrap_or_else(|| "auto".into()),
    );
    let hdr_mode = clean(
        &settings
            .hdr_mode
            .clone()
            .filter(|value| !value.trim().is_empty())
            .unwrap_or_else(|| "auto".into()),
    );
    let audio_tracks = clean(
        &settings
            .audio_tracks
            .clone()
            .map(|value| value.trim().to_owned())
            .filter(|value| !value.is_empty())
            .unwrap_or_else(|| "default".into()),
    );
    let audio_channels = clean(
        &settings
            .audio_channels
            .clone()
            .map(|value| value.trim().to_owned())
            .filter(|value| !value.is_empty())
            .unwrap_or_else(|| "preserve".into()),
    );
    let subtitle_mode = clean(
        &settings
            .subtitle_mode
            .clone()
            .map(|value| value.trim().to_owned())
            .filter(|value| !value.is_empty())
            .unwrap_or_else(|| "auto".into()),
    );
    let fps = clean(settings.fps.as_deref().unwrap_or("").trim());
    let rotate = clean(
        &settings
            .rotate
            .clone()
            .map(|value| value.trim().to_owned())
            .filter(|value| !value.is_empty())
            .unwrap_or_else(|| "none".into()),
    );
    let deinterlace = clean(
        &settings
            .deinterlace
            .clone()
            .map(|value| value.trim().to_owned())
            .filter(|value| !value.is_empty())
            .unwrap_or_else(|| "off".into()),
    );
    let crop = clean(settings.crop.as_deref().unwrap_or("").trim());
    let image_resize = clean(settings.image_resize.as_deref().unwrap_or("").trim());
    [
        ("output_dir", output_dir.as_str()),
        ("fetched_dir", fetched_dir.as_str()),
        ("temp_dir", temp_dir.as_str()),
        ("category", category.as_str()),
        ("format", format.as_str()),
        ("bitrate", bitrate.as_str()),
        ("sample_rate", sample_rate.as_str()),
        ("resolution", resolution.as_str()),
        (
            "normalize",
            if settings.normalize { "true" } else { "false" },
        ),
        ("use_gpu", if settings.use_gpu { "true" } else { "false" }),
        (
            "save_cover",
            if settings.save_cover { "true" } else { "false" },
        ),
        (
            "save_metadata",
            if settings.save_metadata {
                "true"
            } else {
                "false"
            },
        ),
        (
            "allow_png_fallback",
            if settings.allow_png_fallback {
                "true"
            } else {
                "false"
            },
        ),
        (
            "reconstruct_frequency_loss",
            if settings.reconstruct_frequency_loss {
                "true"
            } else {
                "false"
            },
        ),
        (
            "open_in_browser",
            if settings.open_in_browser {
                "true"
            } else {
                "false"
            },
        ),
        (
            "read_browser_cookies",
            if settings.read_browser_cookies {
                "true"
            } else {
                "false"
            },
        ),
        (
            "allow_story_extraction",
            if settings.allow_story_extraction {
                "true"
            } else {
                "false"
            },
        ),
        (
            "archival_fallback",
            if settings.archival_fallback {
                "true"
            } else {
                "false"
            },
        ),
        ("retries", retries.as_str()),
        ("start_time", ""),
        ("end_time", ""),
        ("browser_session", browser_session.as_str()),
        ("playlist_mode", playlist_mode.as_str()),
        ("concurrency", concurrency.as_str()),
        ("audio_bitrate", audio_bitrate.as_str()),
        ("video_codec", video_codec.as_str()),
        ("color_depth", color_depth.as_str()),
        ("hdr_mode", hdr_mode.as_str()),
        ("audio_tracks", audio_tracks.as_str()),
        ("audio_channels", audio_channels.as_str()),
        ("subtitle_mode", subtitle_mode.as_str()),
        ("fps", fps.as_str()),
        ("rotate", rotate.as_str()),
        ("deinterlace", deinterlace.as_str()),
        ("crop", crop.as_str()),
        (
            "image_lossless",
            if settings.image_lossless {
                "true"
            } else {
                "false"
            },
        ),
        ("image_resize", image_resize.as_str()),
        (
            "strip_metadata",
            if settings.strip_metadata {
                "true"
            } else {
                "false"
            },
        ),
        (
            "advanced_mode",
            if settings.advanced_mode {
                "true"
            } else {
                "false"
            },
        ),
        (
            "enable_performance_monitor",
            if settings.enable_performance_monitor {
                "true"
            } else {
                "false"
            },
        ),
    ]
    .iter()
    .map(|(key, value)| format!("{key}={value}\n"))
    .collect::<String>()
}

pub fn write_settings(settings: &ConverterSettings) -> io::Result<()> {
    let target = settings_path();
    if let Some(parent) = target.parent() {
        fs::create_dir_all(parent)?;
    }
    let body = serialize_settings_body(settings);
    write_atomic(&target, &body)?;
    if let Some(backup) = settings_backup_path() {
        let _ = write_atomic(&backup, &body);
    }
    invalidate_kv_cache();
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn recognizes_packaged_engine_names_on_release_platforms() {
        assert!(packaged_engine(Path::new(
            "runtime/engine/JaneConverterEngine"
        )));
        assert!(packaged_engine(Path::new(
            "runtime/engine/JaneConverterEngine.exe"
        )));
        assert!(!packaged_engine(Path::new("uv")));
    }

    #[test]
    fn resolves_ffmpeg_from_path_when_available() {
        if find_executable_in_path(ffmpeg_name()).is_some() {
            let resolved = find_ffmpeg();
            assert!(resolved.is_absolute());
            assert!(resolved.is_file());
            assert!(command_available(resolved.to_str().unwrap_or("ffmpeg")));
        }
    }

    #[test]
    fn packaged_engine_lives_in_the_private_engine_directory() {
        let root = Path::new("resources/runtime");
        assert_eq!(
            root.join("engine").join(packaged_engine_name()),
            root.join("engine").join(if cfg!(target_os = "windows") {
                "JaneConverterEngine.exe"
            } else {
                "JaneConverterEngine"
            })
        );
    }

    #[test]
    fn resolves_runtime_beneath_a_macos_app_bundle() {
        let executable_directory = Path::new("/Applications/JaneConverter.app/Contents/MacOS");
        assert_eq!(
            macos_bundle_runtime(executable_directory),
            Some(PathBuf::from(
                "/Applications/JaneConverter.app/Contents/Resources/runtime"
            ))
        );
        assert_eq!(macos_bundle_runtime(Path::new("/opt/JaneConverter")), None);
    }

    #[test]
    fn uses_macos_application_support_for_user_data() {
        assert_eq!(
            macos_user_data_root(Path::new("/Users/jane")),
            PathBuf::from("/Users/jane/Library/Application Support/JaneConverter")
        );
    }

    #[test]
    fn project_root_candidates_prioritize_private_runtime_over_parent() {
        let dir = Path::new("/opt/JaneConverter");
        let candidates = project_root_candidates(dir);
        let private = dir.join("resources").join("runtime");
        let position = candidates
            .iter()
            .position(|candidate| *candidate == private)
            .expect("the private runtime must be a candidate");
        // Linux AppImage layouts are searched first, then the portable layout,
        // then everything else. The ordering inside each group is fixed.
        assert_eq!(candidates[position + 1], dir.join("runtime"));
        assert_eq!(candidates[position + 2], dir.join("resources"));
        assert_eq!(candidates[position + 3], dir.to_path_buf());
        assert!(position + 3 < candidates.len());
    }

    #[cfg(target_os = "linux")]
    #[test]
    fn resolves_an_appimage_resource_directory_before_the_portable_layout() {
        let dir = Path::new("/tmp/.mount_JaneCo/usr/bin");
        let candidates = project_root_candidates(dir);
        assert!(candidates.contains(&PathBuf::from(
            "/tmp/.mount_JaneCo/usr/lib/JaneConverter/runtime"
        )));
        assert!(candidates.contains(&PathBuf::from(
            "/tmp/.mount_JaneCo/usr/lib/janeconverter-desktop/runtime"
        )));
        assert_eq!(
            candidates[0],
            PathBuf::from("/tmp/.mount_JaneCo/usr/lib/JaneConverter/runtime")
        );
    }

    #[cfg(target_os = "linux")]
    #[test]
    fn keeps_the_relative_runtime_candidates_for_the_portable_tarball() {
        let dir = Path::new("/home/jane/JaneConverter");
        let candidates = project_root_candidates(dir);
        assert!(candidates.contains(&dir.join("resources").join("runtime")));
    }

    #[test]
    fn write_settings_preserves_custom_export_and_temp_paths_atomically() {
        let content = "output_dir=Z:\\My Drive\\Desktop Main\\JaneConverter Library Outputs\ntemp_dir=G:\\temp jc\n";
        let parsed = parse_kv_str(content);
        assert_eq!(
            parsed.get("output_dir").map(String::as_str),
            Some("Z:\\My Drive\\Desktop Main\\JaneConverter Library Outputs")
        );
        assert_eq!(
            parsed.get("temp_dir").map(String::as_str),
            Some("G:\\temp jc")
        );

        let temp_root = std::env::temp_dir().join(format!("janec-paths-test-{}", now_stamp()));
        let target = temp_root.join("native.settings");
        write_atomic(&target, content).expect("atomic write should succeed");
        let round_tripped =
            parse_kv_str(&fs::read_to_string(&target).expect("settings file should be readable"));
        assert_eq!(round_tripped, parsed);
        let _ = fs::remove_dir_all(&temp_root);
    }

    #[test]
    fn trim_timestamps_are_not_loaded_or_persisted_across_sessions() {
        let stale = parse_kv_str("category=Video\nformat=mp4\nstart_time=1:52\nend_time=2:48\n");
        let loaded = settings_from_map(&stale);
        assert_eq!(loaded.start_time.as_deref(), Some(""));
        assert_eq!(loaded.end_time.as_deref(), Some(""));

        let mut with_trim = loaded;
        with_trim.start_time = Some("1:52".into());
        with_trim.end_time = Some("2:48".into());
        let serialized = serialize_settings_body(&with_trim);
        let reparsed = parse_kv_str(&serialized);
        assert_eq!(reparsed.get("start_time").map(String::as_str), Some(""));
        assert_eq!(reparsed.get("end_time").map(String::as_str), Some(""));
    }

    #[test]
    fn pro_video_settings_persist_and_default_to_auto() {
        let defaults = settings_from_map(&parse_kv_str("category=Video\nformat=mp4\n"));
        assert_eq!(defaults.video_codec.as_deref(), Some("auto"));
        assert_eq!(defaults.color_depth.as_deref(), Some("auto"));
        assert_eq!(defaults.hdr_mode.as_deref(), Some("auto"));

        let mut settings = defaults;
        settings.video_codec = Some("hevc".into());
        settings.color_depth = Some("10bit".into());
        settings.hdr_mode = Some("preserve".into());
        let serialized = serialize_settings_body(&settings);
        let reparsed = settings_from_map(&parse_kv_str(&serialized));
        assert_eq!(reparsed.video_codec.as_deref(), Some("hevc"));
        assert_eq!(reparsed.color_depth.as_deref(), Some("10bit"));
        assert_eq!(reparsed.hdr_mode.as_deref(), Some("preserve"));
    }

    #[test]
    fn phase_two_and_three_settings_persist_with_clean_defaults() {
        let defaults = settings_from_map(&parse_kv_str("category=Image\nformat=webp\n"));
        assert_eq!(defaults.audio_tracks.as_deref(), Some("default"));
        assert_eq!(defaults.audio_channels.as_deref(), Some("preserve"));
        assert_eq!(defaults.subtitle_mode.as_deref(), Some("auto"));
        assert_eq!(defaults.fps.as_deref(), Some(""));
        assert_eq!(defaults.rotate.as_deref(), Some("none"));
        assert_eq!(defaults.deinterlace.as_deref(), Some("off"));
        assert_eq!(defaults.crop.as_deref(), Some(""));
        assert!(!defaults.image_lossless);
        assert_eq!(defaults.image_resize.as_deref(), Some(""));
        assert!(!defaults.strip_metadata);

        assert_eq!(
            settings_from_map(&parse_kv_str("sample_rate=0\n")).sample_rate,
            0
        );
        assert_eq!(
            settings_from_map(&parse_kv_str("sample_rate=192000\n")).sample_rate,
            192000
        );
        assert_eq!(
            settings_from_map(&parse_kv_str("sample_rate=12345\n")).sample_rate,
            48000
        );

        let mut settings = defaults;
        settings.audio_tracks = Some("0,1".into());
        settings.audio_channels = Some("stereo".into());
        settings.subtitle_mode = Some("burn".into());
        settings.fps = Some("29.97".into());
        settings.rotate = Some("90".into());
        settings.deinterlace = Some("yadif".into());
        settings.crop = Some("1920:1080:0:0".into());
        settings.image_lossless = true;
        settings.image_resize = Some("1920x1080:fit".into());
        settings.strip_metadata = true;
        let serialized = serialize_settings_body(&settings);
        let reparsed = settings_from_map(&parse_kv_str(&serialized));
        assert_eq!(reparsed.audio_tracks.as_deref(), Some("0,1"));
        assert_eq!(reparsed.audio_channels.as_deref(), Some("stereo"));
        assert_eq!(reparsed.subtitle_mode.as_deref(), Some("burn"));
        assert_eq!(reparsed.fps.as_deref(), Some("29.97"));
        assert_eq!(reparsed.rotate.as_deref(), Some("90"));
        assert_eq!(reparsed.deinterlace.as_deref(), Some("yadif"));
        assert_eq!(reparsed.crop.as_deref(), Some("1920:1080:0:0"));
        assert!(reparsed.image_lossless);
        assert_eq!(reparsed.image_resize.as_deref(), Some("1920x1080:fit"));
        assert!(reparsed.strip_metadata);
    }
}
