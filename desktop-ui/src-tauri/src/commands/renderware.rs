use crate::model::{
    Mesh3dConvertResult, RwAddonSetupResult, RwBlenderInfo, RwConvertResult, RwInspectResult,
};
use crate::paths::{find_executable_in_path, find_python, packaged_engine, project_root};
use rfd::FileDialog;
use std::collections::HashMap;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::{Mutex, OnceLock};
use std::time::Duration;

const RW_DETECT_TIMEOUT: Duration = Duration::from_secs(30);
/// A plain `blender --version` banner answers in under a second, so the
/// fallback probe after a failed background launch gets a shorter deadline
/// than the combined probe that boots Blender's Python interpreter.
const RW_BLENDER_VERSION_TIMEOUT: Duration = Duration::from_secs(8);
const RW_INSPECT_TIMEOUT: Duration = Duration::from_secs(30);
/// Headless Blender start-up, import, decimation and the DFF/TXD write run for
/// minutes on heavy models, so this mirrors `BLENDER_EXTRACT_TIMEOUT = 900.0`
/// in the Python engine instead of killing a good conversion.
const RW_CONVERT_TIMEOUT: Duration = Duration::from_secs(900);
/// Installing mmd_tools and DragonFF downloads wheels and re-parses them inside
/// the target Blender, which is slower than a plain detection probe.
const RW_ADDON_SETUP_TIMEOUT: Duration = Duration::from_secs(180);

/// `.zip` is accepted next to the single-file model formats because a packed
/// MMD or interchange model keeps its `tex/` images inside the archive, which
/// is the easiest way to hand the pipeline a model whose textures resolve.
const RW_MODEL_EXTENSIONS: &[&str] = &[
    "pmx", "pmd", "fbx", "obj", "glb", "gltf", "dae", "stl", "ply", "blend", "zip",
];

/// Target formats the General 3D interchange converter can write. Mirrors
/// `SUPPORTED_3D_OUTPUT_FORMATS` in `src/janeconverter/mesh3d/converter.py`.
const MESH3D_TARGET_FORMATS: &[&str] = &[
    "glb", "gltf", "fbx", "obj", "stl", "ply", "dae", "usdz", "abc",
];

const MESH3D_MIN_DECIMATE_RATIO: f64 = 0.05;
const MESH3D_MAX_DECIMATE_RATIO: f64 = 1.0;

/// Directories that only ever hold images or material side files. A batch scan
/// never queues one of these as its own model, and never descends into one
/// looking for models, because a `tex/` folder next to a mesh is part of that
/// mesh rather than a second job.
const RW_ASSET_DIRS: &[&str] = &[
    "tex",
    "textures",
    "texture",
    "images",
    "img",
    "maps",
    "spa",
    "sph",
    "materials",
    "mat",
];

/// How deep below a candidate subdirectory a model still counts. One packed
/// release commonly nests `Character/Hero/model.pmx`, so two levels covers that
/// without turning a whole drive scan into a queue.
const RW_DISCOVERY_DEPTH: usize = 2;

/// The picker and the multi-select picker share one filter stack so the two
/// dialogs can never drift apart.
fn rw_model_dialog(title: &str) -> FileDialog {
    FileDialog::new()
        .set_title(title)
        .add_filter(
            "3D Models & ZIP Packs (*.pmx;*.pmd;*.fbx;*.obj;*.glb;*.gltf;*.dae;*.stl;*.ply;*.blend;*.zip)",
            RW_MODEL_EXTENSIONS,
        )
        .add_filter("MMD Model (*.pmx;*.pmd)", &["pmx", "pmd"])
        .add_filter("Blender Scene (*.blend)", &["blend"])
        .add_filter(
            "Wavefront / FBX / glTF (*.obj;*.fbx;*.glb;*.gltf)",
            &["obj", "fbx", "glb", "gltf"],
        )
        .add_filter("ZIP Pack (*.zip)", &["zip"])
}

#[tauri::command]
pub async fn choose_3d_model_file() -> Option<String> {
    tauri::async_runtime::spawn_blocking(|| {
        rw_model_dialog(
            "Choose a 3D Model or ZIP pack (.pmx, .pmd, .fbx, .obj, .glb, .gltf, .dae, .stl, .ply, .blend, .zip)",
        )
        .pick_file()
        .map(|path| path.display().to_string())
    })
    .await
    .ok()
    .flatten()
}

/// Multi-select sibling of `choose_3d_model_file`, used by the batch queue.
/// Returns an empty list when the dialog is dismissed so the caller can keep
/// the current selection untouched.
#[tauri::command]
pub async fn rw_choose_3d_model_files() -> Vec<String> {
    tauri::async_runtime::spawn_blocking(|| {
        rw_model_dialog("Choose 3D models or ZIP packs (multi-select, Ctrl or Shift to add)")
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

fn entry_label(path: &Path) -> String {
    path.file_name()
        .and_then(|name| name.to_str())
        .map(str::to_string)
        .unwrap_or_else(|| path.display().to_string())
}

fn path_extension_lower(path: &Path) -> String {
    path.extension()
        .and_then(|extension| extension.to_str())
        .map(|extension| extension.to_ascii_lowercase())
        .unwrap_or_default()
}

fn is_archive_file(path: &Path) -> bool {
    path.is_file() && path_extension_lower(path) == "zip"
}

/// A direct model input: any accepted mesh format that is not the `.zip`
/// archive, which the batch scan queues as a whole pack instead.
fn is_model_file(path: &Path) -> bool {
    if !path.is_file() {
        return false;
    }
    let extension = path_extension_lower(path);
    if extension.is_empty() || extension == "zip" {
        return false;
    }
    RW_MODEL_EXTENSIONS.contains(&extension.as_str())
}

fn is_hidden_entry(name: &str) -> bool {
    name.starts_with('.')
}

fn is_asset_dir(name: &str) -> bool {
    RW_ASSET_DIRS
        .iter()
        .any(|asset| name.eq_ignore_ascii_case(asset))
}

/// Reads a directory sorted case-insensitively, so a batch queue is stable
/// between runs and between platforms instead of following the filesystem's
/// arbitrary enumeration order.
fn sorted_entries(dir: &Path) -> Vec<PathBuf> {
    let Ok(reader) = fs::read_dir(dir) else {
        return Vec::new();
    };
    let mut entries: Vec<PathBuf> = reader
        .filter_map(|entry| entry.ok())
        .map(|entry| entry.path())
        .collect();
    entries.sort_by(|left, right| {
        let left_label = entry_label(left).to_ascii_lowercase();
        let right_label = entry_label(right).to_ascii_lowercase();
        left_label
            .cmp(&right_label)
            .then_with(|| entry_label(left).cmp(&entry_label(right)))
    });
    entries
}

/// True when `dir` holds a model or a `.zip` pack within `depth` levels.
fn contains_model_source(dir: &Path, depth: usize) -> bool {
    if depth == 0 {
        return false;
    }
    for entry in sorted_entries(dir) {
        if entry.is_dir() {
            if contains_model_source(&entry, depth - 1) {
                return true;
            }
        } else if is_model_file(&entry) || is_archive_file(&entry) {
            return true;
        }
    }
    false
}

fn sort_case_insensitive(paths: &mut [PathBuf]) {
    paths.sort_by(|left, right| {
        entry_label(left)
            .to_ascii_lowercase()
            .cmp(&entry_label(right).to_ascii_lowercase())
            .then_with(|| entry_label(left).cmp(&entry_label(right)))
    });
}

/// Expands one chosen path into the list of models a batch run should convert.
///
/// A file is already a single job. A folder is treated as one model when it is
/// really one model (a mesh beside its `tex/` images), and as a batch when it
/// holds several `.zip` packs or several subfolders that each contain a model,
/// which is the shape a downloaded model pack arrives in.
pub fn discover_batch_sources(path: &Path) -> Vec<String> {
    let single = || vec![path.display().to_string()];
    if !path.is_dir() {
        return if path.as_os_str().is_empty() {
            Vec::new()
        } else {
            single()
        };
    }

    let mut archives: Vec<PathBuf> = Vec::new();
    let mut models: Vec<PathBuf> = Vec::new();
    let mut subdirectories: Vec<PathBuf> = Vec::new();

    for entry in sorted_entries(path) {
        let name = entry_label(&entry);
        if name.is_empty() || is_hidden_entry(&name) || name.eq_ignore_ascii_case("__MACOSX") {
            continue;
        }
        if entry.is_dir() {
            if is_asset_dir(&name) {
                continue;
            }
            if contains_model_source(&entry, RW_DISCOVERY_DEPTH) {
                subdirectories.push(entry);
            }
            continue;
        }
        if is_archive_file(&entry) {
            archives.push(entry);
        } else if is_model_file(&entry) {
            models.push(entry);
        }
    }

    if !models.is_empty() && archives.is_empty() && subdirectories.is_empty() {
        // A lone mesh beside its images, or a flat folder of parts that the
        // engine resolves as one model.
        return single();
    }

    if archives.is_empty() && subdirectories.is_empty() {
        return single();
    }

    let mut batch: Vec<PathBuf> = Vec::new();
    batch.extend(archives);
    batch.extend(models);
    batch.extend(subdirectories);
    sort_case_insensitive(&mut batch);
    batch
        .into_iter()
        .map(|entry| entry.display().to_string())
        .collect()
}

#[tauri::command]
pub async fn rw_discover_batch_sources(path: String) -> Vec<String> {
    let trimmed = path.trim().to_string();
    if trimmed.is_empty() {
        return Vec::new();
    }
    tauri::async_runtime::spawn_blocking(move || discover_batch_sources(Path::new(&trimmed)))
        .await
        .unwrap_or_default()
}

/// Picks a whole model folder instead of one file. This is the recommended
/// path for sources whose materials live in a sibling `tex/` directory, since
/// the engine copies the images by resolving them relative to the source.
#[tauri::command]
pub async fn rw_choose_3d_folder() -> Option<String> {
    tauri::async_runtime::spawn_blocking(|| {
        FileDialog::new()
            .set_title("Choose the 3D model folder (keeps tex/ images next to the model)")
            .pick_folder()
            .map(|path| path.display().to_string())
    })
    .await
    .ok()
    .flatten()
}

#[tauri::command]
pub async fn choose_rw_file() -> Option<String> {
    tauri::async_runtime::spawn_blocking(|| {
        FileDialog::new()
            .set_title("Choose RenderWare file (.dff, .txd)")
            .add_filter("RenderWare File (*.dff;*.txd)", &["dff", "txd"])
            .add_filter("RenderWare Model (*.dff)", &["dff"])
            .add_filter("RenderWare Texture Dictionary (*.txd)", &["txd"])
            .pick_file()
            .map(|path| path.display().to_string())
    })
    .await
    .ok()
    .flatten()
}

async fn run_rw_engine_json<T: serde::de::DeserializeOwned + Send + 'static>(
    args: Vec<String>,
    timeout: Duration,
    run_context: &'static str,
    exit_label: &'static str,
    parse_context: &'static str,
) -> Result<T, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let engine = find_python();
        let mut command = Command::new(&engine);
        if !packaged_engine(&engine) {
            command.args(["run", "--locked", "janeconverter"]);
        }
        command.args(&args).current_dir(project_root());
        let output = crate::process::bounded_output(
            &mut command,
            timeout,
            &std::sync::atomic::AtomicBool::new(false),
        )
        .map_err(|error| format!("{run_context}: {error}"))?;
        if !output.status.success() {
            if let Ok(val) = serde_json::from_slice::<serde_json::Value>(&output.stdout) {
                if let Some(err_msg) = val.get("error").and_then(|v| v.as_str()) {
                    if !err_msg.trim().is_empty() {
                        return Err(err_msg.trim().to_string());
                    }
                }
            }
            let detail = String::from_utf8_lossy(&output.stderr).trim().to_string();
            return Err(if detail.is_empty() {
                format!("{exit_label} exited with status {}.", output.status)
            } else {
                detail
            });
        }
        serde_json::from_slice(&output.stdout).map_err(|error| format!("{parse_context}: {error}"))
    })
    .await
    .map_err(|e| format!("Task execution error: {e}"))?
}

