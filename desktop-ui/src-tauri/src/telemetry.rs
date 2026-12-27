//! In-process hardware telemetry.
//!
//! The Hardware tab used to poll by spawning the frozen Python engine every
//! 2.8 seconds. A PyInstaller onedir build takes hundreds of milliseconds to
//! cold start, and `psutil.cpu_percent(interval=0.25)` blocked inside it, so a
//! single sample could cost most of a second of CPU on every tick. This module
//! reads the same numbers straight from the OS instead.

use crate::model::HardwareSnapshot;
use std::path::PathBuf;
use std::process::Command;
use std::sync::{Mutex, OnceLock};
use sysinfo::{Pid, ProcessRefreshKind, ProcessesToUpdate, System};

#[cfg(target_os = "windows")]
use std::os::windows::process::CommandExt;

#[cfg(target_os = "windows")]
const CREATE_NO_WINDOW: u32 = 0x08000000;

/// Latches the saved performance monitor preference once per process launch so
/// changing the setting only takes effect after JaneConverter restarts.
static MONITOR_ENABLED_AT_STARTUP: OnceLock<bool> = OnceLock::new();

const MONITOR_DISABLED_MESSAGE: &str =
    "Performance monitor is disabled. Enable it in Settings > Hardware and restart JaneConverter.";

/// Records whether the performance monitor was enabled when the app launched.
/// Subsequent calls are ignored.
pub fn init_at_startup(enabled: bool) {
    let _ = MONITOR_ENABLED_AT_STARTUP.set(enabled);
}

/// Returns the startup-latched performance monitor setting.
pub fn is_enabled_at_startup() -> bool {
    *MONITOR_ENABLED_AT_STARTUP
        .get_or_init(|| crate::paths::settings_get_internal().enable_performance_monitor)
}

struct Sampler {
    system: System,
}

impl Sampler {
    fn new() -> Option<Self> {
        System::new().ok().map(|system| Self { system })
    }

    fn refresh(&mut self) {
        self.system.refresh_cpu_usage();
        self.system.refresh_memory();
        self.system.refresh_processes_specifics(
            ProcessesToUpdate::All,
            true,
            ProcessRefreshKind::nothing().with_cpu().with_memory(),
        );
    }
}

/// `System::new` can fail to read the host's process table, so the sampler is
/// created lazily and retried rather than aborting app startup.
fn sampler() -> &'static Mutex<Option<Sampler>> {
    static SAMPLER: OnceLock<Mutex<Option<Sampler>>> = OnceLock::new();
    SAMPLER.get_or_init(|| Mutex::new(Sampler::new()))
}

fn with_sampler<T>(action: impl FnOnce(&mut Sampler) -> T) -> Result<T, String> {
    let mut guard = sampler()
        .lock()
        .map_err(|_| "Hardware telemetry state is unavailable.".to_owned())?;
    if guard.is_none() {
        *guard = Sampler::new();
    }
    let sampler = guard
        .as_mut()
        .ok_or_else(|| "Hardware telemetry could not read the process table.".to_owned())?;
    Ok(action(sampler))
}

/// Drops the resident process sampler when the app is idle or minimized.
pub fn drop_sampler() {
    if let Ok(mut guard) = sampler().lock() {
        *guard = None;
    }
}

/// Prime the CPU/memory/process baselines once at startup.
///
/// `refresh_cpu_usage` can only diff against a previous reading, so the very
/// first sample after a cold start is meaningless. Calling this from the app
/// setup hook means the first real poll already has a baseline.
#[cfg(test)]
pub fn warm_up() {
    let _ = with_sampler(|sampler| sampler.refresh());
}

fn cpu_name(system: &System) -> String {
    system
        .cpus()
        .first()
        .map(|cpu| cpu.brand().trim().to_owned())
        .filter(|brand| !brand.is_empty())
        .or_else(|| {
            let long = System::long_os_version().unwrap_or_default();
            if long.trim().is_empty() {
                None
            } else {
                Some(long)
            }
        })
        .unwrap_or_else(|| "Host processor".to_owned())
}

/// Every process that is either us or a descendant of us, with its CPU and
/// resident memory. Conversion workers are children, so this covers them.
fn app_tree(system: &System, root: Pid) -> (Vec<Pid>, f32, u64) {
    let mut pids = Vec::new();
    let mut cpu = 0.0f32;
    let mut memory = 0u64;
    for (pid, process) in system.processes() {
        let mut cursor = Some(*pid);
        let mut depth = 0usize;
        let mut belongs_to_app = false;
        while let Some(current) = cursor {
            if current == root {
                belongs_to_app = true;
                break;
            }
            // A pathological or recycled parent chain should not spin forever.
            if depth >= 32 {
                break;
            }
            depth += 1;
            cursor = system.process(current).and_then(|p| p.parent());
        }
        if belongs_to_app {
            pids.push(*pid);
            cpu += process.cpu_usage();
            memory += process.memory();
        }
    }
    (pids, cpu, memory)
}

