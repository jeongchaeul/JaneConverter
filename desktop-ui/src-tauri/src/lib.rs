mod access;
mod catalog;
pub mod commands;
mod facebook_capture;
pub mod instances;
mod library;
mod model;
mod native_log;
mod paths;
mod process;
mod social_photo_capture;
mod telemetry;

use commands::*;
pub use instances::{
    acquire_instance_slot, bring_active_window_to_top, InstanceGuard, MAX_INSTANCES,
};

use model::{FacebookPhotoManifest, SocialPhotoManifest};
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, AtomicU64};
use std::sync::{mpsc, Arc, Mutex, RwLock};
use std::time::Instant;
use tauri::WebviewWindow;

pub const BUILD_COMMIT: &str = match option_env!("JANECONVERTER_BUILD_COMMIT") {
    Some(commit) => commit,
    None => "unknown",
};

pub(crate) const LEAN_WEBVIEW_ARGS: &str = "--disable-background-networking --disable-component-update --disable-sync --disable-default-apps --disable-extensions --renderer-process-limit=1 --js-flags=--optimize-for-size --disk-cache-size=1048576 --media-cache-size=1048576 --disable-domain-reliability --disable-client-side-phishing-detection --no-pings --disable-speech-api --no-first-run --disable-features=msWebOOUI,msPdfOOUI,msSmartScreenProtection,Translate,BackForwardCache,OptimizationHints,OptimizationGuideModelDownloading,MediaRouter,AutofillServerCommunication,InterestFeedContentSuggestions,Spellcheck";

#[derive(Default)]
pub struct PendingUpdate(pub(crate) Mutex<Option<tauri_plugin_updater::Update>>);

pub(crate) type FacebookRefreshWaiters =
    std::collections::HashMap<String, (String, mpsc::Sender<Vec<String>>)>;

#[derive(Clone)]
pub struct FacebookCaptureSession {
    pub(crate) window: WebviewWindow,
    pub(crate) profile: PathBuf,
    pub(crate) refresh_waiters: Arc<Mutex<FacebookRefreshWaiters>>,
    pub(crate) refresh_function: String,
    pub(crate) created: Instant,
    pub(crate) in_use: Arc<AtomicBool>,
}

pub(crate) type FacebookManifestEntry = (String, FacebookPhotoManifest, std::time::Instant);
pub(crate) type FacebookManifestStore =
    Arc<Mutex<std::collections::HashMap<String, FacebookManifestEntry>>>;
pub(crate) type SocialManifestEntry = (String, SocialPhotoManifest, std::time::Instant);
pub(crate) type SocialManifestStore =
    Arc<Mutex<std::collections::HashMap<String, SocialManifestEntry>>>;

#[derive(Clone)]
pub struct AppState {
    pub(crate) active_child: Arc<Mutex<Option<Arc<Mutex<std::process::Child>>>>>,
    pub(crate) active_stdin: process::SharedChildStdinSlot,
    pub(crate) active_cancel: Arc<Mutex<Option<Arc<AtomicBool>>>>,
    pub(crate) playlist_cancel: Arc<Mutex<Option<Arc<AtomicBool>>>>,
    pub(crate) active_paused: Arc<AtomicBool>,
    pub(crate) active_job: Arc<Mutex<Option<String>>>,
    pub(crate) storage_operation: Arc<Mutex<()>>,
    // Lock ordering across the backend: storage_operation -> settings_gate ->
    // (settings_write | active_job). Storage operations take the write side of
    // settings_gate; settings_save takes a read side plus settings_write; and
    // start_conversion takes a read side while claiming active_job.
    pub(crate) settings_gate: Arc<RwLock<()>>,
    pub(crate) settings_write: Arc<Mutex<()>>,
    pub(crate) sequence: Arc<AtomicU64>,
    pub(crate) access: Arc<Mutex<Option<access::AccessServer>>>,
    pub(crate) facebook_captures:
        Arc<Mutex<std::collections::HashMap<String, FacebookCaptureSession>>>,
    pub(crate) facebook_manifests: FacebookManifestStore,
    pub(crate) facebook_probe_cancels:
        Arc<Mutex<std::collections::HashMap<String, Arc<AtomicBool>>>>,
    pub(crate) social_captures: Arc<Mutex<std::collections::HashMap<String, WebviewWindow>>>,
    pub(crate) social_manifests: SocialManifestStore,
}