fn rw_convert_args(
    source: &str,
    output_dir: Option<&str>,
    max_size_mb: Option<f64>,
    blender_path: Option<&str>,
    preset: Option<&str>,
    verify_preview: bool,
) -> Vec<String> {
    let mut args = vec![format!("--rw-convert={}", source.trim())];
    if let Some(dir) = output_dir {
        if !dir.trim().is_empty() {
            args.push(format!("--rw-output-dir={}", dir.trim()));
        }
    }
    if let Some(value) = max_size_mb {
        if value.is_finite() && value > 0.0 {
            args.push(format!("--rw-max-size-mb={value}"));
        }
    }
    if let Some(path) = blender_path {
        if !path.trim().is_empty() {
            args.push(format!("--rw-blender-path={}", path.trim()));
        }
    }
    if let Some(name) = preset {
        if !name.trim().is_empty() {
            args.push(format!("--rw-preset={}", name.trim()));
        }
    }
    if verify_preview {
        args.push("--rw-verify-preview".to_string());
    }
    args
}

/// Builds the engine arguments for a General 3D-to-3D mesh interchange run.
/// Validates the target format against the supported set, rejects leading `-`
/// on every path (so a crafted value can never be parsed as a flag), and keeps
/// the optional decimation ratio inside `0.05..=1.0`.
fn mesh3d_convert_args(
    source: &str,
    target_format: &str,
    output_dir: Option<&str>,
    decimate_ratio: Option<f64>,
    pack_textures: bool,
    blender_path: Option<&str>,
) -> Result<Vec<String>, String> {
    let source = source.trim();
    if source.is_empty() {
        return Err("Choose a 3D model file to convert.".to_string());
    }
    if source.starts_with('-') {
        return Err(format!("Source path cannot start with '-': {source}"));
    }

    let target = target_format
        .trim()
        .trim_start_matches('.')
        .to_ascii_lowercase();
    if target.is_empty() {
        return Err("Choose a target 3D format.".to_string());
    }
    if !MESH3D_TARGET_FORMATS.contains(&target.as_str()) {
        return Err(format!(
            "Unsupported 3D target format: {target}. Supported: {}.",
            MESH3D_TARGET_FORMATS.join(", ")
        ));
    }

    let mut args = vec![
        format!("--mesh-convert={source}"),
        format!("--mesh-format={target}"),
    ];

    if let Some(dir) = output_dir {
        let dir = dir.trim();
        if !dir.is_empty() {
            if dir.starts_with('-') {
                return Err(format!("Output directory cannot start with '-': {dir}"));
            }
            args.push(format!("--mesh-output-dir={dir}"));
        }
    }

    if let Some(ratio) = decimate_ratio {
        if !ratio.is_finite()
            || ratio < MESH3D_MIN_DECIMATE_RATIO
            || ratio > MESH3D_MAX_DECIMATE_RATIO
        {
            return Err(format!(
                "Decimation ratio must be between {MESH3D_MIN_DECIMATE_RATIO} and {MESH3D_MAX_DECIMATE_RATIO}, got {ratio}."
            ));
        }
        args.push(format!("--mesh-decimate={ratio}"));
    }

    if pack_textures {
        args.push("--mesh-pack-textures".to_string());
    }

    if let Some(path) = blender_path {
        let path = path.trim();
        if !path.is_empty() {
            if path.starts_with('-') {
                return Err(format!("Blender path cannot start with '-': {path}"));
            }
            args.push(format!("--mesh-blender-path={path}"));
        }
    }

    Ok(args)
}

/// Process-wide detector cache keyed by the trimmed `custom_path` hint. A hit
/// is only trusted while the recorded binary still exists on disk, so an
/// uninstalled or moved Blender re-runs discovery instead of serving a ghost.
static BLENDER_DETECT_CACHE: OnceLock<Mutex<HashMap<String, RwBlenderInfo>>> = OnceLock::new();

const RW_BLENDER_ENV_VAR: &str = "JANECONVERTER_BLENDER_PATH";
const RW_BLENDER_PROBE_MARKER: &str = "JC_RW_BLENDER_JSON:";
/// One background Blender launch reports both the version and the enabled
/// addon module list as a marked JSON line, mirroring the Python detector's
/// combined probe while replacing its separate `--version` spawn.
const RW_BLENDER_PROBE_EXPRESSION: &str = "import bpy, json; print('JC_RW_BLENDER_JSON:' + json.dumps({'version': bpy.app.version_string, 'addons': sorted({m.module for m in bpy.context.preferences.addons})}))";

/// Addon module aliases Blender may expose for MMD (.pmx/.pmd) and DFF
/// import/export. Mirrors `BLENDER_MMD_ADDONS` / `BLENDER_DFF_ADDONS` in
/// `src/janeconverter/binaries.py`, including the Blender 4.2+ extension
/// repository prefixes.
const RW_MMD_ADDONS: &[&str] = &[
    "mmd_tools",
    "bl_ext.blender_org.mmd_tools",
    "bl_ext.user_default.mmd_tools",
    "cats_blender_plugin",
];
const RW_DFF_ADDONS: &[&str] = &[
    "io_scene_dragonff",
    "dragonff",
    "bl_ext.blender_org.io_scene_dragonff",
    "bl_ext.user_default.io_scene_dragonff",
];

