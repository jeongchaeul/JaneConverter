import { useEffect, useRef, useState, type DragEvent } from "react";
import {
  AlertCircle,
  AlertTriangle,
  Box,
  Check,
  CheckCircle2,
  Copy,
  Download,
  FolderOpen,
  HardDrive,
  Layers,
  ListChecks,
  LoaderCircle,
  Play,
  Plus,
  RefreshCw,
  Sliders,
  Wand2,
  X,
} from "lucide-react";
import type { Mesh3dConvertResult, RwAddonSetupResult, RwBlenderInfo, RwConvertResult, RwInspectResult } from "../bridge";
import { bridge } from "../bridge";
import {
  RENDERWARE_FILE_EXTENSIONS,
  RENDERWARE_MODEL_EXTENSIONS,
  isRenderWarePath,
} from "./converter/routeUtils";

interface RenderWareConverterViewProps {
  onStatus: (message: string) => void;
  initialFilePath?: string;
}

interface RenderWarePreset {
  id: string;
  label: string;
  engine: string;
  /** Short badge text shown next to the studio title. */
  badge: string;
  /** Size budget in MB applied when the preset is selected. */
  budgetMb: number;
}

const RENDERWARE_PRESETS: RenderWarePreset[] = [
  {
    id: "gtasa",
    label: "GTA: San Andreas",
    engine: "RenderWare 3.6.0.3 · D3D9",
    badge: "GTA: San Andreas · RW 3.6.0.3",
    budgetMb: 3.2,
  },
  {
    id: "gtavc",
    label: "GTA: Vice City",
    engine: "RenderWare 3.4.0.3 · D3D8",
    badge: "GTA: Vice City · RW 3.4.0.3",
    budgetMb: 3.2,
  },
  {
    id: "gta3",
    label: "GTA III",
    engine: "RenderWare 3.3.0.2 · D3D8",
    badge: "GTA III · RW 3.3.0.2",
    budgetMb: 3.2,
  },
  {
    id: "rw36",
    label: "Generic RenderWare 3.6",
    engine: "RenderWare 3.6.0.3 · D3D9",
    badge: "Generic RenderWare 3.6",
    budgetMb: 8.0,
  },
  {
    id: "samp_skin",
    label: "GTA SA / SA-MP Ped Skin",
    engine: "RenderWare 3.6.0.3 · D3D9 · Rigged",
    badge: "GTA SA / SA-MP Ped Skin · RW 3.6.0.3",
    budgetMb: 8.0,
  },
];

const DEFAULT_PRESET_ID = "gtasa";
const DEFAULT_MAX_SIZE_MB =
  RENDERWARE_PRESETS.find((preset) => preset.id === DEFAULT_PRESET_ID)?.budgetMb ?? 3.2;

/**
 * Every source shape the picker and the dropzone accept. `.zip` rides beside
 * the raw mesh formats because a packed model keeps its `tex/` images inside
 * the archive, which is the easiest way to keep textures together.
 */
const MODEL_EXTENSIONS: readonly string[] = [...RENDERWARE_MODEL_EXTENSIONS, "zip"];

/**
 * Source shapes accepted by the General 3D interchange panel. It matches the
 * engine's `SUPPORTED_3D_INPUT_FORMATS` set, including USD/ABC and the MMD
 * formats the RenderWare flow already handles.
 */
const INTERCHANGE_MODEL_EXTENSIONS: readonly string[] = [
  "obj",
  "fbx",
  "glb",
  "gltf",
  "dae",
  "stl",
  "ply",
  "abc",
  "usd",
  "usdz",
  "blend",
  "pmx",
  "pmd",
];

/** Formats the pure-Python native fast path can read and write. */
const INTERCHANGE_NATIVE_FORMATS: readonly string[] = ["obj", "stl", "ply", "glb"];

interface InterchangeTargetFormat {
  id: string;
  label: string;
  native: boolean;
}

const INTERCHANGE_TARGET_FORMATS: InterchangeTargetFormat[] = [
  { id: "glb", label: "GLB", native: true },
  { id: "gltf", label: "GLTF", native: false },
  { id: "fbx", label: "FBX", native: false },
  { id: "obj", label: "OBJ", native: true },
  { id: "stl", label: "STL", native: true },
  { id: "ply", label: "PLY", native: true },
  { id: "dae", label: "DAE", native: false },
  { id: "usdz", label: "USDZ", native: false },
  { id: "abc", label: "ABC", native: false },
];

function interchangeFilterList(): string {
  return INTERCHANGE_MODEL_EXTENSIONS.map((ext) => `.${ext}`).join(", ");
}

const UNKNOWN_BLENDER: RwBlenderInfo = {
  available: false,
  path: "",
  version: "",
  mmdTools: false,
  dragonff: false,
};

type BatchStatus = "queued" | "converting" | "done" | "failed";

interface BatchItem {
  /** Stable key: the source path, which is also what the engine converts. */
  path: string;
  /** Display label: the file name, or the folder name for a model folder. */
  label: string;
  status: BatchStatus;
  /** Populated once a conversion succeeds or fails. */
  result?: RwConvertResult;
  error?: string;
}

function batchLabel(path: string): string {
  const name = baseName(path);
  return name || path;
}

function batchItem(path: string, existing: BatchItem[]): BatchItem | null {
  const clean = path.trim();
  if (!clean) return null;
  // The queue is keyed by source path, so the same model is never converted
  // twice just because it was picked from the dialog and then dropped again.
  if (existing.some((item) => item.path === clean)) return null;
  return { path: clean, label: batchLabel(clean), status: "queued" };
}

