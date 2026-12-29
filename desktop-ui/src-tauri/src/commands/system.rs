use crate::catalog;
use crate::library;
use crate::model::{self, HardwareSnapshot, RuntimeInfo};
use crate::paths::{
    command_available, data_root, detect_gpu, find_ffmpeg, find_python, packaged_engine,
    prepare_command, project_root, set_data_root, settings_get_internal, write_settings,
};
use crate::process::notify_user_attention;
use crate::{AppState, PendingUpdate, BUILD_COMMIT};
use std::path::PathBuf;
use std::process::Command;
use std::time::Duration;
use tauri::State;
use tauri_plugin_updater::UpdaterExt;

pub fn is_commit_sha(value: &str) -> bool {
    value.len() == 40 && value.bytes().all(|byte| byte.is_ascii_hexdigit())
}

pub fn version_core_and_build(value: &str) -> Option<((u64, u64, u64), Option<u64>)> {
    let clean = value.strip_prefix('v').unwrap_or(value);
    let (core, metadata) = clean.split_once('+').unwrap_or((clean, ""));
    let mut parts = core.split('.');
    let core = (
        parts.next()?.parse().ok()?,
        parts.next()?.parse().ok()?,
        parts.next()?.parse().ok()?,
    );
    if parts.next().is_some() {
        return None;
    }
    let mut metadata = metadata.split('.');
    let sequence = if metadata.next() == Some("build") {
        metadata.next().and_then(|value| value.parse::<u64>().ok())
    } else {
        None
    };
    Some((core, sequence))
}

pub fn build_metadata_commit(value: &str) -> Option<&str> {
    let (_, metadata) = value.split_once('+')?;
    let mut parts = metadata.split('.');
    if parts.next()? != "build" || parts.next()?.parse::<u64>().is_err() {
        return None;
    }
    let commit = parts.next()?.strip_prefix('g')?;
    (parts.next().is_none() && is_commit_sha(commit)).then_some(commit)
}

pub fn short_commit(value: &str) -> String {
    value.chars().take(7).collect()
}

pub fn is_newer_updater_build(current: &str, latest: &str) -> bool {
    let (Some((current_core, current_build)), Some((latest_core, latest_build))) = (
        version_core_and_build(current),
        version_core_and_build(latest),
    ) else {
        return false;
    };
    if latest_core != current_core {
        return latest_core > current_core;
    }
    matches!((current_build, latest_build), (Some(current), Some(latest)) if latest > current)
        || matches!((current_build, latest_build), (None, Some(latest)) if latest > 0)
}

pub fn format_update_summary(stdout: &str) -> String {
    let Ok(payload) = serde_json::from_str::<serde_json::Value>(stdout) else {
        return if stdout.trim().is_empty() {
            "Update check completed, but no result was returned.".into()
        } else {
            stdout.trim().into()
        };
    };
    format_update_summary_value(&payload)
}