impl Default for AppState {
    fn default() -> Self {
        Self {
            active_child: Arc::new(Mutex::new(None)),
            active_stdin: Arc::new(Mutex::new(None)),
            active_cancel: Arc::new(Mutex::new(None)),
            playlist_cancel: Arc::new(Mutex::new(None)),
            active_paused: Arc::new(AtomicBool::new(false)),
            active_job: Arc::new(Mutex::new(None)),
            storage_operation: Arc::new(Mutex::new(())),
            settings_gate: Arc::new(RwLock::new(())),
            settings_write: Arc::new(Mutex::new(())),
            sequence: Arc::new(AtomicU64::new(1)),
            access: Arc::new(Mutex::new(None)),
            facebook_captures: Arc::new(Mutex::new(std::collections::HashMap::new())),
            facebook_manifests: Arc::new(Mutex::new(std::collections::HashMap::new())),
            facebook_probe_cancels: Arc::new(Mutex::new(std::collections::HashMap::new())),
            social_captures: Arc::new(Mutex::new(std::collections::HashMap::new())),
            social_manifests: Arc::new(Mutex::new(std::collections::HashMap::new())),
        }
    }
}

pub(crate) fn cleanup_app_state(state: &AppState) {
    if let Ok(mut cancels) = state.facebook_probe_cancels.lock() {
        for (_, flag) in cancels.drain() {
            flag.store(true, std::sync::atomic::Ordering::Relaxed);
        }
    }
    close_all_social_captures(&state.social_captures);
    close_all_facebook_captures(&state.facebook_captures);
    if let Ok(mut access) = state.access.lock() {
        *access = None;
    }
    if let Ok(mut guard) = state.active_child.lock() {
        if let Some(child) = guard.take() {
            if let Ok(mut proc) = child.lock() {
                process::terminate_child(&mut proc);
            }
        }
    }
}

/// Handles `--self-check` before the window or webview is created, so a broken
/// install reports its resolved paths instead of failing silently in the UI.
pub fn try_self_check() {
    let requested = std::env::args().any(|argument| argument == "--self-check");
    if !requested {
        return;
    }
    let (report, healthy) = native_log::self_check();
    println!("{report}");
    if !healthy {
        eprintln!("self-check: resolved runtime is incomplete");
    }
    std::process::exit(if healthy { 0 } else { 1 });
}

/// Parses the arguments passed after the executable name for the `--headless`
/// passthrough. The first `--headless` before a `--` terminator is stripped and
/// every other argument is preserved in order. With no remaining arguments the
/// engine receives `--help` so a bare `--headless` invocation explains itself.
/// Once a `--` terminator appears before `--headless`, the flag is not
/// recognized and `None` is returned.
pub fn parse_headless_args<I, S>(args: I) -> Option<Vec<String>>
where
    I: IntoIterator<Item = S>,
    S: Into<String>,
{
    let mut remaining = Vec::new();
    let mut found = false;
    for argument in args {
        let argument = argument.into();
        if !found {
            if argument == "--" {
                break;
            }
            if argument == "--headless" {
                found = true;
                continue;
            }
        }
        remaining.push(argument);
    }
    if !found {
        return None;
    }
    if remaining.is_empty() {
        remaining.push("--help".to_owned());
    }
    Some(remaining)
}

/// Resolves the working directory a `--headless` run should hand to the engine.
///
/// A Linux AppImage mounts its payload on a read only squashfs path such as
/// `/tmp/.mount_JaneCoxxxxxx`, so `paths::project_root()` is not a writable
/// directory there and any relative path the caller typed would resolve
/// against the mounted image instead of their shell. The AppImage runtime
/// exports `OWD` with the directory the user launched the image from, which is
/// exactly the directory their relative paths refer to. Every other launch
/// shape (plain binary, `cargo run`, packaged install) keeps the caller's real
/// working directory.
pub fn resolve_headless_working_dir(
    appimage: Option<&std::ffi::OsStr>,
    owd: Option<&std::ffi::OsStr>,
    cwd: Option<PathBuf>,
) -> Option<PathBuf> {
    if let (Some(appimage), Some(owd)) = (appimage, owd) {
        if !appimage.is_empty() && !owd.is_empty() {
            return Some(PathBuf::from(owd));
        }
    }
    cwd
}