fn blender_detect_cache() -> &'static Mutex<HashMap<String, RwBlenderInfo>> {
    BLENDER_DETECT_CACHE.get_or_init(|| Mutex::new(HashMap::new()))
}

fn blender_cache_key(custom_path: Option<&str>) -> String {
    custom_path.unwrap_or("").trim().to_string()
}

fn cached_blender_info(key: &str) -> Option<RwBlenderInfo> {
    let guard = blender_detect_cache().lock().ok()?;
    let entry = guard.get(key)?;
    if entry.available && !entry.path.is_empty() && Path::new(&entry.path).is_file() {
        Some(entry.clone())
    } else {
        None
    }
}

/// Cache lookup that honours `force`; force skips the cache entirely so the
/// caller always pays for a fresh probe.
fn cached_blender_info_for(key: &str, force: bool) -> Option<RwBlenderInfo> {
    if force {
        return None;
    }
    cached_blender_info(key)
}

fn store_blender_info(key: &str, info: &RwBlenderInfo) {
    if let Ok(mut guard) = blender_detect_cache().lock() {
        guard.insert(key.to_string(), info.clone());
    }
}

fn clear_blender_cache() {
    if let Ok(mut guard) = blender_detect_cache().lock() {
        guard.clear();
    }
}

fn blender_executable_names() -> &'static [&'static str] {
    if cfg!(target_os = "windows") {
        &["blender.exe", "blender"]
    } else {
        &["blender", "Blender"]
    }
}

fn is_executable_file(path: &Path) -> bool {
    if path.as_os_str().is_empty() || !path.is_file() {
        return false;
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        fs::metadata(path)
            .map(|metadata| metadata.permissions().mode() & 0o111 != 0)
            .unwrap_or(false)
    }
    #[cfg(not(unix))]
    {
        true
    }
}

fn expand_percent_vars(input: &str) -> String {
    let mut output = String::with_capacity(input.len());
    let mut rest = input;
    while let Some(start) = rest.find('%') {
        output.push_str(&rest[..start]);
        let after = &rest[start + 1..];
        if let Some(end) = after.find('%') {
            let name = &after[..end];
            if !name.is_empty() {
                if let Ok(value) = std::env::var(name) {
                    output.push_str(&value);
                    rest = &after[end + 1..];
                    continue;
                }
            }
        }
        output.push('%');
        rest = after;
    }
    output.push_str(rest);
    output
}

fn expand_dollar_vars(input: &str) -> String {
    let mut output = String::with_capacity(input.len());
    let bytes = input.as_bytes();
    let mut index = 0usize;
    while index < bytes.len() {
        if bytes[index] == b'$' && index + 1 < bytes.len() {
            let next = index + 1;
            let (name, after): (&str, usize) = if bytes[next] == b'{' {
                let name_start = next + 1;
                match bytes[name_start..].iter().position(|&byte| byte == b'}') {
                    Some(offset) => (
                        &input[name_start..name_start + offset],
                        name_start + offset + 1,
                    ),
                    None => (&input[name_start..], bytes.len()),
                }
            } else {
                let name_start = next;
                let mut end = name_start;
                while end < bytes.len()
                    && (bytes[end].is_ascii_alphanumeric() || bytes[end] == b'_')
                {
                    end += 1;
                }
                (&input[name_start..end], end)
            };
            if !name.is_empty() {
                if let Ok(value) = std::env::var(name) {
                    output.push_str(&value);
                    index = after;
                    continue;
                }
            }
        }
        let character = input[index..].chars().next().unwrap_or('\u{0}');
        output.push(character);
        index += character.len_utf8();
    }
    output
}

/// Normalises a user-supplied binary path or folder hint: trims whitespace and
/// wrapping quotes, expands `~` and environment variables.
fn clean_binary_hint(value: Option<&str>) -> String {
    let Some(raw) = value else {
        return String::new();
    };
    let trimmed = raw.trim().trim_matches('"').trim_matches('\'').trim();
    if trimmed.is_empty() {
        return String::new();
    }
    let mut expanded = expand_dollar_vars(&expand_percent_vars(trimmed))
        .trim()
        .to_string();
    if expanded == "~" {
        if let Some(home) = std::env::var_os("HOME").or_else(|| std::env::var_os("USERPROFILE")) {
            expanded = PathBuf::from(home).display().to_string();
        }
    } else if let Some(rest) = expanded
        .strip_prefix("~/")
        .or_else(|| expanded.strip_prefix("~\\"))
    {
        if let Some(home) = std::env::var_os("HOME").or_else(|| std::env::var_os("USERPROFILE")) {
            expanded = format!(
                "{}{}{}",
                PathBuf::from(home).display(),
                std::path::MAIN_SEPARATOR,
                rest
            );
        }
    }
    expanded
}

/// Resolves a file path, install folder, or macOS `.app` bundle to Blender.
fn resolve_blender_hint(value: Option<&str>) -> Option<PathBuf> {
    let cleaned = clean_binary_hint(value);
    if cleaned.is_empty() {
        return None;
    }
    let path = PathBuf::from(&cleaned);
    if path.is_file() {
        return if is_executable_file(&path) {
            Some(path)
        } else {
            None
        };
    }
    if !path.is_dir() {
        return None;
    }
    for name in blender_executable_names() {
        let candidate = path.join(name);
        if is_executable_file(&candidate) {
            return Some(candidate);
        }
    }
    for relative in [
        "Contents/MacOS/Blender",
        "blender.app/Contents/MacOS/Blender",
        "Blender.app/Contents/MacOS/Blender",
    ] {
        let candidate = relative
            .split('/')
            .fold(path.clone(), |accumulated, part| accumulated.join(part));
        if is_executable_file(&candidate) {
            return Some(candidate);
        }
    }
    None
}

fn parse_version_number(bytes: &[u8], start: usize) -> Option<String> {
    let mut index = start;
    let begin = index;
    if index >= bytes.len() || !bytes[index].is_ascii_digit() {
        return None;
    }
    while index < bytes.len() && bytes[index].is_ascii_digit() {
        index += 1;
    }
    if index >= bytes.len() || bytes[index] != b'.' {
        return None;
    }
    index += 1;
    let minor_start = index;
    while index < bytes.len() && bytes[index].is_ascii_digit() {
        index += 1;
    }
    if index == minor_start {
        return None;
    }
    let mut end = index;
    if index < bytes.len() && bytes[index] == b'.' {
        let patch_start = index + 1;
        let mut patch_end = patch_start;
        while patch_end < bytes.len() && bytes[patch_end].is_ascii_digit() {
            patch_end += 1;
        }
        if patch_end > patch_start {
            end = patch_end;
        }
    }
    Some(String::from_utf8_lossy(&bytes[begin..end]).into_owned())
}

/// Extracts a `major.minor[.patch]` version from `blender --version` output or
/// a plain version string like `4.2.3 LTS`, without pulling in a regex crate.
fn parse_blender_version(text: &str) -> String {
    let lowered: Vec<u8> = text.bytes().map(|byte| byte.to_ascii_lowercase()).collect();
    let mut index = 0usize;
    while index + 7 <= lowered.len() {
        if &lowered[index..index + 7] != b"blender" {
            index += 1;
            continue;
        }
        let mut after = index + 7;
        let mut saw_space = false;
        while after < lowered.len() && lowered[after].is_ascii_whitespace() {
            saw_space = true;
            after += 1;
        }
        if saw_space {
            if let Some(version) = parse_version_number(&lowered, after) {
                return version;
            }
        }
        index = after.max(index + 1);
    }
    for position in 0..lowered.len() {
        if let Some(version) = parse_version_number(&lowered, position) {
            return version;
        }
    }
    String::new()
}

/// Numeric sort key putting the newest Blender install directory first, e.g.
/// `Blender 5.2` > `Blender 4.2` > `Blender 3.6`.
fn version_sort_key(name: &str) -> (u64, u64, u64) {
    let mut parts = name
        .split(|character: char| !character.is_ascii_digit())
        .filter(|chunk| !chunk.is_empty())
        .take(3)
        .map(|chunk| chunk.parse::<u64>().unwrap_or(0));
    let major = parts.next().unwrap_or(0);
    let minor = parts.next().unwrap_or(0);
    let patch = parts.next().unwrap_or(0);
    (major, minor, patch)
}

#[cfg(target_os = "windows")]
fn env_dir(name: &str) -> Option<PathBuf> {
    let value = std::env::var_os(name)?;
    if value.is_empty() {
        return None;
    }
    Some(PathBuf::from(value))
}

