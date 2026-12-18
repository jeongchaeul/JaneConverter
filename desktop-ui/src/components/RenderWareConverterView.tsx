import { useEffect, useRef, useState, type DragEvent } from "react";
import {
  AlertCircle,
  AlertTriangle,
  Box,
  Check,
  CheckCircle2,
  Copy,
  FolderOpen,
  HardDrive,
  Layers,
  LoaderCircle,
  Play,
  RefreshCw,
  Sliders,
} from "lucide-react";
import { motion, AnimatePresence } from "framer-motion";
import type { RwBlenderInfo, RwConvertResult, RwInspectResult } from "../bridge";
import { bridge } from "../bridge";
import {
  RENDERWARE_FILE_EXTENSIONS,
  RENDERWARE_MODEL_EXTENSIONS,
  is3dModelPath,
  isRenderWarePath,
} from "./converter/routeUtils";

interface RenderWareConverterViewProps {
  onStatus: (message: string) => void;
  initialFilePath?: string;
}

const DEFAULT_MAX_SIZE_MB = 3.2;
const GTA_SA_PRESET_LABEL = "GTA San Andreas · RenderWare 3.6.0.3";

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

function modelFilterList(): string {
  return RENDERWARE_MODEL_EXTENSIONS.map((ext) => `.${ext}`).join(", ");
}

function rwFilterList(): string {
  return RENDERWARE_FILE_EXTENSIONS.map((ext) => `.${ext}`).join(", ");
}

