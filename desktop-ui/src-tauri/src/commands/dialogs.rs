use crate::library;
use crate::AppState;
use rfd::FileDialog;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;
use tauri::State;

#[tauri::command]
pub async fn choose_file() -> Option<String> {
    tauri::async_runtime::spawn_blocking(|| {
        FileDialog::new()
            .set_title("Choose media file")
            .pick_file()
            .map(|path| path.display().to_string())
    })
    .await
    .ok()
    .flatten()
}

#[tauri::command]
pub async fn choose_files() -> Vec<String> {
    tauri::async_runtime::spawn_blocking(|| {
        FileDialog::new()
            .set_title("Choose media files")
            .pick_files()
            .map(|paths| {
                paths
                    .into_iter()
                    .map(|path| path.display().to_string())
                    .collect()
            })
            .unwrap_or_default()
    })
    .await
    .unwrap_or_default()
}

#[tauri::command]
pub async fn choose_folder() -> Option<String> {
    tauri::async_runtime::spawn_blocking(|| {
        FileDialog::new()
            .set_title("Choose export folder")
            .pick_folder()
            .map(|path| path.display().to_string())
    })
    .await
    .ok()
    .flatten()
}

#[tauri::command]
pub async fn export_log_file(
    content: String,
    default_filename: Option<String>,
) -> Result<Option<String>, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let name = default_filename.unwrap_or_else(|| "janeconverter-logs.txt".to_string());
        let path = FileDialog::new()
            .set_title("Export Console Logs")
            .set_file_name(&name)
            .add_filter("Text File (*.txt)", &["txt"])
            .add_filter("Log File (*.log)", &["log"])
            .save_file();

        if let Some(path) = path {
            fs::write(&path, content.as_bytes())
                .map_err(|error| format!("Could not save log file: {error}"))?;
            Ok(Some(path.display().to_string()))
        } else {
            Ok(None)
        }
    })
    .await
    .map_err(|error| format!("Task execution error: {error}"))?
}

fn spawn_system_open(target: &Path) -> Result<(), String> {
    #[cfg(target_os = "windows")]
    {
        Command::new("explorer")
            .arg(target)
            .spawn()
            .map_err(|error| error.to_string())?;
    }
    #[cfg(target_os = "macos")]
    {
        Command::new("open")
            .arg(target)
            .spawn()
            .map_err(|error| error.to_string())?;
    }
    #[cfg(all(unix, not(target_os = "macos")))]
    {
        Command::new("xdg-open")
            .arg(target)
            .spawn()
            .map_err(|error| error.to_string())?;
    }
    Ok(())
}

fn spawn_file_manager_select(target: &Path) -> Result<(), String> {
    #[cfg(target_os = "windows")]
    {
        use std::os::windows::process::CommandExt;
        let mut command = Command::new("explorer");
        if target.is_file() {
            command.raw_arg(format!("/select,\"{}\"", target.display()));
        } else {
            command.arg(target);
        }
        command.spawn().map_err(|error| error.to_string())?;
    }
    #[cfg(target_os = "macos")]
    {
        let mut command = Command::new("open");
        if target.is_file() {
            command.arg("-R");
        }
        command.arg(target);
        command.spawn().map_err(|error| error.to_string())?;
    }
    #[cfg(all(unix, not(target_os = "macos")))]
    {
        let folder = if target.is_file() {
            target.parent().unwrap_or(target)
        } else {
            target
        };
        Command::new("xdg-open")
            .arg(folder)
            .spawn()
            .map_err(|error| error.to_string())?;
    }
    Ok(())
}

fn open_path_sync(path: &str) -> Result<(), String> {
    let resolved = library::resolve_existing_path(path)
        .unwrap_or_else(|| PathBuf::from(library::clean_windows_path(path)));
    let raw_target = if resolved.exists() {
        resolved
    } else if let Some(parent) = resolved.parent() {
        if parent.exists() {
            parent.to_path_buf()
        } else {
            resolved
        }
    } else {
        resolved
    };
    if !raw_target.exists() {
        return Err("That file or folder no longer exists.".into());
    }
    let canonical = fs::canonicalize(&raw_target)
        .map_err(|error| format!("Could not resolve path: {error}"))?;
    let target = PathBuf::from(library::clean_windows_path(
        &canonical.display().to_string(),
    ));
    spawn_file_manager_select(&target)
}

#[tauri::command]
pub async fn open_path(path: String) -> Result<(), String> {
    tauri::async_runtime::spawn_blocking(move || open_path_sync(&path))
        .await
        .map_err(|error| format!("Task execution error: {error}"))?
}