#[cfg(target_os = "windows")]
fn versioned_blender_subdirs(parent: &Path, prefix: Option<&str>) -> Vec<PathBuf> {
    let mut dirs: Vec<PathBuf> = fs::read_dir(parent)
        .map(|reader| {
            reader
                .flatten()
                .map(|entry| entry.path())
                .filter(|path| path.is_dir())
                .filter(|path| match prefix {
                    Some(prefix) => entry_label(path).to_ascii_lowercase().starts_with(prefix),
                    None => true,
                })
                .collect()
        })
        .unwrap_or_default();
    dirs.sort_by_key(|path| std::cmp::Reverse(version_sort_key(&entry_label(path))));
    dirs
}

/// OS-specific directories that may contain Blender installations. Mirrors
/// `_blender_install_roots` in `binaries.py`.
#[cfg(target_os = "windows")]
fn blender_install_roots() -> Vec<PathBuf> {
    let program_files =
        env_dir("ProgramFiles").unwrap_or_else(|| PathBuf::from(r"C:\Program Files"));
    let program_files_x86 =
        env_dir("ProgramFiles(x86)").unwrap_or_else(|| PathBuf::from(r"C:\Program Files (x86)"));
    let program_w6432 =
        env_dir("ProgramW6432").unwrap_or_else(|| PathBuf::from(r"C:\Program Files"));
    let mut roots = vec![
        program_files.join("Blender Foundation"),
        program_files_x86.join("Blender Foundation"),
        program_w6432.join("Blender Foundation"),
    ];
    if let Some(local_app_data) = env_dir("LOCALAPPDATA") {
        roots.push(local_app_data.join("Programs").join("Blender Foundation"));
    }
    let mut unique: Vec<PathBuf> = Vec::new();
    for root in roots {
        if root.is_dir() && !unique.contains(&root) {
            unique.push(root);
        }
    }
    unique
}

/// Portable locations inside the JaneConverter install folder.
fn bundled_blender_locations() -> Vec<PathBuf> {
    let root = project_root();
    let mut locations = Vec::new();
    for folder in ["blender", "bin"] {
        for name in blender_executable_names() {
            locations.push(root.join(folder).join(name));
        }
    }
    for name in blender_executable_names() {
        locations.push(root.join(name));
    }
    locations
}

/// Known system install locations, newest version first.
fn standard_blender_locations() -> Vec<PathBuf> {
    #[cfg(target_os = "windows")]
    {
        let mut found = Vec::new();
        for root in blender_install_roots() {
            for entry in versioned_blender_subdirs(&root, Some("blender")) {
                for name in blender_executable_names() {
                    found.push(entry.join(name));
                }
            }
            for name in blender_executable_names() {
                found.push(root.join(name));
            }
        }
        found
    }
    #[cfg(target_os = "macos")]
    {
        let mut locations = vec![PathBuf::from(
            "/Applications/Blender.app/Contents/MacOS/Blender",
        )];
        if let Some(home) = std::env::var_os("HOME") {
            locations.push(
                PathBuf::from(home)
                    .join("Applications")
                    .join("Blender.app")
                    .join("Contents")
                    .join("MacOS")
                    .join("Blender"),
            );
        }
        locations.extend([
            PathBuf::from("/opt/homebrew/bin/blender"),
            PathBuf::from("/opt/homebrew/opt/blender/blender"),
        ]);
        locations
    }
    #[cfg(all(not(target_os = "windows"), not(target_os = "macos")))]
    {
        vec![
            PathBuf::from("/usr/bin/blender"),
            PathBuf::from("/snap/bin/blender"),
            PathBuf::from("/usr/local/bin/blender"),
            PathBuf::from("/opt/blender/blender"),
            PathBuf::from("/var/lib/flatpak/exports/bin/org.blender.Blender"),
        ]
    }
}

/// Turns an uninstall entry's location fields into a Blender executable path.
#[cfg(target_os = "windows")]
fn blender_from_registry_entry(install_location: &str, display_icon: &str) -> Option<PathBuf> {
    let mut candidates: Vec<PathBuf> = Vec::new();
    let location = install_location.trim().trim_matches('"').trim();
    if !location.is_empty() {
        let directory = Path::new(location);
        for name in blender_executable_names() {
            candidates.push(directory.join(name));
        }
    }
    let raw_icon = display_icon.trim().trim_matches('"').trim();
    if !raw_icon.is_empty() {
        // DisplayIcon is often `C:\path\blender.exe,0` or a bare executable path.
        let icon_text = match raw_icon.rsplit_once(',') {
            Some((prefix, suffix)) if suffix.trim().parse::<i32>().is_ok() => {
                prefix.trim().trim_matches('"')
            }
            _ => raw_icon,
        };
        let icon_path = PathBuf::from(icon_text.trim().trim_matches('"'));
        if icon_text.trim().to_ascii_lowercase().ends_with(".exe") {
            candidates.push(icon_path.clone());
        }
        for name in blender_executable_names() {
            candidates.push(icon_path.join(name));
        }
        // Walk up a few ancestors in case the icon lives in a subfolder of the
        // install tree rather than beside blender.exe itself.
        let mut ancestor = icon_path.parent();
        for _ in 0..3 {
            let Some(directory) = ancestor else {
                break;
            };
            for name in blender_executable_names() {
                candidates.push(directory.join(name));
            }
            ancestor = directory.parent();
        }
    }
    candidates
        .into_iter()
        .find(|candidate| is_executable_file(candidate))
}

/// Blender executables recorded in the Windows uninstall registry, covering
/// custom and portable installs outside the standard Program Files roots.
#[cfg(target_os = "windows")]
fn registry_blender_locations() -> Vec<PathBuf> {
    use std::collections::HashSet;
    use winreg::enums::{
        HKEY_CURRENT_USER, HKEY_LOCAL_MACHINE, KEY_READ, KEY_WOW64_32KEY, KEY_WOW64_64KEY,
    };
    use winreg::RegKey;

    let uninstall_keys = [
        (
            HKEY_LOCAL_MACHINE,
            r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall",
            false,
        ),
        (
            HKEY_LOCAL_MACHINE,
            r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall",
            true,
        ),
        (
            HKEY_CURRENT_USER,
            r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall",
            false,
        ),
    ];

    let mut found: Vec<PathBuf> = Vec::new();
    let mut seen: HashSet<String> = HashSet::new();
    for (hive, subkey, wow6432node) in uninstall_keys {
        let root_key = RegKey::predef(hive);
        let accesses: Vec<u32> = if wow6432node {
            vec![KEY_READ]
        } else {
            vec![KEY_READ | KEY_WOW64_64KEY, KEY_READ | KEY_WOW64_32KEY]
        };
        for access in accesses {
            let Ok(root) = root_key.open_subkey_with_flags(subkey, access) else {
                continue;
            };
            for child_name in root.enum_keys().flatten() {
                let Ok(child) = root.open_subkey_with_flags(&child_name, access) else {
                    continue;
                };
                let display_name: String = child.get_value("DisplayName").unwrap_or_default();
                if !display_name.to_ascii_lowercase().contains("blender") {
                    continue;
                }
                let install_location: String =
                    child.get_value("InstallLocation").unwrap_or_default();
                let display_icon: String = child.get_value("DisplayIcon").unwrap_or_default();
                if let Some(executable) =
                    blender_from_registry_entry(&install_location, &display_icon)
                {
                    let identity = executable.display().to_string().to_ascii_lowercase();
                    if seen.insert(identity) {
                        found.push(executable);
                    }
                }
            }
        }
    }
    found
}

/// Last-resort Windows search for unpacked or non-standard Blender folders.
#[cfg(target_os = "windows")]
fn last_resort_blender_locations() -> Vec<PathBuf> {
    let program_files =
        env_dir("ProgramFiles").unwrap_or_else(|| PathBuf::from(r"C:\Program Files"));
    let mut found = Vec::new();
    for directory in versioned_blender_subdirs(&program_files, Some("blender")) {
        for name in blender_executable_names() {
            found.push(directory.join(name));
        }
    }
    for directory in versioned_blender_subdirs(&program_files.join("Blender Foundation"), None) {
        for name in blender_executable_names() {
            found.push(directory.join(name));
        }
    }
    found
}