pub fn format_update_summary_value(payload: &serde_json::Value) -> String {
    let mut messages = Vec::new();
    if let Some(engine) = payload.get("engine") {
        if engine
            .get("has_update")
            .and_then(serde_json::Value::as_bool)
            .unwrap_or(false)
        {
            let current = engine
                .get("current_version")
                .and_then(serde_json::Value::as_str)
                .unwrap_or("installed");
            let latest = engine
                .get("latest_version")
                .and_then(serde_json::Value::as_str)
                .unwrap_or("latest");
            messages.push(format!(
                "Extractor engine update available: v{current} -> v{latest}."
            ));
        } else if !engine
            .get("online")
            .and_then(serde_json::Value::as_bool)
            .unwrap_or(true)
        {
            messages.push("Extractor engine check unavailable.".to_owned());
        } else {
            messages.push("Extractor engine is up to date.".to_owned());
        }
    }

    if let Some(ffmpeg) = payload.get("ffmpeg") {
        if ffmpeg
            .get("has_update")
            .and_then(serde_json::Value::as_bool)
            .unwrap_or(false)
        {
            let current = ffmpeg
                .get("current_version")
                .and_then(serde_json::Value::as_str)
                .unwrap_or("installed");
            let latest = ffmpeg
                .get("latest_version")
                .and_then(serde_json::Value::as_str)
                .unwrap_or("latest");
            messages.push(format!("FFmpeg update available: v{current} -> v{latest}."));
        } else if !ffmpeg
            .get("installed")
            .and_then(serde_json::Value::as_bool)
            .unwrap_or(true)
        {
            messages.push("FFmpeg binary not detected.".to_owned());
        } else if !ffmpeg
            .get("online")
            .and_then(serde_json::Value::as_bool)
            .unwrap_or(true)
        {
            messages.push("FFmpeg check unavailable.".to_owned());
        } else {
            messages.push("FFmpeg is up to date.".to_owned());
        }
    }

    if let Some(repo) = payload.get("repo") {
        let current_commit = repo
            .get("current_commit")
            .and_then(serde_json::Value::as_str);
        let latest_commit = repo
            .get("latest_commit")
            .and_then(serde_json::Value::as_str);
        if let (Some(current_commit), Some(latest_commit)) = (current_commit, latest_commit) {
            if is_commit_sha(current_commit) && is_commit_sha(latest_commit) {
                if repo
                    .get("has_update")
                    .and_then(serde_json::Value::as_bool)
                    .unwrap_or(false)
                {
                    messages.push(format!(
                        "JaneConverter repository update available: {} -> {}. Choose Update now to install it.",
                        short_commit(current_commit),
                        short_commit(latest_commit)
                    ));
                } else if let Some(error) = repo.get("error").and_then(serde_json::Value::as_str) {
                    if !error.trim().is_empty() {
                        messages.push(format!(
                            "JaneConverter repository update check unavailable: {error}"
                        ));
                    } else {
                        messages.push(format!(
                            "JaneConverter repository build is up to date ({}).",
                            short_commit(current_commit)
                        ));
                    }
                } else {
                    messages.push(format!(
                        "JaneConverter repository build is up to date ({}).",
                        short_commit(current_commit)
                    ));
                }
                return format!("Update check complete. {}", messages.join(" "));
            }
        }

        let packaged_snapshot = !repo
            .get("is_git")
            .and_then(serde_json::Value::as_bool)
            .unwrap_or(true)
            && repo.get("current_version").is_some();
        if packaged_snapshot
            && repo
                .get("has_update")
                .and_then(serde_json::Value::as_bool)
                .unwrap_or(false)
        {
            let current = repo
                .get("current_version")
                .and_then(serde_json::Value::as_str)
                .unwrap_or("installed");
            let latest = repo
                .get("latest_version")
                .and_then(serde_json::Value::as_str)
                .unwrap_or("latest");
            let installer_note = if repo
                .get("installer_available")
                .and_then(serde_json::Value::as_bool)
                .unwrap_or(false)
            {
                " The latest consumer installer is available from GitHub."
            } else {
                " Open the published GitHub release to update this snapshot."
            };
            messages.push(format!(
                "JaneConverter update available: v{current} -> v{latest}.{installer_note}"
            ));
        } else if packaged_snapshot {
            if let Some(error) = repo.get("error").and_then(serde_json::Value::as_str) {
                if !error.trim().is_empty() {
                    messages.push(format!("JaneConverter release check unavailable: {error}"));
                } else {
                    let current = repo
                        .get("current_version")
                        .and_then(serde_json::Value::as_str)
                        .unwrap_or("installed");
                    messages.push(format!("JaneConverter is up to date (v{current})."));
                }
            } else {
                let current = repo
                    .get("current_version")
                    .and_then(serde_json::Value::as_str)
                    .unwrap_or("installed");
                messages.push(format!("JaneConverter is up to date (v{current})."));
            }
        } else if repo
            .get("has_update")
            .and_then(serde_json::Value::as_bool)
            .unwrap_or(false)
        {
            let commits = repo
                .get("commits_behind")
                .and_then(serde_json::Value::as_u64)
                .unwrap_or(1);
            let noun = if commits == 1 { "commit" } else { "commits" };
            messages.push(format!(
                "JaneConverter has {commits} newer repository {noun}."
            ));
        } else if let Some(error) = repo.get("error").and_then(serde_json::Value::as_str) {
            if !error.trim().is_empty() {
                messages.push(format!(
                    "JaneConverter repository check unavailable: {error}"
                ));
            }
        } else {
            messages.push("JaneConverter is up to date.".to_owned());
        }
    }

    if messages.is_empty() {
        "Update check completed, but no update details were returned.".into()
    } else {
        format!("Update check complete. {}", messages.join(" "))
    }
}

