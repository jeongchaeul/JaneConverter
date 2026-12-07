//! In-process hardware telemetry.
//!
//! The Hardware tab used to poll by spawning the frozen Python engine every
//! 2.8 seconds. A PyInstaller onedir build takes hundreds of milliseconds to
//! cold start, and `psutil.cpu_percent(interval=0.25)` blocked inside it, so a
//! single sample could cost most of a second of CPU on every tick. This module
//! reads the same numbers straight from the OS instead.

use crate::model::HardwareSnapshot;
use std::collections::HashMap;
use std::process::Command;
use std::sync::{Mutex, OnceLock};
use sysinfo::{Pid, ProcessesToUpdate, System};

#[cfg(target_os = "windows")]
use std::os::windows::process::CommandExt;

#[cfg(target_os = "windows")]
const CREATE_NO_WINDOW: u32 = 0x08000000;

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
        self.system.refresh_processes(ProcessesToUpdate::All, true);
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

/// Prime the CPU/memory/process baselines once at startup.
///
/// `refresh_cpu_usage` can only diff against a previous reading, so the very
/// first sample after a cold start is meaningless. Calling this from the app
/// setup hook means the first real poll already has a baseline.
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
    let parents: HashMap<Pid, Option<Pid>> = system
        .processes()
        .iter()
        .map(|(pid, process)| (*pid, process.parent()))
        .collect();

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
            cursor = parents.get(&current).copied().flatten();
        }
        if belongs_to_app {
            pids.push(*pid);
            cpu += process.cpu_usage();
            memory += process.memory();
        }
    }
    (pids, cpu, memory)
}

fn nvidia_telemetry() -> Option<(String, f64, u64, u64, Option<u32>)> {
    if crate::paths::find_executable_in_path("nvidia-smi").is_none() {
        return None;
    }

    let mut query = Command::new("nvidia-smi");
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
    let first = text.lines().next()?;
    let fields: Vec<&str> = first.split(',').map(str::trim).collect();
    if fields.len() < 5 {
        return None;
    }
    let name = fields[0].to_owned();
    let utilization = fields[1].parse::<f64>().unwrap_or(0.0);
    let used = fields[2].parse::<u64>().unwrap_or(0);
    let total = fields[3].parse::<u64>().unwrap_or(0);
    let temperature = fields[4].parse::<u32>().ok();
    Some((name, utilization, used, total, temperature))
}

fn nvidia_app_vram(app_pids: &[Pid]) -> u64 {
    let mut query = Command::new("nvidia-smi");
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
            total += fields[1].parse::<u64>().unwrap_or(0);
        }
    }
    total
}

pub fn hardware_snapshot() -> Result<HardwareSnapshot, String> {
    let (snapshot, app_pids) = with_sampler(|sampler| {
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

        let (
            gpu_name,
            gpu_system_pct,
            gpu_vram_used_mb,
            gpu_vram_total_mb,
            gpu_temp_c,
            telemetry_source,
        ) = match nvidia_telemetry() {
            Some((name, utilization, used, total, temperature)) => (
                name,
                utilization,
                used,
                total,
                temperature,
                "nvidia-smi".to_owned(),
            ),
            None => (String::new(), 0.0, 0, 0, None, "sysinfo".to_owned()),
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
            gpu_system_pct,
            gpu_vram_used_mb,
            gpu_vram_total_mb,
            gpu_app_vram_mb: 0,
            gpu_temp_c,
            gpu_name,
            telemetry_source,
        };
        (snapshot, app.0)
    })?;

    if snapshot.telemetry_source != "nvidia-smi" {
        return Ok(snapshot);
    }
    Ok(HardwareSnapshot {
        gpu_app_vram_mb: nvidia_app_vram(&app_pids),
        ..snapshot
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn snapshot_reports_a_processor_and_a_core_count() {
        warm_up();
        let snapshot = hardware_snapshot().expect("telemetry should sample on the host");
        assert!(!snapshot.cpu_name.trim().is_empty());
        assert!(snapshot.logical_cores >= 1);
        assert!(snapshot.ram_total_gb > 0.0);
        assert!(snapshot.ram_system_pct >= 0.0 && snapshot.ram_system_pct <= 100.0);
    }
}