/// Resolves the Blender executable natively in Rust, or `None` when Blender
/// is not installed. Resolution order mirrors `get_blender_binary` in
/// `binaries.py`: explicit hint, environment variable, bundled folders, PATH,
/// standard OS install roots, then the Windows uninstall registry.
fn find_blender_binary(custom_path: Option<&str>) -> Option<PathBuf> {
    if let Some(resolved) = resolve_blender_hint(custom_path) {
        return Some(resolved);
    }
    if let Ok(environment) = std::env::var(RW_BLENDER_ENV_VAR) {
        if let Some(resolved) = resolve_blender_hint(Some(&environment)) {
            return Some(resolved);
        }
    }
    for candidate in bundled_blender_locations() {
        if is_executable_file(&candidate) {
            return Some(candidate);
        }
    }
    for name in blender_executable_names() {
        if let Some(found) = find_executable_in_path(name) {
            if is_executable_file(&found) {
                return Some(found);
            }
        }
    }
    for candidate in standard_blender_locations() {
        if is_executable_file(&candidate) {
            return Some(candidate);
        }
    }
    #[cfg(target_os = "windows")]
    {
        for candidate in registry_blender_locations() {
            if is_executable_file(&candidate) {
                return Some(candidate);
            }
        }
        for candidate in last_resort_blender_locations() {
            if is_executable_file(&candidate) {
                return Some(candidate);
            }
        }
    }
    None
}

fn blender_addon_config_root() -> Option<PathBuf> {
    #[cfg(target_os = "windows")]
    {
        let app_data = std::env::var_os("APPDATA")?;
        if app_data.is_empty() {
            return None;
        }
        return Some(
            PathBuf::from(app_data)
                .join("Blender Foundation")
                .join("Blender"),
        );
    }
    #[cfg(target_os = "macos")]
    {
        let home = std::env::var_os("HOME")?;
        return Some(
            PathBuf::from(home)
                .join("Library")
                .join("Application Support")
                .join("Blender"),
        );
    }
    #[cfg(all(not(target_os = "windows"), not(target_os = "macos")))]
    {
        if let Some(xdg) = std::env::var_os("XDG_CONFIG_HOME") {
            if !xdg.is_empty() {
                return Some(PathBuf::from(xdg).join("blender"));
            }
        }
        let home = std::env::var_os("HOME")?;
        Some(PathBuf::from(home).join(".config").join("blender"))
    }
}

/// Per-version Blender addon folders in the user configuration directory,
/// newest Blender version first and with Blender 4.2+ extension repository
/// subfolders included.
fn blender_addon_config_dirs() -> Vec<PathBuf> {
    let Some(base) = blender_addon_config_root() else {
        return Vec::new();
    };
    if !base.is_dir() {
        return Vec::new();
    }
    let mut versions: Vec<PathBuf> = fs::read_dir(&base)
        .map(|reader| {
            reader
                .flatten()
                .map(|entry| entry.path())
                .filter(|path| path.is_dir())
                .collect()
        })
        .unwrap_or_default();
    versions.sort_by_key(|path| std::cmp::Reverse(version_sort_key(&entry_label(path))));
    let mut directories = Vec::new();
    for version in versions {
        for relative in ["scripts/addons", "scripts/addons_core", "extensions"] {
            let folder = relative
                .split('/')
                .fold(version.clone(), |accumulated, part| accumulated.join(part));
            if !folder.is_dir() {
                continue;
            }
            directories.push(folder.clone());
            if let Ok(entries) = fs::read_dir(&folder) {
                for entry in entries.flatten() {
                    let nested = entry.path();
                    if nested.is_dir() {
                        directories.push(nested);
                    }
                }
            }
        }
    }
    directories
}

/// Fallback addon discovery when Blender could not report enabled addons.
fn scan_blender_addon_folders() -> Vec<String> {
    let mut names = Vec::new();
    for folder in blender_addon_config_dirs() {
        if let Ok(entries) = fs::read_dir(&folder) {
            for entry in entries.flatten() {
                if let Some(name) = entry.file_name().to_str() {
                    names.push(name.to_string());
                }
            }
        }
    }
    names
}

/// Matches enabled addon module names against known module aliases, mirroring
/// `_addon_present` in `binaries.py` (substring match after lowercasing and
/// normalising dashes to underscores).
fn addon_present(addon_names: &[String], candidates: &[&str]) -> bool {
    if addon_names.is_empty() {
        return false;
    }
    let lowered_candidates: Vec<String> = candidates
        .iter()
        .map(|candidate| candidate.to_ascii_lowercase())
        .collect();
    addon_names.iter().any(|name| {
        let lowered = name.to_ascii_lowercase().replace('-', "_");
        lowered_candidates
            .iter()
            .any(|candidate| lowered.contains(candidate.as_str()))
    })
}

#[derive(Debug, Clone, Default, PartialEq)]
struct BlenderProbeOutput {
    version: String,
    addons: Vec<String>,
}

/// Parses the marked JSON payload emitted by the combined background probe.
fn parse_blender_probe_output(text: &str) -> Option<BlenderProbeOutput> {
    let mut version = String::new();
    let mut addons: Vec<String> = Vec::new();
    let mut saw_marker = false;
    for line in text.lines() {
        let Some(index) = line.find(RW_BLENDER_PROBE_MARKER) else {
            continue;
        };
        let payload = line[index + RW_BLENDER_PROBE_MARKER.len()..].trim();
        if payload.is_empty() {
            continue;
        }
        let Ok(parsed) = serde_json::from_str::<serde_json::Value>(payload) else {
            continue;
        };
        saw_marker = true;
        if version.is_empty() {
            if let Some(raw) = parsed.get("version").and_then(|value| value.as_str()) {
                let parsed_version = parse_blender_version(raw);
                version = if parsed_version.is_empty() {
                    raw.trim().to_string()
                } else {
                    parsed_version
                };
            }
        }
        if let Some(items) = parsed.get("addons").and_then(|value| value.as_array()) {
            for item in items {
                if let Some(name) = item.as_str() {
                    addons.push(name.to_string());
                }
            }
        }
    }
    if !saw_marker {
        return None;
    }
    Some(BlenderProbeOutput { version, addons })
}

fn blender_info_from_parts(
    blender_path: &str,
    version: String,
    addons: &[String],
) -> RwBlenderInfo {
    RwBlenderInfo {
        available: true,
        path: blender_path.to_string(),
        version,
        mmd_tools: addon_present(addons, RW_MMD_ADDONS),
        dragonff: addon_present(addons, RW_DFF_ADDONS),
    }
}

/// Runs Blender through the shared bounded-output helper so Windows applies
/// `CREATE_NO_WINDOW` (via `prepare_command`) and the process never flashes a
/// console window, with a hard deadline on every probe.
fn run_blender_command(
    blender_path: &str,
    args: &[&str],
    timeout: Duration,
) -> Result<std::process::Output, String> {
    let mut command = Command::new(blender_path);
    command.args(args);
    crate::process::bounded_output(
        &mut command,
        timeout,
        &std::sync::atomic::AtomicBool::new(false),
    )
}

/// Detects Blender and its RenderWare addons natively in Rust. Returns an
/// unavailable `RwBlenderInfo` immediately (no process spawned) when no
/// Blender binary can be located.
fn detect_blender_info_sync(custom_path: Option<&str>) -> RwBlenderInfo {
    let mut info = RwBlenderInfo::default();
    let Some(blender_path) = find_blender_binary(custom_path) else {
        return info;
    };
    let path_text = blender_path.display().to_string();
    info.path = path_text.clone();

    // Preferred: one background launch reports version and enabled addons.
    // `-noaudio` is Blender's single-dash flag; `--noaudio` is rejected as an
    // unknown argument by Blender 4.x/5.x and would abort the probe.
    let probe = run_blender_command(
        &path_text,
        &[
            "--background",
            "-noaudio",
            "--python-expr",
            RW_BLENDER_PROBE_EXPRESSION,
        ],
        RW_DETECT_TIMEOUT,
    );
    if let Ok(output) = probe {
        let combined = format!(
            "{}\n{}",
            String::from_utf8_lossy(&output.stdout),
            String::from_utf8_lossy(&output.stderr)
        );
        if let Some(parsed) = parse_blender_probe_output(&combined) {
            if !parsed.version.is_empty() {
                let addons = if parsed.addons.is_empty() {
                    scan_blender_addon_folders()
                } else {
                    parsed.addons
                };
                return blender_info_from_parts(&path_text, parsed.version, &addons);
            }
        }
    }

    // Fallback: a plain `--version` banner plus an addon folder scan.
    let version_output =
        run_blender_command(&path_text, &["--version"], RW_BLENDER_VERSION_TIMEOUT);
    let Ok(output) = version_output else {
        return info;
    };
    let combined = format!(
        "{}\n{}",
        String::from_utf8_lossy(&output.stdout),
        String::from_utf8_lossy(&output.stderr)
    );
    let version = parse_blender_version(&combined);
    if !output.status.success() && version.is_empty() {
        return info;
    }
    let addons = scan_blender_addon_folders();
    blender_info_from_parts(&path_text, version, &addons)
}

