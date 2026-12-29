import { invoke } from "@tauri-apps/api/core";
import { listen, type UnlistenFn } from "@tauri-apps/api/event";

export type Category = "Audio" | "Music" | "Video" | "Image" | "Miscellaneous";
export type EventKind = "started" | "log" | "progress" | "status" | "finished" | "partial" | "failed" | "cancelled";

export interface RuntimeInfo {
  mode: "tauri" | "browser";
  pythonReady: boolean;
  ffmpegReady: boolean;
  ffmpegPath: string;
  pythonPath: string;
  dataRoot: string;
  projectRoot: string;
  gpuAvailable: boolean;
  gpuLabel: string;
  packaged: boolean;
  performanceMonitorActive?: boolean;
}

export interface HardwareSnapshot {
  cpuName: string;
  logicalCores: number;
  cpuSystemPct: number;
  cpuAppPct: number;
  ramSystemPct: number;
  ramUsedGb: number;
  ramTotalGb: number;
  ramAppMb: number;
  gpuSystemPct: number;
  gpuVramUsedMb: number;
  gpuVramTotalMb: number;
  gpuAppVramMb: number;
  gpuTempC: number | null;
  gpuName: string;
  telemetrySource: string;
}

export interface ConverterSettings {
  outputDir: string;
  fetchedDir: string;
  tempDir?: string;
  category: Category;
  format: string;
  bitrate: string;
  sampleRate: number;
  resolution: string;
  normalize: boolean;
  useGpu: boolean;
  saveCover: boolean;
  saveMetadata: boolean;
  allowPngFallback?: boolean;
  reconstructFrequencyLoss?: boolean;
  openInBrowser?: boolean;
  readBrowserCookies?: boolean;
  browserSession?: string;
  retries: number;
  startTime?: string;
  endTime?: string;
  allowStoryExtraction?: boolean;
  archivalFallback?: boolean;
  playlistMode?: "linear" | "concurrent";
  concurrency?: number;
  audioBitrate?: string;
  videoCodec?: string;
  colorDepth?: string;
  hdrMode?: string;
  /** When false, batch, playlist and story controls collapse behind a disclosure. */
  advancedMode?: boolean;
  /** Opt-in live hardware telemetry. Takes effect after restarting JaneConverter. */
  enablePerformanceMonitor?: boolean;
  audioTracks?: string;
  audioChannels?: string;
  subtitleMode?: string;
  fps?: string;
  rotate?: string;
  deinterlace?: string;
  crop?: string;
  imageLossless?: boolean;
  imageResize?: string;
  stripMetadata?: boolean;
}

export interface UpdateCheckResult {
  message: string;
  engine?: {
    has_update?: boolean;
    online?: boolean;
    current_version?: string;
    latest_version?: string;
    error?: string | null;
  };
  ffmpeg?: {
    has_update?: boolean;
    installed?: boolean;
    online?: boolean;
    current_version?: string;
    latest_version?: string;
    release_url?: string;
    error?: string | null;
  };
  repo?: {
    has_update?: boolean;
    current_commit?: string;
    latest_commit?: string;
    current_version?: string;
    latest_version?: string;
    installer_available?: boolean;
    release_url?: string;
    commits_behind?: number;
    commits?: string[];
    notes?: string;
    error?: string | null;
  };
}

export interface EngineUpdateResult {
  success: boolean;
  updated?: boolean;
  current_version?: string;
  latest_version?: string;
  message?: string;
  error?: string | null;
}

export interface ConversionRequest extends Omit<ConverterSettings, "fetchedDir"> {
  source: string;
  playlistIndexes?: string;
  browserSession?: string;
  browserCapturePath?: string;
  facebookCaptureId?: string;
  socialCaptureId?: string;
}

export interface FacebookCaptureResult {
  captureId: string;
  title: string;
  photoCount: number;
  mediaKind: "photo" | "video";
}

export interface SocialCaptureResult {
  captureId: string;
  title: string;
  photoCount: number;
  mediaKind?: "photo" | "video";
}

export interface ConverterEvent {
  jobId: string;
  kind: EventKind;
  message: string;
  progress?: number;
  output?: string;
}

export interface PlaylistItem {
  index: number;
  title: string;
  artist: string;
  duration: string;
  url: string;
}

export interface PlaylistCatalog {
  title: string;
  items: PlaylistItem[];
}

export interface FlpProjectInfo {
  filePath: string;
  fileName: string;
  fileSize: number;
  version: string;
  majorVersion: number;
  build?: number;
  title: string;
  bpm: number;
  ppq: number;
  channels: number;
  registered: boolean;
  registrationName: string;
  eventsCount: number;
}

export interface FlpDowngradeResult {
  success: boolean;
  sourcePath: string;
  outputPath: string;
  sourceVersion: string;
  sourceMajor: number;
  sourceBuild?: number;
  targetVersion: string;
  targetBuild?: number;
  targetMajor?: number;
  targetProfile: string;
  targetLabel: string;
  recordsAdjusted: number;
  eventsCount: number;
  outputSizeBytes: number;
  backupPath?: string | null;
}

