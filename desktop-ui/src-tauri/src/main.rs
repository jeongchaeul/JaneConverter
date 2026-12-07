#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

fn main() {
    // Runs before the instance guard: `--self-check` must report on the install
    // even when another copy is already running, and must not be answered by
    // "focus the existing window, exit 0".
    janeconverter_desktop_lib::try_self_check();

    let _instance_guard = match janeconverter_desktop_lib::acquire_instance_slot() {
        Some(guard) => guard,
        None => {
            janeconverter_desktop_lib::bring_active_window_to_top();
            std::process::exit(0);
        }
    };

    janeconverter_desktop_lib::run();
}