fn resolve_blender_info(custom_path: Option<String>, force: bool) -> Result<RwBlenderInfo, String> {
    let key = blender_cache_key(custom_path.as_deref());
    if let Some(cached) = cached_blender_info_for(&key, force) {
        return Ok(cached);
    }
    let info = detect_blender_info_sync(custom_path.as_deref());
    store_blender_info(&key, &info);
    Ok(info)
}

#[tauri::command]
pub async fn rw_detect_blender(
    custom_path: Option<String>,
    force: Option<bool>,
) -> Result<RwBlenderInfo, String> {
    let force = force.unwrap_or(false);
    tauri::async_runtime::spawn_blocking(move || resolve_blender_info(custom_path, force))
        .await
        .map_err(|error| format!("Could not detect Blender for the RenderWare pipeline: {error}"))?
}

#[tauri::command]
pub async fn rw_inspect(path: String) -> Result<RwInspectResult, String> {
    run_rw_engine_json(
        vec![format!("--rw-inspect={path}")],
        RW_INSPECT_TIMEOUT,
        "Could not inspect RenderWare file",
        "RenderWare inspector",
        "Could not read RenderWare inspector output",
    )
    .await
}

/// Installs or reloads the Blender add-ons the RenderWare pipeline needs
/// (mmd_tools for MMD sources, DragonFF for the DFF/TXD write) inside the
/// detected or supplied Blender install.
#[tauri::command]
pub async fn rw_setup_addons(custom_path: Option<String>) -> Result<RwAddonSetupResult, String> {
    let cache_key = blender_cache_key(custom_path.as_deref());
    let mut args = vec!["--rw-setup-addons".to_string()];
    if let Some(ref path) = custom_path {
        if !path.trim().is_empty() {
            args.push(format!("--rw-blender-path={}", path.trim()));
        }
    }
    let result: RwAddonSetupResult = run_rw_engine_json(
        args,
        RW_ADDON_SETUP_TIMEOUT,
        "Could not set up the Blender add-ons for the RenderWare pipeline",
        "RenderWare add-on setup",
        "Could not read RenderWare add-on setup output",
    )
    .await?;
    // The addon set just changed inside Blender, so drop every cached probe
    // result and seed the fresh one for this hint so the next detect is instant.
    clear_blender_cache();
    if result.blender.available {
        store_blender_info(&cache_key, &result.blender);
    }
    Ok(result)
}

#[tauri::command]
pub async fn rw_convert(
    source: String,
    output_dir: Option<String>,
    max_size_mb: Option<f64>,
    blender_path: Option<String>,
    preset: Option<String>,
    verify_preview: Option<bool>,
) -> Result<RwConvertResult, String> {
    let args = rw_convert_args(
        &source,
        output_dir.as_deref(),
        max_size_mb,
        blender_path.as_deref(),
        preset.as_deref(),
        verify_preview.unwrap_or(false),
    );
    run_rw_engine_json(
        args,
        RW_CONVERT_TIMEOUT,
        "Could not convert 3D model to RenderWare",
        "RenderWare converter",
        "Could not read RenderWare converter output",
    )
    .await
}