pub fn disable_unsigned_installer(payload: &mut serde_json::Value) {
    if let Some(repo) = payload
        .get_mut("repo")
        .and_then(serde_json::Value::as_object_mut)
    {
        repo.insert("installer_available".into(), serde_json::Value::Bool(false));
    }
}

#[tauri::command]
pub async fn runtime_info() -> Result<RuntimeInfo, String> {
    tauri::async_runtime::spawn_blocking(|| {
        let (gpu_available, gpu_label) = detect_gpu();
        let python = find_python();
        let ffmpeg = find_ffmpeg();
        let packaged = packaged_engine(&python);
        RuntimeInfo {
            mode: "tauri",
            python_ready: if python.is_file() {
                true
            } else {
                command_available(python.to_str().unwrap_or("python"))
            },
            ffmpeg_ready: command_available(ffmpeg.to_str().unwrap_or("ffmpeg")),
            ffmpeg_path: ffmpeg.display().to_string(),
            python_path: python.display().to_string(),
            data_root: data_root().display().to_string(),
            project_root: project_root().display().to_string(),
            gpu_available,
            gpu_label,
            packaged,
            performance_monitor_active: crate::telemetry::is_enabled_at_startup(),
        }
    })
    .await
    .map_err(|e| format!("Task execution error: {e}"))
}

#[tauri::command]
pub async fn hardware_snapshot() -> Result<HardwareSnapshot, String> {
    // Sampled in-process. This used to spawn the frozen Python engine on every
    // poll, which cost most of a second of CPU per sample on a 2.8s timer.
    tauri::async_runtime::spawn_blocking(crate::telemetry::hardware_snapshot)
        .await
        .map_err(|error| format!("Hardware telemetry task failed: {error}"))?
}

#[tauri::command]
pub fn settings_get() -> model::ConverterSettings {
    settings_get_internal()
}

#[tauri::command]
pub fn native_log_path() -> String {
    crate::native_log::log_path().display().to_string()
}

#[tauri::command]
pub async fn runtime_self_check() -> Result<serde_json::Value, String> {
    tauri::async_runtime::spawn_blocking(|| {
        let (report, healthy) = crate::native_log::self_check();
        serde_json::json!({
            "healthy": healthy,
            "logPath": crate::native_log::log_path().display().to_string(),
            "report": report,
        })
    })
    .await
    .map_err(|e| format!("Task execution error: {e}"))
}

fn acquire_settings_save_guards<'a>(
    settings_gate: &'a std::sync::RwLock<()>,
    settings_write: &'a std::sync::Mutex<()>,
) -> Result<
    (
        std::sync::RwLockReadGuard<'a, ()>,
        std::sync::MutexGuard<'a, ()>,
    ),
    String,
> {
    let gate_guard = settings_gate.try_read().map_err(|error| match error {
        std::sync::TryLockError::WouldBlock => "A library move is already running.",
        std::sync::TryLockError::Poisoned(_) => "The storage operation registry is unavailable.",
    })?;
    let write_guard = settings_write
        .lock()
        .map_err(|_| "The settings writer is unavailable.".to_owned())?;
    Ok((gate_guard, write_guard))
}

#[tauri::command]
pub async fn settings_save(
    state: State<'_, AppState>,
    settings: model::ConverterSettings,
) -> Result<(), String> {
    let settings_gate = std::sync::Arc::clone(&state.settings_gate);
    let settings_write = std::sync::Arc::clone(&state.settings_write);
    tauri::async_runtime::spawn_blocking(move || {
        let (_gate_guard, _write_guard) =
            acquire_settings_save_guards(&settings_gate, &settings_write)?;
        write_settings(&settings).map_err(|error| format!("Could not save settings: {error}"))
    })
    .await
    .map_err(|e| format!("Task execution error: {e}"))?
}