export interface AlsProjectInfo {
  filePath: string;
  fileName: string;
  fileSize: number;
  creator: string;
  version: string;
  majorVersion: number;
  schemaChangeCount: string;
  revision: string;
  title: string;
  bpm: number;
  tracksCount: number;
  tracks: string[];
  pluginsCount: number;
  plugins: string[];
}

export interface AlsMigrationResult {
  success: boolean;
  sourceCreator: string;
  sourceVersion: string;
  sourceMajor: number;
  targetVersion: string;
  targetMajor: number;
  targetProfile: string;
  targetLabel: string;
  outputSizeBytes: number;
  tracksCount: number;
  pluginsCount: number;
  sourcePath?: string | null;
  outputPath?: string | null;
  backupPath?: string | null;
}

export interface InstalledFlStudio {
  name: string;
  fullVersion: string;
  version: string;
  build: number;
  executablePath: string;
}

export interface RwBlenderInfo {
  available: boolean;
  path: string;
  version: string;
  mmdTools: boolean;
  dragonff: boolean;
}

export interface RwTextureInfo {
  name: string;
  maskName: string;
  width: number;
  height: number;
  depth: number;
  mipmapCount: number;
  d3dFormat: string;
  hasAlpha: boolean;
  isPowerOfTwo: boolean;
}

export interface RwInspectResult {
  path: string;
  fileType: string;
  sizeBytes: number;
  rwVersionHex: string;
  rwVersionLabel: string;
  isGtasaCompatible: boolean;
  platformId: number;
  clumpCount: number;
  frameCount: number;
  geometryCount: number;
  atomicCount: number;
  vertexCount: number;
  triangleCount: number;
  materialNames: string[];
  textureNames: string[];
  textures: RwTextureInfo[];
  warnings: string[];
  errors: string[];
}

export interface RwConvertResult {
  success: boolean;
  inputPath: string;
  dffPath: string;
  txdPath: string;
  dffSizeBytes: number;
  txdSizeBytes: number;
  maxSizeBytes: number;
  withinSizeBudget: boolean;
  vertexCount: number;
  triangleCount: number;
  textureCount: number;
  decimationRatio: number;
  textureMaxDim: number;
  backendUsed: string;
  preset?: string;
  verified: boolean;
  previewVerified: boolean;
  warnings: string[];
  error?: string | null;
}

export interface RwAddonSetupResult {
  success: boolean;
  installed: string[];
  errors: string[];
  message: string;
  blender: RwBlenderInfo;
}

export interface Mesh3dConvertResult {
  success: boolean;
  sourcePath: string;
  outputPath: string;
  sourceFormat: string;
  targetFormat: string;
  backend: "native" | "blender" | string;
  vertexCount: number;
  triangleCount: number;
  outputSizeBytes: number;
  error?: string | null;
}

export interface UniversalToolStatus {
  available: boolean;
  path: string;
  version: string;
}

export interface UniversalCapabilities {
  families: string[];
  pandoc: UniversalToolStatus;
  libreoffice: UniversalToolStatus;
  fonttools: boolean;
  brotli: boolean;
  py7zr: boolean;
  zstandard: boolean;
}

export interface UniversalConvertResult {
  success: boolean;
  family: string;
  sourcePath: string;
  outputPath: string;
  sourceFormat: string;
  targetFormat: string;
  backend: string;
  outputSizeBytes: number;
  error?: string | null;
}

export interface AccessStatus {
  active: boolean;
  link: string;
  browser: string;
  source?: string | null;
  bridgeConnected: boolean;
  captureCount?: number;
  capturedMediaKind?: "video" | "audio" | "image" | "stream" | "model";
}

export interface FetchedMedia {
  captureMethod?: string;
  sourceUrl?: string;
  capturedAt?: number;
  path: string;
  name: string;
  mediaKind: "video" | "audio" | "image" | "stream" | "model";
  mimeType: string;
  captureMode: "current" | "sequence" | "collect" | "network" | "saved";
  title: string;
  size: number;
}

export interface AccessDiagnostic {
  id: number;
  message: string;
}

export interface LibraryEntry {
  path: string;
  name: string;
  isDirectory: boolean;
  isPlaylist: boolean;
  mediaCount: number;
  totalBytes: number;
  extension: string;
  conversionMs?: number;
}

export interface MoveDirectoryResult {
  destination: string;
  cleanupWarning?: string | null;
}

export interface ConversionHistoryItem {
  id: string;
  timestamp: string;
  source: string;
  fileName: string;
  exportPath: string;
  presetName: string;
  formatLabel: string;
  qualityLabel: string;
  elapsedMs: number;
  totalBytes?: number;
  status: "succeeded" | "failed" | "partial";
  fallbackNote?: string | null;
  errorMessage?: string | null;
}

export type BugReportCategory = "converter" | "capturer" | "daw" | "renderware" | "ui" | "other";