/// Converts between general 3D mesh formats (GLB, GLTF, FBX, OBJ, STL, PLY,
/// DAE, USDZ, ABC) through the engine's mesh3d interchange pipeline.
#[tauri::command]
pub async fn mesh3d_convert(
    source: String,
    target_format: String,
    output_dir: Option<String>,
    decimate_ratio: Option<f64>,
    pack_textures: Option<bool>,
    blender_path: Option<String>,
) -> Result<Mesh3dConvertResult, String> {
    let args = mesh3d_convert_args(
        &source,
        &target_format,
        output_dir.as_deref(),
        decimate_ratio,
        pack_textures.unwrap_or(false),
        blender_path.as_deref(),
    )?;
    run_rw_engine_json(
        args,
        RW_CONVERT_TIMEOUT,
        "Could not convert 3D model",
        "3D interchange converter",
        "Could not read 3D interchange converter output",
    )
    .await
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Builds a throwaway directory tree under the system temp dir. The
    /// workspace has no `tempfile` dev-dependency, so the helper keeps its own
    /// unique name and removes itself on drop instead of adding a crate.
    struct TempTree(PathBuf);

    impl TempTree {
        fn new(label: &str) -> Self {
            let nanos = std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .map(|elapsed| elapsed.as_nanos())
                .unwrap_or(0);
            let root = std::env::temp_dir().join(format!(
                "janeconverter-rw-{label}-{}-{nanos}",
                std::process::id()
            ));
            fs::create_dir_all(&root).expect("create temp tree");
            Self(root)
        }

        fn root(&self) -> &Path {
            &self.0
        }

        fn dir(&self, relative: &str) -> PathBuf {
            let path = self.0.join(relative);
            fs::create_dir_all(&path).expect("create temp subdirectory");
            path
        }

        fn file(&self, relative: &str) -> PathBuf {
            let path = self.0.join(relative);
            if let Some(parent) = path.parent() {
                fs::create_dir_all(parent).expect("create temp parent");
            }
            fs::write(&path, b"stub").expect("write temp file");
            path
        }
    }

    impl Drop for TempTree {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    fn labels(paths: &[String]) -> Vec<String> {
        paths
            .iter()
            .map(|path| entry_label(Path::new(path)))
            .collect()
    }

    #[test]
    fn model_extensions_accept_zip_packs_beside_every_mesh_format() {
        assert!(RW_MODEL_EXTENSIONS.contains(&"zip"));
        for extension in [
            "pmx", "pmd", "fbx", "obj", "glb", "gltf", "dae", "stl", "ply", "blend",
        ] {
            assert!(
                RW_MODEL_EXTENSIONS.contains(&extension),
                "{extension} must stay accepted"
            );
        }
    }

    #[test]
    fn model_extensions_have_no_duplicates() {
        let mut seen = std::collections::HashSet::new();
        for extension in RW_MODEL_EXTENSIONS {
            assert!(seen.insert(*extension), "{extension} is listed twice");
        }
    }

    #[test]
    fn convert_args_skip_blank_optionals() {
        let args = rw_convert_args(
            " D:\\Models\\Hero.pmx ",
            Some("   "),
            Some(0.0),
            Some(""),
            Some("  "),
            false,
        );
        assert_eq!(args, vec!["--rw-convert=D:\\Models\\Hero.pmx"]);
    }

    #[test]
    fn convert_args_carry_every_explicit_flag() {
        let args = rw_convert_args(
            "D:\\Models\\Hero.pmx",
            Some(" D:\\out "),
            Some(3.2),
            Some(" C:\\Program Files\\Blender\\blender.exe "),
            Some("gtavc"),
            true,
        );
        assert_eq!(
            args,
            vec![
                "--rw-convert=D:\\Models\\Hero.pmx",
                "--rw-output-dir=D:\\out",
                "--rw-max-size-mb=3.2",
                "--rw-blender-path=C:\\Program Files\\Blender\\blender.exe",
                "--rw-preset=gtavc",
                "--rw-verify-preview",
            ]
        );
    }

    #[test]
    fn convert_args_forward_the_generic_renderware_preset() {
        let args = rw_convert_args(
            "D:\\Models\\Hero.pmx",
            None,
            Some(8.0),
            None,
            Some("rw36"),
            false,
        );
        assert_eq!(
            args,
            vec![
                "--rw-convert=D:\\Models\\Hero.pmx",
                "--rw-max-size-mb=8",
                "--rw-preset=rw36",
            ]
        );
    }

    #[test]
    fn inspect_result_serializes_as_camel_case() {
        let payload = serde_json::to_value(RwInspectResult {
            path: "hero.dff".into(),
            file_type: "dff".into(),
            size_bytes: 1024,
            rw_version_hex: "0x36003".into(),
            rw_version_label: "RW 3.6.0.3".into(),
            is_gtasa_compatible: true,
            platform_id: 0,
            clump_count: 1,
            vertex_count: 4661,
            triangle_count: 3120,
            texture_names: vec!["hero".into()],
            warnings: vec!["w".into()],
            ..Default::default()
        })
        .expect("serialize inspect result");
        assert_eq!(payload["isGtasaCompatible"], true);
        assert_eq!(payload["rwVersionHex"], "0x36003");
        assert_eq!(payload["textureNames"][0], "hero");
        assert_eq!(payload["triangleCount"], 3120);
    }

    #[test]
    fn convert_result_deserializes_from_python_camel_case() {
        let parsed: RwConvertResult = serde_json::from_str(
            r#"{"success":true,"inputPath":"hero.pmx","dffPath":"hero.dff","txdPath":"hero.txd","dffSizeBytes":1000,"txdSizeBytes":2000,"maxSizeBytes":3355443,"withinSizeBudget":true,"vertexCount":4661,"triangleCount":3120,"textureCount":4,"decimationRatio":0.65,"textureMaxDim":512,"backendUsed":"blender-mmd_tools","preset":"gtavc","verified":true,"previewVerified":false,"warnings":[],"error":null}"#,
        )
        .expect("parse convert result");
        assert!(parsed.success);
        assert!(parsed.within_size_budget);
        assert_eq!(parsed.backend_used, "blender-mmd_tools");
        assert_eq!(parsed.preset, "gtavc");
        assert_eq!(parsed.decimation_ratio, 0.65);
        assert!(parsed.error.is_none());
    }

    #[test]
    fn convert_result_without_a_preset_still_parses() {
        // Older engine builds never emit `preset`, so the field has to default
        // instead of failing the whole conversion payload.
        let parsed: RwConvertResult = serde_json::from_str(
            r#"{"success":true,"inputPath":"hero.pmx","dffPath":"hero.dff","txdPath":"hero.txd"}"#,
        )
        .expect("parse convert result without preset");
        assert!(parsed.preset.is_empty());
        assert_eq!(parsed.dff_path, "hero.dff");
    }

    #[test]
    fn addon_setup_result_deserializes_and_serializes_as_camel_case() {
        let parsed: RwAddonSetupResult = serde_json::from_str(
            r#"{"success":true,"installed":["mmd_tools","DragonFF"],"errors":[],"message":"Add-ons installed","blender":{"available":true,"path":"C:\\Blender\\blender.exe","version":"4.2.3 LTS","mmdTools":true,"dragonff":true}}"#,
        )
        .expect("parse add-on setup result");
        assert!(parsed.success);
        assert_eq!(parsed.installed, vec!["mmd_tools", "DragonFF"]);
        assert!(parsed.errors.is_empty());
        assert_eq!(parsed.message, "Add-ons installed");
        assert!(parsed.blender.available);
        assert!(parsed.blender.mmd_tools);
        assert!(parsed.blender.dragonff);

        let payload = serde_json::to_value(&parsed).expect("serialize add-on setup result");
        assert_eq!(payload["installed"][1], "DragonFF");
        assert_eq!(payload["blender"]["mmdTools"], true);
        assert_eq!(payload["blender"]["dragonff"], true);
    }

    #[test]
    fn addon_setup_result_defaults_every_optional_field() {
        let parsed: RwAddonSetupResult =
            serde_json::from_str(r#"{"success":false}"#).expect("parse minimal add-on result");
        assert!(!parsed.success);
        assert!(parsed.installed.is_empty());
        assert!(parsed.errors.is_empty());
        assert!(parsed.message.is_empty());
        assert!(!parsed.blender.available);
    }

    #[test]
    fn addon_setup_timeout_leaves_room_for_the_download() {
        assert!(RW_ADDON_SETUP_TIMEOUT.as_secs() >= 180);
        assert!(RW_ADDON_SETUP_TIMEOUT > RW_DETECT_TIMEOUT);
    }

    #[test]
    fn convert_timeout_leaves_room_for_headless_blender() {
        // Mirrors BLENDER_EXTRACT_TIMEOUT (900 s) in the Python engine so a
        // heavy high-quality conversion is never killed by this bridge.
        assert!(RW_CONVERT_TIMEOUT.as_secs() >= 900);
        assert!(RW_CONVERT_TIMEOUT > RW_INSPECT_TIMEOUT);
    }

    #[test]
    fn discover_keeps_a_single_model_folder_whole() {
        // One .pmx beside its tex/ images is one model, not a two-item batch,
        // so the engine still sees the folder and can resolve the textures.
        let tree = TempTree::new("single-model");
        tree.file("hero.pmx");
        tree.file("tex/body.png");
        tree.file("tex/face.png");

        let discovered = discover_batch_sources(tree.root());

        assert_eq!(discovered, vec![tree.root().display().to_string()]);
    }

    #[test]
    fn discover_returns_a_plain_file_as_its_own_batch() {
        let tree = TempTree::new("one-file");
        let model = tree.file("hero.zip");

        let discovered = discover_batch_sources(&model);

        assert_eq!(discovered, vec![model.display().to_string()]);
    }

    #[test]
    fn discover_expands_a_pack_of_archives_and_model_folders() {
        let tree = TempTree::new("batch-pack");
        tree.file("a_hero.zip");
        tree.file("b_rival.zip");
        tree.file("loose.fbx");
        tree.file("Miku/body.pmx");
        tree.file("Miku/tex/body.png");
        tree.file("Nested/Deep/model.glb");
        // Noise a real download carries: macOS metadata, hidden folders and a
        // bare image folder must never become queued jobs.
        tree.file("__MACOSX/._a_hero.zip");
        tree.file(".git/objects/blob.pmx");
        tree.file("Textures/skin.png");
        tree.file("tex/ignored.png");
        tree.dir("Empty");
        tree.file("readme.txt");

        let discovered = discover_batch_sources(tree.root());
        let names = labels(&discovered);

        assert_eq!(
            names,
            vec!["a_hero.zip", "b_rival.zip", "loose.fbx", "Miku", "Nested",]
        );
        assert!(!names.contains(&"tex".to_string()));
        assert!(!names.contains(&"Textures".to_string()));
        assert!(!names.contains(&"__MACOSX".to_string()));
        assert!(!names.contains(&"Empty".to_string()));
        assert!(!names.contains(&"readme.txt".to_string()));
    }

    #[test]
    fn discover_ignores_archive_only_subdirectories() {
        // A subfolder with no model and no zip inside depth two is a support
        // folder, so a flat model folder keeps collapsing to one job.
        let tree = TempTree::new("support-only");
        tree.file("hero.pmx");
        tree.file("docs/notes.txt");

        let discovered = discover_batch_sources(tree.root());

        assert_eq!(discovered, vec![tree.root().display().to_string()]);
    }

    #[test]
    fn discover_sorts_deterministically_regardless_of_case() {
        let tree = TempTree::new("sorting");
        tree.file("zeta.zip");
        tree.file("Alpha.zip");
        tree.file("mike.zip");

        let names = labels(&discover_batch_sources(tree.root()));

        assert_eq!(names, vec!["Alpha.zip", "mike.zip", "zeta.zip"]);
    }

    #[test]
    fn discover_returns_nothing_for_an_empty_path() {
        assert!(discover_batch_sources(Path::new("")).is_empty());
    }

    #[test]
    fn asset_directory_names_cover_the_common_texture_folders() {
        for name in ["tex", "TEX", "Textures", "texture", "images", "maps", "mat"] {
            assert!(is_asset_dir(name), "{name} must count as an asset folder");
        }
        assert!(!is_asset_dir("Miku"));
        assert!(!is_asset_dir("model"));
    }

    #[test]
    fn blender_probe_output_parses_version_and_bl_ext_addons() {
        let output = "JC_RW_BLENDER_JSON:{\"version\":\"4.2.3 LTS\",\"addons\":[\"bl_ext.blender_org.mmd_tools\",\"bl_ext.blender_org.io_scene_dragonff\",\"cycles\"]}\nBlender 4.2.3 LTS (hash abc)\n";
        let parsed = parse_blender_probe_output(output).expect("marker payload should parse");
        assert_eq!(parsed.version, "4.2.3");

        let info = blender_info_from_parts(
            "C:\\Program Files\\Blender Foundation\\Blender 4.2\\blender.exe",
            parsed.version.clone(),
            &parsed.addons,
        );
        assert!(info.available);
        assert!(info.mmd_tools);
        assert!(info.dragonff);
        assert_eq!(info.version, "4.2.3");

        assert!(parse_blender_probe_output("Blender quit\n").is_none());
        let legacy = parse_blender_probe_output(
            "JC_RW_BLENDER_JSON:{\"version\":\"4.2.3\",\"addons\":[\"mmd_tools\"]}\n",
        )
        .expect("legacy marker payload should parse");
        assert!(addon_present(&legacy.addons, RW_MMD_ADDONS));
        assert!(!addon_present(&legacy.addons, RW_DFF_ADDONS));
    }

    #[test]
    fn blender_addon_alias_matching_covers_legacy_and_extension_modules() {
        for names in [
            vec!["mmd_tools".to_string()],
            vec!["CATS_Blender_Plugin".to_string()],
            vec!["bl_ext.user_default.mmd_tools".to_string()],
            vec!["bl_ext.blender_org.mmd_tools".to_string()],
        ] {
            assert!(
                addon_present(&names, RW_MMD_ADDONS),
                "{names:?} must match mmd_tools"
            );
        }
        for names in [
            vec!["io_scene_dragonff".to_string()],
            vec!["dragonff".to_string()],
            vec!["DragonFF".to_string()],
            vec!["bl_ext.user_default.io_scene_dragonff".to_string()],
            vec!["bl_ext.blender_org.io_scene_dragonff".to_string()],
        ] {
            assert!(
                addon_present(&names, RW_DFF_ADDONS),
                "{names:?} must match dragonff"
            );
        }
        assert!(!addon_present(&["cycles".to_string()], RW_MMD_ADDONS));
        assert!(!addon_present(&["cycles".to_string()], RW_DFF_ADDONS));
        assert!(!addon_present(&[], RW_DFF_ADDONS));
    }

    #[test]
    fn blender_version_parsing_handles_banner_and_plain_strings() {
        assert_eq!(
            parse_blender_version("Blender 4.2.3 LTS (hash abc)"),
            "4.2.3"
        );
        assert_eq!(parse_blender_version("Blender 5.2"), "5.2");
        assert_eq!(parse_blender_version("4.2.3 LTS"), "4.2.3");
        assert_eq!(parse_blender_version("blender 3.6.5"), "3.6.5");
        assert_eq!(parse_blender_version("no version here"), "");
    }

    #[test]
    fn blender_version_sort_prefers_newest_install() {
        assert!(version_sort_key("Blender 5.2") > version_sort_key("Blender 4.2"));
        assert!(version_sort_key("Blender 4.2") > version_sort_key("Blender 3.6"));
        assert!(version_sort_key("Blender 4.2.1") > version_sort_key("Blender 4.2"));
        let mut names = vec!["Blender 3.6", "Blender 5.2", "Blender 4.2", "Blender 4.2.1"];
        names.sort_by_key(|name| std::cmp::Reverse(version_sort_key(name)));
        assert_eq!(
            names,
            vec!["Blender 5.2", "Blender 4.2.1", "Blender 4.2", "Blender 3.6"]
        );
    }

    #[test]
    fn blender_detect_cache_hits_invalidates_and_force_bypasses() {
        let tree = TempTree::new("blender-cache");
        let fake = tree.file("blender.exe");
        let key = format!("cache-test-{}", std::process::id());
        let info = RwBlenderInfo {
            available: true,
            path: fake.display().to_string(),
            version: "4.2.3".into(),
            mmd_tools: true,
            dragonff: false,
        };
        store_blender_info(&key, &info);

        // Cache hit while the recorded binary still exists on disk.
        let hit = cached_blender_info_for(&key, false).expect("cache should hit");
        assert_eq!(hit.version, "4.2.3");
        assert!(hit.mmd_tools);
        assert!(!hit.dragonff);
        assert_eq!(hit.path, info.path);

        // resolve_blender_info returns the cached entry without probing: the
        // custom_path is not a real binary, so a cache miss would come back
        // unavailable instead.
        let resolved = resolve_blender_info(Some(key.clone()), false).expect("resolve from cache");
        assert_eq!(resolved.version, "4.2.3");

        // force bypasses the cache lookup entirely.
        assert!(cached_blender_info_for(&key, true).is_none());

        // Stale entry: once the cached binary is gone, lookup rejects it.
        fs::remove_file(&fake).expect("remove fake blender");
        assert!(cached_blender_info_for(&key, false).is_none());

        // rw_setup_addons clears the cache and re-seeds the fresh entry.
        fs::write(&fake, b"stub").expect("restore fake blender");
        store_blender_info(&key, &info);
        assert!(cached_blender_info(&key).is_some());
        clear_blender_cache();
        assert!(cached_blender_info(&key).is_none());

        assert_eq!(
            blender_cache_key(Some("  C:\\Blender\\blender.exe  ")),
            "C:\\Blender\\blender.exe"
        );
        assert_eq!(blender_cache_key(None), "");
    }

    #[test]
    fn mesh3d_convert_args_builds_minimal_valid_command() {
        let args = mesh3d_convert_args(" D:\\Models\\Hero.obj ", "GLB", None, None, false, None)
            .expect("valid mesh args");
        assert_eq!(
            args,
            vec!["--mesh-convert=D:\\Models\\Hero.obj", "--mesh-format=glb"]
        );
    }

    #[test]
    fn mesh3d_convert_args_carry_every_optional_flag() {
        let args = mesh3d_convert_args(
            "D:\\Models\\Hero.fbx",
            ".GLTF",
            Some(" D:\\out "),
            Some(0.65),
            true,
            Some(" C:\\Program Files\\Blender\\blender.exe "),
        )
        .expect("valid mesh args with options");
        assert_eq!(
            args,
            vec![
                "--mesh-convert=D:\\Models\\Hero.fbx",
                "--mesh-format=gltf",
                "--mesh-output-dir=D:\\out",
                "--mesh-decimate=0.65",
                "--mesh-pack-textures",
                "--mesh-blender-path=C:\\Program Files\\Blender\\blender.exe",
            ]
        );
    }

    #[test]
    fn mesh3d_convert_args_skip_blank_optionals() {
        let args = mesh3d_convert_args(
            "D:\\Models\\Hero.obj",
            "stl",
            Some("   "),
            None,
            false,
            Some(""),
        )
        .expect("valid mesh args");
        assert_eq!(
            args,
            vec!["--mesh-convert=D:\\Models\\Hero.obj", "--mesh-format=stl"]
        );
    }

    #[test]
    fn mesh3d_convert_args_reject_unsupported_target_format() {
        let error = mesh3d_convert_args("D:\\Models\\Hero.obj", "dff", None, None, false, None)
            .expect_err("dff is not an interchange target");
        assert!(error.contains("Unsupported 3D target format"));
        assert!(error.contains("dff"));

        let blank = mesh3d_convert_args("D:\\Models\\Hero.obj", "  ", None, None, false, None)
            .expect_err("blank format is rejected");
        assert!(blank.contains("Choose a target 3D format"));
    }

    #[test]
    fn mesh3d_convert_args_reject_leading_dash_paths() {
        let source = mesh3d_convert_args("--evil.obj", "glb", None, None, false, None)
            .expect_err("leading dash source is rejected");
        assert!(source.contains("Source path cannot start with '-'"));

        let output = mesh3d_convert_args(
            "D:\\Models\\Hero.obj",
            "glb",
            Some("-D:\\out"),
            None,
            false,
            None,
        )
        .expect_err("leading dash output dir is rejected");
        assert!(output.contains("Output directory cannot start with '-'"));

        let blender = mesh3d_convert_args(
            "D:\\Models\\Hero.obj",
            "glb",
            None,
            None,
            false,
            Some("--blender"),
        )
        .expect_err("leading dash blender path is rejected");
        assert!(blender.contains("Blender path cannot start with '-'"));
    }

    #[test]
    fn mesh3d_convert_args_validate_decimate_ratio_bounds() {
        for bad in [0.0, 0.01, 1.5, f64::NAN, f64::INFINITY] {
            assert!(
                mesh3d_convert_args("D:\\Models\\Hero.obj", "glb", None, Some(bad), false, None,)
                    .is_err(),
                "ratio {bad} must be rejected"
            );
        }
        for good in [0.05, 0.5, 1.0] {
            let args =
                mesh3d_convert_args("D:\\Models\\Hero.obj", "glb", None, Some(good), false, None)
                    .expect("in-range ratio is accepted");
            assert!(args.iter().any(|arg| arg.starts_with("--mesh-decimate=")));
        }
    }

    #[test]
    fn mesh3d_convert_result_deserializes_from_python_camel_case() {
        let parsed: Mesh3dConvertResult = serde_json::from_str(
            r#"{"success":true,"sourcePath":"D:\\Models\\Hero.obj","outputPath":"D:\\Models\\Hero.glb","sourceFormat":"obj","targetFormat":"glb","backend":"native","vertexCount":4661,"triangleCount":3120,"outputSizeBytes":1048576}"#,
        )
        .expect("parse mesh3d result");
        assert!(parsed.success);
        assert_eq!(parsed.source_format, "obj");
        assert_eq!(parsed.target_format, "glb");
        assert_eq!(parsed.backend, "native");
        assert_eq!(parsed.triangle_count, 3120);
        assert!(parsed.error.is_none());
    }

    #[test]
    fn mesh3d_convert_result_defaults_optional_error() {
        let parsed: Mesh3dConvertResult = serde_json::from_str(
            r#"{"success":false,"error":"Blender not found","backend":"blender"}"#,
        )
        .expect("parse failed mesh3d result");
        assert!(!parsed.success);
        assert_eq!(parsed.error.as_deref(), Some("Blender not found"));
        assert_eq!(parsed.output_size_bytes, 0);
    }
}