#[tauri::command]
pub async fn set_data_root_path(
    state: State<'_, AppState>,
    path: String,
) -> Result<String, String> {
    let storage_operation = std::sync::Arc::clone(&state.storage_operation);
    let settings_gate = std::sync::Arc::clone(&state.settings_gate);
    let active_job = std::sync::Arc::clone(&state.active_job);
    tauri::async_runtime::spawn_blocking(move || {
        let _storage_guard = storage_operation.try_lock().map_err(|error| match error {
            std::sync::TryLockError::WouldBlock => "Another storage operation is already running.",
            std::sync::TryLockError::Poisoned(_) => {
                "The storage operation registry is unavailable."
            }
        })?;
        let _gate_guard = settings_gate
            .write()
            .map_err(|_| "The storage operation registry is unavailable.")?;
        if active_job
            .lock()
            .map_err(|_| "The conversion registry is unavailable.")?
            .is_some()
        {
            return Err(
                "Wait for the active conversion to finish before changing the data root.".into(),
            );
        }
        set_data_root(PathBuf::from(path.trim()).as_path())
            .map(|value| value.display().to_string())
            .map_err(|error| format!("Could not change the data root: {error}"))
    })
    .await
    .map_err(|e| format!("Task execution error: {e}"))?
}

#[tauri::command]
pub fn set_taskbar_progress(
    window: tauri::WebviewWindow,
    progress: Option<u64>,
    status: Option<String>,
) -> Result<(), String> {
    let bar_status = match status.as_deref() {
        Some("normal") => Some(tauri::window::ProgressBarStatus::Normal),
        Some("indeterminate") => Some(tauri::window::ProgressBarStatus::Indeterminate),
        Some("paused") => Some(tauri::window::ProgressBarStatus::Paused),
        Some("error") => Some(tauri::window::ProgressBarStatus::Error),
        Some("none") | None => Some(tauri::window::ProgressBarStatus::None),
        _ => Some(tauri::window::ProgressBarStatus::Normal),
    };
    window
        .set_progress_bar(tauri::window::ProgressBarState {
            status: bar_status,
            progress,
        })
        .map_err(|error| format!("Could not set taskbar progress: {error}"))
}

#[tauri::command]
pub fn clear_conversion_timings() -> Result<(), String> {
    library::clear_conversion_timings()
}

#[tauri::command]
pub fn relaunch(app: tauri::AppHandle) -> Result<(), String> {
    let root = project_root();
    let launcher = std::env::current_exe()
        .map_err(|error| format!("Could not locate JaneConverter: {error}"))?;
    let mut command = Command::new(&launcher);
    command
        .current_dir(&root)
        .env("JANECONVERTER_RELAUNCH", "1");
    prepare_command(&mut command);
    command.env_remove("JANECONVERTER_DATA_DIR");
    command
        .spawn()
        .map_err(|error| format!("Could not relaunch JaneConverter: {error}"))?;
    app.exit(0);
    Ok(())
}