/// Handles `--headless` before any GUI setup or instance guard work, forwarding
/// the remaining arguments to the Python engine with inherited standard streams
/// so the caller can read stdout/stderr and supply stdin.
pub fn try_headless() {
    let Some(args) = parse_headless_args(std::env::args().skip(1)) else {
        return;
    };
    let python = paths::find_python();
    let packaged = paths::packaged_engine(&python);
    let project_root = paths::project_root();
    let mut command = std::process::Command::new(&python);
    let mut python_path_dirs: Vec<PathBuf> = Vec::new();
    if !packaged {
        let is_uv = python
            .file_name()
            .and_then(|name| name.to_str())
            .is_some_and(|name| {
                name.eq_ignore_ascii_case("uv") || name.eq_ignore_ascii_case("uv.exe")
            });
        if is_uv {
            // `--project` makes `uv` read `pyproject.toml` and `uv.lock` from
            // the checkout, so `--locked` and the package import both hold from
            // any caller directory. Without it `uv` would look in the caller's
            // directory and fail outside the repository.
            command
                .arg("run")
                .arg("--project")
                .arg(&project_root)
                .arg("--locked")
                .args(["python", "-m", "janeconverter.cli"]);
        } else {
            // A bare interpreter has no project discovery of its own, so expose
            // the checkout's `src` on `PYTHONPATH` while preserving whatever
            // the caller already had there.
            command.args(["-m", "janeconverter.cli"]);
            python_path_dirs.push(project_root.join("src"));
        }
    }
    if !python_path_dirs.is_empty() {
        if let Some(existing) = std::env::var_os("PYTHONPATH") {
            python_path_dirs.extend(std::env::split_paths(&existing));
        }
        if let Ok(joined) = std::env::join_paths(python_path_dirs) {
            command.env("PYTHONPATH", joined);
        }
    }
    let cwd = std::env::current_dir().ok();
    // `OWD` arrives from the environment, so only honor a resolved directory
    // that still exists. Anything else keeps the caller's real directory.
    let working_dir = match resolve_headless_working_dir(
        std::env::var_os("APPIMAGE").as_deref(),
        std::env::var_os("OWD").as_deref(),
        cwd.clone(),
    ) {
        Some(dir) if dir.is_dir() => Some(dir),
        _ => cwd.filter(|dir| dir.is_dir()),
    };
    command
        .args(&args)
        .env("PYTHONUNBUFFERED", "1")
        .stdin(std::process::Stdio::inherit())
        .stdout(std::process::Stdio::inherit())
        .stderr(std::process::Stdio::inherit());
    if let Some(dir) = working_dir {
        command.current_dir(dir);
    }
    paths::prepare_command(&mut command);
    // `prepare_command` sets CREATE_NO_WINDOW on Windows for GUI-spawned
    // children. Headless mode keeps inherited stdio handles, which still point
    // at the caller's terminal or pipes, and leaving CREATE_NO_WINDOW in place
    // prevents a second console window from appearing when the desktop binary
    // runs under the Windows GUI subsystem.
    match command.status() {
        Ok(status) => std::process::exit(status.code().unwrap_or(1)),
        Err(error) => {
            eprintln!("headless: could not start the Python engine: {error}");
            std::process::exit(1);
        }
    }
}

fn parse_env_flag(value: Option<&str>) -> bool {
    value
        .map(|value| {
            matches!(
                value.trim().to_ascii_lowercase().as_str(),
                "1" | "true" | "yes" | "on"
            )
        })
        .unwrap_or(false)
}