fn resolve_nvidia_smi() -> Option<&'static PathBuf> {
    static NVIDIA_SMI_PATH: OnceLock<Option<PathBuf>> = OnceLock::new();
    NVIDIA_SMI_PATH
        .get_or_init(|| {
            if let Some(path) = crate::paths::find_executable_in_path("nvidia-smi") {
                return Some(path);
            }
            #[cfg(target_os = "windows")]
            {
                if let Some(system_root) = std::env::var_os("SystemRoot") {
                    let candidate = PathBuf::from(system_root)
                        .join("System32")
                        .join("nvidia-smi.exe");
                    if candidate.is_file() {
                        return Some(candidate);
                    }
                }
                if let Some(program_files) = std::env::var_os("ProgramFiles") {
                    let candidate = PathBuf::from(program_files)
                        .join("NVIDIA Corporation")
                        .join("NVSMI")
                        .join("nvidia-smi.exe");
                    if candidate.is_file() {
                        return Some(candidate);
                    }
                }
            }
            None
        })
        .as_ref()
}

fn parse_rounded_u64(raw: &str) -> Option<u64> {
    let value = raw.trim().parse::<f64>().ok()?;
    if value.is_finite() && value >= 0.0 {
        Some(value.round() as u64)
    } else {
        None
    }
}

fn parse_rounded_u32(raw: &str) -> Option<u32> {
    let value = raw.trim().parse::<f64>().ok()?;
    if value.is_finite() && value >= 0.0 {
        Some(value.round() as u32)
    } else {
        None
    }
}

fn parse_nvidia_telemetry_output(text: &str) -> Option<(String, f64, u64, u64, Option<u32>)> {
    for line in text.lines() {
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        let fields: Vec<&str> = trimmed.split(',').map(str::trim).collect();
        if fields.len() < 5 || fields[0].is_empty() {
            continue;
        }
        let name = fields[0].to_owned();
        let utilization = fields[1]
            .parse::<f64>()
            .ok()
            .filter(|v| v.is_finite())
            .map(|v| v.clamp(0.0, 100.0))
            .unwrap_or(0.0);
        let used = parse_rounded_u64(fields[2]).unwrap_or(0);
        let total = parse_rounded_u64(fields[3]).unwrap_or(0);
        let temperature = parse_rounded_u32(fields[4]);
        return Some((name, utilization, used, total, temperature));
    }
    None
}

fn parse_nvidia_app_vram_output(text: &str, app_pids: &[Pid]) -> u64 {
    let mut total = 0u64;
    for line in text.lines() {
        let fields: Vec<&str> = line.split(',').map(str::trim).collect();
        if fields.len() < 2 {
            continue;
        }
        let Ok(pid) = fields[0].parse::<u32>() else {
            continue;
        };
        if app_pids.iter().any(|value| value.as_u32() == pid) {
            total += parse_rounded_u64(fields[1]).unwrap_or(0);
        }
    }
    total
}

fn nvidia_telemetry() -> Option<(String, f64, u64, u64, Option<u32>)> {
    let executable = resolve_nvidia_smi()?;

    let mut query = Command::new(executable);
    query.args([
        "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu",
        "--format=csv,noheader,nounits",
    ]);
    #[cfg(target_os = "windows")]
    query.creation_flags(CREATE_NO_WINDOW);

    let output = query.output().ok()?;
    if !output.status.success() {
        return None;
    }
    let text = String::from_utf8_lossy(&output.stdout);
    parse_nvidia_telemetry_output(&text)
}

fn nvidia_app_vram(app_pids: &[Pid]) -> u64 {
    let Some(executable) = resolve_nvidia_smi() else {
        return 0;
    };

    let mut query = Command::new(executable);
    query.args([
        "--query-compute-apps=pid,used_memory",
        "--format=csv,noheader,nounits",
    ]);
    #[cfg(target_os = "windows")]
    query.creation_flags(CREATE_NO_WINDOW);

    let Ok(output) = query.output() else {
        return 0;
    };
    let Ok(text) = String::from_utf8(output.stdout) else {
        return 0;
    };
    parse_nvidia_app_vram_output(&text, app_pids)
}

