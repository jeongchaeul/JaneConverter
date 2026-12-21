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
/// which is what makes the app launch at all on those systems. It costs some
/// compositing performance, so it stays opt-out: anyone whose driver handles
/// DMA-BUF correctly can set `JANECONVERTER_ENABLE_DMABUF=1` and get the fast
/// path back. An existing `WEBKIT_DISABLE_DMABUF_RENDERER` is never overwritten,
/// so a user who already knows their own answer keeps it.
///
/// This has to run before the webview initialises, which means before the
/// Tauri builder, and it is why the setting lives here instead of in `run()`.
#[cfg(target_os = "linux")]
fn prepare_linux_webview() {
    if std::env::var_os("WEBKIT_DISABLE_DMABUF_RENDERER").is_some() {
        return;
    }
    let opted_in = std::env::var("JANECONVERTER_ENABLE_DMABUF")
        .map(|value| matches!(value.trim(), "1" | "true" | "yes" | "on"))
        .unwrap_or(false);
    if !opted_in {
        std::env::set_var("WEBKIT_DISABLE_DMABUF_RENDERER", "1");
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