#[tauri::command]
pub async fn check_updates(
    app: tauri::AppHandle,
    pending_update: State<'_, PendingUpdate>,
) -> Result<serde_json::Value, String> {
    let engine = find_python();
    let mut command = Command::new(&engine);
    if !packaged_engine(&engine) {
        command.args(["run", "--locked", "janeconverter"]);
    }
    if is_commit_sha(BUILD_COMMIT) {
        command.arg("--check-engine-updates");
    } else {
        command.arg("--check-updates");
    }
    command.current_dir(project_root());
    let output_res = tauri::async_runtime::spawn_blocking(move || {
        let cancel = std::sync::atomic::AtomicBool::new(false);
        crate::process::bounded_output(&mut command, Duration::from_secs(12), &cancel)
    })
    .await
    .map_err(|e| format!("Task execution error: {e}"))?;
    let mut payload = match output_res {
        Ok(output) if output.status.success() => {
            serde_json::from_slice(&output.stdout).unwrap_or_else(|_| serde_json::json!({}))
        }
        Ok(output) if is_commit_sha(BUILD_COMMIT) => {
            let detail = String::from_utf8_lossy(&output.stderr).trim().to_owned();
            serde_json::json!({
                "engine": { "has_update": false, "online": false, "error": detail.clone() },
                "ffmpeg": { "has_update": false, "online": false, "error": detail }
            })
        }
        Ok(output) => {
            let stdout = String::from_utf8_lossy(&output.stdout).trim().to_owned();
            let stderr = String::from_utf8_lossy(&output.stderr).trim().to_owned();
            return Err(if stderr.is_empty() { stdout } else { stderr });
        }
        Err(error) if is_commit_sha(BUILD_COMMIT) => serde_json::json!({
            "engine": { "has_update": false, "online": false, "error": error.clone() },
            "ffmpeg": { "has_update": false, "online": false, "error": error }
        }),
        Err(error) => return Err(format!("Could not start update check: {error}")),
    };
    if !payload.is_object() {
        payload = serde_json::json!({});
    }
    if !is_commit_sha(BUILD_COMMIT) {
        disable_unsigned_installer(&mut payload);
    }
    if let Some(object) = payload.as_object_mut() {
        if is_commit_sha(BUILD_COMMIT) {
            *pending_update
                .0
                .lock()
                .map_err(|_| "The pending update state is unavailable.".to_owned())? = None;

            let updater = app
                .updater_builder()
                .version_comparator(|current, release| {
                    is_newer_updater_build(&current.to_string(), &release.version.to_string())
                })
                .timeout(Duration::from_secs(12))
                .build();

            let current_version = app.package_info().version.to_string();
            let check = match updater {
                Ok(updater) => updater.check().await,
                Err(_) => {
                    object.insert(
                        "repo".into(),
                        serde_json::json!({
                            "has_update": false,
                            "is_git": false,
                            "online": false,
                            "current_commit": BUILD_COMMIT,
                            "latest_commit": BUILD_COMMIT,
                            "commits_behind": 0,
                            "current_version": current_version,
                            "latest_version": current_version,
                            "installer_available": false,
                            "release_url": "https://github.com/jeongchaeul/JaneConverter/releases/tag/continuous",
                            "error": "The signed repository updater is not configured."
                        }),
                    );
                    let summary =
                        format_update_summary_value(&serde_json::Value::Object(object.clone()));
                    object.insert("message".into(), serde_json::Value::String(summary));
                    return Ok(payload);
                }
            };

            match check {
                Ok(Some(update)) => {
                    let latest_version = update.version.to_string();
                    let latest_commit =
                        build_metadata_commit(&latest_version).unwrap_or(BUILD_COMMIT);
                    let has_update = is_newer_updater_build(&current_version, &latest_version);
                    object.insert(
                        "repo".into(),
                        serde_json::json!({
                            "has_update": has_update,
                            "is_git": false,
                            "online": true,
                            "current_commit": BUILD_COMMIT,
                            "latest_commit": latest_commit,
                            "commits_behind": if has_update { 1 } else { 0 },
                            "current_version": current_version,
                            "latest_version": latest_version,
                            "installer_available": true,
                            "release_url": "https://github.com/jeongchaeul/JaneConverter/releases/tag/continuous",
                            "error": serde_json::Value::Null
                        }),
                    );
                    if has_update {
                        *pending_update
                            .0
                            .lock()
                            .map_err(|_| "The pending update state is unavailable.".to_owned())? =
                            Some(update);
                    }
                }
                Ok(None) => {
                    object.insert(
                        "repo".into(),
                        serde_json::json!({
                            "has_update": false,
                            "is_git": false,
                            "online": true,
                            "current_commit": BUILD_COMMIT,
                            "latest_commit": BUILD_COMMIT,
                            "commits_behind": 0,
                            "current_version": current_version,
                            "latest_version": current_version,
                            "installer_available": false,
                            "release_url": "https://github.com/jeongchaeul/JaneConverter/releases/tag/continuous",
                            "error": serde_json::Value::Null
                        }),
                    );
                }
                Err(error) => {
                    let error_message = error.to_string();
                    object.insert(
                        "repo".into(),
                        serde_json::json!({
                            "has_update": false,
                            "is_git": false,
                            "online": false,
                            "current_commit": BUILD_COMMIT,
                            "latest_commit": BUILD_COMMIT,
                            "commits_behind": 0,
                            "current_version": current_version,
                            "latest_version": current_version,
                            "installer_available": false,
                            "release_url": "https://github.com/jeongchaeul/JaneConverter/releases/tag/continuous",
                            "error": error_message
                        }),
                    );
                }
            }
        }
        let summary = format_update_summary_value(&serde_json::Value::Object(object.clone()));
        object.insert("message".into(), serde_json::Value::String(summary));
    }
    Ok(payload)
}