fn open_file_sync(path: &str) -> Result<(), String> {
    let resolved = library::resolve_existing_path(path)
        .unwrap_or_else(|| PathBuf::from(library::clean_windows_path(path)));
    let target = if resolved.is_dir() {
        library::first_media_file_in_dir(&resolved).unwrap_or(resolved)
    } else {
        resolved
    };
    if !target.exists() {
        return Err("That media file no longer exists.".into());
    }
    if target.is_dir() {
        return open_path_sync(&target.display().to_string());
    }
    let sym_meta = fs::symlink_metadata(&target)
        .map_err(|error| format!("Could not inspect file metadata: {error}"))?;
    if sym_meta.file_type().is_symlink() {
        return Err("Opening symbolic links is not supported.".into());
    }
    if !library::openable_file_extension(&target) {
        return Err("Only supported media, DAW project, and metadata files can be opened.".into());
    }
    let canonical = fs::canonicalize(&target)
        .map_err(|error| format!("Could not resolve file path: {error}"))?;
    let clean_target = PathBuf::from(library::clean_windows_path(
        &canonical.display().to_string(),
    ));
    spawn_system_open(&clean_target)
}

#[tauri::command]
pub async fn open_file(path: String) -> Result<(), String> {
    tauri::async_runtime::spawn_blocking(move || open_file_sync(&path))
        .await
        .map_err(|error| format!("Task execution error: {error}"))?
}

#[tauri::command]
pub fn open_url(state: State<'_, AppState>, url: String) -> Result<(), String> {
    let value = url.trim();
    let parsed = url::Url::parse(value)
        .map_err(|_| "Only http and https URLs can be opened.".to_string())?;
    if !matches!(parsed.scheme(), "http" | "https") {
        return Err("Only http and https URLs can be opened.".into());
    }
    let is_active_access_link = state
        .access
        .lock()
        .ok()
        .and_then(|access| {
            access
                .as_ref()
                .map(|server| server.link.trim_end_matches('/') == value.trim_end_matches('/'))
        })
        .unwrap_or(false);

    let is_local_ipv4 = |ip: &std::net::Ipv4Addr| {
        ip.is_loopback() || ip.is_unspecified() || ip.is_private() || ip.is_link_local()
    };
    let is_local_host = match parsed.host() {
        Some(url::Host::Domain(domain)) => {
            let d = domain.trim_end_matches('.').to_ascii_lowercase();
            d == "localhost" || d.ends_with(".localhost") || d.ends_with(".local")
        }
        Some(url::Host::Ipv4(ip)) => is_local_ipv4(&ip),
        Some(url::Host::Ipv6(ip)) => {
            ip.is_loopback()
                || ip.is_unspecified()
                || (ip.segments()[0] & 0xfe00) == 0xfc00
                || (ip.segments()[0] & 0xffc0) == 0xfe80
                || ip.to_ipv4_mapped().is_some_and(|v4| is_local_ipv4(&v4))
        }
        None => true,
    };
    if !is_active_access_link && is_local_host {
        return Err("Opening local or loopback addresses in external browsers is blocked.".into());
    }
    #[cfg(target_os = "windows")]
    {
        use std::ffi::OsStr;
        use std::os::windows::ffi::OsStrExt;

        #[link(name = "shell32")]
        extern "system" {
            fn ShellExecuteW(
                hwnd: *mut std::ffi::c_void,
                lpOperation: *const u16,
                lpFile: *const u16,
                lpParameters: *const u16,
                lpDirectory: *const u16,
                nShowCmd: i32,
            ) -> isize;
        }

        let op: Vec<u16> = OsStr::new("open").encode_wide().chain(Some(0)).collect();
        let file: Vec<u16> = OsStr::new(value).encode_wide().chain(Some(0)).collect();
        let res = unsafe {
            ShellExecuteW(
                std::ptr::null_mut(),
                op.as_ptr(),
                file.as_ptr(),
                std::ptr::null(),
                std::ptr::null(),
                1,
            )
        };
        if res <= 32 {
            return Err(format!(
                "Could not open URL with default browser (error code {res})."
            ));
        }
    }
    #[cfg(target_os = "macos")]
    {
        Command::new("open")
            .arg(value)
            .spawn()
            .map_err(|error| error.to_string())?;
    }
    #[cfg(all(unix, not(target_os = "macos")))]
    {
        Command::new("xdg-open")
            .arg(value)
            .spawn()
            .map_err(|error| error.to_string())?;
    }
    Ok(())
}