/// Decides whether JaneConverter should force WebKitGTK off its DMA-BUF
/// renderer at startup. An explicit `WEBKIT_DISABLE_DMABUF_RENDERER` always
/// wins, then the JaneConverter overrides, and only then the GPU vendor
/// default: NVIDIA needs DMA-BUF disabled to launch reliably, while Intel and
/// AMD keep it enabled so WebKitGTK does not allocate software RGBA backing
/// buffers in CPU RAM.
pub fn should_disable_linux_dmabuf(
    existing_webkit_env: Option<&str>,
    enable_override: Option<&str>,
    disable_override: Option<&str>,
    has_nvidia: bool,
) -> bool {
    if existing_webkit_env.is_some() {
        return false;
    }
    if parse_env_flag(disable_override) {
        return true;
    }
    if parse_env_flag(enable_override) {
        return false;
    }
    has_nvidia
}

/// Environment caps applied to the WebKitGTK stack on Linux when the user has
/// not already set them. `JSC_useFTLJIT=0` drops the heavy tier-3 FTL compiler
/// (baseline and DFG JIT stay active), `MALLOC_ARENA_MAX=2` bounds glibc arenas
/// in the WebKit child processes, and `G_SLICE=always-malloc` stops the GLib
/// slice allocator from hoarding freed blocks.
pub fn linux_webview_memory_env() -> [(&'static str, &'static str); 3] {
    [
        ("JSC_useFTLJIT", "0"),
        ("MALLOC_ARENA_MAX", "2"),
        ("G_SLICE", "always-malloc"),
    ]
}

#[cfg(all(target_os = "linux", target_env = "gnu"))]
fn trim_linux_heap() {
    extern "C" {
        fn malloc_trim(pad: usize) -> std::ffi::c_int;
    }
    unsafe {
        let _ = malloc_trim(0);
    }
}

#[cfg(all(target_os = "linux", not(target_env = "gnu")))]
fn trim_linux_heap() {}

fn is_app_state_idle(state: &AppState) -> bool {
    let no_job = state
        .active_job
        .lock()
        .map(|g| g.is_none())
        .unwrap_or(false);
    let no_access = state.access.lock().map(|g| g.is_none()).unwrap_or(false);
    let no_fb = state
        .facebook_captures
        .lock()
        .map(|g| g.is_empty())
        .unwrap_or(false);
    let no_social = state
        .social_captures
        .lock()
        .map(|g| g.is_empty())
        .unwrap_or(false);
    no_job && no_access && no_fb && no_social
}

#[cfg(target_os = "windows")]
fn trim_windows_working_set() {
    extern "system" {
        fn GetCurrentProcess() -> isize;
        fn SetProcessWorkingSetSize(
            h_process: isize,
            dw_minimum_working_set_size: usize,
            dw_maximum_working_set_size: usize,
        ) -> i32;
    }
    unsafe {
        let _ = SetProcessWorkingSetSize(GetCurrentProcess(), usize::MAX, usize::MAX);
    }
}

#[cfg(target_os = "linux")]
fn configure_linux_webview_memory_management(window: &WebviewWindow, state: AppState) {
    use webkit2gtk::{CacheModel, WebContextExt, WebViewExt};

    let _ = window.with_webview(move |webview| {
        if let Some(context) = webview.inner().context() {
            context.set_cache_model(CacheModel::DocumentViewer);
        }
    });

    let webview_window = window.clone();
    let was_minimized = Arc::new(AtomicBool::new(false));
    window.on_window_event(move |event| match event {
        tauri::WindowEvent::Focused(false) => {
            let _ = webview_window.with_webview(|webview| {
                if let Some(context) = webview.inner().context() {
                    context.clear_cache();
                }
            });
            catalog::clear_cache();
            library::clear_timings_cache();
            trim_linux_heap();
        }
        tauri::WindowEvent::Resized(_) => {
            let minimized = webview_window.is_minimized().unwrap_or(false);
            if minimized && !was_minimized.swap(true, std::sync::atomic::Ordering::Relaxed) {
                catalog::clear_cache();
                library::clear_timings_cache();
                if is_app_state_idle(&state) {
                    telemetry::drop_sampler();
                }
                trim_linux_heap();
            } else if !minimized {
                was_minimized.store(false, std::sync::atomic::Ordering::Relaxed);
            }
        }
        _ => {}
    });
}