#[tauri::command]
pub async fn install_update(
    _app: tauri::AppHandle,
    pending_update: State<'_, PendingUpdate>,
) -> Result<(), String> {
    let update = pending_update
        .0
        .lock()
        .map_err(|_| "The pending update state is unavailable.".to_owned())?
        .take()
        .ok_or_else(|| "Check for updates again before installing.".to_owned())?;
    // Preserve a readable catalog snapshot before the signed installer runs.
    let fetched_dir = PathBuf::from(settings_get_internal().fetched_dir);
    let backup_root = data_root();
    tauri::async_runtime::spawn_blocking(move || {
        catalog::backup_for_update(&backup_root, &fetched_dir)
    })
    .await
    .map_err(|error| format!("Task execution error: {error}"))??;
    update
        .download_and_install(|_, _| {}, || {})
        .await
        .map_err(|_| {
            "The signed JaneConverter update could not be downloaded or installed.".to_owned()
        })?;

    #[cfg(not(target_os = "windows"))]
    _app.restart();

    Ok(())
}

#[tauri::command]
pub async fn update_engine(state: State<'_, AppState>) -> Result<serde_json::Value, String> {
    if state
        .active_job
        .lock()
        .map_err(|_| "The conversion registry is unavailable.".to_owned())?
        .is_some()
    {
        return Err("Wait for the active conversion to finish before updating yt-dlp.".into());
    }

    let engine = find_python();
    let mut command = Command::new(&engine);
    if !packaged_engine(&engine) {
        command.args(["run", "--locked", "janeconverter"]);
    }
    command.arg("--update-engine");
    command.current_dir(project_root());

    let output = tauri::async_runtime::spawn_blocking(move || {
        let cancel = std::sync::atomic::AtomicBool::new(false);
        crate::process::bounded_output(&mut command, Duration::from_secs(90), &cancel)
    })
    .await
    .map_err(|e| format!("Task execution error: {e}"))??;

    let payload = serde_json::from_slice::<serde_json::Value>(&output.stdout).ok();
    if !output.status.success()
        || payload
            .as_ref()
            .and_then(|v| v.get("success"))
            .and_then(serde_json::Value::as_bool)
            == Some(false)
    {
        if let Some(error_msg) = payload
            .as_ref()
            .and_then(|v| v.get("error"))
            .and_then(serde_json::Value::as_str)
            .filter(|s| !s.trim().is_empty())
        {
            return Err(error_msg.to_owned());
        }
        let stderr = String::from_utf8_lossy(&output.stderr).trim().to_owned();
        let stdout = String::from_utf8_lossy(&output.stdout).trim().to_owned();
        return Err(if !stderr.is_empty() {
            stderr
        } else if !stdout.is_empty() {
            stdout
        } else {
            "yt-dlp update failed.".to_owned()
        });
    }

    Ok(payload.unwrap_or_else(|| serde_json::json!({ "success": true })))
}