export function RenderWareConverterView({ onStatus, initialFilePath }: RenderWareConverterViewProps) {
  const [mode, setMode] = useState<"convert" | "inspect">("convert");

  // Convert 3D -> DFF/TXD
  const [modelPath, setModelPath] = useState<string>("");
  const [maxSizeMb, setMaxSizeMb] = useState<string>(String(DEFAULT_MAX_SIZE_MB));
  const [verifyPreview, setVerifyPreview] = useState<boolean>(true);
  const [showBlenderPath, setShowBlenderPath] = useState<boolean>(false);
  const [customBlenderPath, setCustomBlenderPath] = useState<string>("");
  const [blender, setBlender] = useState<RwBlenderInfo | null>(null);
  const [detectingBlender, setDetectingBlender] = useState<boolean>(false);
  const [converting, setConverting] = useState<boolean>(false);
  const [convertResult, setConvertResult] = useState<RwConvertResult | null>(null);
  const [convertError, setConvertError] = useState<string | null>(null);
  const [isConvertDragOver, setIsConvertDragOver] = useState<boolean>(false);
  const modelInputRef = useRef<HTMLInputElement>(null);

  // Inspect existing DFF/TXD
  const [inspectPath, setInspectPath] = useState<string>("");
  const [inspectResult, setInspectResult] = useState<RwInspectResult | null>(null);
  const [inspectError, setInspectError] = useState<string | null>(null);
  const [inspecting, setInspecting] = useState<boolean>(false);
  const [isInspectDragOver, setIsInspectDragOver] = useState<boolean>(false);
  const rwInputRef = useRef<HTMLInputElement>(null);

  const [copiedPath, setCopiedPath] = useState<string>("");

  const isMountedRef = useRef<boolean>(true);
  useEffect(() => {
    isMountedRef.current = true;
    return () => {
      isMountedRef.current = false;
    };
  }, []);

  async function detectBlender(customPath?: string) {
    if (isMountedRef.current) setDetectingBlender(true);
    try {
      const trimmed = (customPath ?? "").trim();
      const info = await bridge.rwDetectBlender(trimmed ? trimmed : undefined);
      if (!isMountedRef.current) return;
      setBlender(info);
      if (trimmed) {
        onStatus(
          info.available
            ? `Blender accepted: ${info.version || info.path || trimmed}`
            : "Blender could not be started from that path.",
        );
      }
    } catch (err) {
      if (!isMountedRef.current) return;
      setBlender({ available: false, path: "", version: "", mmdTools: false, dragonff: false });
      if (customPath) {
        const msg = err instanceof Error ? err.message : String(err);
        onStatus(`Blender detection failed: ${msg}`);
      }
    } finally {
      if (isMountedRef.current) setDetectingBlender(false);
    }
  }

  // Probe the local Blender environment once so the badge is honest before
  // the first conversion attempt.
  useEffect(() => {
    let active = true;
    async function probe() {
      try {
        const info = await bridge.rwDetectBlender();
        if (active && isMountedRef.current) setBlender(info);
      } catch (err) {
        if (active && isMountedRef.current) {
          setBlender({ available: false, path: "", version: "", mmdTools: false, dragonff: false });
          console.warn("Could not detect Blender for the RenderWare pipeline:", err);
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
    if (is3dModelPath(supplied)) {
      setMode("convert");
      setModelPath(supplied);
      onStatus(`Loaded 3D model: ${baseName(supplied)}`);
      return;
    }
    if (isRenderWarePath(supplied)) {
      setMode("inspect");
      setInspectPath(supplied);
      void handleInspect(supplied);
    }
  }, [initialFilePath]);

  async function handleBrowseModel() {
    try {
      const selected = await bridge.choose3dModelFile();
      if (selected) {
        setMode("convert");
        setModelPath(selected);
        setConvertResult(null);
        setConvertError(null);
        onStatus(`Loaded 3D model: ${baseName(selected)}`);
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      onStatus(`Could not open the model picker: ${msg}`);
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
    const file = event.dataTransfer.files && event.dataTransfer.files[0];
    if (!file) return;
    const path = (file as unknown as { path?: string }).path || file.name;
    if (is3dModelPath(path)) {
      setMode("convert");
      setModelPath(path);
      setConvertResult(null);
      setConvertError(null);
      onStatus(`Loaded 3D model: ${baseName(path)}`);
    } else if (isRenderWarePath(path)) {
      setMode("inspect");
      void handleInspect(path);
    } else {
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
    } else if (is3dModelPath(path)) {
      setMode("convert");
      setModelPath(path);
      onStatus(`Loaded 3D model: ${baseName(path)}. Convert it to get a .dff/.txd pair.`);
    } else {
      onStatus(`Please drop a RenderWare file (${rwFilterList()}).`);
    }
  }

  const parsedMaxSize = Number.parseFloat(maxSizeMb.replace(",", "."));
  const effectiveMaxSizeMb =
    Number.isFinite(parsedMaxSize) && parsedMaxSize > 0 ? parsedMaxSize : DEFAULT_MAX_SIZE_MB;

  async function handleConvert() {
    const clean = modelPath.trim();
    if (!clean) {
      setConvertError("Choose or drop a 3D model first.");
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
    setTimeout(() => setCopiedPath(""), 2000);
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
  const budgetBytes = Math.round(effectiveMaxSizeMb * 1024 * 1024);
  const totalOutputBytes = convertResult
    ? convertResult.dffSizeBytes + convertResult.txdSizeBytes
    : 0;
  const withinBudget = convertResult
    ? convertResult.withinSizeBudget || (convertResult.maxSizeBytes || budgetBytes) >= totalOutputBytes
    : false;

  return (
    <div className="space-y-4 pb-6">
      {/* RenderWare pipeline banner */}
      <div className="flex items-start gap-3 rounded-xl border border-cyan-500/25 bg-cyan-500/[0.06] p-3 text-xs text-cyan-100/90">
        <Box size={16} className="mt-0.5 shrink-0 text-cyan-400" />
        <div className="space-y-0.5">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-semibold text-cyan-200">3D to RenderWare Studio</span>
            <span className="rounded border border-cyan-500/30 bg-cyan-500/15 px-1.5 py-0.5 text-[9px] font-medium text-cyan-300">
              {GTA_SA_PRESET_LABEL}
            </span>
          </div>
          <p className="text-[11px] leading-relaxed text-zinc-400">
            Converts MMD, Blender and interchange meshes into a size-budgeted <span className="text-zinc-300">.dff</span> model
            plus <span className="text-zinc-300">.txd</span> texture dictionary, and reads existing RenderWare files back.
            Decimation and texture packing run inside headless Blender.
          </p>
        </div>
      </div>

      {/* Blender environment badge */}
      <div className="panel flex flex-wrap items-center justify-between gap-3 p-3.5">
        <div className="flex min-w-0 items-center gap-3">
          <div
            className={`flex size-9 shrink-0 items-center justify-center rounded-lg border ${
              blenderReady
                ? "border-emerald-500/30 bg-emerald-500/15 text-emerald-300"
                : "border-amber-500/30 bg-amber-500/10 text-amber-300"
            }`}
          >
            <HardDrive size={17} />
          </div>
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-xs font-semibold text-white">
                {detectingBlender
                  ? "Checking Blender environment..."
                  : blenderReady
                    ? "Blender ready"
                    : "Blender not detected"}
              </span>
              {blender?.version && (
                <span className="rounded border border-white/[0.08] bg-white/[0.04] px-1.5 py-0.5 text-[10px] text-zinc-300">
                  {blender.version}
                </span>
              )}
              {blenderReady && (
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
              {blenderReady && (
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
              {blender?.path || "Set BLENDER_PATH or point at blender.exe below."}
            </p>
          </div>
        </div>

        <div className="flex items-center gap-2">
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
            Re-detect
          </button>
        </div>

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
              accept={RENDERWARE_MODEL_EXTENSIONS.map((ext) => `.${ext}`).join(",")}
              className="hidden"
              onChange={(event) => {
                const file = event.target.files && event.target.files[0];
                if (!file) return;
                const path = (file as unknown as { path?: string }).path || file.name;
                setMode("convert");
                setModelPath(path);
                setConvertResult(null);
                setConvertError(null);
                onStatus(`Loaded 3D model: ${file.name}`);
              }}
            />

            <div className="mx-auto flex size-12 items-center justify-center rounded-xl border border-white/[0.08] bg-white/[0.03]">
              <Box size={22} className="text-cyan-300/80" />
            </div>

            <h3 className="mt-3 text-sm font-medium text-white">
              {modelPath ? "Loaded 3D model" : `Drag & drop a 3D model (${modelFilterList()})`}
            </h3>
            <p className="mx-auto mt-1 max-w-lg break-all text-xs leading-relaxed text-zinc-500">
              {modelPath
                ? modelPath
                : "MMD, Blender and interchange meshes are imported through headless Blender, decimated, and packed into a GTA San Andreas compatible pair."}
            </p>

            <div className="mt-4 flex flex-wrap items-center justify-center gap-2.5">
              <button
                type="button"
                onClick={() => void handleBrowseModel()}
                className="subtle-button flex items-center gap-2 px-3.5 py-1.5 text-xs font-medium"
              >
                <FolderOpen size={13} className="text-zinc-400" />
                Browse 3D model
              </button>
              {modelPath && (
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
                <h4 className="mt-1 text-sm font-semibold text-white">{GTA_SA_PRESET_LABEL}</h4>
              </div>
              <span className="rounded-lg border border-cyan-500/30 bg-cyan-500/10 px-2.5 py-1 text-xs font-medium text-cyan-300">
                .dff + .txd
              </span>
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
                  Default 3.2 MB keeps the pair inside the SA streaming budget.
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
                Headless Blender decimation can take a minute or two on heavy MMD meshes.
              </div>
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
            </div>
          </div>

          {/* Conversion outcome */}
          <AnimatePresence>
            {convertResult && (
              <motion.div
                initial={{ opacity: 0, scale: 0.98 }}
                animate={{ opacity: 1, scale: 1 }}
                exit={{ opacity: 0, scale: 0.98 }}
                className={`panel p-5 ${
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

                {/* Output cards */}
                <div className="mt-3 grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <div className="rounded-xl border border-white/[0.06] bg-black/20 p-3.5">
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <Box size={13} className="text-cyan-300" />
                        <span className="text-xs font-semibold text-white">.dff model</span>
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
              </motion.div>
            )}
          </AnimatePresence>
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
                : "Reads the chunk header, RenderWare version, GTA San Andreas compatibility, polycount and every texture in a .dff or .txd."}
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

          <AnimatePresence>
            {inspectResult && (
              <motion.div
                initial={{ opacity: 0, y: 10 }}
                animate={{ opacity: 1, y: 0 }}
                exit={{ opacity: 0, y: -10 }}
                className="panel space-y-4 p-5"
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
              </motion.div>
            )}
          </AnimatePresence>
        </div>
      )}
    </div>
  );
}