#[cfg(target_os = "windows")]
fn set_webview_memory_state(
    window: &WebviewWindow,
    low_memory: bool,
    action: WebviewSuspendAction,
) {
    let _ = window.with_webview(move |webview| {
        use webview2_com::Microsoft::Web::WebView2::Win32::{
            ICoreWebView2_19, ICoreWebView2_3, COREWEBVIEW2_MEMORY_USAGE_TARGET_LEVEL_LOW,
            COREWEBVIEW2_MEMORY_USAGE_TARGET_LEVEL_NORMAL,
        };
        use windows_core::Interface;

        unsafe {
            if let Ok(core) = webview.controller().CoreWebView2() {
                if let Ok(core19) = core.cast::<ICoreWebView2_19>() {
                    let level = if low_memory {
                        COREWEBVIEW2_MEMORY_USAGE_TARGET_LEVEL_LOW
                    } else {
                        COREWEBVIEW2_MEMORY_USAGE_TARGET_LEVEL_NORMAL
                    };
                    let _ = core19.SetMemoryUsageTargetLevel(level);
                }
                if let Ok(core3) = core.cast::<ICoreWebView2_3>() {
                    match action {
                        WebviewSuspendAction::None => {}
                        WebviewSuspendAction::Resume => {
                            let _ = core3.Resume();
                        }
                        WebviewSuspendAction::TrySuspend => {
                            let handler = webview2_com::TrySuspendCompletedHandler::create(
                                Box::new(|_result, _succeeded| Ok(())),
                            );
                            let _ = core3.TrySuspend(&handler);
                        }
                    }
                }
            }
        }
    });
}

#[cfg(target_os = "windows")]
enum WebviewSuspendAction {
    None,
    Resume,
    TrySuspend,
}

#[cfg(target_os = "windows")]
fn configure_webview_memory_management(window: &WebviewWindow, state: AppState) {
    let webview_window = window.clone();
    let was_minimized = Arc::new(AtomicBool::new(false));
    window.on_window_event(move |event| match event {
        tauri::WindowEvent::Focused(focused) => {
            if *focused {
                set_webview_memory_state(&webview_window, false, WebviewSuspendAction::Resume);
            } else {
                set_webview_memory_state(&webview_window, true, WebviewSuspendAction::None);
                catalog::clear_cache();
                library::clear_timings_cache();
                trim_windows_working_set();
            }
        }
        tauri::WindowEvent::Resized(_) => {
            let minimized = webview_window.is_minimized().unwrap_or(false);
            if minimized && !was_minimized.swap(true, std::sync::atomic::Ordering::Relaxed) {
                catalog::clear_cache();
                library::clear_timings_cache();
                if is_app_state_idle(&state) {
                    telemetry::drop_sampler();
                    set_webview_memory_state(
                        &webview_window,
                        true,
                        WebviewSuspendAction::TrySuspend,
                    );
                }
                trim_windows_working_set();
            } else if !minimized && was_minimized.swap(false, std::sync::atomic::Ordering::Relaxed)
            {
                set_webview_memory_state(&webview_window, false, WebviewSuspendAction::Resume);
            }
        }
        _ => {}
    });
}