#[tauri::command]
pub fn get_chromium_cookie_policy() -> Result<bool, String> {
    #[cfg(target_os = "windows")]
    {
        use winreg::enums::{HKEY_CURRENT_USER, HKEY_LOCAL_MACHINE};
        use winreg::RegKey;
        for root in [
            RegKey::predef(HKEY_CURRENT_USER),
            RegKey::predef(HKEY_LOCAL_MACHINE),
        ] {
            for subkey in [
                r"Software\Policies\Microsoft\Edge",
                r"Software\Policies\Google\Chrome",
            ] {
                if let Ok(key) = root.open_subkey(subkey) {
                    if let Ok(val) = key.get_value::<u32, _>("ApplicationBoundEncryptionEnabled") {
                        if val == 0 {
                            return Ok(true);
                        }
                    }
                }
            }
        }
        Ok(false)
    }
    #[cfg(not(target_os = "windows"))]
    {
        Ok(false)
    }
}

pub fn set_chromium_cookie_policy_sync(enabled: bool) -> Result<bool, String> {
    #[cfg(target_os = "windows")]
    {
        use winreg::enums::{HKEY_CURRENT_USER, KEY_SET_VALUE};
        use winreg::RegKey;
        let hkcu = RegKey::predef(HKEY_CURRENT_USER);
        let targets = [
            r"Software\Policies\Microsoft\Edge",
            r"Software\Policies\Google\Chrome",
        ];

        let mut direct_ok = true;
        for target in targets {
            if enabled {
                if hkcu
                    .create_subkey(target)
                    .and_then(|(k, _)| k.set_value("ApplicationBoundEncryptionEnabled", &0u32))
                    .is_err()
                {
                    direct_ok = false;
                    break;
                }
            } else if let Ok(key) = hkcu.open_subkey_with_flags(target, KEY_SET_VALUE) {
                let _ = key.delete_value("ApplicationBoundEncryptionEnabled");
            }
        }

        if direct_ok {
            let current = get_chromium_cookie_policy().unwrap_or(false);
            if current == enabled {
                return Ok(enabled);
            }
        }

        // Direct write was blocked by Windows ACL or a legacy policy remains. Elevate via PowerShell Start-Process -Verb RunAs.
        // We strictly modify HKCU for enabling (per-user policy), and ensure both HKCU and any legacy HKLM keys are cleaned on disable.
        let ps_script = if enabled {
            r#"Start-Process cmd.exe -Verb RunAs -Wait -ArgumentList '/c reg add "HKCU\Software\Policies\Microsoft\Edge" /v ApplicationBoundEncryptionEnabled /t REG_DWORD /d 0 /f & reg add "HKCU\Software\Policies\Google\Chrome" /v ApplicationBoundEncryptionEnabled /t REG_DWORD /d 0 /f'"#
        } else {
            r#"Start-Process cmd.exe -Verb RunAs -Wait -ArgumentList '/c reg delete "HKCU\Software\Policies\Microsoft\Edge" /v ApplicationBoundEncryptionEnabled /f & reg delete "HKCU\Software\Policies\Google\Chrome" /v ApplicationBoundEncryptionEnabled /f & reg delete "HKLM\Software\Policies\Microsoft\Edge" /v ApplicationBoundEncryptionEnabled /f & reg delete "HKLM\Software\Policies\Google\Chrome" /v ApplicationBoundEncryptionEnabled /f'"#
        };

        let mut ps_cmd = std::process::Command::new("powershell");
        ps_cmd.args(["-NoProfile", "-NonInteractive", "-Command", ps_script]);
        #[cfg(target_os = "windows")]
        {
            use std::os::windows::process::CommandExt;
            ps_cmd.creation_flags(crate::paths::CREATE_NO_WINDOW);
        }
        let status = ps_cmd
            .status()
            .map_err(|e| format!("Could not launch administrator setup: {e}"))?;

        if !status.success() {
            return Err("Administrator approval was declined or cancelled.".into());
        }

        let current = get_chromium_cookie_policy().unwrap_or(false);
        if current == enabled {
            Ok(enabled)
        } else {
            Err("Windows policy was not updated. If a UAC prompt appeared, please ensure you select 'Yes'.".into())
        }
    }
    #[cfg(not(target_os = "windows"))]
    {
        Ok(enabled)
    }
}

