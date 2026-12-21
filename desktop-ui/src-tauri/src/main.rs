#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

/// WebKitGTK 2.42 and later draw through a DMA-BUF renderer that assumes the
/// GPU driver can allocate and map GBM buffers. On NVIDIA it frequently cannot:
/// the driver's GBM backend needs `nvidia_drm.modeset=1`, and without it the
/// buffer allocation fails only after GBM has already reported success. The
/// user sees `Could not create default EGL display: EGL_BAD_PARAMETER`,
/// `KMS: DRM_IOCTL_MODE_CREATE_DUMB failed`, or a floating point exception from
/// deep inside the driver, and the window never appears.
///
/// Disabling the DMA-BUF renderer moves WebKit onto its shared-memory path,
/// which is what makes the app launch at all on those systems. That path is
/// expensive in CPU RAM because the backing buffers live in system memory, so
/// the default is now NVIDIA-only: Intel and AMD drivers handle DMA-BUF
/// correctly and keep the low-memory path. Users can force either direction
/// with `JANECONVERTER_ENABLE_DMABUF=1` or `JANECONVERTER_DISABLE_DMABUF=1`,
/// and an existing `WEBKIT_DISABLE_DMABUF_RENDERER` is never overwritten, so a
/// user who already knows their own answer keeps it.
///
/// The same hook caps the remaining idle memory sinks in the WebKitGTK stack:
/// the JavaScriptCore FTL JIT tier, glibc's per-thread malloc arenas, and the
/// GLib slice allocator. Each one is only set when the environment does not
/// already define it, so every cap stays user-overridable.
///
/// This has to run before the webview initialises, which means before the
/// Tauri builder, and it is why the settings live here instead of in `run()`.
#[cfg(target_os = "linux")]
fn prepare_linux_webview() {
    let existing_webkit = std::env::var_os("WEBKIT_DISABLE_DMABUF_RENDERER")
        .map(|value| value.to_string_lossy().into_owned());
    let enable_override = std::env::var("JANECONVERTER_ENABLE_DMABUF").ok();
    let disable_override = std::env::var("JANECONVERTER_DISABLE_DMABUF").ok();
    let has_nvidia = std::path::Path::new("/sys/module/nvidia").exists()
        || std::path::Path::new("/proc/driver/nvidia").exists();
    if janeconverter_desktop_lib::should_disable_linux_dmabuf(
        existing_webkit.as_deref(),
        enable_override.as_deref(),
        disable_override.as_deref(),
        has_nvidia,
    ) {
        std::env::set_var("WEBKIT_DISABLE_DMABUF_RENDERER", "1");
    }
    for (key, value) in janeconverter_desktop_lib::linux_webview_memory_env() {
        if std::env::var_os(key).is_none() {
            std::env::set_var(key, value);
        }
    }
}

#[cfg(not(target_os = "linux"))]
fn prepare_linux_webview() {}

fn main() {
    // Runs before the instance guard: `--self-check` must report on the install
    // even when another copy is already running, and must not be answered by
    // "focus the existing window, exit 0".
    janeconverter_desktop_lib::try_self_check();
    // Runs before GUI preparation and the instance guard so `--headless`
    // works with no display server and even while another GUI copy is open.
    janeconverter_desktop_lib::try_headless();

    prepare_linux_webview();

    let _instance_guard = match janeconverter_desktop_lib::acquire_instance_slot() {
        Some(guard) => guard,
        None => {
            janeconverter_desktop_lib::bring_active_window_to_top();
            std::process::exit(0);
        }
    };

    janeconverter_desktop_lib::run();
}
