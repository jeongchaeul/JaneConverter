use serde::{Deserialize, Serialize};

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct ConverterSettings {
    pub output_dir: String,
    pub fetched_dir: String,
    #[serde(default)]
    pub temp_dir: String,
    pub category: String,
    pub format: String,
    pub bitrate: String,
    pub sample_rate: u32,
    pub resolution: String,
    pub normalize: bool,
    pub use_gpu: bool,
    pub save_cover: bool,
    pub save_metadata: bool,
    #[serde(default)]
    pub allow_png_fallback: bool,
    #[serde(default)]
    pub reconstruct_frequency_loss: bool,
    #[serde(default)]
    pub open_in_browser: bool,
    #[serde(default)]
    pub read_browser_cookies: bool,
    #[serde(default)]
    pub browser_session: Option<String>,
    pub retries: u8,
    #[serde(default)]
    pub start_time: Option<String>,
    #[serde(default)]
    pub end_time: Option<String>,
    #[serde(default)]
    pub allow_story_extraction: bool,
    #[serde(default)]
    pub archival_fallback: bool,
    #[serde(default)]
    pub playlist_mode: Option<String>,
    #[serde(default)]
    pub concurrency: Option<u8>,
    #[serde(default)]
    pub audio_bitrate: Option<String>,
    /// Pro video encoder override (`auto`, `h264`, `hevc`, `av1`, `vp9`,
    /// `prores`, `dnxhr`, `ffv1`). `auto` or empty keeps the default encoder.
    #[serde(default)]
    pub video_codec: Option<String>,
    /// Output color depth (`auto`, `8bit`, `10bit`).
    #[serde(default)]
    pub color_depth: Option<String>,
    /// HDR handling (`auto`, `preserve`, `tonemap-sdr`).
    #[serde(default)]
    pub hdr_mode: Option<String>,
    /// When false, batch, playlist and story controls collapse behind a
    /// disclosure so the default view is one URL field and a convert button.
    #[serde(default)]
    pub advanced_mode: bool,
    /// When true, enables live hardware telemetry sampling (sysinfo + nvidia-smi).
    /// Changes take effect after restarting the app.
    #[serde(default)]
    pub enable_performance_monitor: bool,
    /// Audio track selection (`default`, `all`, or a comma list such as `0,1`).
    #[serde(default)]
    pub audio_tracks: Option<String>,
    /// Channel layout handling (`preserve`, `stereo`, `mono`).
    #[serde(default)]
    pub audio_channels: Option<String>,
    /// Subtitle handling (`auto`, `copy`, `convert`, `burn`, `extract`, `strip`).
    #[serde(default)]
    pub subtitle_mode: Option<String>,
    /// Target frame rate as a positive decimal string.
    #[serde(default)]
    pub fps: Option<String>,
    /// Rotate or flip (`none`, `90`, `180`, `270`, `hflip`, `vflip`).
    #[serde(default)]
    pub rotate: Option<String>,
    /// Deinterlace filter (`off`, `yadif`, `bwdif`).
    #[serde(default)]
    pub deinterlace: Option<String>,
    /// Crop geometry (`auto` or `W:H:X:Y`).
    #[serde(default)]
    pub crop: Option<String>,
    /// Lossless encoding for configurable image formats (`webp`, `avif`, `jxl`).
    #[serde(default)]
    pub image_lossless: bool,
    /// Image resize specification (`WxH[:fit|:fill|:exact]`).
    #[serde(default)]
    pub image_resize: Option<String>,
    /// Remove EXIF/GPS metadata from image outputs.
    #[serde(default)]
    pub strip_metadata: bool,
}