#[tauri::command]
pub async fn set_chromium_cookie_policy(enabled: bool) -> Result<bool, String> {
    tauri::async_runtime::spawn_blocking(move || set_chromium_cookie_policy_sync(enabled))
        .await
        .map_err(|e| format!("Task execution error: {e}"))?
}

#[tauri::command]
pub fn notify_attention(app: tauri::AppHandle) {
    notify_user_attention(&app);
}

#[tauri::command]
pub fn window_minimize(window: tauri::Window) -> Result<(), String> {
    window.minimize().map_err(|e| e.to_string())
}

#[tauri::command]
pub fn window_start_dragging(window: tauri::Window) -> Result<(), String> {
    window.start_dragging().map_err(|e| e.to_string())
}

#[tauri::command]
pub fn window_toggle_maximize(window: tauri::Window) -> Result<bool, String> {
    if window.is_maximized().map_err(|e| e.to_string())? {
        window.unmaximize().map_err(|e| e.to_string())?;
        Ok(false)
    } else {
        window.maximize().map_err(|e| e.to_string())?;
        Ok(true)
    }
}

#[tauri::command]
pub fn window_close(
    app: tauri::AppHandle,
    state: State<'_, crate::AppState>,
    window: tauri::Window,
) -> Result<(), String> {
    if window.label() == "main" {
        crate::cleanup_app_state(&state);
        let res = window.close().map_err(|e| e.to_string());
        app.exit(0);
        res
    } else {
        window.close().map_err(|e| e.to_string())
    }
}

#[tauri::command]
pub fn window_is_maximized(window: tauri::Window) -> Result<bool, String> {
    window.is_maximized().map_err(|e| e.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicUsize, Ordering};
    use std::sync::{Arc, Barrier, Mutex, RwLock};
    use std::thread;
    use std::time::Duration;

    #[test]
    fn concurrent_settings_save_lock_acquisitions_serialize_without_would_block() {
        let gate = Arc::new(RwLock::new(()));
        let writer = Arc::new(Mutex::new(()));
        let barrier = Arc::new(Barrier::new(2));
        let active = Arc::new(AtomicUsize::new(0));
        let max_active = Arc::new(AtomicUsize::new(0));

        let handles: Vec<_> = (0..2)
            .map(|_| {
                let gate = Arc::clone(&gate);
                let writer = Arc::clone(&writer);
                let barrier = Arc::clone(&barrier);
                let active = Arc::clone(&active);
                let max_active = Arc::clone(&max_active);
                thread::spawn(move || {
                    barrier.wait();
                    let guards = acquire_settings_save_guards(&gate, &writer)
                        .expect("concurrent settings_save must queue, not fail");
                    let current = active.fetch_add(1, Ordering::SeqCst) + 1;
                    max_active.fetch_max(current, Ordering::SeqCst);
                    thread::sleep(Duration::from_millis(30));
                    active.fetch_sub(1, Ordering::SeqCst);
                    drop(guards);
                })
            })
            .collect();

        for handle in handles {
            handle.join().expect("thread should finish cleanly");
        }
        assert_eq!(max_active.load(Ordering::SeqCst), 1);
    }

    #[test]
    fn settings_save_reports_library_move_while_storage_operation_holds_gate() {
        let gate = RwLock::new(());
        let writer = Mutex::new(());
        let _storage_guard = gate.write().expect("acquire storage gate write lock");

        let error = acquire_settings_save_guards(&gate, &writer)
            .err()
            .expect("settings save must be rejected during a storage operation");
        assert_eq!(error, "A library move is already running.");
    }

    #[test]
    fn conversion_read_gate_blocks_only_for_storage_operations() {
        let gate = RwLock::new(());
        let writer = Mutex::new(());

        {
            let guards =
                acquire_settings_save_guards(&gate, &writer).expect("acquire settings save guards");
            assert!(gate.try_read().is_ok());
            drop(guards);
        }

        let _storage_guard = gate.write().expect("acquire storage gate write lock");
        assert!(matches!(
            gate.try_read(),
            Err(std::sync::TryLockError::WouldBlock)
        ));
    }
}