function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 B";
  if (bytes < 1024) return `${Math.round(bytes)} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function formatCount(value: number): string {
  if (!Number.isFinite(value) || value <= 0) return "0";
  return value.toLocaleString("en-US");
}

function baseName(path: string): string {
  return path.replace(/^.*[\\/]/, "");
}

function pathExtension(value: string): string {
  const match = /\.([a-z0-9]+)$/i.exec(value.trim());
  return match ? match[1].toLowerCase() : "";
}

/**
 * A chosen folder path carries no extension, so it can never match an
 * extension allow-list. Keep extensionless paths valid so "Choose folder" and
 * a dropped folder are never blocked by a UI check, while an unrelated file
 * with a known foreign extension (.mp4, .txt) is still rejected as a model.
 */
function isModelSourcePath(value: string): boolean {
  const clean = value.trim();
  if (!clean) return false;
  const extension = pathExtension(clean);
  if (!extension) return true;
  return MODEL_EXTENSIONS.includes(extension);
}

function modelFilterList(): string {
  return MODEL_EXTENSIONS.map((ext) => `.${ext}`).join(", ");
}

function rwFilterList(): string {
  return RENDERWARE_FILE_EXTENSIONS.map((ext) => `.${ext}`).join(", ");
}

export function RenderWareConverterView({ onStatus, initialFilePath }: RenderWareConverterViewProps) {
  const [mode, setMode] = useState<"convert" | "inspect" | "interchange">("convert");

  // Convert 3D -> DFF/TXD
  const [modelPath, setModelPath] = useState<string>("");
  const [presetId, setPresetId] = useState<string>(DEFAULT_PRESET_ID);
  const [maxSizeMb, setMaxSizeMb] = useState<string>(String(DEFAULT_MAX_SIZE_MB));
  const [verifyPreview, setVerifyPreview] = useState<boolean>(true);
  const [showBlenderPath, setShowBlenderPath] = useState<boolean>(false);
  const [customBlenderPath, setCustomBlenderPath] = useState<string>("");
  const [blender, setBlender] = useState<RwBlenderInfo | null>(null);
  const [detectingBlender, setDetectingBlender] = useState<boolean>(true);
  const [detectingPath, setDetectingPath] = useState<string>("");
  const detectRequestIdRef = useRef<number>(0);
  const [settingUpAddons, setSettingUpAddons] = useState<boolean>(false);
  const [addonSetup, setAddonSetup] = useState<RwAddonSetupResult | null>(null);
  const [converting, setConverting] = useState<boolean>(false);
  const [convertResult, setConvertResult] = useState<RwConvertResult | null>(null);
  const [convertError, setConvertError] = useState<string | null>(null);
  const [isConvertDragOver, setIsConvertDragOver] = useState<boolean>(false);
  const modelInputRef = useRef<HTMLInputElement>(null);

  // Batch queue. A queue of zero or one model behaves exactly like the single
  // model flow above, so the batch panel only appears once there are two.
  const [batchQueue, setBatchQueue] = useState<BatchItem[]>([]);
  const [batchOutputDir, setBatchOutputDir] = useState<string>("");
  const [batchRunning, setBatchRunning] = useState<boolean>(false);
  const [batchProgress, setBatchProgress] = useState<{ current: number; total: number } | null>(null);
  const [batchSummary, setBatchSummary] = useState<string | null>(null);
  const cancelBatchRef = useRef<boolean>(false);

  // Inspect existing DFF/TXD
  const [inspectPath, setInspectPath] = useState<string>("");
  const [inspectResult, setInspectResult] = useState<RwInspectResult | null>(null);
  const [inspectError, setInspectError] = useState<string | null>(null);
  const [inspecting, setInspecting] = useState<boolean>(false);
  const [isInspectDragOver, setIsInspectDragOver] = useState<boolean>(false);
  const rwInputRef = useRef<HTMLInputElement>(null);

  // General 3D interchange (mesh3d): converts between 3D formats directly.
  const [interchangePath, setInterchangePath] = useState<string>("");
  const [interchangeFormat, setInterchangeFormat] = useState<string>("glb");
  const [interchangeDecimateEnabled, setInterchangeDecimateEnabled] = useState<boolean>(false);
  const [interchangeDecimateRatio, setInterchangeDecimateRatio] = useState<string>("0.5");
  const [interchangePackTextures, setInterchangePackTextures] = useState<boolean>(false);
  const [interchangeOutputDir, setInterchangeOutputDir] = useState<string>("");
  const [interchangeConverting, setInterchangeConverting] = useState<boolean>(false);
  const [interchangeResult, setInterchangeResult] = useState<Mesh3dConvertResult | null>(null);
  const [interchangeError, setInterchangeError] = useState<string | null>(null);
  const [isInterchangeDragOver, setIsInterchangeDragOver] = useState<boolean>(false);
  const interchangeInputRef = useRef<HTMLInputElement>(null);

  const [copiedPath, setCopiedPath] = useState<string>("");
  const copiedTimerRef = useRef<number | null>(null);

  const isMountedRef = useRef<boolean>(true);
  useEffect(() => {
    isMountedRef.current = true;
    return () => {
      isMountedRef.current = false;
      if (copiedTimerRef.current !== null) {
        window.clearTimeout(copiedTimerRef.current);
      }
    };
  }, []);

  async function detectBlender(customPath?: string) {
    const trimmed = (customPath ?? "").trim();
    const requestId = ++detectRequestIdRef.current;
    if (isMountedRef.current) {
      setDetectingBlender(true);
      setDetectingPath(trimmed);
    }
    try {
      const info = await bridge.rwDetectBlender(trimmed ? trimmed : undefined, true);
      if (!isMountedRef.current || detectRequestIdRef.current !== requestId) return;
      setBlender(info);
      if (trimmed) {
        onStatus(
          info.available
            ? `Blender accepted: ${info.version || info.path || trimmed}`
            : "Blender could not be started from that path.",
        );
      }
    } catch (err) {
      if (!isMountedRef.current || detectRequestIdRef.current !== requestId) return;
      setBlender(UNKNOWN_BLENDER);
      if (customPath) {
        const msg = err instanceof Error ? err.message : String(err);
        onStatus(`Blender detection failed: ${msg}`);
      }
    } finally {
      if (isMountedRef.current && detectRequestIdRef.current === requestId) {
        setDetectingBlender(false);
        setDetectingPath("");
      }
    }
  }

  // Installs or reloads mmd_tools and DragonFF inside the detected Blender, so
  // a first-time user does not have to open Blender's preferences by hand.
  async function handleSetupAddons() {
    if (isMountedRef.current) {
      setSettingUpAddons(true);
      setAddonSetup(null);
    }
    try {
      const trimmed = customBlenderPath.trim();
      const result = await bridge.rwSetupAddons(trimmed ? trimmed : undefined);
      if (!isMountedRef.current) return;
      if (result.blender) setBlender(result.blender);
      setAddonSetup(result);
      if (result.success) {
        onStatus(result.message || "Blender add-ons are installed and enabled.");
      } else {
        onStatus(
          result.message || "The Blender add-on setup finished with errors. See the details below.",
        );
      }
    } catch (err) {
      if (!isMountedRef.current) return;
      const msg = err instanceof Error ? err.message : String(err);
      setAddonSetup({
        success: false,
        installed: [],
        errors: [msg],
        message: "Add-on setup failed.",
        blender: blender ?? UNKNOWN_BLENDER,
      });
      onStatus(`Blender add-on setup failed: ${msg}`);
    } finally {
      if (isMountedRef.current) setSettingUpAddons(false);
    }
  }

  // Probe the local Blender environment once so the badge is honest before
  // the first conversion attempt.
  useEffect(() => {
    let active = true;
    const requestId = ++detectRequestIdRef.current;
    async function probe() {
      if (isMountedRef.current) {
        setDetectingBlender(true);
        setDetectingPath("");
      }
      try {
        const info = await bridge.rwDetectBlender();
        if (active && isMountedRef.current && detectRequestIdRef.current === requestId) {
          setBlender(info);
        }
      } catch (err) {
        if (active && isMountedRef.current && detectRequestIdRef.current === requestId) {
          setBlender(UNKNOWN_BLENDER);
          console.warn("Could not detect Blender for the RenderWare pipeline:", err);
        }
      } finally {
        if (active && isMountedRef.current && detectRequestIdRef.current === requestId) {
          setDetectingBlender(false);
          setDetectingPath("");
        }
      }
    }
    void probe();
    return () => {
      active = false;
    };
  }, []);

  async function handleInspect(path: string) {
    const clean = path.trim().replace(/^"|"$/g, "");
    if (!clean) return;
    setInspectPath(clean);
    setInspectError(null);
    setInspectResult(null);
    setInspecting(true);
    try {
      const result = await bridge.rwInspect(clean);
      if (!isMountedRef.current) return;
      setInspectResult(result);
      onStatus(
        `Inspected ${result.fileType ? result.fileType.toUpperCase() : "RenderWare"} file: ${
          result.rwVersionLabel || result.rwVersionHex || "unknown version"
        }`,
      );
    } catch (err) {
      if (!isMountedRef.current) return;
      const msg = err instanceof Error ? err.message : String(err);
      setInspectError(msg);
      onStatus(`Could not inspect RenderWare file: ${msg}`);
    } finally {
      if (isMountedRef.current) setInspecting(false);
    }
  }

  useEffect(() => {
    const supplied = (initialFilePath ?? "").trim();
    if (!supplied) return;
    if (isRenderWarePath(supplied)) {
      setMode("inspect");
      setInspectPath(supplied);
      void handleInspect(supplied);
      return;
    }
    if (isModelSourcePath(supplied)) {
      setMode("convert");
      setModelPath(supplied);
      onStatus(`Loaded 3D model: ${baseName(supplied)}`);
    }
  }, [initialFilePath]);

  /**
   * Resolves the sources from the multi-select picker. The bridge is typed with
   * the multi-select command, but an older desktop build may not expose it, so
   * a missing or failing picker returns an empty list and the caller falls back
   * to the single-file dialog.
   */
  async function pickModelFiles(): Promise<string[]> {
    const picker = (bridge as Partial<typeof bridge>).choose3dModelFiles;
    if (typeof picker !== "function") return [];
    try {
      const picked = await picker.call(bridge);
      if (!Array.isArray(picked)) return [];
      return picked
        .filter((entry): entry is string => typeof entry === "string")
        .map((entry) => entry.trim())
        .filter((entry) => entry.length > 0);
    } catch {
      return [];
    }
  }

  /**
   * Routes freshly chosen sources. One source keeps the seamless single-model
   * flow untouched; two or more open the batch queue, which is the only place
   * where a shared output folder and per-model progress make sense.
   */
  function queueSources(paths: string[]) {
    const cleaned = paths.map((path) => path.trim()).filter((path) => path.length > 0);
    if (cleaned.length === 0) return;

    setConvertResult(null);
    setConvertError(null);
    setBatchSummary(null);

    const next = [...batchQueue];
    for (const path of cleaned) {
      const item = batchItem(path, next);
      if (item) next.push(item);
    }
    if (next.length === 0) return;

    if (next.length === 1) {
      setBatchQueue([]);
      setModelPath(next[0].path);
      onStatus(`Loaded 3D model: ${next[0].label}`);
      return;
    }

    const added = next.length - batchQueue.length;
    setBatchQueue(next);
    // The queue owns the work from here, so the single-path field steps aside
    // instead of showing a stale model that is not part of the batch.
    setModelPath("");
    onStatus(
      added > 0
        ? `Queued ${next.length} models for batch conversion.`
        : `Batch queue already holds ${next.length} models.`,
    );
  }

  function handleRemoveBatchItem(path: string) {
    if (batchRunning) return;
    const remaining = batchQueue.filter((item) => item.path !== path);
    setBatchSummary(null);
    if (remaining.length === 0) {
      setBatchQueue([]);
      onStatus("Removed the last queued model.");
      return;
    }
    if (remaining.length === 1) {
      // A single leftover collapses back into the plain single-model flow so
      // there is never a one-item "batch" with a hidden panel.
      setBatchQueue([]);
      setModelPath(remaining[0].path);
      onStatus(`Keep ${remaining[0].label} as the selected model.`);
      return;
    }
    setBatchQueue(remaining);
    onStatus(`Removed ${batchLabel(path)} from the batch queue.`);
  }

  function handleClearBatch() {
    if (batchRunning) return;
    setBatchQueue([]);
    setBatchSummary(null);
    onStatus("Cleared the batch queue.");
  }

  async function handleCancelBatch() {
    cancelBatchRef.current = true;
    onStatus("Cancelling the batch after the current model finishes...");
  }

  /**
   * Converts the queue one model at a time. Each model is isolated in its own
   * try/catch so a single bad mesh never stops the rest of the batch.
   */
  async function handleBatchConvert() {
    const items = [...batchQueue];
    if (items.length === 0 || batchRunning) return;

    cancelBatchRef.current = false;
    setBatchRunning(true);
    setBatchSummary(null);
    setConvertError(null);
    setConvertResult(null);
    setBatchProgress({ current: 1, total: items.length });
    setBatchQueue(items.map((item) => ({ ...item, status: "queued", result: undefined, error: undefined })));

    let succeeded = 0;
    let failed = 0;
    let current = 0;

    for (const item of items) {
      if (cancelBatchRef.current) break;
      current += 1;
      if (isMountedRef.current) setBatchProgress({ current, total: items.length });
      if (isMountedRef.current) {
        setBatchQueue((queue) =>
          queue.map((entry) =>
            entry.path === item.path
              ? { ...entry, status: "converting", result: undefined, error: undefined }
              : entry,
          ),
        );
      }

      try {
        const result = await bridge.rwConvert(
          item.path,
          batchOutputDir.trim() || undefined,
          effectiveMaxSizeMb,
          customBlenderPath.trim() || undefined,
          verifyPreview,
          activePreset.id,
        );
        if (!isMountedRef.current) break;
        if (result.success) {
          succeeded += 1;
          setBatchQueue((queue) =>
            queue.map((entry) =>
              entry.path === item.path ? { ...entry, status: "done", result, error: undefined } : entry,
            ),
          );
        } else {
          failed += 1;
          const message = result.error || "The RenderWare conversion did not complete.";
          setBatchQueue((queue) =>
            queue.map((entry) =>
              entry.path === item.path ? { ...entry, status: "failed", result, error: message } : entry,
            ),
          );
        }
      } catch (err) {
        if (!isMountedRef.current) break;
        failed += 1;
        const message = err instanceof Error ? err.message : String(err);
        setBatchQueue((queue) =>
          queue.map((entry) =>
            entry.path === item.path ? { ...entry, status: "failed", error: message } : entry,
          ),
        );
      }
    }

    if (!isMountedRef.current) return;
    setBatchRunning(false);
    setBatchProgress(null);

    const cancelled = cancelBatchRef.current && current < items.length;
    const processed = succeeded + failed;
    const summary = cancelled
      ? `${succeeded} of ${items.length} converted before you cancelled, ${failed} failed.`
      : failed === 0
        ? `${succeeded} of ${items.length} converted.`
        : `${succeeded} succeeded, ${failed} failed.`;
    setBatchSummary(summary);
    onStatus(
      cancelled
        ? `Batch cancelled after ${processed} of ${items.length} models.`
        : failed === 0
          ? `Batch complete: ${succeeded} of ${items.length} converted.`
          : `Batch finished: ${succeeded} succeeded, ${failed} failed.`,
    );
  }

  async function handleBrowseModel() {
    try {
      // The multi-select picker is preferred so one dialog covers a single
      // model and a whole pack. An older bridge without it falls back to the
      // single-file picker instead of failing.
      const picked = await pickModelFiles();
      if (picked.length > 0) {
        setMode("convert");
        queueSources(picked);
        return;
      }
      const selected = await bridge.choose3dModelFile();
      if (selected) {
        setMode("convert");
        queueSources([selected]);
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      onStatus(`Could not open the model picker: ${msg}`);
    }
  }

  // Folder selection is the shortest path for a model whose materials sit in a
  // sibling `tex/` directory: the engine resolves the images from the source
  // folder instead of the .txd ending up as fallback colour swatches.
  async function handleBrowseModelFolder() {
    try {
      const selected = await bridge.choose3dModelFolder();
      if (!selected) return;
      setMode("convert");
      // A chosen folder may be one model packing its own tex/ images, or a
      // parent folder holding a whole pack. The engine decides, so the UI does
      // not have to guess from the folder name.
      let expanded: string[] = [];
      try {
        const found = await bridge.rwDiscoverBatchSources(selected);
        if (Array.isArray(found)) {
          expanded = found.filter((entry) => typeof entry === "string" && entry.trim());
        }
      } catch {
        expanded = [];
      }
      if (expanded.length > 1) {
        queueSources(expanded);
        return;
      }
      const single = expanded[0] ?? selected;
      setModelPath(single);
      setConvertResult(null);
      setConvertError(null);
      setBatchQueue([]);
      setBatchSummary(null);
      onStatus(`Loaded 3D model folder: ${baseName(single) || single}`);
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      onStatus(`Could not open the folder picker: ${msg}`);
    }
  }

  /** Adds freshly picked files to the batch queue. */
  async function handleAddBatchFiles() {
    try {
      const picked = await pickModelFiles();
      if (picked.length === 0) return;
      setMode("convert");
      queueSources(picked);
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      onStatus(`Could not open the model picker: ${msg}`);
    }
  }

  async function handleAddBatchFolder() {
    try {
      const selected = await bridge.choose3dModelFolder();
      if (!selected) return;
      let expanded: string[] = [];
      try {
        const found = await bridge.rwDiscoverBatchSources(selected);
        if (Array.isArray(found)) {
          expanded = found.filter((entry) => typeof entry === "string" && entry.trim());
        }
      } catch {
        expanded = [];
      }
      setMode("convert");
      queueSources(expanded.length > 0 ? expanded : [selected]);
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      onStatus(`Could not open the folder picker: ${msg}`);
    }
  }

  async function handleChooseBatchOutputDir() {
    try {
      const selected = await bridge.chooseFolder();
      if (selected && isMountedRef.current) {
        setBatchOutputDir(selected);
        onStatus(`Batch output folder: ${selected}`);
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      onStatus(`Could not open the output folder picker: ${msg}`);
    }
  }

  async function handleBrowseRw() {
    try {
      const selected = await bridge.chooseRwFile();
      if (selected) {
        setMode("inspect");
        await handleInspect(selected);
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      onStatus(`Could not open the RenderWare picker: ${msg}`);
    }
  }

  function handleConvertDragOver(event: DragEvent<HTMLDivElement>) {
    event.preventDefault();
    setIsConvertDragOver(true);
  }

  function handleConvertDragLeave(event: DragEvent<HTMLDivElement>) {
    event.preventDefault();
    setIsConvertDragOver(false);
  }

  function handleConvertDrop(event: DragEvent<HTMLDivElement>) {
    event.preventDefault();
    setIsConvertDragOver(false);
    const files = event.dataTransfer?.files ? Array.from(event.dataTransfer.files) : [];
    if (files.length === 0) return;
    const paths = files.map((file) => (file as unknown as { path?: string }).path || file.name);
    const models: string[] = [];
    let inspectTarget: string | null = null;
    for (const path of paths) {
      if (isRenderWarePath(path)) {
        inspectTarget = inspectTarget ?? path;
      } else if (isModelSourcePath(path)) {
        models.push(path);
      }
    }
    if (models.length > 0) {
      setMode("convert");
      queueSources(models);
    }
    if (inspectTarget) {
      setMode("inspect");
      void handleInspect(inspectTarget);
      return;
    }
    if (models.length === 0) {
      onStatus(`Please drop a 3D model (${modelFilterList()}) or a RenderWare file (${rwFilterList()}).`);
    }
  }

  function handleInspectDragOver(event: DragEvent<HTMLDivElement>) {
    event.preventDefault();
    setIsInspectDragOver(true);
  }

  function handleInspectDragLeave(event: DragEvent<HTMLDivElement>) {
    event.preventDefault();
    setIsInspectDragOver(false);
  }

  function handleInspectDrop(event: DragEvent<HTMLDivElement>) {
    event.preventDefault();
    setIsInspectDragOver(false);
    const file = event.dataTransfer.files && event.dataTransfer.files[0];
    if (!file) return;
    const path = (file as unknown as { path?: string }).path || file.name;
    if (isRenderWarePath(path)) {
      void handleInspect(path);
    } else if (isModelSourcePath(path)) {
      setMode("convert");
      setModelPath(path);
      setConvertResult(null);
      setConvertError(null);
      onStatus(`Loaded 3D model: ${baseName(path)}. Convert it to get a .dff/.txd pair.`);
    } else {
      onStatus(`Please drop a RenderWare file (${rwFilterList()}).`);
    }
  }

  async function handleBrowseInterchange() {
    try {
      const selected = await bridge.choose3dModelFile();
      if (!selected) return;
      setInterchangePath(selected);
      setInterchangeResult(null);
      setInterchangeError(null);
      onStatus(`Loaded 3D model: ${baseName(selected)}`);
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      onStatus(`Could not open the model picker: ${msg}`);
    }
  }

  async function handleChooseInterchangeOutputDir() {
    try {
      const selected = await bridge.chooseFolder();
      if (selected && isMountedRef.current) {
        setInterchangeOutputDir(selected);
        onStatus(`Interchange output folder: ${selected}`);
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      onStatus(`Could not open the output folder picker: ${msg}`);
    }
  }

  function handleInterchangeDragOver(event: DragEvent<HTMLDivElement>) {
    event.preventDefault();
    setIsInterchangeDragOver(true);
  }

  function handleInterchangeDragLeave(event: DragEvent<HTMLDivElement>) {
    event.preventDefault();
    setIsInterchangeDragOver(false);
  }

  function handleInterchangeDrop(event: DragEvent<HTMLDivElement>) {
    event.preventDefault();
    setIsInterchangeDragOver(false);
    const file = event.dataTransfer?.files && event.dataTransfer.files[0];
    if (!file) return;
    const path = (file as unknown as { path?: string }).path || file.name;
    const extension = pathExtension(path);
    if (!extension || !INTERCHANGE_MODEL_EXTENSIONS.includes(extension)) {
      onStatus(`Please drop a 3D model (${interchangeFilterList()}).`);
      return;
    }
    setInterchangePath(path);
    setInterchangeResult(null);
    setInterchangeError(null);
    onStatus(`Loaded 3D model: ${baseName(path)}`);
  }

  async function handleInterchangeConvert() {
    const clean = interchangePath.trim();
    if (!clean) {
      setInterchangeError("Choose a 3D model file first.");
      return;
    }

    setInterchangeConverting(true);
    setInterchangeResult(null);
    setInterchangeError(null);

    try {
      const parsedRatio = Number.parseFloat(interchangeDecimateRatio.replace(",", "."));
      const ratio = interchangeDecimateEnabled
        ? Math.min(1, Math.max(0.05, Number.isFinite(parsedRatio) ? parsedRatio : 0.5))
        : undefined;
      const result = await bridge.mesh3dConvert(
        clean,
        interchangeFormat,
        interchangeOutputDir.trim() || undefined,
        ratio,
        interchangePackTextures,
        customBlenderPath.trim() || undefined,
      );
      if (!isMountedRef.current) return;
      setInterchangeResult(result);
      if (result.success) {
        onStatus(
          `Converted ${baseName(clean)} to ${result.targetFormat.toUpperCase()}: ${formatCount(result.triangleCount)} triangles.`,
        );
      } else {
        setInterchangeError(result.error || "The 3D interchange conversion did not complete.");
        onStatus("3D interchange conversion failed.");
      }
    } catch (err) {
      if (!isMountedRef.current) return;
      const msg = err instanceof Error ? err.message : String(err);
      setInterchangeError(msg);
      onStatus(`3D interchange conversion error: ${msg}`);
    } finally {
      if (isMountedRef.current) setInterchangeConverting(false);
    }
  }

  const activePreset =
    RENDERWARE_PRESETS.find((preset) => preset.id === presetId) ?? RENDERWARE_PRESETS[0];

  const parsedMaxSize = Number.parseFloat(maxSizeMb.replace(",", "."));
  const effectiveMaxSizeMb =
    Number.isFinite(parsedMaxSize) && parsedMaxSize > 0 ? parsedMaxSize : activePreset.budgetMb;

  function handleSelectPreset(preset: RenderWarePreset) {
    if (preset.id === presetId) return;
    setPresetId(preset.id);
    // Switching preset resets the budget to that target's default, and the
    // number input stays editable for a one-off override.
    setMaxSizeMb(String(preset.budgetMb));
    setConvertResult(null);
    setConvertError(null);
    onStatus(`Target preset set to ${preset.badge}. Default budget ${preset.budgetMb} MB.`);
  }

  async function handleConvert() {
    const clean = modelPath.trim();
    if (!clean) {
      setConvertError("Choose a 3D model, .zip pack, or model folder first.");
      return;
    }

    setConverting(true);
    setConvertResult(null);
    setConvertError(null);

    try {
      const result = await bridge.rwConvert(
        clean,
        undefined,
        effectiveMaxSizeMb,
        customBlenderPath.trim() || undefined,
        verifyPreview,
        activePreset.id,
      );
      if (!isMountedRef.current) return;
      setConvertResult(result);
      if (result.success) {
        onStatus(
          `Converted ${baseName(clean)} to RenderWare: ${formatCount(result.triangleCount)} triangles, ${result.textureCount} textures.`,
        );
      } else {
        setConvertError(result.error || "The RenderWare conversion did not complete.");
        onStatus("RenderWare conversion failed.");
      }
    } catch (err) {
      if (!isMountedRef.current) return;
      const msg = err instanceof Error ? err.message : String(err);
      setConvertError(msg);
      onStatus(`RenderWare conversion error: ${msg}`);
    } finally {
      if (isMountedRef.current) setConverting(false);
    }
  }

  function handleCopyPath(path: string) {
    void navigator.clipboard.writeText(path);
    setCopiedPath(path);
    if (copiedTimerRef.current !== null) {
      window.clearTimeout(copiedTimerRef.current);
    }
    copiedTimerRef.current = window.setTimeout(() => {
      setCopiedPath("");
      copiedTimerRef.current = null;
    }, 2000);
    onStatus("Copied path to clipboard.");
  }

  async function handleOpenFile(path: string) {
    try {
      await bridge.openFile(path);
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      onStatus(`Could not open file: ${msg}`);
    }
  }

  async function handleOpenFolder(path: string) {
    try {
      await bridge.openPath(path);
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      onStatus(`Could not open folder: ${msg}`);
    }
  }

  const blenderReady = Boolean(blender?.available);
  const interchangeTarget =
    INTERCHANGE_TARGET_FORMATS.find((format) => format.id === interchangeFormat) ??
    INTERCHANGE_TARGET_FORMATS[0];
  const interchangeSourceExtension = pathExtension(interchangePath);
  const interchangeNativeFastPath =
    INTERCHANGE_NATIVE_FORMATS.includes(interchangeSourceExtension) &&
    INTERCHANGE_NATIVE_FORMATS.includes(interchangeFormat) &&
    !interchangeDecimateEnabled &&
    !interchangePackTextures;
  const addonsInstalled = Boolean(blender?.mmdTools && blender?.dragonff);
  const resultPresetLabel =
    RENDERWARE_PRESETS.find((preset) => preset.id === convertResult?.preset)?.label ?? null;
  const budgetBytes = Math.round(effectiveMaxSizeMb * 1024 * 1024);
  const totalOutputBytes = convertResult
    ? convertResult.dffSizeBytes + convertResult.txdSizeBytes
    : 0;
  const withinBudget = convertResult
    ? convertResult.withinSizeBudget && (convertResult.maxSizeBytes || budgetBytes) >= totalOutputBytes
    : false;
  // The engine puts this summary at the head of ``warnings``. Surfacing it
  // above the output cards means a user sees why the .txd is tiny without
  // scrolling to the warning list: the model's texture folder was never
  // copied next to the source file, so every entry is a colour swatch.
  const missingTextureBanner =
    convertResult?.warnings?.find(
      (warning) => warning.startsWith("Missing texture folder") || warning.startsWith("Missing texture file"),
    ) ??
    convertResult?.warnings?.find((warning) => warning.includes("every texture was synthesized")) ??
    null;

  return (
    <div className="space-y-4 pb-6">
      {/* RenderWare pipeline banner */}
      <div className="flex items-start gap-3 rounded-xl border border-cyan-500/25 bg-cyan-500/[0.06] p-3 text-xs text-cyan-100/90">
        <Box size={16} className="mt-0.5 shrink-0 text-cyan-400" />
        <div className="space-y-0.5">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-semibold text-cyan-200">3D / RenderWare Studio</span>
            <span className="rounded border border-cyan-500/30 bg-cyan-500/15 px-1.5 py-0.5 text-[9px] font-medium text-cyan-300">
              {activePreset.badge}
            </span>
          </div>
          <p className="text-[11px] leading-relaxed text-zinc-400">
            Convert MMD, Blender and interchange 3D meshes into a size-budgeted{" "}
            <span className="text-zinc-300">.dff</span> model plus{" "}
            <span className="text-zinc-300">.txd</span> texture dictionary using a target preset, and
            read existing RenderWare files back. Decimation and texture packing run inside headless
            Blender.
          </p>
        </div>
      </div>

      {/* Blender environment badge */}
      <div className="panel flex flex-wrap items-center justify-between gap-3 p-3.5">
        <div className="flex min-w-0 items-center gap-3">
          <div
            className={`flex size-9 shrink-0 items-center justify-center rounded-lg border ${
              detectingBlender
                ? "border-cyan-500/30 bg-cyan-500/10 text-cyan-300"
                : blenderReady
                  ? "border-emerald-500/30 bg-emerald-500/15 text-emerald-300"
                  : "border-amber-500/30 bg-amber-500/10 text-amber-300"
            }`}
          >
            {detectingBlender ? (
              <LoaderCircle size={17} className="animate-spin" />
            ) : (
              <HardDrive size={17} />
            )}
          </div>
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2" role="status" aria-live="polite">
              <span className="text-xs font-semibold text-white">
                {detectingBlender
                  ? "Scanning for Blender..."
                  : blenderReady
                    ? "Blender ready"
                    : "Blender not detected"}
              </span>
              {detectingBlender && (
                <span className="inline-flex animate-pulse items-center gap-1 rounded border border-cyan-500/30 bg-cyan-500/10 px-1.5 py-0.5 text-[9px] font-medium text-cyan-300">
                  <span className="size-1.5 rounded-full bg-cyan-300" />
                  Searching
                </span>
              )}
              {!detectingBlender && blender?.version && (
                <span className="rounded border border-white/[0.08] bg-white/[0.04] px-1.5 py-0.5 text-[10px] text-zinc-300">
                  {blender.version}
                </span>
              )}
              {!detectingBlender && blenderReady && (
                <span
                  className={`rounded border px-1.5 py-0.5 text-[9px] font-medium ${
                    blender?.mmdTools
                      ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
                      : "border-white/[0.08] bg-white/[0.03] text-zinc-500"
                  }`}
                >
                  mmd_tools {blender?.mmdTools ? "installed" : "missing"}
                </span>
              )}
              {!detectingBlender && blenderReady && (
                <span
                  className={`rounded border px-1.5 py-0.5 text-[9px] font-medium ${
                    blender?.dragonff
                      ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
                      : "border-white/[0.08] bg-white/[0.03] text-zinc-500"
                  }`}
                >
                  DragonFF {blender?.dragonff ? "installed" : "missing"}
                </span>
              )}
            </div>
            <p className="mt-0.5 truncate text-[11px] text-zinc-500">
              {detectingBlender
                ? detectingPath
                  ? `Checking ${detectingPath} and installed add-ons...`
                  : "Scanning local installs, BLENDER_PATH, and add-ons..."
                : blender?.path || "Set BLENDER_PATH or point at blender.exe below."}
            </p>
          </div>
        </div>

        <div className="flex items-center gap-2">
          {blenderReady && (
            <button
              type="button"
              disabled={settingUpAddons || detectingBlender}
              onClick={() => void handleSetupAddons()}
              className={
                "flex items-center gap-1.5 rounded-lg border px-3 py-1.5 text-xs font-medium transition-colors disabled:opacity-50 " +
                (addonsInstalled
                  ? "border-white/[0.08] bg-white/[0.04] text-zinc-300 hover:border-white/[0.16] hover:text-white"
                  : "border-amber-500/40 bg-amber-500/15 text-amber-200 hover:border-amber-400/60 hover:bg-amber-500/20")
              }
            >
              {settingUpAddons ? (
                <LoaderCircle size={12} className="animate-spin" />
              ) : addonsInstalled ? (
                <RefreshCw size={12} />
              ) : (
                <Wand2 size={12} />
              )}
              {settingUpAddons
                ? "Setting up add-ons..."
                : addonsInstalled
                  ? "Reload add-ons"
                  : "Auto-setup add-ons"}
            </button>
          )}
          <button
            type="button"
            onClick={() => setShowBlenderPath((value) => !value)}
            aria-expanded={showBlenderPath}
            className="subtle-button flex items-center gap-1.5 px-3 py-1.5 text-xs"
          >
            <Sliders size={12} className="text-zinc-400" />
            {showBlenderPath ? "Hide Blender path" : "Custom Blender path"}
          </button>
          <button
            type="button"
            disabled={detectingBlender}
            onClick={() => void detectBlender(customBlenderPath)}
            className="subtle-button flex items-center gap-1.5 px-3 py-1.5 text-xs disabled:opacity-50"
          >
            <RefreshCw size={12} className={detectingBlender ? "animate-spin text-zinc-400" : "text-zinc-400"} />
            {detectingBlender ? "Scanning..." : "Re-detect"}
          </button>
        </div>

        {addonSetup && (
          <div
            className={
              "w-full space-y-1.5 border-t border-white/[0.06] pt-3 text-[11px] " +
              (addonSetup.success ? "text-emerald-200/90" : "text-rose-200/90")
            }
          >
            <div className="flex items-center gap-2 font-medium">
              {addonSetup.success ? (
                <Download size={12} className="text-emerald-400" />
              ) : (
                <AlertCircle size={12} className="text-rose-400" />
              )}
              <span>{addonSetup.success ? "Add-ons ready" : "Add-on setup reported problems"}</span>
              {addonSetup.message ? (
                <span className="font-normal text-zinc-500">{addonSetup.message}</span>
              ) : null}
            </div>
            {addonSetup.installed.length > 0 && (
              <div className="flex flex-wrap items-center gap-1.5">
                {addonSetup.installed.map((name) => (
                  <span
                    key={name}
                    className="inline-flex items-center gap-1 rounded border border-emerald-500/30 bg-emerald-500/10 px-1.5 py-0.5 text-[10px] font-medium text-emerald-300"
                  >
                    <Check size={9} />
                    {name}
                  </span>
                ))}
              </div>
            )}
            {addonSetup.errors.map((error, index) => (
              <p key={`${error}-${index}`} className="leading-relaxed">
                {error}
              </p>
            ))}
          </div>
        )}

        {showBlenderPath && (
          <div className="w-full space-y-1.5 border-t border-white/[0.06] pt-3">
            <label className="text-[11px] font-medium text-zinc-400">Blender executable (optional)</label>
            <div className="flex flex-wrap gap-2">
              <input
                type="text"
                value={customBlenderPath}
                onChange={(event) => setCustomBlenderPath(event.target.value)}
                placeholder="e.g. C:\Program Files\Blender Foundation\Blender 4.2\blender.exe"
                className="field min-w-0 flex-1 px-3 py-1.5 text-xs font-medium"
              />
              <button
                type="button"
                disabled={detectingBlender}
                onClick={() => void detectBlender(customBlenderPath)}
                className="subtle-button px-3 py-1.5 text-xs disabled:opacity-50"
              >
                Use this Blender
              </button>
            </div>
            <span className="text-[10px] text-zinc-500">
              Leave empty to use the detected install or BLENDER_PATH.
            </span>
          </div>
        )}
      </div>

      {/* Section switcher */}
      <div className="inline-flex items-center gap-1 rounded-xl border border-white/[0.08] bg-white/[0.025] p-1">
        <button
          type="button"
          aria-pressed={mode === "convert"}
          onClick={() => setMode("convert")}
          className={
            "inline-flex items-center gap-2 rounded-lg px-3 py-1.5 text-xs font-medium transition-colors " +
            (mode === "convert" ? "bg-white/[0.09] text-white" : "text-zinc-500 hover:text-zinc-300")
          }
        >
          <Box size={13} className={mode === "convert" ? "text-cyan-300" : "text-zinc-500"} />
          Convert 3D to DFF / TXD
        </button>
        <button
          type="button"
          aria-pressed={mode === "inspect"}
          onClick={() => setMode("inspect")}
          className={
            "inline-flex items-center gap-2 rounded-lg px-3 py-1.5 text-xs font-medium transition-colors " +
            (mode === "inspect" ? "bg-white/[0.09] text-white" : "text-zinc-500 hover:text-zinc-300")
          }
        >
          <Layers size={13} className={mode === "inspect" ? "text-violet-300" : "text-zinc-500"} />
          Inspect existing DFF / TXD
        </button>
        <button
          type="button"
          aria-pressed={mode === "interchange"}
          onClick={() => setMode("interchange")}
          className={
            "inline-flex items-center gap-2 rounded-lg px-3 py-1.5 text-xs font-medium transition-colors " +
            (mode === "interchange" ? "bg-white/[0.09] text-white" : "text-zinc-500 hover:text-zinc-300")
          }
        >
          <RefreshCw size={13} className={mode === "interchange" ? "text-emerald-300" : "text-zinc-500"} />
          General 3D Interchange
        </button>
      </div>

      {mode === "convert" ? (
        <div className="space-y-4">
          {/* Model dropzone */}
          <div
            onDragOver={handleConvertDragOver}
            onDragLeave={handleConvertDragLeave}
            onDrop={handleConvertDrop}
            className={`panel relative overflow-hidden transition-all duration-200 ${
              isConvertDragOver
                ? "border-cyan-500/50 bg-cyan-500/[0.05] shadow-[0_0_24px_rgba(6,182,212,0.15)] ring-1 ring-cyan-500/40"
                : "hover:border-white/[0.14]"
            } p-6 text-center`}
          >
            <input
              ref={modelInputRef}
              type="file"
              multiple
              accept={MODEL_EXTENSIONS.map((ext) => `.${ext}`).join(",")}
              className="hidden"
              onChange={(event) => {
                const files = event.target.files ? Array.from(event.target.files) : [];
                if (files.length === 0) return;
                const paths = files.map(
                  (file) => (file as unknown as { path?: string }).path || file.name,
                );
                setMode("convert");
                queueSources(paths);
              }}
            />

            <div className="mx-auto flex size-12 items-center justify-center rounded-xl border border-white/[0.08] bg-white/[0.03]">
              <Box size={22} className="text-cyan-300/80" />
            </div>

            <h3 className="mt-3 text-sm font-medium text-white">
              {batchQueue.length > 1
                ? `Batch queue ready (${batchQueue.length} models)`
                : modelPath
                  ? "Loaded 3D model"
                  : "Drop a 3D model, .zip pack, or model folder"}
            </h3>
            <p className="mx-auto mt-1 max-w-lg break-all text-xs leading-relaxed text-zinc-500">
              {batchQueue.length > 1
                ? "Drop more models or use the batch buttons below. Each model converts on its own, so one failure never stops the rest."
                : modelPath
                  ? modelPath
                  : "Point at a .zip archive or the whole model folder to keep tex/ images together automatically."}
            </p>

            <div className="mt-4 flex flex-wrap items-center justify-center gap-2.5">
              <button
                type="button"
                onClick={() => void handleBrowseModel()}
                className="subtle-button flex items-center gap-2 px-3.5 py-1.5 text-xs font-medium"
              >
                <FolderOpen size={13} className="text-zinc-400" />
                Browse 3D model / .zip
              </button>
              <button
                type="button"
                onClick={() => void handleBrowseModelFolder()}
                className="subtle-button flex items-center gap-2 px-3.5 py-1.5 text-xs font-medium"
              >
                <FolderOpen size={13} className="text-zinc-400" />
                Choose folder
              </button>
              {modelPath && batchQueue.length === 0 && (
                <button
                  type="button"
                  onClick={() => {
                    setModelPath("");
                    setConvertResult(null);
                    setConvertError(null);
                    onStatus("Cleared the selected 3D model.");
                  }}
                  className="subtle-button px-3 py-1.5 text-xs text-zinc-400"
                >
                  Clear
                </button>
              )}
            </div>
          </div>

          {/* Target budget + preset */}
          <div className="panel space-y-3 p-5">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-white/[0.06] pb-3">
              <div>
                <div className="mono-label">Target output</div>
                <h4 className="mt-1 text-sm font-semibold text-white">{activePreset.label}</h4>
                <p className="mt-0.5 text-[11px] text-zinc-500">{activePreset.engine}</p>
              </div>
              <span className="rounded-lg border border-cyan-500/30 bg-cyan-500/10 px-2.5 py-1 text-xs font-medium text-cyan-300">
                .dff + .txd
              </span>
            </div>

            {/* Target preset selector */}
            <div className="space-y-1.5">
              <div className="flex items-center gap-1.5 text-[11px] font-medium text-zinc-400">
                <Layers size={11} className="text-zinc-500" />
                Target preset
              </div>
              <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 xl:grid-cols-4">
                {RENDERWARE_PRESETS.map((preset) => {
                  const selected = preset.id === activePreset.id;
                  return (
                    <button
                      key={preset.id}
                      type="button"
                      aria-pressed={selected}
                      data-preset={preset.id}
                      onClick={() => handleSelectPreset(preset)}
                      className={
                        "rounded-xl border px-3 py-2 text-left transition-colors " +
                        (selected
                          ? "border-cyan-500/50 bg-cyan-500/[0.12] text-white"
                          : "border-white/[0.08] bg-white/[0.025] text-zinc-400 hover:border-white/[0.16] hover:text-zinc-200")
                      }
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-xs font-semibold">{preset.label}</span>
                        {selected && <Check size={12} className="shrink-0 text-cyan-300" />}
                      </div>
                      <div className="mt-0.5 text-[10px] leading-relaxed text-zinc-500">{preset.engine}</div>
                      <div className="mt-1 text-[10px] font-medium text-zinc-400">
                        {preset.budgetMb.toFixed(1)} MB default
                      </div>
                    </button>
                  );
                })}
              </div>
            </div>

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
              <div className="space-y-1.5">
                <label className="flex items-center gap-1.5 text-[11px] font-medium text-zinc-400">
                  <Sliders size={11} className="text-zinc-500" />
                  Target size budget (MB)
                </label>
                <input
                  type="number"
                  step="0.1"
                  min="0.1"
                  value={maxSizeMb}
                  onChange={(event) => setMaxSizeMb(event.target.value)}
                  className="field w-full px-3 py-1.5 text-xs font-medium"
                />
                <span className="text-[10px] text-zinc-500">
                  Default {activePreset.budgetMb.toFixed(1)} MB for {activePreset.label}.
                </span>
              </div>

              <div className="space-y-1.5">
                <label className="text-[11px] font-medium text-zinc-400">Effective cap</label>
                <div className="field flex items-center px-3 py-1.5 text-xs font-semibold text-white">
                  {formatBytes(budgetBytes)}
                </div>
                <span className="text-[10px] text-zinc-500">Model and dictionary combined.</span>
              </div>

              <div className="space-y-1.5">
                <label className="text-[11px] font-medium text-zinc-400">Preview verification</label>
                <label className="field flex cursor-pointer items-center gap-2.5 p-2 transition-all hover:border-white/[0.14]">
                  <input
                    type="checkbox"
                    checked={verifyPreview}
                    onChange={(event) => setVerifyPreview(event.target.checked)}
                    className="size-4 rounded border-white/20 bg-black/40 text-cyan-400 focus:ring-cyan-400"
                  />
                  <div className="text-left">
                    <div className="text-xs font-medium text-white">Verify in Blender</div>
                    <div className="text-[10px] text-zinc-500">Re-imports the output for a sanity check</div>
                  </div>
                </label>
              </div>
            </div>

            {convertError && (
              <div className="flex items-center gap-3 rounded-xl border border-rose-500/30 bg-rose-500/10 p-3.5 text-xs text-rose-300">
                <AlertCircle size={15} className="shrink-0 text-rose-400" />
                <span className="break-all">{convertError}</span>
              </div>
            )}

            <div className="flex flex-wrap items-center justify-between gap-3 border-t border-white/[0.06] pt-3">
              <div className="text-[11px] text-zinc-500">
                {batchQueue.length > 1
                  ? `Batch mode: ${batchQueue.length} models convert one after another.`
                  : "Headless Blender decimation can take a minute or two on heavy MMD meshes."}
              </div>
              {batchQueue.length > 1 ? (
                <button
                  type="button"
                  disabled={batchRunning}
                  onClick={() => void handleBatchConvert()}
                  className="primary-button flex items-center gap-2 px-4 py-2 text-xs font-semibold disabled:opacity-50"
                >
                  {batchRunning ? (
                    <>
                      <LoaderCircle size={14} className="animate-spin" />
                      Converting {batchProgress?.current ?? 1} of {batchQueue.length}...
                    </>
                  ) : (
                    <>
                      <ListChecks size={13} />
                      Convert {batchQueue.length} models to DFF / TXD
                    </>
                  )}
                </button>
              ) : (
                <button
                  type="button"
                  disabled={converting || !modelPath.trim()}
                  onClick={() => void handleConvert()}
                  className="primary-button flex items-center gap-2 px-4 py-2 text-xs font-semibold disabled:opacity-50"
                >
                  {converting ? (
                    <>
                      <LoaderCircle size={14} className="animate-spin" />
                      Building RenderWare pair...
                    </>
                  ) : (
                    <>
                      <Box size={13} />
                      Convert to DFF / TXD
                    </>
                  )}
                </button>
              )}
            </div>
          </div>

          {/* Batch queue */}
          {batchQueue.length > 1 && (
            <div className="panel space-y-3 p-5">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-white/[0.06] pb-3">
                <div className="flex items-center gap-2">
                  <ListChecks size={14} className="text-cyan-300" />
                  <h4 className="text-sm font-semibold text-white">
                    Batch queue ({batchQueue.length} models)
                  </h4>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    disabled={batchRunning}
                    onClick={() => void handleAddBatchFiles()}
                    className="subtle-button flex items-center gap-1.5 px-2.5 py-1 text-[11px] disabled:opacity-40"
                  >
                    <Plus size={11} />
                    Add files
                  </button>
                  <button
                    type="button"
                    disabled={batchRunning}
                    onClick={() => void handleAddBatchFolder()}
                    className="subtle-button flex items-center gap-1.5 px-2.5 py-1 text-[11px] disabled:opacity-40"
                  >
                    <FolderOpen size={11} />
                    Add folder
                  </button>
                  <button
                    type="button"
                    disabled={batchRunning}
                    onClick={handleClearBatch}
                    className="subtle-button px-2.5 py-1 text-[11px] text-zinc-400 disabled:opacity-40"
                  >
                    Clear
                  </button>
                </div>
              </div>

              <div className="flex flex-wrap items-end gap-2">
                <div className="min-w-0 flex-1 space-y-1.5">
                  <label className="text-[11px] font-medium text-zinc-400">
                    Shared output folder (optional)
                  </label>
                  <input
                    type="text"
                    value={batchOutputDir}
                    readOnly
                    placeholder="Leave blank to write beside each source"
                    className="field w-full px-3 py-1.5 text-xs font-medium"
                  />
                </div>
                <button
                  type="button"
                  disabled={batchRunning}
                  onClick={() => void handleChooseBatchOutputDir()}
                  className="subtle-button flex items-center gap-1.5 px-2.5 py-1.5 text-[11px] disabled:opacity-40"
                >
                  <FolderOpen size={11} />
                  Choose output folder
                </button>
                {batchOutputDir && (
                  <button
                    type="button"
                    disabled={batchRunning}
                    onClick={() => setBatchOutputDir("")}
                    className="subtle-button px-2.5 py-1.5 text-[11px] text-zinc-400 disabled:opacity-40"
                  >
                    Clear output
                  </button>
                )}
              </div>

              <div className="space-y-2">
                {batchQueue.map((item) => (
                  <div
                    key={item.path}
                    className="rounded-xl border border-white/[0.06] bg-black/20 p-3"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="min-w-0">
                        <div className="truncate text-xs font-medium text-white" title={item.path}>
                          {item.label}
                        </div>
                        <div className="truncate font-mono text-[10px] text-zinc-500" title={item.path}>
                          {item.path}
                        </div>
                      </div>
                      <div className="flex shrink-0 items-center gap-1.5">
                        <span
                          className={
                            "rounded border px-1.5 py-0.5 text-[9px] font-medium " +
                            (item.status === "done"
                              ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
                              : item.status === "failed"
                                ? "border-rose-500/30 bg-rose-500/10 text-rose-300"
                                : item.status === "converting"
                                  ? "border-cyan-500/30 bg-cyan-500/10 text-cyan-300"
                                  : "border-white/[0.08] bg-white/[0.04] text-zinc-400")
                          }
                        >
                          {item.status === "done"
                            ? "Done"
                            : item.status === "failed"
                              ? "Failed"
                              : item.status === "converting"
                                ? "Converting..."
                                : "Queued"}
                        </span>
                        <button
                          type="button"
                          disabled={batchRunning}
                          onClick={() => handleRemoveBatchItem(item.path)}
                          aria-label={`Remove ${item.label} from the batch queue`}
                          className="subtle-button flex items-center justify-center px-1.5 py-0.5 text-[11px] text-zinc-400 disabled:opacity-40"
                        >
                          <X size={11} />
                        </button>
                      </div>
                    </div>

                    {item.status === "done" && item.result && (
                      <div className="mt-2 flex flex-wrap items-center gap-3 text-[10px] text-zinc-400">
                        <span>.dff {formatBytes(item.result.dffSizeBytes)}</span>
                        <span>.txd {formatBytes(item.result.txdSizeBytes)}</span>
                        <button
                          type="button"
                          onClick={() => void handleOpenFolder(item.result?.dffPath || item.path)}
                          className="subtle-button flex items-center gap-1 px-2 py-0.5 text-[10px]"
                        >
                          <FolderOpen size={10} />
                          Show in folder
                        </button>
                        <button
                          type="button"
                          onClick={() => handleCopyPath(item.result?.dffPath || item.path)}
                          className="subtle-button flex items-center gap-1 px-2 py-0.5 text-[10px]"
                        >
                          <Copy size={10} />
                          Copy path
                        </button>
                      </div>
                    )}

                    {item.status === "failed" && item.error && (
                      <p className="mt-2 break-words text-[10px] leading-relaxed text-rose-300/90">
                        {item.error}
                      </p>
                    )}
                  </div>
                ))}
              </div>

              {batchRunning && (
                <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-cyan-500/25 bg-cyan-500/[0.06] px-3 py-2 text-[11px] text-cyan-200">
                  <span>
                    Converting {batchProgress?.current ?? 1} of {batchQueue.length}...
                  </span>
                  <button
                    type="button"
                    onClick={() => void handleCancelBatch()}
                    className="subtle-button px-2.5 py-1 text-[11px] text-cyan-200 hover:border-cyan-500/40"
                  >
                    Cancel remaining
                  </button>
                </div>
              )}

              {batchSummary && (
                <div
                  role="status"
                  className="flex items-center gap-2 rounded-xl border border-white/[0.08] bg-white/[0.03] p-3 text-[11px] text-zinc-300"
                >
                  <Check size={12} className="shrink-0 text-emerald-400" />
                  <span>{batchSummary}</span>
                </div>
              )}
            </div>
          )}

          {/* Conversion outcome */}
          {convertResult && (
            <div
              className={`animate-fade-in panel p-5 ${
                convertResult.success
                  ? "border-emerald-500/25 bg-emerald-500/[0.04]"
                  : "border-rose-500/25 bg-rose-500/[0.04]"
              }`}
            >
                <div className="flex flex-wrap items-start justify-between gap-3 border-b border-white/[0.06] pb-3">
                  <div className="flex items-start gap-3">
                    <div
                      className={`flex size-9 shrink-0 items-center justify-center rounded-xl ${
                        convertResult.success ? "bg-emerald-500/15 text-emerald-400" : "bg-rose-500/15 text-rose-400"
                      }`}
                    >
                      {convertResult.success ? <CheckCircle2 size={18} /> : <AlertTriangle size={18} />}
                    </div>
                    <div>
                      <h4 className="text-sm font-semibold text-white">
                        {convertResult.success ? "RenderWare pair written" : "Conversion did not complete"}
                      </h4>
                      <p className="mt-0.5 text-xs text-zinc-400">
                        Backend: <span className="text-zinc-300">{convertResult.backendUsed || "unknown"}</span>
                        {" · "}
                        {formatCount(convertResult.triangleCount)} triangles
                        {" · "}
                        {formatCount(convertResult.vertexCount)} vertices
                        {" · "}
                        {convertResult.textureCount} textures
                        {resultPresetLabel ? (
                          <>
                            {" · "}
                            Target: <span className="text-zinc-300">{resultPresetLabel}</span>
                          </>
                        ) : null}
                      </p>
                    </div>
                  </div>

                  <span
                    className={`rounded-lg border px-2.5 py-1 text-xs font-medium ${
                      withinBudget
                        ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
                        : "border-amber-500/30 bg-amber-500/10 text-amber-300"
                    }`}
                  >
                    {withinBudget ? `Within ${formatBytes(budgetBytes)} budget` : `Over ${formatBytes(budgetBytes)} budget`}
                  </span>
                </div>

                {/* Missing texture folder / files callout: shown above the
                    output cards so the reason a .txd is tiny is immediate. */}
                {missingTextureBanner && (
                  <div
                    role="alert"
                    className="mt-3 flex items-start gap-3 rounded-xl border border-amber-500/40 bg-amber-500/[0.10] p-3.5 text-[11px] text-amber-200/90"
                  >
                    <AlertTriangle size={15} className="mt-0.5 shrink-0 text-amber-400" />
                    <div className="min-w-0 space-y-1">
                      <div className="text-xs font-semibold text-amber-200">
                        Missing texture folder or image files
                      </div>
                      <p className="break-words leading-relaxed text-amber-200/85">
                        {missingTextureBanner}
                      </p>
                      <p className="leading-relaxed text-amber-200/60">
                        The .dff and .txd below are still usable, but every surface shows a flat
                        fallback colour until the textures are found.
                      </p>
                    </div>
                  </div>
                )}

                {/* Output cards */}
                <div className="mt-3 grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <div className="rounded-xl border border-white/[0.06] bg-black/20 p-3.5">
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <Box size={13} className="text-cyan-300" />
                        <span className="text-xs font-semibold text-white">.dff model</span>
                        <span className="rounded border border-white/[0.08] bg-white/[0.04] px-1.5 py-0.5 text-[9px] font-medium text-zinc-400">
                          3D mesh &amp; bones
                        </span>
                      </div>
                      <span className="text-xs font-semibold text-cyan-200">
                        {formatBytes(convertResult.dffSizeBytes)}
                      </span>
                    </div>
                    <div className="mt-2 break-all font-mono text-[11px] text-zinc-400">
                      {convertResult.dffPath || "Not written"}
                    </div>
                    <div className="mt-2 flex flex-wrap items-center gap-2">
                      <button
                        type="button"
                        disabled={!convertResult.dffPath}
                        onClick={() => handleCopyPath(convertResult.dffPath)}
                        className="subtle-button flex items-center gap-1.5 px-2.5 py-1 text-[11px] disabled:opacity-40"
                      >
                        {copiedPath === convertResult.dffPath ? (
                          <Check size={11} className="text-emerald-400" />
                        ) : (
                          <Copy size={11} />
                        )}
                        {copiedPath === convertResult.dffPath ? "Copied" : "Copy path"}
                      </button>
                      <button
                        type="button"
                        disabled={!convertResult.dffPath}
                        onClick={() => void handleOpenFolder(convertResult.dffPath)}
                        className="subtle-button flex items-center gap-1.5 px-2.5 py-1 text-[11px] disabled:opacity-40"
                      >
                        <FolderOpen size={11} />
                        Show in folder
                      </button>
                    </div>
                  </div>

                  <div className="rounded-xl border border-white/[0.06] bg-black/20 p-3.5">
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <Layers size={13} className="text-violet-300" />
                        <span className="text-xs font-semibold text-white">.txd texture dictionary</span>
                        <span className="rounded border border-white/[0.08] bg-white/[0.04] px-1.5 py-0.5 text-[9px] font-medium text-zinc-400">
                          textures
                        </span>
                      </div>
                      <span className="text-xs font-semibold text-violet-200">
                        {formatBytes(convertResult.txdSizeBytes)}
                      </span>
                    </div>
                    <div className="mt-2 break-all font-mono text-[11px] text-zinc-400">
                      {convertResult.txdPath || "Not written"}
                    </div>
                    <div className="mt-2 flex flex-wrap items-center gap-2">
                      <button
                        type="button"
                        disabled={!convertResult.txdPath}
                        onClick={() => handleCopyPath(convertResult.txdPath)}
                        className="subtle-button flex items-center gap-1.5 px-2.5 py-1 text-[11px] disabled:opacity-40"
                      >
                        {copiedPath === convertResult.txdPath ? (
                          <Check size={11} className="text-emerald-400" />
                        ) : (
                          <Copy size={11} />
                        )}
                        {copiedPath === convertResult.txdPath ? "Copied" : "Copy path"}
                      </button>
                      <button
                        type="button"
                        disabled={!convertResult.txdPath}
                        onClick={() => void handleOpenFolder(convertResult.txdPath)}
                        className="subtle-button flex items-center gap-1.5 px-2.5 py-1 text-[11px] disabled:opacity-40"
                      >
                        <FolderOpen size={11} />
                        Show in folder
                      </button>
                    </div>
                  </div>
                </div>

                {/* Metrics */}
                <div className="mt-3 grid grid-cols-2 gap-2.5 sm:grid-cols-4">
                  <div className="rounded-xl border border-white/[0.06] bg-black/20 p-3">
                    <div className="text-[11px] text-zinc-500">Polycount</div>
                    <div className="mt-1 text-sm font-semibold text-white">
                      {formatCount(convertResult.triangleCount)} tris
                    </div>
                  </div>
                  <div className="rounded-xl border border-white/[0.06] bg-black/20 p-3">
                    <div className="text-[11px] text-zinc-500">Textures</div>
                    <div className="mt-1 text-sm font-semibold text-white">
                      {convertResult.textureCount} ({convertResult.textureMaxDim}px max)
                    </div>
                  </div>
                  <div className="rounded-xl border border-white/[0.06] bg-black/20 p-3">
                    <div className="text-[11px] text-zinc-500">Decimation kept</div>
                    <div className="mt-1 text-sm font-semibold text-white">
                      {Math.round((convertResult.decimationRatio || 0) * 100)}%
                    </div>
                  </div>
                  <div className="rounded-xl border border-white/[0.06] bg-black/20 p-3">
                    <div className="text-[11px] text-zinc-500">Verification</div>
                    <div
                      className={`mt-1 text-sm font-semibold ${
                        convertResult.verified ? "text-emerald-300" : "text-amber-300"
                      }`}
                    >
                      {convertResult.verified ? "Structure verified" : "Unverified"}
                      {convertResult.previewVerified ? " · preview ok" : ""}
                    </div>
                  </div>
                </div>

                <div className="mt-3 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-white/[0.06] bg-black/30 px-3 py-2 text-[11px] text-zinc-400">
                  <span>
                    Total {formatBytes(totalOutputBytes)} of {formatBytes(budgetBytes)} cap
                  </span>
                  <button
                    type="button"
                    disabled={!convertResult.dffPath}
                    onClick={() => void handleOpenFile(convertResult.dffPath)}
                    className="subtle-button flex items-center gap-1.5 px-2.5 py-1 text-[11px] text-cyan-300 hover:border-cyan-500/40 disabled:opacity-40"
                  >
                    <Play size={11} />
                    Open .dff
                  </button>
                </div>

                {convertResult.warnings && convertResult.warnings.length > 0 && (
                  <div className="mt-3 space-y-1.5 rounded-xl border border-amber-500/25 bg-amber-500/[0.06] p-3">
                    <div className="flex items-center gap-2 text-[11px] font-medium text-amber-300">
                      <AlertTriangle size={12} />
                      Converter warnings
                    </div>
                    {convertResult.warnings.map((warning, index) => (
                      <p key={`${warning}-${index}`} className="text-[11px] leading-relaxed text-amber-200/80">
                        {warning}
                      </p>
                    ))}
                  </div>
                )}

                {convertResult.error && (
                  <div className="mt-3 flex items-center gap-2 rounded-xl border border-rose-500/30 bg-rose-500/10 p-3 text-[11px] text-rose-300">
                    <AlertCircle size={13} className="shrink-0 text-rose-400" />
                    <span className="break-all">{convertResult.error}</span>
                  </div>
                )}
            </div>
          )}
        </div>
      ) : mode === "interchange" ? (
        <div className="space-y-4">
          {/* Interchange dropzone */}
          <div
            onDragOver={handleInterchangeDragOver}
            onDragLeave={handleInterchangeDragLeave}
            onDrop={handleInterchangeDrop}
            className={`panel relative overflow-hidden transition-all duration-200 ${
              isInterchangeDragOver
                ? "border-emerald-500/50 bg-emerald-500/[0.05] shadow-[0_0_24px_rgba(16,185,129,0.15)] ring-1 ring-emerald-500/40"
                : "hover:border-white/[0.14]"
            } p-6 text-center`}
          >
            <input
              ref={interchangeInputRef}
              type="file"
              accept={INTERCHANGE_MODEL_EXTENSIONS.map((ext) => `.${ext}`).join(",")}
              className="hidden"
              onChange={(event) => {
                const file = event.target.files && event.target.files[0];
                if (!file) return;
                const path = (file as unknown as { path?: string }).path || file.name;
                setInterchangePath(path);
                setInterchangeResult(null);
                setInterchangeError(null);
                onStatus(`Loaded 3D model: ${baseName(path)}`);
              }}
            />

            <div className="mx-auto flex size-12 items-center justify-center rounded-xl border border-white/[0.08] bg-white/[0.03]">
              <RefreshCw size={22} className="text-emerald-300/80" />
            </div>

            <h3 className="mt-3 text-sm font-medium text-white">
              {interchangePath ? "Loaded 3D model" : "Drop a 3D model for interchange"}
            </h3>
            <p className="mx-auto mt-1 max-w-lg break-all text-xs leading-relaxed text-zinc-500">
              {interchangePath
                ? interchangePath
                : `Converts between 3D formats (${interchangeFilterList()}) without the RenderWare budget step.`}
            </p>

            <div className="mt-4 flex flex-wrap items-center justify-center gap-2.5">
              <button
                type="button"
                onClick={() => void handleBrowseInterchange()}
                className="subtle-button flex items-center gap-2 px-3.5 py-1.5 text-xs font-medium"
              >
                <FolderOpen size={13} className="text-zinc-400" />
                Browse 3D model
              </button>
              {interchangePath && (
                <button
                  type="button"
                  onClick={() => {
                    setInterchangePath("");
                    setInterchangeResult(null);
                    setInterchangeError(null);
                    onStatus("Cleared the selected 3D model.");
                  }}
                  className="subtle-button px-3 py-1.5 text-xs text-zinc-400"
                >
                  Clear
                </button>
              )}
            </div>
          </div>

          {/* Target format + options */}
          <div className="panel space-y-3 p-5">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-white/[0.06] pb-3">
              <div>
                <div className="mono-label">General 3D interchange</div>
                <h4 className="mt-1 text-sm font-semibold text-white">
                  Convert to {interchangeTarget.label}
                </h4>
                <p className="mt-0.5 text-[11px] text-zinc-500">
                  {interchangeNativeFastPath
                    ? "Native fast path: converts in milliseconds with no Blender wait."
                    : "Runs inside headless Blender."}
                </p>
              </div>
              <span className="rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-2.5 py-1 text-xs font-medium text-emerald-300">
                .{interchangeFormat}
              </span>
            </div>

            <div className="space-y-1.5">
              <div className="flex items-center gap-1.5 text-[11px] font-medium text-zinc-400">
                <Layers size={11} className="text-zinc-500" />
                Target format
              </div>
              <div className="flex flex-wrap gap-2">
                {INTERCHANGE_TARGET_FORMATS.map((format) => {
                  const selected = format.id === interchangeFormat;
                  return (
                    <button
                      key={format.id}
                      type="button"
                      aria-pressed={selected}
                      data-format={format.id}
                      onClick={() => {
                        setInterchangeFormat(format.id);
                        setInterchangeResult(null);
                        setInterchangeError(null);
                        onStatus(`Target format set to ${format.label}.`);
                      }}
                      className={
                        "flex items-center gap-1.5 rounded-xl border px-3 py-1.5 text-xs font-semibold transition-colors " +
                        (selected
                          ? "border-emerald-500/50 bg-emerald-500/[0.12] text-white"
                          : "border-white/[0.08] bg-white/[0.025] text-zinc-400 hover:border-white/[0.16] hover:text-zinc-200")
                      }
                    >
                      {format.label}
                      {format.native && (
                        <span className="rounded border border-emerald-500/25 bg-emerald-500/10 px-1 py-0.5 text-[9px] font-medium text-emerald-300">
                          Native
                        </span>
                      )}
                    </button>
                  );
                })}
              </div>
              <p className="text-[10px] leading-relaxed text-zinc-500">
                OBJ, STL, PLY and GLB run natively with zero Blender wait when decimation and texture
                packing are off.
              </p>
            </div>

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
              <div className="space-y-1.5">
                <label className="flex items-center gap-1.5 text-[11px] font-medium text-zinc-400">
                  <Sliders size={11} className="text-zinc-500" />
                  Decimation
                </label>
                <label className="field flex cursor-pointer items-center gap-2.5 p-2 transition-all hover:border-white/[0.14]">
                  <input
                    type="checkbox"
                    checked={interchangeDecimateEnabled}
                    onChange={(event) => setInterchangeDecimateEnabled(event.target.checked)}
                    className="size-4 rounded border-white/20 bg-black/40 text-emerald-400 focus:ring-emerald-400"
                  />
                  <span className="text-xs font-medium text-white">Decimate mesh</span>
                </label>
                <input
                  type="number"
                  step="0.05"
                  min="0.05"
                  max="1"
                  disabled={!interchangeDecimateEnabled}
                  value={interchangeDecimateRatio}
                  onChange={(event) => setInterchangeDecimateRatio(event.target.value)}
                  aria-label="Decimation ratio"
                  className="field w-full px-3 py-1.5 text-xs font-medium disabled:opacity-50"
                />
                <span className="text-[10px] text-zinc-500">
                  Ratio 0.05 to 1.0 (1.0 keeps every triangle). Uses Blender.
                </span>
              </div>

              <div className="space-y-1.5">
                <label className="text-[11px] font-medium text-zinc-400">Textures</label>
                <label className="field flex cursor-pointer items-center gap-2.5 p-2 transition-all hover:border-white/[0.14]">
                  <input
                    type="checkbox"
                    checked={interchangePackTextures}
                    onChange={(event) => setInterchangePackTextures(event.target.checked)}
                    className="size-4 rounded border-white/20 bg-black/40 text-emerald-400 focus:ring-emerald-400"
                  />
                  <span className="text-xs font-medium text-white">Pack textures</span>
                </label>
                <span className="text-[10px] text-zinc-500">
                  Embeds and copies textures through Blender.
                </span>
              </div>

              <div className="space-y-1.5">
                <label className="text-[11px] font-medium text-zinc-400">
                  Output folder (optional)
                </label>
                <input
                  type="text"
                  value={interchangeOutputDir}
                  readOnly
                  placeholder="Leave blank to write beside the source"
                  className="field w-full px-3 py-1.5 text-xs font-medium"
                />
                <div className="flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    onClick={() => void handleChooseInterchangeOutputDir()}
                    className="subtle-button flex items-center gap-1.5 px-2.5 py-1 text-[11px]"
                  >
                    <FolderOpen size={11} />
                    Choose output folder
                  </button>
                  {interchangeOutputDir && (
                    <button
                      type="button"
                      onClick={() => setInterchangeOutputDir("")}
                      className="subtle-button px-2.5 py-1 text-[11px] text-zinc-400"
                    >
                      Clear output
                    </button>
                  )}
                </div>
              </div>
            </div>

            {interchangeError && (
              <div className="flex items-center gap-3 rounded-xl border border-rose-500/30 bg-rose-500/10 p-3.5 text-xs text-rose-300">
                <AlertCircle size={15} className="shrink-0 text-rose-400" />
                <span className="break-all">{interchangeError}</span>
              </div>
            )}

            <div className="flex flex-wrap items-center justify-between gap-3 border-t border-white/[0.06] pt-3">
              <div className="text-[11px] text-zinc-500">
                {interchangeNativeFastPath
                  ? "Native fast path selected: no Blender process is started."
                  : "Blender handles this combination; heavy meshes can take a minute or two."}
              </div>
              <button
                type="button"
                disabled={interchangeConverting || !interchangePath.trim()}
                onClick={() => void handleInterchangeConvert()}
                className="primary-button flex items-center gap-2 px-4 py-2 text-xs font-semibold disabled:opacity-50"
              >
                {interchangeConverting ? (
                  <>
                    <LoaderCircle size={14} className="animate-spin" />
                    Converting mesh...
                  </>
                ) : (
                  <>
                    <RefreshCw size={13} />
                    Convert to {interchangeTarget.label}
                  </>
                )}
              </button>
            </div>
          </div>

          {/* Interchange outcome */}
          {interchangeResult && (
            <div
              className={`animate-fade-in panel p-5 ${
                interchangeResult.success
                  ? "border-emerald-500/25 bg-emerald-500/[0.04]"
                  : "border-rose-500/25 bg-rose-500/[0.04]"
              }`}
            >
              <div className="flex flex-wrap items-start justify-between gap-3 border-b border-white/[0.06] pb-3">
                <div className="flex items-start gap-3">
                  <div
                    className={`flex size-9 shrink-0 items-center justify-center rounded-xl ${
                      interchangeResult.success
                        ? "bg-emerald-500/15 text-emerald-400"
                        : "bg-rose-500/15 text-rose-400"
                    }`}
                  >
                    {interchangeResult.success ? <CheckCircle2 size={18} /> : <AlertTriangle size={18} />}
                  </div>
                  <div>
                    <h4 className="text-sm font-semibold text-white">
                      {interchangeResult.success ? "3D mesh written" : "Conversion did not complete"}
                    </h4>
                    <p className="mt-0.5 text-xs text-zinc-400">
                      {formatCount(interchangeResult.triangleCount)} triangles
                      {" · "}
                      {formatCount(interchangeResult.vertexCount)} vertices
                      {" · "}
                      {formatBytes(interchangeResult.outputSizeBytes)}
                    </p>
                  </div>
                </div>
                <span
                  className={
                    "rounded-lg border px-2.5 py-1 text-xs font-medium " +
                    (interchangeResult.backend === "native"
                      ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
                      : "border-cyan-500/30 bg-cyan-500/10 text-cyan-300")
                  }
                >
                  {interchangeResult.backend === "native" ? "Native fast path" : "Blender"}
                </span>
              </div>

              <div className="mt-3 rounded-xl border border-white/[0.06] bg-black/20 p-3.5">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-xs font-semibold text-white">
                    .{interchangeResult.targetFormat || interchangeFormat} output
                  </span>
                  <span className="text-xs font-semibold text-emerald-200">
                    {formatBytes(interchangeResult.outputSizeBytes)}
                  </span>
                </div>
                <div className="mt-2 break-all font-mono text-[11px] text-zinc-400">
                  {interchangeResult.outputPath || "Not written"}
                </div>
                <div className="mt-2 flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    disabled={!interchangeResult.outputPath}
                    onClick={() => handleCopyPath(interchangeResult.outputPath)}
                    className="subtle-button flex items-center gap-1.5 px-2.5 py-1 text-[11px] disabled:opacity-40"
                  >
                    {copiedPath === interchangeResult.outputPath ? (
                      <Check size={11} className="text-emerald-400" />
                    ) : (
                      <Copy size={11} />
                    )}
                    {copiedPath === interchangeResult.outputPath ? "Copied" : "Copy Path"}
                  </button>
                  <button
                    type="button"
                    disabled={!interchangeResult.outputPath}
                    onClick={() => void handleOpenFolder(interchangeResult.outputPath)}
                    className="subtle-button flex items-center gap-1.5 px-2.5 py-1 text-[11px] disabled:opacity-40"
                  >
                    <FolderOpen size={11} />
                    Open Folder
                  </button>
                </div>
              </div>

              <div className="mt-3 grid grid-cols-2 gap-2.5 sm:grid-cols-3">
                <div className="rounded-xl border border-white/[0.06] bg-black/20 p-3">
                  <div className="text-[11px] text-zinc-500">Triangles</div>
                  <div className="mt-1 text-sm font-semibold text-white">
                    {formatCount(interchangeResult.triangleCount)}
                  </div>
                </div>
                <div className="rounded-xl border border-white/[0.06] bg-black/20 p-3">
                  <div className="text-[11px] text-zinc-500">Vertices</div>
                  <div className="mt-1 text-sm font-semibold text-white">
                    {formatCount(interchangeResult.vertexCount)}
                  </div>
                </div>
                <div className="rounded-xl border border-white/[0.06] bg-black/20 p-3">
                  <div className="text-[11px] text-zinc-500">Output size</div>
                  <div className="mt-1 text-sm font-semibold text-white">
                    {formatBytes(interchangeResult.outputSizeBytes)}
                  </div>
                </div>
              </div>

              {interchangeResult.error && (
                <div className="mt-3 flex items-center gap-2 rounded-xl border border-rose-500/30 bg-rose-500/10 p-3 text-[11px] text-rose-300">
                  <AlertCircle size={13} className="shrink-0 text-rose-400" />
                  <span className="break-all">{interchangeResult.error}</span>
                </div>
              )}
            </div>
          )}
        </div>
      ) : (
        <div className="space-y-4">
          {/* RenderWare dropzone */}
          <div
            onDragOver={handleInspectDragOver}
            onDragLeave={handleInspectDragLeave}
            onDrop={handleInspectDrop}
            className={`panel relative overflow-hidden transition-all duration-200 ${
              isInspectDragOver
                ? "border-violet-500/50 bg-violet-500/[0.05] shadow-[0_0_24px_rgba(139,92,246,0.15)] ring-1 ring-violet-500/40"
                : "hover:border-white/[0.14]"
            } p-6 text-center`}
          >
            <input
              ref={rwInputRef}
              type="file"
              accept={RENDERWARE_FILE_EXTENSIONS.map((ext) => `.${ext}`).join(",")}
              className="hidden"
              onChange={(event) => {
                const file = event.target.files && event.target.files[0];
                if (!file) return;
                const path = (file as unknown as { path?: string }).path || file.name;
                void handleInspect(path);
              }}
            />

            <div className="mx-auto flex size-12 items-center justify-center rounded-xl border border-white/[0.08] bg-white/[0.03]">
              <Layers size={22} className="text-violet-300/80" />
            </div>

            <h3 className="mt-3 text-sm font-medium text-white">
              {inspectPath ? "Loaded RenderWare file" : `Drag & drop a RenderWare file (${rwFilterList()})`}
            </h3>
            <p className="mx-auto mt-1 max-w-lg break-all text-xs leading-relaxed text-zinc-500">
              {inspectPath
                ? inspectPath
                : "Reads the chunk header, RenderWare version, game compatibility, polycount and every texture in a .dff or .txd."}
            </p>

            <div className="mt-4 flex flex-wrap items-center justify-center gap-2.5">
              <button
                type="button"
                onClick={() => void handleBrowseRw()}
                className="subtle-button flex items-center gap-2 px-3.5 py-1.5 text-xs font-medium"
              >
                <FolderOpen size={13} className="text-zinc-400" />
                Browse .dff / .txd
              </button>
              {inspectPath && (
                <button
                  type="button"
                  disabled={inspecting}
                  onClick={() => void handleInspect(inspectPath)}
                  className="subtle-button flex items-center gap-2 px-3 py-1.5 text-xs disabled:opacity-50"
                >
                  <RefreshCw size={12} className={inspecting ? "animate-spin text-zinc-400" : "text-zinc-400"} />
                  {inspecting ? "Inspecting..." : "Inspect file"}
                </button>
              )}
            </div>
          </div>

          {inspectError && (
            <div className="flex items-center gap-3 rounded-xl border border-rose-500/30 bg-rose-500/10 p-3.5 text-xs text-rose-300">
              <AlertCircle size={15} className="shrink-0 text-rose-400" />
              <span className="break-all">{inspectError}</span>
            </div>
          )}

          {inspectResult && (
            <div
              className="animate-fade-in panel space-y-4 p-5"
            >
                <div className="flex flex-wrap items-center justify-between gap-3 border-b border-white/[0.06] pb-4">
                  <div className="min-w-0">
                    <div className="mono-label">RenderWare inspection</div>
                    <h4 className="mt-1 break-all text-base font-semibold tracking-tight text-white">
                      {baseName(inspectResult.path) || "RenderWare file"}
                    </h4>
                    <p className="mt-0.5 break-all text-xs text-zinc-400">{inspectResult.path}</p>
                  </div>

                  <div className="flex flex-wrap items-center gap-2">
                    <span className="rounded-lg border border-white/[0.08] bg-white/[0.04] px-2.5 py-1 text-xs font-medium text-zinc-300">
                      {inspectResult.rwVersionLabel || "RenderWare version unknown"}
                      {inspectResult.rwVersionHex ? ` (${inspectResult.rwVersionHex})` : ""}
                    </span>
                    <span
                      className={`rounded-lg border px-2.5 py-1 text-xs font-medium ${
                        inspectResult.isGtasaCompatible
                          ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-400"
                          : "border-amber-500/30 bg-amber-500/10 text-amber-300"
                      }`}
                    >
                      {inspectResult.isGtasaCompatible ? "GTA SA compatible" : "Not GTA SA compatible"}
                    </span>
                    {inspectResult.fileType && (
                      <span className="rounded-lg border border-violet-500/30 bg-violet-500/10 px-2.5 py-1 text-xs font-medium uppercase text-violet-300">
                        {inspectResult.fileType}
                      </span>
                    )}
                  </div>
                </div>

                <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4">
                  <div className="rounded-xl border border-white/[0.06] bg-black/20 p-3">
                    <div className="text-[11px] text-zinc-500">Polycount</div>
                    <div className="mt-1 text-sm font-semibold text-white">
                      {formatCount(inspectResult.triangleCount)} tris
                    </div>
                    <div className="text-[10px] text-zinc-500">{formatCount(inspectResult.vertexCount)} vertices</div>
                  </div>
                  <div className="rounded-xl border border-white/[0.06] bg-black/20 p-3">
                    <div className="text-[11px] text-zinc-500">Clumps / atoms</div>
                    <div className="mt-1 text-sm font-semibold text-white">
                      {inspectResult.clumpCount} / {inspectResult.atomicCount}
                    </div>
                    <div className="text-[10px] text-zinc-500">
                      {inspectResult.frameCount} frames · {inspectResult.geometryCount} geometries
                    </div>
                  </div>
                  <div className="rounded-xl border border-white/[0.06] bg-black/20 p-3">
                    <div className="text-[11px] text-zinc-500">File size</div>
                    <div className="mt-1 text-sm font-semibold text-white">{formatBytes(inspectResult.sizeBytes)}</div>
                    <div className="text-[10px] text-zinc-500">Platform id {inspectResult.platformId}</div>
                  </div>
                  <div className="rounded-xl border border-white/[0.06] bg-black/20 p-3">
                    <div className="text-[11px] text-zinc-500">Materials / textures</div>
                    <div className="mt-1 text-sm font-semibold text-white">
                      {inspectResult.materialNames.length} / {inspectResult.textureNames.length}
                    </div>
                    <div className="text-[10px] text-zinc-500">
                      {inspectResult.materialNames.join(", ") || "No named materials"}
                    </div>
                  </div>
                </div>

                {/* Texture table */}
                <div className="space-y-2">
                  <div className="flex items-center gap-2 text-xs font-medium text-zinc-300">
                    <Layers size={13} className="text-violet-300" />
                    Textures
                  </div>
                  {inspectResult.textures.length === 0 ? (
                    <p className="rounded-xl border border-white/[0.06] bg-black/20 p-3 text-[11px] text-zinc-500">
                      {inspectResult.textureNames.length > 0
                        ? `Named but unreferenced: ${inspectResult.textureNames.join(", ")}`
                        : "This file contains no texture dictionaries."}
                    </p>
                  ) : (
                    <div className="overflow-hidden rounded-xl border border-white/[0.06]">
                      <div className="grid grid-cols-[1.4fr_repeat(4,minmax(0,1fr))] gap-2 border-b border-white/[0.06] bg-white/[0.03] px-3 py-2 text-[10px] uppercase tracking-wide text-zinc-500">
                        <span>Name</span>
                        <span>Size</span>
                        <span>Format</span>
                        <span>Mips</span>
                        <span>Alpha</span>
                      </div>
                      {inspectResult.textures.map((texture, index) => (
                        <div
                          key={`${texture.name}-${index}`}
                          className="grid grid-cols-[1.4fr_repeat(4,minmax(0,1fr))] gap-2 border-b border-white/[0.04] px-3 py-2 text-[11px] text-zinc-300 last:border-b-0"
                        >
                          <span className="truncate font-medium text-white" title={texture.name}>
                            {texture.name || "(unnamed)"}
                          </span>
                          <span>
                            {texture.width}×{texture.height}
                            {texture.depth ? ` · ${texture.depth}bpp` : ""}
                          </span>
                          <span>{texture.d3dFormat || "n/a"}</span>
                          <span>{texture.mipmapCount}</span>
                          <span className={texture.hasAlpha ? "text-emerald-300" : "text-zinc-500"}>
                            {texture.hasAlpha ? "yes" : "no"}
                          </span>
                        </div>
                      ))}
                    </div>
                  )}
                </div>

                {inspectResult.warnings.length > 0 && (
                  <div className="space-y-1.5 rounded-xl border border-amber-500/25 bg-amber-500/[0.06] p-3">
                    <div className="flex items-center gap-2 text-[11px] font-medium text-amber-300">
                      <AlertTriangle size={12} />
                      Inspector warnings
                    </div>
                    {inspectResult.warnings.map((warning, index) => (
                      <p key={`${warning}-${index}`} className="text-[11px] leading-relaxed text-amber-200/80">
                        {warning}
                      </p>
                    ))}
                  </div>
                )}

                {inspectResult.errors.length > 0 && (
                  <div className="space-y-1.5 rounded-xl border border-rose-500/25 bg-rose-500/[0.06] p-3">
                    <div className="flex items-center gap-2 text-[11px] font-medium text-rose-300">
                      <AlertCircle size={12} />
                      Inspector errors
                    </div>
                    {inspectResult.errors.map((error, index) => (
                      <p key={`${error}-${index}`} className="text-[11px] leading-relaxed text-rose-200/80">
                        {error}
                      </p>
                    ))}
                  </div>
                )}

                <div className="flex flex-wrap items-center gap-2 border-t border-white/[0.06] pt-3">
                  <button
                    type="button"
                    onClick={() => handleCopyPath(inspectResult.path)}
                    className="subtle-button flex items-center gap-1.5 px-3 py-1.5 text-xs"
                  >
                    {copiedPath === inspectResult.path ? (
                      <Check size={12} className="text-emerald-400" />
                    ) : (
                      <Copy size={12} />
                    )}
                    {copiedPath === inspectResult.path ? "Copied" : "Copy path"}
                  </button>
                  <button
                    type="button"
                    onClick={() => void handleOpenFolder(inspectResult.path)}
                    className="subtle-button flex items-center gap-1.5 px-3 py-1.5 text-xs"
                  >
                    <FolderOpen size={12} />
                    Show in folder
                  </button>
                  <button
                    type="button"
                    onClick={() => void handleOpenFile(inspectResult.path)}
                    className="subtle-button flex items-center gap-1.5 px-3 py-1.5 text-xs text-violet-300 hover:border-violet-500/40"
                  >
                    <Play size={12} />
                    Open file
                  </button>
                </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