export interface BugReportAttachmentInfo {
  path: string;
  name: string;
  sizeBytes: number;
}

export interface BugReportDiagnostics {
  appVersion: string;
  buildCommit: string;
  platform: string;
  packaged: boolean;
  selfCheckReport: string;
  nativeLogTail: string;
}

export interface BugReportSubmission {
  title: string;
  category: BugReportCategory;
  description: string;
  reporter?: string;
  diagnostics?: string;
  attachmentPaths: string[];
}

export interface BugReportReceipt {
  reportId: string;
  issueNumber: number;
  issueUrl: string;
}

export interface JaneBridge {
  conversionHistory(legacy?: ConversionHistoryItem[], entry?: ConversionHistoryItem, remove?: string, clear?: boolean): Promise<{ history: ConversionHistoryItem[]; warning?: string | null }>;
  runtimeInfo(): Promise<RuntimeInfo>;
  hardwareSnapshot(): Promise<HardwareSnapshot>;
  settingsGet(): Promise<ConverterSettings>;
  settingsSave(settings: ConverterSettings): Promise<void>;
  nativeLogPath(): Promise<string>;
  runtimeSelfCheck(): Promise<{ healthy: boolean; logPath: string; report: string }>;
  chooseBugReportAttachments(): Promise<BugReportAttachmentInfo[]>;
  collectBugReportDiagnostics(): Promise<BugReportDiagnostics>;
  submitBugReport(request: BugReportSubmission): Promise<BugReportReceipt>;
  setDataRoot(path: string): Promise<string>;
  chooseFile(): Promise<string | null>;
  chooseFiles(): Promise<string[]>;
  chooseFolder(): Promise<string | null>;
  openPath(path: string): Promise<void>;
  openFile(path: string): Promise<void>;
  openUrl(url: string): Promise<void>;
  startConversion(request: ConversionRequest): Promise<string>;
  requeueTrack(index: number, url?: string): Promise<boolean>;
  captureFacebookAlbum(source: string, captureId: string): Promise<FacebookCaptureResult>;
  cancelFacebookAlbum(captureId: string): Promise<void>;
  captureSocialPostPhotos(source: string, captureId: string): Promise<SocialCaptureResult>;
  cancelSocialPostPhotos(captureId: string): Promise<void>;
  pauseConversion(jobId?: string): Promise<void>;
  resumeConversion(jobId?: string): Promise<void>;
  cancelConversion(jobId: string): Promise<void>;
  loadPlaylist(source: string): Promise<PlaylistCatalog>;
  cancelPlaylist(): Promise<void>;
  subscribe(listener: (event: ConverterEvent) => void): Promise<UnlistenFn>;
  scanLibrary(path: string): Promise<LibraryEntry[]>;
  isConvertedLibraryPath(path: string): Promise<boolean>;
  recentConversions(path: string, limit: number): Promise<LibraryEntry[]>;
  clearConversionTimings(): Promise<void>;
  dragLibraryFile(path: string): Promise<void>;
  getThumbnail(root: string, path: string): Promise<string | null>;
  moveLibrary(source: string, destinationParent: string): Promise<MoveDirectoryResult>;
  moveFetchedFolder(source: string, destinationParent: string): Promise<MoveDirectoryResult>;
  deleteLibraryEntry(root: string, path: string): Promise<void>;
  createAccessLink(source: string): Promise<AccessStatus>;
  accessStatus(): Promise<AccessStatus>;
  fetchedMedia(): Promise<FetchedMedia[]>;
  accessDiagnostics(): Promise<AccessDiagnostic[]>;
  fetchedMediaThumbnail(path: string): Promise<string | null>;
  discardFetchedMedia(path: string): Promise<void>;
  clearAccessLink(): Promise<void>;
  relaunch(): Promise<void>;
  notifyAttention(): Promise<void>;
  checkUpdates(): Promise<UpdateCheckResult>;
  installUpdate(): Promise<void>;
  updateEngine(): Promise<EngineUpdateResult>;
  chooseFlpFile(): Promise<string | null>;
  chooseAlsFile(): Promise<string | null>;
  flpDetectInstalled(): Promise<InstalledFlStudio[]>;
  flpInspect(path: string): Promise<FlpProjectInfo>;
  flpDowngrade(source: string, targetVersion: string, targetBuild?: number, outputPath?: string, overwrite?: boolean): Promise<FlpDowngradeResult>;
  alsInspect(path: string): Promise<AlsProjectInfo>;
  alsMigrate(source: string, targetVersion: string, outputPath?: string, overwrite?: boolean): Promise<AlsMigrationResult>;
  choose3dModelFile(): Promise<string | null>;
  choose3dModelFolder(): Promise<string | null>;
  /** Multi-select picker for the batch queue. Returns an empty list on cancel. */
  choose3dModelFiles(): Promise<string[]>;
  /** Expands a chosen folder into the models a batch run should convert. */
  rwDiscoverBatchSources(path: string): Promise<string[]>;
  chooseRwFile(): Promise<string | null>;
  rwDetectBlender(customPath?: string, force?: boolean): Promise<RwBlenderInfo>;
  rwInspect(path: string): Promise<RwInspectResult>;
  rwConvert(source: string, outputDir?: string, maxSizeMb?: number, blenderPath?: string, verifyPreview?: boolean, preset?: string): Promise<RwConvertResult>;
  rwSetupAddons(customPath?: string): Promise<RwAddonSetupResult>;
  mesh3dConvert(source: string, targetFormat: string, outputDir?: string, decimateRatio?: number, packTextures?: boolean, blenderPath?: string): Promise<Mesh3dConvertResult>;
  chooseUniversalFile(): Promise<string | null>;
  universalCapabilities(): Promise<UniversalCapabilities>;
  universalConvert(source: string, targetFormat: string, outputDir?: string): Promise<UniversalConvertResult>;
  exportLogFile(content: string, defaultFilename?: string): Promise<string | null>;
  setTaskbarProgress(progress?: number, status?: "normal" | "paused" | "error" | "none" | "indeterminate"): Promise<void>;
  pathSize(path: string): Promise<number>;
  windowMinimize(): Promise<void>;
  windowStartDragging(): Promise<void>;
  windowToggleMaximize(): Promise<boolean>;
  windowClose(): Promise<void>;
  windowIsMaximized(): Promise<boolean>;
}