#[derive(Debug, Clone, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct ConversionRequest {
    pub source: String,
    pub output_dir: String,
    #[serde(default)]
    pub temp_dir: Option<String>,
    pub category: String,
    pub format: String,
    pub bitrate: String,
    pub sample_rate: u32,
    pub resolution: String,
    pub normalize: bool,
    pub use_gpu: bool,
    pub save_cover: bool,
    pub save_metadata: bool,
    #[serde(default)]
    pub allow_png_fallback: bool,
    #[serde(default)]
    pub reconstruct_frequency_loss: bool,
    #[serde(default)]
    pub read_browser_cookies: bool,
    pub retries: u8,
    pub playlist_indexes: Option<String>,
    pub browser_session: Option<String>,
    pub browser_capture_path: Option<String>,
    pub facebook_capture_id: Option<String>,
    pub social_capture_id: Option<String>,
    #[serde(default)]
    pub start_time: Option<String>,
    #[serde(default)]
    pub end_time: Option<String>,
    #[serde(default)]
    pub allow_story_extraction: bool,
    #[serde(default)]
    pub archival_fallback: bool,
    #[serde(default)]
    pub playlist_mode: Option<String>,
    #[serde(default)]
    pub concurrency: Option<u8>,
    #[serde(default)]
    pub audio_bitrate: Option<String>,
    #[serde(default)]
    pub video_codec: Option<String>,
    #[serde(default)]
    pub color_depth: Option<String>,
    #[serde(default)]
    pub hdr_mode: Option<String>,
    #[serde(default)]
    pub audio_tracks: Option<String>,
    #[serde(default)]
    pub audio_channels: Option<String>,
    #[serde(default)]
    pub subtitle_mode: Option<String>,
    #[serde(default)]
    pub fps: Option<String>,
    #[serde(default)]
    pub rotate: Option<String>,
    #[serde(default)]
    pub deinterlace: Option<String>,
    #[serde(default)]
    pub crop: Option<String>,
    #[serde(default)]
    pub image_lossless: bool,
    #[serde(default)]
    pub image_resize: Option<String>,
    #[serde(default)]
    pub strip_metadata: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct FacebookPhoto {
    pub id: String,
    pub url: String,
    pub width: u32,
    #[serde(default)]
    pub alternates: Vec<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct FacebookPhotoManifest {
    pub title: String,
    pub photos: Vec<FacebookPhoto>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct SocialPhotoManifest {
    pub platform: String,
    pub title: String,
    pub photos: Vec<FacebookPhoto>,
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct FacebookCaptureResult {
    pub capture_id: String,
    pub title: String,
    pub photo_count: usize,
    pub media_kind: &'static str,
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct SocialCaptureResult {
    pub capture_id: String,
    pub title: String,
    pub photo_count: usize,
    pub media_kind: &'static str,
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct RuntimeInfo {
    pub mode: &'static str,
    pub python_ready: bool,
    pub ffmpeg_ready: bool,
    pub ffmpeg_path: String,
    pub python_path: String,
    pub data_root: String,
    pub project_root: String,
    pub gpu_available: bool,
    pub gpu_label: String,
    pub packaged: bool,
    pub performance_monitor_active: bool,
}

#[derive(Debug, Clone, Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct HardwareSnapshot {
    pub cpu_name: String,
    pub logical_cores: usize,
    pub cpu_system_pct: f64,
    pub cpu_app_pct: f64,
    pub ram_system_pct: f64,
    pub ram_used_gb: f64,
    pub ram_total_gb: f64,
    pub ram_app_mb: f64,
    pub gpu_system_pct: f64,
    pub gpu_vram_used_mb: u64,
    pub gpu_vram_total_mb: u64,
    pub gpu_app_vram_mb: u64,
    pub gpu_temp_c: Option<u32>,
    pub gpu_name: String,
    pub telemetry_source: String,
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct ConverterEvent {
    pub job_id: String,
    pub kind: String,
    pub message: String,
    pub progress: Option<f32>,
    pub output: Option<String>,
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct PlaylistItem {
    pub index: u32,
    pub title: String,
    pub artist: String,
    pub duration: String,
    pub url: String,
}

#[derive(Debug, Clone, Serialize)]
pub struct PlaylistCatalog {
    pub title: String,
    pub items: Vec<PlaylistItem>,
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct AccessStatus {
    pub active: bool,
    pub link: String,
    pub browser: String,
    pub source: Option<String>,
    pub bridge_connected: bool,
    pub capture_count: usize,
    pub captured_media_kind: Option<String>,
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct AccessDiagnostic {
    pub id: u64,
    pub message: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct FetchedMedia {
    pub path: String,
    pub name: String,
    pub media_kind: String,
    pub mime_type: String,
    pub capture_mode: String,
    pub title: String,
    pub size: u64,
    #[serde(default)]
    pub source_url: String,
    #[serde(default)]
    pub captured_at: u64,
    #[serde(default)]
    pub capture_method: String,
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct LibraryEntry {
    pub path: String,
    pub name: String,
    pub is_directory: bool,
    pub is_playlist: bool,
    pub media_count: usize,
    pub total_bytes: u64,
    pub extension: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub conversion_ms: Option<u64>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct FlpProjectInfo {
    pub file_path: String,
    pub file_name: String,
    pub file_size: u64,
    pub version: String,
    pub major_version: u32,
    #[serde(default)]
    pub build: u32,
    pub title: String,
    pub bpm: f64,
    pub ppq: u32,
    pub channels: u32,
    pub registered: bool,
    pub registration_name: String,
    pub events_count: usize,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct FlpDowngradeResult {
    pub success: bool,
    pub source_path: String,
    pub output_path: String,
    pub source_version: String,
    pub source_major: u32,
    #[serde(default)]
    pub source_build: u32,
    pub target_version: String,
    #[serde(default)]
    pub target_build: u32,
    pub target_profile: String,
    pub target_label: String,
    pub records_adjusted: usize,
    pub events_count: usize,
    pub output_size_bytes: u64,
    #[serde(default)]
    pub backup_path: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct InstalledFlStudio {
    pub name: String,
    pub full_version: String,
    pub version: String,
    pub build: u32,
    pub executable_path: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct AlsProjectInfo {
    pub file_path: String,
    pub file_name: String,
    pub file_size: u64,
    pub creator: String,
    pub version: String,
    pub major_version: u32,
    pub schema_change_count: String,
    pub revision: String,
    pub title: String,
    pub bpm: f64,
    pub tracks_count: usize,
    pub tracks: Vec<String>,
    pub plugins_count: usize,
    pub plugins: Vec<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct AlsMigrationResult {
    pub success: bool,
    pub source_creator: String,
    pub source_version: String,
    pub source_major: u32,
    pub target_version: String,
    pub target_major: u32,
    pub target_profile: String,
    pub target_label: String,
    pub output_size_bytes: u64,
    pub tracks_count: usize,
    pub plugins_count: usize,
    #[serde(default)]
    pub source_path: Option<String>,
    #[serde(default)]
    pub output_path: Option<String>,
    #[serde(default)]
    pub backup_path: Option<String>,
}

/// Headless Blender environment used by the RenderWare pipeline.
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct RwBlenderInfo {
    pub available: bool,
    #[serde(default)]
    pub path: String,
    #[serde(default)]
    pub version: String,
    #[serde(default)]
    pub mmd_tools: bool,
    #[serde(default)]
    pub dragonff: bool,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct RwTextureInfo {
    pub name: String,
    #[serde(default)]
    pub mask_name: String,
    #[serde(default)]
    pub width: u32,
    #[serde(default)]
    pub height: u32,
    #[serde(default)]
    pub depth: u32,
    #[serde(default)]
    pub mipmap_count: u32,
    #[serde(default)]
    pub d3d_format: String,
    #[serde(default)]
    pub has_alpha: bool,
    #[serde(default)]
    pub is_power_of_two: bool,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct RwInspectResult {
    pub path: String,
    #[serde(default)]
    pub file_type: String,
    #[serde(default)]
    pub size_bytes: u64,
    #[serde(default)]
    pub rw_version_hex: String,
    #[serde(default)]
    pub rw_version_label: String,
    #[serde(default)]
    pub is_gtasa_compatible: bool,
    #[serde(default)]
    pub platform_id: u32,
    #[serde(default)]
    pub clump_count: u32,
    #[serde(default)]
    pub frame_count: u32,
    #[serde(default)]
    pub geometry_count: u32,
    #[serde(default)]
    pub atomic_count: u32,
    #[serde(default)]
    pub vertex_count: u64,
    #[serde(default)]
    pub triangle_count: u64,
    #[serde(default)]
    pub material_names: Vec<String>,
    #[serde(default)]
    pub texture_names: Vec<String>,
    #[serde(default)]
    pub textures: Vec<RwTextureInfo>,
    #[serde(default)]
    pub warnings: Vec<String>,
    #[serde(default)]
    pub errors: Vec<String>,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct RwConvertResult {
    pub success: bool,
    #[serde(default)]
    pub input_path: String,
    #[serde(default)]
    pub dff_path: String,
    #[serde(default)]
    pub txd_path: String,
    #[serde(default)]
    pub dff_size_bytes: u64,
    #[serde(default)]
    pub txd_size_bytes: u64,
    #[serde(default)]
    pub max_size_bytes: u64,
    #[serde(default)]
    pub within_size_budget: bool,
    #[serde(default)]
    pub vertex_count: u64,
    #[serde(default)]
    pub triangle_count: u64,
    #[serde(default)]
    pub texture_count: u32,
    #[serde(default)]
    pub decimation_ratio: f64,
    #[serde(default)]
    pub texture_max_dim: u32,
    #[serde(default)]
    pub backend_used: String,
    /// Target preset that shaped the output (`gtasa`, `gtavc`, `gta3`, `rw36`).
    #[serde(default)]
    pub preset: String,
    #[serde(default)]
    pub verified: bool,
    #[serde(default)]
    pub preview_verified: bool,
    #[serde(default)]
    pub warnings: Vec<String>,
    #[serde(default)]
    pub error: Option<String>,
}

/// Outcome of an automatic Blender add-on install/reload pass for the
/// RenderWare pipeline (mmd_tools + DragonFF).
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct RwAddonSetupResult {
    pub success: bool,
    #[serde(default)]
    pub installed: Vec<String>,
    #[serde(default)]
    pub errors: Vec<String>,
    #[serde(default)]
    pub message: String,
    #[serde(default)]
    pub blender: RwBlenderInfo,
}

/// Outcome of a General 3D-to-3D mesh interchange conversion.
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Mesh3dConvertResult {
    pub success: bool,
    #[serde(default)]
    pub source_path: String,
    #[serde(default)]
    pub output_path: String,
    #[serde(default)]
    pub source_format: String,
    #[serde(default)]
    pub target_format: String,
    #[serde(default)]
    pub backend: String,
    #[serde(default)]
    pub vertex_count: u64,
    #[serde(default)]
    pub triangle_count: u64,
    #[serde(default)]
    pub output_size_bytes: u64,
    #[serde(default)]
    pub error: Option<String>,
}

/// Detection status for an optional external universal conversion tool
/// (Pandoc or LibreOffice).
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct UniversalToolStatus {
    pub available: bool,
    #[serde(default)]
    pub path: String,
    #[serde(default)]
    pub version: String,
}

/// Capabilities reported by the engine's `--universal-detect` probe.
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct UniversalCapabilities {
    #[serde(default)]
    pub families: Vec<String>,
    #[serde(default)]
    pub pandoc: UniversalToolStatus,
    #[serde(default)]
    pub libreoffice: UniversalToolStatus,
    #[serde(default)]
    pub fonttools: bool,
    #[serde(default)]
    pub brotli: bool,
    #[serde(default)]
    pub py7zr: bool,
    #[serde(default)]
    pub zstandard: bool,
}

/// Outcome of a universal Documents & Files conversion (documents, data,
/// archives and fonts).
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct UniversalConvertResult {
    pub success: bool,
    #[serde(default)]
    pub family: String,
    #[serde(default)]
    pub source_path: String,
    #[serde(default)]
    pub output_path: String,
    #[serde(default)]
    pub source_format: String,
    #[serde(default)]
    pub target_format: String,
    #[serde(default)]
    pub backend: String,
    #[serde(default)]
    pub output_size_bytes: u64,
    #[serde(default)]
    pub error: Option<String>,
}
