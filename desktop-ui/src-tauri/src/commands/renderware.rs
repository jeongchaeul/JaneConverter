use crate::model::{RwAddonSetupResult, RwBlenderInfo, RwConvertResult, RwInspectResult};
use crate::paths::{find_python, packaged_engine, project_root};
use rfd::FileDialog;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::time::Duration;

const RW_DETECT_TIMEOUT: Duration = Duration::from_secs(30);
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

#[tauri::command]
pub async fn rw_detect_blender(custom_path: Option<String>) -> Result<RwBlenderInfo, String> {
    let mut args = vec!["--rw-blender-detect".to_string()];
    if let Some(ref path) = custom_path {
        if !path.trim().is_empty() {
            args.push(format!("--rw-blender-path={}", path.trim()));
        }
    }
    run_rw_engine_json(
        args,
        RW_DETECT_TIMEOUT,
        "Could not detect Blender for the RenderWare pipeline",
        "RenderWare Blender detector",
        "Could not read RenderWare Blender detector output",
    )
    .await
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
    let mut args = vec!["--rw-setup-addons".to_string()];
    if let Some(ref path) = custom_path {
        if !path.trim().is_empty() {
            args.push(format!("--rw-blender-path={}", path.trim()));
        }
    }
    run_rw_engine_json(
        args,
        RW_ADDON_SETUP_TIMEOUT,
        "Could not set up the Blender add-ons for the RenderWare pipeline",
        "RenderWare add-on setup",
        "Could not read RenderWare add-on setup output",
    )
    .await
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
}