const demoSettings: ConverterSettings = {
  outputDir: "Project-local/converted",
  fetchedDir: "Project-local/fetched",
  tempDir: "",
  category: "Music",
  format: "mp3",
  bitrate: "320k",
  sampleRate: 48000,
  resolution: "original",
  normalize: false,
  useGpu: false,
  saveCover: true,
  saveMetadata: true,
  allowPngFallback: false,
  openInBrowser: false,
  readBrowserCookies: true,
  retries: 2,
  startTime: "",
  endTime: "",
  allowStoryExtraction: false,
  archivalFallback: true,
  audioBitrate: "original",
  videoCodec: "auto",
  colorDepth: "auto",
  hdrMode: "auto",
  enablePerformanceMonitor: false,
  audioTracks: "default",
  audioChannels: "preserve",
  subtitleMode: "auto",
  fps: "",
  rotate: "none",
  deinterlace: "off",
  crop: "",
  imageLossless: false,
  imageResize: "",
  stripMetadata: false,
};

const demoBridge: JaneBridge = {
  async conversionHistory(legacy = [], entry, remove, clear) {
    const saved: ConversionHistoryItem[] = JSON.parse(window.localStorage.getItem("janeconverter.preview-history") || "null") || legacy;
    const history = clear ? [] : entry ? [entry, ...saved.filter((item) => item.id !== entry.id)] : saved.filter((item) => item.id !== remove);
    window.localStorage.setItem("janeconverter.preview-history", JSON.stringify(history));
    return { history };
  },
  async runtimeInfo() {
    return { mode: "browser", pythonReady: false, ffmpegReady: false, ffmpegPath: "", pythonPath: "", dataRoot: "Project-local", projectRoot: "Project-local", gpuAvailable: false, gpuLabel: "Preview mode", packaged: false, performanceMonitorActive: false };
  },
  async hardwareSnapshot() {
    return { cpuName: "Preview mode", logicalCores: 0, cpuSystemPct: 0, cpuAppPct: 0, ramSystemPct: 0, ramUsedGb: 0, ramTotalGb: 0, ramAppMb: 0, gpuSystemPct: 0, gpuVramUsedMb: 0, gpuVramTotalMb: 0, gpuAppVramMb: 0, gpuTempC: null, gpuName: "Unavailable in browser preview", telemetrySource: "Unavailable" };
  },
  async settingsGet() { return { ...demoSettings }; },
  async settingsSave() {},
  async nativeLogPath() { return "Unavailable in browser preview"; },
  async runtimeSelfCheck() {
    return { healthy: false, logPath: "Unavailable in browser preview", report: "Preview mode" };
  },
  async chooseBugReportAttachments() { return []; },
  async collectBugReportDiagnostics() {
    return {
      appVersion: "2.3.7",
      buildCommit: "preview",
      platform: "browser-preview",
      packaged: false,
      selfCheckReport: "Preview mode diagnostics",
      nativeLogTail: "",
    };
  },
  async submitBugReport() {
    return {
      reportId: "JC-PREVIEW-0001",
      issueNumber: 0,
      issueUrl: "https://github.com/jeongchaeul/JaneConverter/issues",
    };
  },
  async setDataRoot(path) { return path; },
  async chooseFile() { return null; },
  async chooseFiles() { return []; },
  async chooseFolder() { return null; },
  async openPath() {},
  async openFile() {},
  async openUrl() {},
  async startConversion() { return "preview-job"; },
  async requeueTrack() { return true; },
  async captureFacebookAlbum() { throw new Error("Facebook album capture is available in the JaneConverter desktop app."); },
  async cancelFacebookAlbum() {},
  async captureSocialPostPhotos() { return { captureId: "", title: "", photoCount: 0 }; },
  async cancelSocialPostPhotos() {},
  async pauseConversion() {},
  async resumeConversion() {},
  async cancelConversion() {},
  async loadPlaylist() { return { title: "Preview playlist", items: [] }; },
  async cancelPlaylist() {},
  async subscribe() { return () => {}; },
  async scanLibrary() { return []; },
  async isConvertedLibraryPath() { return false; },
  async recentConversions() { return []; },
  async clearConversionTimings() {},
  async dragLibraryFile() { throw new Error("Drag files into other apps from the desktop build."); },
  async getThumbnail() { return null; },
  async moveLibrary(source) { return { destination: source }; },
  async moveFetchedFolder(source) { return { destination: source }; },
  async deleteLibraryEntry() {},
  async createAccessLink() { return { active: true, link: "Preview mode", browser: "", bridgeConnected: false }; },
  async accessStatus() { return { active: false, link: "", browser: "", bridgeConnected: false }; },
  async fetchedMedia() { return []; },
  async accessDiagnostics() { return []; },
  async fetchedMediaThumbnail() { return null; },
  async discardFetchedMedia() {},
  async clearAccessLink() {},
  async relaunch() {},
  async notifyAttention() {},
  async checkUpdates() { return { message: "Preview mode: update checks are available in the desktop build." }; },
  async installUpdate() {},
  async updateEngine() { return { success: false, updated: false, error: "Engine updates are available in the desktop build." }; },
  async chooseFlpFile() { return null; },
  async chooseAlsFile() { return null; },
  async flpDetectInstalled() {
    return [
      {
        name: "FL Studio 21.2.3",
        fullVersion: "21.2.3.4004",
        version: "21.2.3",
        build: 4004,
        executablePath: "D:\\Programs\\FL Studio 21.2.3\\FL64.exe",
      },
    ];
  },
  async flpInspect(path: string) {
    return {
      filePath: path,
      fileName: "Preview_Project.flp",
      fileSize: 1048576,
      version: "26.1.4.5589",
      majorVersion: 26,
      build: 5589,
      title: "Preview Project",
      bpm: 140.0,
      ppq: 96,
      channels: 16,
      registered: true,
      registrationName: "Jane Cerys",
      eventsCount: 1250,
    };
  },
  async flpDowngrade(source: string, targetVersion: string, targetBuild?: number, outputPath?: string, overwrite?: boolean) {
    return {
      success: true,
      sourcePath: source,
      outputPath: overwrite ? source : (outputPath || source.replace(/\.flp$/i, `_downgraded_FL${targetVersion}.flp`)),
      sourceVersion: "26.1.4.5589",
      sourceMajor: 26,
      sourceBuild: 5589,
      targetVersion: targetVersion.includes(".") ? targetVersion : `${targetVersion}.0.0.${targetBuild ?? 0}`,
      targetBuild: targetBuild ?? 4004,
      targetMajor: parseInt(targetVersion, 10) || 21,
      targetProfile: targetVersion,
      targetLabel: `FL Studio ${targetVersion}`,
      recordsAdjusted: 16,
      eventsCount: 1250,
      outputSizeBytes: 1047500,
      backupPath: overwrite ? `${source}.bak` : null,
    };
  },
  async alsInspect(path: string) {
    return {
      filePath: path,
      fileName: "Preview_Live_Set.als",
      fileSize: 524288,
      creator: "Ableton Live 12.0.1",
      version: "12.0_12049",
      majorVersion: 12,
      schemaChangeCount: "3",
      revision: "12049",
      title: "Preview Live Set",
      bpm: 128.0,
      tracksCount: 2,
      tracks: ["Drums", "Bass"],
      pluginsCount: 1,
      plugins: ["Serum"],
    };
  },
  async alsMigrate(source: string, targetVersion: string, _outputPath?: string, overwrite?: boolean) {
    const labels: Record<string, string> = {
      "11": "Ableton Live 11 (11.3.10)",
      "10": "Ableton Live 10 (10.1.43)",
      "9": "Ableton Live 9 (9.7.7)",
    };
    return {
      success: true,
      sourceCreator: "Ableton Live 12.0.1",
      sourceVersion: "12.0_12049",
      sourceMajor: 12,
      targetVersion: `${targetVersion}.0`,
      targetMajor: parseInt(targetVersion, 10) || 11,
      targetProfile: targetVersion,
      targetLabel: labels[targetVersion] || `Ableton Live ${targetVersion}`,
      outputSizeBytes: 523000,
      tracksCount: 2,
      pluginsCount: 1,
      sourcePath: source,
      outputPath: overwrite ? source : source.replace(/\.als$/i, `_migrated_Live${targetVersion}.als`),
      backupPath: overwrite ? `${source}.bak` : null,
    };
  },
  async choose3dModelFile() { return null; },
  async choose3dModelFolder() { return null; },
  async choose3dModelFiles() { return []; },
  async rwDiscoverBatchSources(path: string) { return [path]; },
  async chooseRwFile() { return null; },
  async rwDetectBlender(_customPath?: string, _force?: boolean) {
    return {
      available: true,
      path: "C:\\Program Files\\Blender Foundation\\Blender 4.2\\blender.exe",
      version: "4.2.3 LTS",
      mmdTools: true,
      dragonff: true,
    };
  },
  async rwInspect(path: string) {
    return {
      path,
      fileType: path.toLowerCase().endsWith(".txd") ? "txd" : "dff",
      sizeBytes: 1245184,
      rwVersionHex: "0x36003",
      rwVersionLabel: "RenderWare 3.6.0.3",
      isGtasaCompatible: true,
      platformId: 0,
      clumpCount: 1,
      frameCount: 12,
      geometryCount: 1,
      atomicCount: 1,
      vertexCount: 4661,
      triangleCount: 3120,
      materialNames: ["hero_body", "hero_face"],
      textureNames: ["hero_body", "hero_face"],
      textures: [
        {
          name: "hero_body",
          maskName: "",
          width: 512,
          height: 512,
          depth: 32,
          mipmapCount: 9,
          d3dFormat: "DXT1",
          hasAlpha: false,
          isPowerOfTwo: true,
        },
      ],
      warnings: [],
      errors: [],
    };
  },
  async rwConvert(
    source: string,
    outputDir?: string,
    maxSizeMb?: number,
    _blenderPath?: string,
    verifyPreview?: boolean,
    preset?: string,
  ) {
    const stems = source.replace(/^.*[\\/]/, "").replace(/\.[^.]+$/, "") || "preview_model";
    const folder = (outputDir && outputDir.trim()) || "Project-local/converted";
    const budget = Math.round((maxSizeMb && maxSizeMb > 0 ? maxSizeMb : 3.2) * 1024 * 1024);
    return {
      success: true,
      inputPath: source,
      dffPath: `${folder}/${stems}.dff`,
      txdPath: `${folder}/${stems}.txd`,
      dffSizeBytes: 1932735,
      txdSizeBytes: 1048576,
      maxSizeBytes: budget,
      withinSizeBudget: true,
      vertexCount: 4661,
      triangleCount: 3120,
      textureCount: 4,
      decimationRatio: 0.65,
      textureMaxDim: 512,
      backendUsed: "blender-mmd_tools",
      preset: preset || "gtasa",
      verified: true,
      previewVerified: Boolean(verifyPreview),
      warnings: [],
      error: null,
    };
  },
  async rwSetupAddons() {
    return {
      success: true,
      installed: ["mmd_tools", "DragonFF"],
      errors: [],
      message: "mmd_tools and DragonFF are installed and enabled.",
      blender: {
        available: true,
        path: "C:\\Program Files\\Blender Foundation\\Blender 4.2\\blender.exe",
        version: "4.2.3 LTS",
        mmdTools: true,
        dragonff: true,
      },
    };
  },
  async mesh3dConvert(
    source: string,
    targetFormat: string,
    outputDir?: string,
    decimateRatio?: number,
    packTextures?: boolean,
    _blenderPath?: string,
  ) {
    const stems = source.replace(/^.*[\\/]/, "").replace(/\.[^.]+$/, "") || "preview_mesh";
    const sourceFormat = source.replace(/^.*\./, "").toLowerCase() || "obj";
    const target = targetFormat.replace(/^\./, "").toLowerCase();
    const folder = (outputDir && outputDir.trim()) || "Project-local/converted";
    const nativeFormats = ["obj", "stl", "ply", "glb"];
    const native =
      nativeFormats.includes(sourceFormat) &&
      nativeFormats.includes(target) &&
      decimateRatio === undefined &&
      !packTextures;
    return {
      success: true,
      sourcePath: source,
      outputPath: `${folder}/${stems}.${target}`,
      sourceFormat,
      targetFormat: target,
      backend: native ? "native" : "blender",
      vertexCount: 4661,
      triangleCount: 3120,
      outputSizeBytes: 1048576,
      error: null,
    };
  },
  async chooseUniversalFile() { return null; },
  async universalCapabilities() {
    return {
      families: ["documents", "data", "archives", "fonts"],
      pandoc: { available: true, path: "C:\\Tools\\pandoc.exe", version: "3.1.9" },
      libreoffice: { available: true, path: "C:\\Program Files\\LibreOffice\\soffice.exe", version: "24.8" },
      fonttools: true,
      brotli: true,
      py7zr: true,
      zstandard: true,
    };
  },
  async universalConvert(source: string, targetFormat: string, outputDir?: string) {
    const stems = source.replace(/^.*[\\/]/, "").replace(/\.[^.]+$/, "") || "preview_file";
    const sourceFormat = source.replace(/^.*\./, "").toLowerCase() || "md";
    const target = targetFormat.replace(/^\./, "").toLowerCase();
    const folder = (outputDir && outputDir.trim()) || "Project-local/converted";
    return {
      success: true,
      family: sourceFormat === "csv" || sourceFormat === "json" ? "data" : "documents",
      sourcePath: source,
      outputPath: `${folder}/${stems}.${target}`,
      sourceFormat,
      targetFormat: target,
      backend: "native",
      outputSizeBytes: 2048,
      error: null,
    };
  },
  async exportLogFile(content: string, defaultFilename = "janeconverter-logs.txt") {
    const blob = new Blob([content], { type: "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = defaultFilename;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
    return defaultFilename;
  },
  async setTaskbarProgress() {},
  async pathSize() { return 0; },
  async windowMinimize() {},
  async windowStartDragging() {},
  async windowToggleMaximize() { return false; },
  async windowClose() {},
  async windowIsMaximized() { return false; },
};

const isTauriRuntime = () => "__TAURI_INTERNALS__" in window;

const tauriBridge: JaneBridge = {
  conversionHistory: (legacy = [], entry, remove, clear = false) => invoke("conversion_history", { legacy, entry: entry ?? null, remove: remove ?? null, clear }),
  runtimeInfo: () => invoke<RuntimeInfo>("runtime_info"),
  hardwareSnapshot: () => invoke<HardwareSnapshot>("hardware_snapshot"),
  settingsGet: () => invoke<ConverterSettings>("settings_get"),
  settingsSave: (settings) => invoke<void>("settings_save", { settings }),
  nativeLogPath: () => invoke<string>("native_log_path"),
  runtimeSelfCheck: () => invoke<{ healthy: boolean; logPath: string; report: string }>("runtime_self_check"),
  chooseBugReportAttachments: () => invoke<BugReportAttachmentInfo[]>("choose_bug_report_attachments"),
  collectBugReportDiagnostics: () => invoke<BugReportDiagnostics>("collect_bug_report_diagnostics"),
  submitBugReport: (request) => invoke<BugReportReceipt>("submit_bug_report", { request }),
  setDataRoot: (path) => invoke<string>("set_data_root_path", { path }),
  chooseFile: () => invoke<string | null>("choose_file"),
  chooseFiles: () => invoke<string[]>("choose_files"),
  chooseFolder: () => invoke<string | null>("choose_folder"),
  chooseFlpFile: () => invoke<string | null>("choose_flp_file"),
  chooseAlsFile: () => invoke<string | null>("choose_als_file"),
  flpDetectInstalled: () => invoke<InstalledFlStudio[]>("flp_detect_installed"),
  flpInspect: (path: string) => invoke<FlpProjectInfo>("flp_inspect", { path }),
  flpDowngrade: (source: string, targetVersion: string, targetBuild?: number, outputPath?: string, overwrite?: boolean) =>
    invoke<FlpDowngradeResult>("flp_downgrade", {
      source,
      targetVersion,
      targetBuild: targetBuild ?? null,
      outputPath: outputPath ?? null,
      overwrite: overwrite ?? null,
    }),
  alsInspect: (path: string) => invoke<AlsProjectInfo>("als_inspect", { path }),
  alsMigrate: (source: string, targetVersion: string, outputPath?: string, overwrite?: boolean) =>
    invoke<AlsMigrationResult>("als_migrate", {
      source,
      targetVersion,
      outputPath: outputPath ?? null,
      overwrite: overwrite ?? false,
    }),
  choose3dModelFile: () => invoke<string | null>("choose_3d_model_file"),
  choose3dModelFolder: () => invoke<string | null>("rw_choose_3d_folder"),
  choose3dModelFiles: () => invoke<string[]>("rw_choose_3d_model_files"),
  rwDiscoverBatchSources: (path: string) =>
    invoke<string[]>("rw_discover_batch_sources", { path }),
  chooseRwFile: () => invoke<string | null>("choose_rw_file"),
  rwDetectBlender: (customPath?: string, force?: boolean) =>
    invoke<RwBlenderInfo>("rw_detect_blender", {
      customPath: customPath ?? null,
      force: force ?? false,
    }),
  rwInspect: (path: string) => invoke<RwInspectResult>("rw_inspect", { path }),
  rwConvert: (
    source: string,
    outputDir?: string,
    maxSizeMb?: number,
    blenderPath?: string,
    verifyPreview?: boolean,
    preset?: string,
  ) =>
    invoke<RwConvertResult>("rw_convert", {
      source,
      outputDir: outputDir ?? null,
      maxSizeMb: maxSizeMb ?? null,
      blenderPath: blenderPath ?? null,
      preset: preset ?? null,
      verifyPreview: verifyPreview ?? null,
    }),
  rwSetupAddons: (customPath?: string) =>
    invoke<RwAddonSetupResult>("rw_setup_addons", { customPath: customPath ?? null }),
  mesh3dConvert: (
    source: string,
    targetFormat: string,
    outputDir?: string,
    decimateRatio?: number,
    packTextures?: boolean,
    blenderPath?: string,
  ) =>
    invoke<Mesh3dConvertResult>("mesh3d_convert", {
      source,
      targetFormat,
      outputDir: outputDir ?? null,
      decimateRatio: decimateRatio ?? null,
      packTextures: packTextures ?? null,
      blenderPath: blenderPath ?? null,
    }),
  chooseUniversalFile: () => invoke<string | null>("choose_universal_file"),
  universalCapabilities: () => invoke<UniversalCapabilities>("universal_capabilities"),
  universalConvert: (source: string, targetFormat: string, outputDir?: string) =>
    invoke<UniversalConvertResult>("universal_convert", {
      source,
      targetFormat,
      outputDir: outputDir ?? null,
    }),
  openPath: (path) => invoke<void>("open_path", { path }),
  openFile: (path) => invoke<void>("open_file", { path }),
  openUrl: (url) => invoke<void>("open_url", { url }),
  startConversion: (request) => invoke<string>("start_conversion", { request }),
  requeueTrack: (index, url) => invoke<boolean>("requeue_track", { index, url: url ?? null }),
  captureFacebookAlbum: (source, captureId) => invoke<FacebookCaptureResult>("capture_facebook_album", { source, captureId }),
  cancelFacebookAlbum: (captureId) => invoke<void>("cancel_facebook_album", { captureId }),
  captureSocialPostPhotos: (source, captureId) => invoke<SocialCaptureResult>("capture_social_post_photos", { source, captureId }),
  cancelSocialPostPhotos: (captureId) => invoke<void>("cancel_social_post_photos", { captureId }),
  pauseConversion: (jobId) => invoke<void>("pause_conversion", { jobId }),
  resumeConversion: (jobId) => invoke<void>("resume_conversion", { jobId }),
  cancelConversion: (jobId) => invoke<void>("cancel_conversion", { jobId }),
  loadPlaylist: (source) => invoke<PlaylistCatalog>("load_playlist", { source }),
  cancelPlaylist: () => invoke<void>("cancel_playlist"),
  subscribe: (listener) => listen<ConverterEvent>("converter-event", (event) => listener(event.payload)),
  scanLibrary: (path) => invoke<LibraryEntry[]>("scan_library", { path }),
  isConvertedLibraryPath: (path) => invoke<boolean>("is_converted_library_path", { path }),
  recentConversions: (path, limit) => invoke<LibraryEntry[]>("recent_conversions", { path, limit }),
  clearConversionTimings: () => invoke<void>("clear_conversion_timings"),
  dragLibraryFile: (path) => invoke<void>("drag_library_file", { path }),
  getThumbnail: (root, path) => invoke<string | null>("get_thumbnail", { root, path }),
  moveLibrary: (source, destinationParent) => invoke<MoveDirectoryResult>("move_library", { source, destinationParent }),
  moveFetchedFolder: (source, destinationParent) => invoke<MoveDirectoryResult>("move_fetched_folder", { source, destinationParent }),
  deleteLibraryEntry: (root, path) => invoke<void>("delete_library_entry", { root, path }),
  createAccessLink: (source) => invoke<AccessStatus>("create_access_link", { source }),
  accessStatus: () => invoke<AccessStatus>("access_status"),
  fetchedMedia: () => invoke<FetchedMedia[]>("fetched_media"),
  accessDiagnostics: () => invoke<AccessDiagnostic[]>("access_diagnostics"),
  fetchedMediaThumbnail: (path) => invoke<string | null>("fetched_media_thumbnail", { path }),
  discardFetchedMedia: (path) => invoke<void>("discard_fetched_media", { path }),
  clearAccessLink: () => invoke<void>("clear_access_link"),
  relaunch: () => invoke<void>("relaunch"),
  notifyAttention: () => invoke<void>("notify_attention"),
  checkUpdates: () => invoke<UpdateCheckResult>("check_updates"),
  installUpdate: () => invoke<void>("install_update"),
  updateEngine: () => invoke<EngineUpdateResult>("update_engine"),
  exportLogFile: (content: string, defaultFilename?: string) =>
    invoke<string | null>("export_log_file", { content, defaultFilename: defaultFilename ?? null }),
  setTaskbarProgress: (progress, status) =>
    invoke<void>("set_taskbar_progress", {
      progress: progress !== undefined ? Math.round(progress) : null,
      status: status ?? null,
    }),
  pathSize: (path: string) => invoke<number>("path_size", { path }),
  windowMinimize: () => invoke<void>("window_minimize"),
  windowStartDragging: () => invoke<void>("window_start_dragging"),
  windowToggleMaximize: () => invoke<boolean>("window_toggle_maximize"),
  windowClose: () => invoke<void>("window_close"),
  windowIsMaximized: () => invoke<boolean>("window_is_maximized"),
};

export const bridge: JaneBridge = isTauriRuntime() ? tauriBridge : demoBridge;