pub(crate) fn sample_hardware_snapshot() -> Result<HardwareSnapshot, String> {
    let (mut snapshot, app_pids) = with_sampler(|sampler| {
        sampler.refresh();
        let system = &sampler.system;
        let cpus = system.cpus();
        let logical_cores = cpus.len().max(1);
        let cpu_total: f32 = cpus.iter().map(|cpu| cpu.usage()).sum();
        let cpu_system_pct = if cpus.is_empty() {
            0.0
        } else {
            (cpu_total / cpus.len() as f32) as f64
        };

        let app = app_tree(system, Pid::from_u32(std::process::id()));
        let cpu_app_pct = (app.1 / logical_cores as f32) as f64;
        let ram_app_mb = app.2 as f64 / (1024.0 * 1024.0);

        let total_memory = system.total_memory();
        let used_memory = system.used_memory();
        let ram_total_gb = total_memory as f64 / (1024.0 * 1024.0 * 1024.0);
        let ram_used_gb = used_memory as f64 / (1024.0 * 1024.0 * 1024.0);
        let ram_system_pct = if total_memory == 0 {
            0.0
        } else {
            used_memory as f64 / total_memory as f64 * 100.0
        };

        let snapshot = HardwareSnapshot {
            cpu_name: cpu_name(system),
            logical_cores,
            cpu_system_pct,
            cpu_app_pct,
            ram_system_pct,
            ram_used_gb,
            ram_total_gb,
            ram_app_mb,
            gpu_system_pct: 0.0,
            gpu_vram_used_mb: 0,
            gpu_vram_total_mb: 0,
            gpu_app_vram_mb: 0,
            gpu_temp_c: None,
            gpu_name: String::new(),
            telemetry_source: "sysinfo".to_owned(),
        };
        (snapshot, app.0)
    })?;

    if let Some((name, utilization, used, total, temperature)) = nvidia_telemetry() {
        snapshot.gpu_name = name;
        snapshot.gpu_system_pct = utilization;
        snapshot.gpu_vram_used_mb = used;
        snapshot.gpu_vram_total_mb = total;
        snapshot.gpu_temp_c = temperature;
        snapshot.telemetry_source = "nvidia-smi".to_owned();
        if used > 0 {
            snapshot.gpu_app_vram_mb = nvidia_app_vram(&app_pids);
        }
    }
    Ok(snapshot)
}

fn hardware_snapshot_guarded(enabled_at_startup: bool) -> Result<HardwareSnapshot, String> {
    if !enabled_at_startup {
        return Err(MONITOR_DISABLED_MESSAGE.to_owned());
    }
    sample_hardware_snapshot()
}

pub fn hardware_snapshot() -> Result<HardwareSnapshot, String> {
    hardware_snapshot_guarded(is_enabled_at_startup())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn snapshot_reports_a_processor_and_a_core_count() {
        warm_up();
        let snapshot = sample_hardware_snapshot().expect("telemetry should sample on the host");
        assert!(!snapshot.cpu_name.trim().is_empty());
        assert!(snapshot.logical_cores >= 1);
        assert!(snapshot.ram_total_gb > 0.0);
        assert!(snapshot.ram_system_pct >= 0.0 && snapshot.ram_system_pct <= 100.0);
    }

    #[test]
    fn disabled_monitor_guard_returns_restart_guidance() {
        let error = hardware_snapshot_guarded(false)
            .expect_err("disabled performance monitor must not sample");
        assert_eq!(
            error,
            "Performance monitor is disabled. Enable it in Settings > Hardware and restart JaneConverter."
        );
    }

    #[test]
    fn parses_integer_nvidia_telemetry_output() {
        let parsed =
            parse_nvidia_telemetry_output("NVIDIA GeForce RTX 3080, 24, 2048, 10240, 58\n")
                .expect("valid nvidia-smi line should parse");
        assert_eq!(parsed.0, "NVIDIA GeForce RTX 3080");
        assert_eq!(parsed.1, 24.0);
        assert_eq!(parsed.2, 2048);
        assert_eq!(parsed.3, 10240);
        assert_eq!(parsed.4, Some(58));
    }

    #[test]
    fn parses_decimal_nvidia_telemetry_output() {
        let parsed =
            parse_nvidia_telemetry_output("NVIDIA GeForce RTX 5060, 12.5, 3184.4, 8151, 50.21\n")
                .expect("decimal nvidia-smi line should parse");
        assert_eq!(parsed.0, "NVIDIA GeForce RTX 5060");
        assert_eq!(parsed.1, 12.5);
        assert_eq!(parsed.2, 3184);
        assert_eq!(parsed.3, 8151);
        assert_eq!(parsed.4, Some(50));
    }

    #[test]
    fn handles_not_supported_nvidia_telemetry_fields() {
        let parsed = parse_nvidia_telemetry_output(
            "NVIDIA GeForce GTX 1050, [N/A], [Not Supported], 4096, [N/A]\n",
        )
        .expect("partially unsupported nvidia-smi line should still parse");
        assert_eq!(parsed.0, "NVIDIA GeForce GTX 1050");
        assert_eq!(parsed.1, 0.0);
        assert_eq!(parsed.2, 0);
        assert_eq!(parsed.3, 4096);
        assert_eq!(parsed.4, None);
    }

    #[test]
    fn parses_nvidia_app_vram_with_decimals_and_na() {
        let pids = [Pid::from_u32(101), Pid::from_u32(202)];
        let output = "101, 512\n202, 128.6\n303, 999\n101, [N/A]\n";
        assert_eq!(parse_nvidia_app_vram_output(output, &pids), 641);
    }
}