pub fn run() {
    let builder = tauri::Builder::default();
    #[cfg(feature = "updater")]
    let builder = builder.plugin(tauri_plugin_updater::Builder::new().build());

    builder
        .manage(AppState::default())
        .manage(PendingUpdate::default())
        .setup(|app| {
            telemetry::init_at_startup(paths::performance_monitor_enabled_setting());
            let _ = std::thread::Builder::new()
                .name("jane-startup-bg".into())
                .spawn(|| {
                    sweep_stale_webview_profiles_sync();
                    native_log::log_startup();
                    std::thread::sleep(std::time::Duration::from_secs(5));
                    #[cfg(target_os = "windows")]
                    trim_windows_working_set();
                    #[cfg(target_os = "linux")]
                    trim_linux_heap();
                });
            #[cfg(any(target_os = "windows", target_os = "linux"))]
            {
                use tauri::Manager;
                let state = app.state::<AppState>().inner().clone();
                if let Some(window) = app.get_webview_window("main") {
                    #[cfg(target_os = "windows")]
                    configure_webview_memory_management(&window, state);
                    #[cfg(target_os = "linux")]
                    configure_linux_webview_memory_management(&window, state);
                }
            }
            let _ = app;
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            runtime_info,
            hardware_snapshot,
            settings_get,
            settings_save,
            native_log_path,
            runtime_self_check,
            choose_bug_report_attachments,
            collect_bug_report_diagnostics,
            submit_bug_report,
            set_data_root_path,
            choose_file,
            choose_files,
            choose_folder,
            choose_flp_file,
            choose_als_file,
            als_inspect,
            als_migrate,
            flp_inspect,
            flp_downgrade,
            flp_detect_installed,
            choose_3d_model_file,
            rw_choose_3d_model_files,
            rw_discover_batch_sources,
            rw_choose_3d_folder,
            choose_rw_file,
            rw_detect_blender,
            rw_inspect,
            rw_convert,
            rw_setup_addons,
            mesh3d_convert,
            choose_universal_file,
            universal_capabilities,
            universal_convert,
            open_path,
            open_file,
            open_url,
            capture_facebook_album,
            cancel_facebook_album,
            capture_social_post_photos,
            cancel_social_post_photos,
            start_conversion,
            requeue_track,
            pause_conversion,
            resume_conversion,
            cancel_conversion,
            load_playlist,
            cancel_playlist,
            conversion_history,
            scan_library,
            is_converted_library_path,
            recent_conversions,
            clear_conversion_timings,
            drag_library_file,
            get_thumbnail,
            move_library,
            move_fetched_folder,
            delete_library_entry,
            create_access_link,
            access_status,
            fetched_media,
            access_diagnostics,
            fetched_media_thumbnail,
            discard_fetched_media,
            clear_access_link,
            relaunch,
            notify_attention,
            check_updates,
            install_update,
            update_engine,
            export_log_file,
            set_taskbar_progress,
            get_chromium_cookie_policy,
            set_chromium_cookie_policy,
            path_size,
            window_minimize,
            window_start_dragging,
            window_toggle_maximize,
            window_close,
            window_is_maximized,
        ])
        .on_window_event(|window, event| {
            if window.label() == "main" && matches!(event, tauri::WindowEvent::Destroyed) {
                use tauri::Manager;
                let app_handle = window.app_handle();
                cleanup_app_state(&app_handle.state::<AppState>());
                app_handle.exit(0);
            }
        })
        .build(tauri::generate_context!())
        .expect("error while building JaneConverter Desktop")
        .run(|app_handle, event| {
            if let tauri::RunEvent::Exit = event {
                use tauri::Manager;
                let state = app_handle.state::<AppState>();
                cleanup_app_state(&state);
            }
        });
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::model::ConversionRequest;

    #[test]
    fn cancellation_only_matches_the_active_job() {
        assert!(job_is_active(Some("conversion-123"), " conversion-123 "));
        assert!(!job_is_active(Some("conversion-123"), "conversion-stale"));
        assert!(!job_is_active(None, "conversion-123"));
    }

    #[test]
    fn facebook_refresh_ids_are_strictly_bounded() {
        assert!(valid_refresh_request_id("0123456789abcdef0123456789abcdef"));
        assert!(!valid_refresh_request_id("0123456789abcdef"));
        assert!(valid_facebook_photo_id("123456789"));
        assert!(!valid_facebook_photo_id("123"));
        assert!(!valid_facebook_photo_id("12abc6789"));
    }

    #[test]
    fn settings_default_is_project_local() {
        assert!(paths::default_output_dir().ends_with("converted"));
    }

    #[test]
    fn project_root_contains_converter_engine() {
        assert!(paths::project_root()
            .join("src")
            .join("janeconverter")
            .join("cli.py")
            .is_file());
    }

    #[test]
    fn update_summary_is_human_readable() {
        let summary = format_update_summary(
            r#"{"engine":{"has_update":false,"current_version":"2026.08.30","latest_version":"2026.08.19","online":true},"repo":{"has_update":false,"is_git":false,"current_commit":"unknown","latest_commit":"unknown","commits_behind":0,"error":"Not a Git repository"}}"#,
        );
        assert!(summary.contains("Extractor engine is up to date"));
        assert!(summary.contains("repository check unavailable"));
        assert!(!summary.contains("\"engine\""));
    }

    #[test]
    fn update_summary_includes_ffmpeg_status() {
        let summary = format_update_summary(
            r#"{"engine":{"has_update":false,"current_version":"2026.10.26","latest_version":"2026.10.26","online":true},"ffmpeg":{"has_update":true,"installed":true,"current_version":"8.1","latest_version":"9.0.2","online":true},"repo":{"has_update":false,"is_git":false,"current_version":"2.3.5","latest_version":"2.3.5"}}"#,
        );
        assert!(summary.contains("Extractor engine is up to date"));
        assert!(summary.contains("FFmpeg update available: v8.1 -> v9.0.2"));
        assert!(summary.contains("JaneConverter is up to date (v2.3.5)"));
    }

    #[test]
    fn packaged_snapshot_reports_published_release() {
        let summary = format_update_summary(
            r#"{"engine":{"has_update":false,"current_version":"2026.08.30","latest_version":"2026.08.19","online":true},"repo":{"has_update":true,"is_git":false,"current_version":"1.2.0","latest_version":"1.3.0","installer_available":true,"error":null}}"#,
        );
        assert!(summary.contains("JaneConverter update available: v1.2.0 -> v1.3.0"));
        assert!(summary.contains("latest consumer installer"));
        assert!(!summary.contains("not a Git repository"));
    }

    #[test]
    fn unsigned_build_does_not_offer_a_downloadable_installer() {
        let mut payload = serde_json::json!({
            "repo": {
                "has_update": true,
                "installer_available": true,
                "release_url": "https://github.com/jeongchaeul/JaneConverter/releases/tag/v2.3.0"
            }
        });

        disable_unsigned_installer(&mut payload);

        assert_eq!(payload["repo"]["has_update"], true);
        assert_eq!(payload["repo"]["installer_available"], false);
        assert!(payload["repo"]["release_url"].is_string());
    }

    #[test]
    fn updater_accepts_newer_build_metadata_without_version_bump() {
        let commit = "0123456789abcdef0123456789abcdef01234567";
        assert!(is_newer_updater_build(
            "2.2.6",
            &format!("2.2.6+build.1.g{commit}")
        ));
        assert!(is_newer_updater_build(
            &format!("2.2.6+build.4.g{commit}"),
            &format!("2.2.6+build.5.g{commit}")
        ));
        assert!(!is_newer_updater_build(
            &format!("2.2.6+build.5.g{commit}"),
            &format!("2.2.6+build.5.g{commit}")
        ));
        assert!(!is_newer_updater_build(
            "2.2.7",
            &format!("2.2.6+build.99.g{commit}")
        ));
    }

    #[test]
    fn updater_commit_metadata_must_match_a_full_sha() {
        let commit = "0123456789abcdef0123456789abcdef01234567";
        assert_eq!(
            build_metadata_commit(&format!("2.2.6+build.4.g{commit}")),
            Some(commit)
        );
        assert!(build_metadata_commit("2.2.6+build.4.gshort").is_none());
        assert_eq!(short_commit("é123456789"), "é123456");
    }

    #[test]
    fn conversion_request_rejects_empty_source() {
        let request = ConversionRequest {
            source: " ".into(),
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
        assert!(
            crate::process::build_conversion_args_with_capture(&request, None, None, false)
                .is_err()
        );
    }

    #[test]
    fn chromium_cookie_policy_query_does_not_panic() {
        let res = get_chromium_cookie_policy();
        assert!(res.is_ok());
    }

    #[test]
    fn headless_flag_is_ignored_during_normal_launch() {
        assert_eq!(parse_headless_args(Vec::<String>::new()), None);
        assert_eq!(parse_headless_args(["--self-check"]), None);
    }

    #[test]
    fn bare_headless_requests_help() {
        assert_eq!(
            parse_headless_args(["--headless"]),
            Some(vec!["--help".to_owned()])
        );
    }

    #[test]
    fn headless_forwards_arguments_after_the_flag() {
        assert_eq!(
            parse_headless_args(["--headless", "--rw-inspect", "model.dff"]),
            Some(vec!["--rw-inspect".to_owned(), "model.dff".to_owned()])
        );
    }

    #[test]
    fn headless_forwards_arguments_before_the_flag() {
        assert_eq!(
            parse_headless_args(["--rw-inspect", "model.dff", "--headless"]),
            Some(vec!["--rw-inspect".to_owned(), "model.dff".to_owned()])
        );
    }

    #[test]
    fn headless_is_not_recognized_after_double_dash() {
        assert_eq!(parse_headless_args(["--", "--headless"]), None);
    }

    #[test]
    fn dmabuf_disable_follows_gpu_vendor_and_overrides() {
        assert!(should_disable_linux_dmabuf(None, None, None, true));
        assert!(!should_disable_linux_dmabuf(None, None, None, false));
        assert!(!should_disable_linux_dmabuf(None, Some("1"), None, true));
        assert!(should_disable_linux_dmabuf(None, None, Some("1"), false));
        assert!(!should_disable_linux_dmabuf(
            Some("1"),
            Some("1"),
            Some("1"),
            true
        ));
    }

    #[test]
    fn dmabuf_override_flags_accept_truthy_spellings() {
        for flag in ["1", "true", "yes", "on", " TRUE ", "Yes"] {
            assert!(parse_env_flag(Some(flag)));
        }
        for flag in ["", "0", "false", "no", "off", "2"] {
            assert!(!parse_env_flag(Some(flag)));
        }
        assert!(!parse_env_flag(None));
    }

    #[test]
    fn linux_webview_memory_env_pins_expected_caps() {
        assert_eq!(
            linux_webview_memory_env(),
            [
                ("JSC_useFTLJIT", "0"),
                ("MALLOC_ARENA_MAX", "2"),
                ("G_SLICE", "always-malloc"),
            ]
        );
    }

    #[test]
    fn headless_working_dir_prefers_appimage_owd() {
        let appimage = std::ffi::OsStr::new("/tmp/.mount_JaneCo123456/janeconverter-desktop");
        let owd = std::ffi::OsStr::new("/home/jane/projects");
        let cwd = PathBuf::from("/tmp/.mount_JaneCo123456");
        assert_eq!(
            resolve_headless_working_dir(Some(appimage), Some(owd), Some(cwd)),
            Some(PathBuf::from("/home/jane/projects"))
        );
    }

    #[test]
    fn headless_working_dir_ignores_owd_without_appimage() {
        let owd = std::ffi::OsStr::new("/home/jane/projects");
        let cwd = PathBuf::from("/home/jane/media");
        assert_eq!(
            resolve_headless_working_dir(None, Some(owd), Some(cwd.clone())),
            Some(cwd)
        );
    }

    #[test]
    fn headless_working_dir_falls_back_to_cwd_without_owd() {
        let appimage = std::ffi::OsStr::new("/tmp/.mount_JaneCo123456/janeconverter-desktop");
        let cwd = PathBuf::from("D:\\work");
        assert_eq!(
            resolve_headless_working_dir(Some(appimage), None, Some(cwd.clone())),
            Some(cwd.clone())
        );
        assert_eq!(
            resolve_headless_working_dir(
                Some(appimage),
                Some(std::ffi::OsStr::new("")),
                Some(cwd.clone())
            ),
            Some(cwd.clone())
        );
        assert_eq!(
            resolve_headless_working_dir(
                Some(std::ffi::OsStr::new("")),
                Some(std::ffi::OsStr::new("/home/jane")),
                Some(cwd.clone())
            ),
            Some(cwd.clone())
        );
        assert_eq!(resolve_headless_working_dir(None, None, None), None);
    }
}
