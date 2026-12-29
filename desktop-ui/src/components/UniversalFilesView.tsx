import { useEffect, useRef, useState, type DragEvent } from "react";
import {
  AlertCircle,
  AlertTriangle,
  Check,
  CheckCircle2,
  Copy,
  FileText,
  FolderOpen,
  HardDrive,
  Layers,
  LoaderCircle,
  Play,
  RefreshCw,
} from "lucide-react";
import type { UniversalCapabilities, UniversalConvertResult, UniversalToolStatus } from "../bridge";
import { bridge } from "../bridge";
import {
  detectUniversalFamilyFromPath,
  UNIVERSAL_FILE_EXTENSIONS,
  type UniversalFamily,
} from "./converter/routeUtils";

interface UniversalFilesViewProps {
  onStatus: (message: string) => void;
  initialFilePath?: string;
}

interface UniversalFamilyMeta {
  id: UniversalFamily;
  label: string;
  badge: string;
  description: string;
  targets: readonly string[];
  /** Preferred default target order when a source file of this family loads. */
  preferredTargets: readonly string[];
}

const UNIVERSAL_FAMILIES: UniversalFamilyMeta[] = [
  {
    id: "documents",
    label: "Documents",
    badge: "Markdown · Office · EPUB · PDF",
    description: "Convert documents between Markdown, HTML, Office, EPUB and PDF.",
    targets: ["md", "html", "txt", "rst", "rtf", "docx", "odt", "epub", "pdf"],
    preferredTargets: ["html", "pdf", "docx", "md", "txt", "odt", "rtf", "epub", "rst"],
  },
  {
    id: "data",
    label: "Data",
    badge: "CSV · JSON · XLSX · SQLite",
    description: "Convert tabular and structured data between CSV, JSON, YAML, XML, XLSX and SQLite.",
    targets: ["csv", "tsv", "json", "jsonl", "yaml", "toml", "xml", "xlsx", "sqlite"],
    preferredTargets: ["json", "csv", "xlsx", "sqlite", "yaml", "xml", "tsv", "toml", "jsonl"],
  },
  {
    id: "archives",
    label: "Archives",
    badge: "ZIP · TAR · 7Z",
    description: "Repack archives between ZIP, TAR, compressed TAR and 7Z.",
    targets: ["zip", "tar", "tar.gz", "tar.bz2", "tar.xz", "tar.zst", "7z"],
    preferredTargets: ["zip", "7z", "tar", "tar.gz", "tar.xz", "tar.bz2", "tar.zst"],
  },
  {
    id: "fonts",
    label: "Fonts",
    badge: "TTF · OTF · WOFF2",
    description: "Convert font files between TTF, OTF, WOFF and WOFF2.",
    targets: ["ttf", "otf", "woff", "woff2"],
    preferredTargets: ["woff2", "ttf", "otf", "woff"],
  },
];

const COMPOUND_ARCHIVE_EXTENSIONS = ["tar.gz", "tar.bz2", "tar.xz", "tar.zst"] as const;

function familyMeta(id: UniversalFamily | null): UniversalFamilyMeta | null {
  if (!id) return null;
  return UNIVERSAL_FAMILIES.find((meta) => meta.id === id) ?? null;
}

function formatLabel(format: string): string {
  return format.trim().toUpperCase();
}

function familyLabel(id: string): string {
  const meta = UNIVERSAL_FAMILIES.find((entry) => entry.id === id);
  return meta ? meta.label : id ? id.charAt(0).toUpperCase() + id.slice(1) : "Unknown";
}

function baseName(path: string): string {
  return path.replace(/^.*[\\/]/, "");
}

function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 B";
  if (bytes < 1024) return `${Math.round(bytes)} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

/** Resolves the source format, keeping compound archive suffixes intact. */
function sourceFormatFromPath(path: string): string {
  const lowered = path.trim().toLowerCase();
  for (const compound of COMPOUND_ARCHIVE_EXTENSIONS) {
    if (lowered.endsWith(`.${compound}`)) return compound;
  }
  const match = /\.([a-z0-9]+)$/.exec(lowered);
  return match ? match[1] : "";
}

function allowedTargets(meta: UniversalFamilyMeta | null, sourceFormat: string): string[] {
  if (!meta) return [];
  return meta.targets.filter((target) => target !== sourceFormat);
}

function defaultTarget(meta: UniversalFamilyMeta | null, allowed: string[]): string {
  if (!meta || allowed.length === 0) return "";
  const preferred = meta.preferredTargets.find((target) => allowed.includes(target));
  return preferred ?? allowed[0];
}

function ToolChip({ label, status }: { label: string; status?: UniversalToolStatus }) {
  if (!status) {
    return (
      <span className="rounded border border-white/[0.08] bg-white/[0.03] px-1.5 py-0.5 text-[9px] font-medium text-zinc-500">
        {label} checking...
      </span>
    );
  }
  const available = Boolean(status.available);
  return (
    <span
      title={available ? status.path || status.version || label : `${label} not detected`}
      className={
        "rounded border px-1.5 py-0.5 text-[9px] font-medium " +
        (available
          ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
          : "border-white/[0.08] bg-white/[0.03] text-zinc-500")
      }
    >
      {label} {available ? status.version || "ready" : "missing"}
    </span>
  );
}

export function UniversalFilesView({ onStatus, initialFilePath }: UniversalFilesViewProps) {
  const [capabilities, setCapabilities] = useState<UniversalCapabilities | null>(null);
  const [detectingCaps, setDetectingCaps] = useState<boolean>(true);
  const [selectedPath, setSelectedPath] = useState<string>("");
  const [targetFormat, setTargetFormat] = useState<string>("");
  const [outputDir, setOutputDir] = useState<string>("");
  const [converting, setConverting] = useState<boolean>(false);
  const [result, setResult] = useState<UniversalConvertResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [isDragOver, setIsDragOver] = useState<boolean>(false);
  const [copiedPath, setCopiedPath] = useState<string>("");
  const copiedTimerRef = useRef<number | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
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

  useEffect(() => {
    let active = true;
    const detector = bridge.universalCapabilities;
    if (typeof detector !== "function") {
      setDetectingCaps(false);
      return () => {
        active = false;
      };
    }
    async function probe() {
      setDetectingCaps(true);
      try {
        const caps = await bridge.universalCapabilities();
        if (active) setCapabilities(caps);
      } catch (err) {
        if (active) {
          setCapabilities(null);
          console.warn("Could not detect universal conversion tools:", err);
        }
      } finally {
        if (active) setDetectingCaps(false);
      }
    }
    void probe();
    return () => {
      active = false;
    };
  }, []);

  const sourceFormat = sourceFormatFromPath(selectedPath);
  const family = detectUniversalFamilyFromPath(selectedPath);
  const meta = familyMeta(family);
  const targetOptions = allowedTargets(meta, sourceFormat);
  const selectedTarget = targetOptions.includes(targetFormat) ? targetFormat : defaultTarget(meta, targetOptions);

  function loadPath(path: string) {
    const clean = path.trim();
    if (!clean) return;
    setSelectedPath(clean);
    setResult(null);
    setError(null);
    const nextFamily = detectUniversalFamilyFromPath(clean);
    const nextMeta = familyMeta(nextFamily);
    const nextSource = sourceFormatFromPath(clean);
    const nextAllowed = allowedTargets(nextMeta, nextSource);
    setTargetFormat(defaultTarget(nextMeta, nextAllowed));
    onStatus(
      nextMeta
        ? `Loaded ${baseName(clean)} (${nextMeta.label}).`
        : `Loaded ${baseName(clean)}. This file type is not part of the universal families.`,
    );
  }

  useEffect(() => {
    const supplied = (initialFilePath ?? "").trim();
    if (!supplied) return;
    loadPath(supplied);
    // `loadPath` only depends on the supplied path here; rerunning on every
    // render would reset a target the user just picked.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [initialFilePath]);

  async function handleBrowse() {
    try {
      const picker = bridge.chooseUniversalFile;
      if (typeof picker !== "function") {
        onStatus("The universal file picker is available in the desktop build.");
        return;
      }
      const selected = await bridge.chooseUniversalFile();
      if (selected && isMountedRef.current) {
        loadPath(selected);
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      onStatus(`Could not open the file picker: ${msg}`);
    }
  }

  async function handleChooseOutputDir() {
    try {
      const selected = await bridge.chooseFolder();
      if (selected && isMountedRef.current) {
        setOutputDir(selected);
        onStatus(`Output folder: ${selected}`);
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      onStatus(`Could not open the output folder picker: ${msg}`);
    }
  }

  function handleDragOver(event: DragEvent<HTMLDivElement>) {
    event.preventDefault();
    setIsDragOver(true);
  }

  function handleDragLeave(event: DragEvent<HTMLDivElement>) {
    event.preventDefault();
    setIsDragOver(false);
  }

  function handleDrop(event: DragEvent<HTMLDivElement>) {
    event.preventDefault();
    setIsDragOver(false);
    const files = event.dataTransfer?.files ? Array.from(event.dataTransfer.files) : [];
    if (files.length === 0) return;
    const path = (files[0] as unknown as { path?: string }).path || files[0].name;
    if (!path) return;
    loadPath(path);
  }

  async function handleConvert() {
    const clean = selectedPath.trim();
    if (!clean) {
      setError("Choose a document, data file, archive or font first.");
      return;
    }
    if (!meta) {
      setError("This file type is not part of the Documents, Data, Archives or Fonts families.");
      return;
    }
    if (!selectedTarget) {
      setError("Choose a target format.");
      return;
    }

    setConverting(true);
    setResult(null);
    setError(null);
    try {
      const converted = await bridge.universalConvert(
        clean,
        selectedTarget,
        outputDir.trim() || undefined,
      );
      if (!isMountedRef.current) return;
      if (converted.success) {
        setResult(converted);
        onStatus(
          `Converted ${baseName(clean)} to ${formatLabel(converted.targetFormat || selectedTarget)}.`,
        );
      } else {
        setResult(null);
        setError(converted.error || "The conversion did not complete.");
        onStatus("Universal conversion failed.");
      }
    } catch (err) {
      if (!isMountedRef.current) return;
      const msg = err instanceof Error ? err.message : String(err);
      setResult(null);
      setError(msg);
      onStatus(`Universal conversion error: ${msg}`);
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

  const fontToolsReady = Boolean(capabilities?.fonttools);

  return (
    <div className="space-y-4 pb-6">
      {/* Documents & Files banner */}
      <div className="flex items-start gap-3 rounded-xl border border-sky-500/25 bg-sky-500/[0.06] p-3 text-xs text-sky-100/90">
        <FileText size={16} className="mt-0.5 shrink-0 text-sky-400" />
        <div className="space-y-0.5">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-semibold text-sky-200">Documents &amp; Files Studio</span>
            <span className="rounded border border-sky-500/30 bg-sky-500/15 px-1.5 py-0.5 text-[9px] font-medium text-sky-300">
              Docs · Data · Archives · Fonts
            </span>
          </div>
          <p className="text-[11px] leading-relaxed text-zinc-400">
            Convert documents, tabular data, archives and fonts in one place. Pandoc, LibreOffice
            and fontTools are detected automatically when installed.
          </p>
        </div>
      </div>

      {/* Capability strip */}
      <div className="panel flex flex-wrap items-center justify-between gap-3 p-3.5">
        <div className="flex min-w-0 items-center gap-3">
          <div
            className={`flex size-9 shrink-0 items-center justify-center rounded-lg border ${
              detectingCaps
                ? "border-sky-500/30 bg-sky-500/10 text-sky-300"
                : "border-emerald-500/30 bg-emerald-500/15 text-emerald-300"
            }`}
          >
            {detectingCaps ? (
              <LoaderCircle size={17} className="animate-spin" />
            ) : (
              <HardDrive size={17} />
            )}
          </div>
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2" role="status" aria-live="polite">
              <span className="text-xs font-semibold text-white">
                {detectingCaps ? "Scanning conversion tools..." : "Universal conversion ready"}
              </span>
              {UNIVERSAL_FAMILIES.map((entry) => (
                <span
                  key={entry.id}
                  data-family={entry.id}
                  className="inline-flex items-center gap-1 rounded border border-emerald-500/30 bg-emerald-500/10 px-1.5 py-0.5 text-[9px] font-medium text-emerald-300"
                >
                  <Check size={9} />
                  {entry.label}
                </span>
              ))}
            </div>
            <p className="mt-0.5 truncate text-[11px] text-zinc-500">
              {detectingCaps
                ? "Probing Pandoc, LibreOffice and fontTools..."
                : "Built-in families run without extra tools."}
            </p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <ToolChip label="Pandoc" status={capabilities?.pandoc} />
          <ToolChip label="LibreOffice" status={capabilities?.libreoffice} />
          <span
            className={
              "rounded border px-1.5 py-0.5 text-[9px] font-medium " +
              (fontToolsReady
                ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
                : "border-white/[0.08] bg-white/[0.03] text-zinc-500")
            }
          >
            fontTools {detectingCaps ? "checking..." : fontToolsReady ? "ready" : "missing"}
          </span>
        </div>
      </div>

      {/* File dropzone */}
      <div
        onDragOver={handleDragOver}
        onDragLeave={handleDragLeave}
        onDrop={handleDrop}
        className={`panel relative overflow-hidden transition-all duration-200 ${
          isDragOver
            ? "border-sky-500/50 bg-sky-500/[0.05] shadow-[0_0_24px_rgba(14,165,233,0.15)] ring-1 ring-sky-500/40"
            : "hover:border-white/[0.14]"
        } p-6 text-center`}
      >
        <input
          ref={fileInputRef}
          type="file"
          accept={UNIVERSAL_FILE_EXTENSIONS.map((ext) => `.${ext}`).join(",")}
          className="hidden"
          onChange={(event) => {
            const file = event.target.files && event.target.files[0];
            if (!file) return;
            const path = (file as unknown as { path?: string }).path || file.name;
            loadPath(path);
          }}
        />

        <div className="mx-auto flex size-12 items-center justify-center rounded-xl border border-white/[0.08] bg-white/[0.03]">
          <FileText size={22} className="text-sky-300/80" />
        </div>

        <h3 className="mt-3 text-sm font-medium text-white">
          {selectedPath ? "Loaded file" : "Drop a document, data file, archive or font"}
        </h3>
        <p className="mx-auto mt-1 max-w-lg break-all text-xs leading-relaxed text-zinc-500">
          {selectedPath
            ? selectedPath
            : "Supports Markdown, Office, PDF, CSV, JSON, YAML, XLSX, SQLite, ZIP, TAR, 7Z, TTF, OTF, WOFF and WOFF2."}
        </p>
        {selectedPath && !meta && (
          <p className="mt-2 text-[11px] text-rose-300">
            This file type is not part of the Documents, Data, Archives or Fonts families.
          </p>
        )}

        <div className="mt-4 flex flex-wrap items-center justify-center gap-2.5">
          <button
            type="button"
            onClick={() => void handleBrowse()}
            className="subtle-button flex items-center gap-2 px-3.5 py-1.5 text-xs font-medium"
          >
            <FolderOpen size={13} className="text-zinc-400" />
            Browse file
          </button>
          {selectedPath && (
            <button
              type="button"
              onClick={() => {
                setSelectedPath("");
                setTargetFormat("");
                setResult(null);
                setError(null);
                onStatus("Cleared the selected file.");
              }}
              className="subtle-button px-3 py-1.5 text-xs text-zinc-400"
            >
              Clear
            </button>
          )}
        </div>
      </div>

      {/* Target format + output */}
      <div className="panel space-y-3 p-5">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-white/[0.06] pb-3">
          <div>
            <div className="mono-label">{meta ? meta.label : "Documents & Files"}</div>
            <h4 className="mt-1 text-sm font-semibold text-white">
              {meta && selectedTarget
                ? `Convert to ${formatLabel(selectedTarget)}`
                : "Choose a target format"}
            </h4>
            <p className="mt-0.5 text-[11px] text-zinc-500">
              {meta
                ? meta.description
                : "Load a file to see the formats it can convert into."}
            </p>
          </div>
          <span className="rounded-lg border border-sky-500/30 bg-sky-500/10 px-2.5 py-1 text-xs font-medium text-sky-300">
            {selectedTarget ? `.${selectedTarget}` : "Select target"}
          </span>
        </div>

        {meta ? (
          <div className="space-y-1.5">
            <div className="flex items-center gap-1.5 text-[11px] font-medium text-zinc-400">
              <Layers size={11} className="text-zinc-500" />
              Target format
            </div>
            <div className="flex flex-wrap gap-2">
              {targetOptions.map((format) => {
                const selected = format === selectedTarget;
                return (
                  <button
                    key={format}
                    type="button"
                    aria-pressed={selected}
                    data-format={format}
                    onClick={() => {
                      setTargetFormat(format);
                      setResult(null);
                      setError(null);
                      onStatus(`Target format set to ${formatLabel(format)}.`);
                    }}
                    className={
                      "rounded-xl border px-3 py-1.5 text-xs font-semibold transition-colors " +
                      (selected
                        ? "border-sky-500/50 bg-sky-500/[0.12] text-white"
                        : "border-white/[0.08] bg-white/[0.025] text-zinc-400 hover:border-white/[0.16] hover:text-zinc-200")
                    }
                  >
                    {formatLabel(format)}
                  </button>
                );
              })}
            </div>
            <p className="text-[10px] leading-relaxed text-zinc-500">
              Source format {formatLabel(sourceFormat)} is hidden from the target list.
            </p>
          </div>
        ) : (
          <p className="text-[11px] leading-relaxed text-zinc-500">
            Drop or browse a document, data file, archive or font to unlock its target formats.
          </p>
        )}

        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <div className="space-y-1.5">
            <label className="text-[11px] font-medium text-zinc-400">
              Output folder (optional)
            </label>
            <input
              type="text"
              value={outputDir}
              readOnly
              placeholder="Leave blank to write beside the source"
              className="field w-full px-3 py-1.5 text-xs font-medium"
            />
          </div>
          <div className="flex flex-wrap items-end gap-2">
            <button
              type="button"
              onClick={() => void handleChooseOutputDir()}
              className="subtle-button flex items-center gap-1.5 px-2.5 py-1.5 text-[11px]"
            >
              <FolderOpen size={11} />
              Choose output folder
            </button>
            {outputDir && (
              <button
                type="button"
                onClick={() => setOutputDir("")}
                className="subtle-button px-2.5 py-1.5 text-[11px] text-zinc-400"
              >
                Clear output
              </button>
            )}
          </div>
        </div>

        {error && (
          <div
            role="alert"
            className="flex items-center gap-3 rounded-xl border border-rose-500/30 bg-rose-500/10 p-3.5 text-xs text-rose-300"
          >
            <AlertCircle size={15} className="shrink-0 text-rose-400" />
            <span className="break-all">{error}</span>
          </div>
        )}

        <div className="flex flex-wrap items-center justify-between gap-3 border-t border-white/[0.06] pt-3">
          <div className="text-[11px] text-zinc-500">
            {meta && selectedTarget
              ? `${formatLabel(sourceFormat)} to ${formatLabel(selectedTarget)} conversion.`
              : "Choose a file and target format to convert."}
          </div>
          <button
            type="button"
            disabled={converting || !selectedPath.trim() || !meta || !selectedTarget}
            onClick={() => void handleConvert()}
            className="primary-button flex items-center gap-2 px-4 py-2 text-xs font-semibold disabled:opacity-50"
          >
            {converting ? (
              <>
                <LoaderCircle size={14} className="animate-spin" />
                Converting...
              </>
            ) : (
              <>
                <RefreshCw size={13} />
                {selectedTarget ? `Convert to ${formatLabel(selectedTarget)}` : "Convert"}
              </>
            )}
          </button>
        </div>
      </div>

      {/* Conversion outcome */}
      {result && (
        <div
          className={`animate-fade-in panel p-5 ${
            result.success
              ? "border-emerald-500/25 bg-emerald-500/[0.04]"
              : "border-rose-500/25 bg-rose-500/[0.04]"
          }`}
        >
          <div className="flex flex-wrap items-start justify-between gap-3 border-b border-white/[0.06] pb-3">
            <div className="flex items-start gap-3">
              <div
                className={`flex size-9 shrink-0 items-center justify-center rounded-xl ${
                  result.success
                    ? "bg-emerald-500/15 text-emerald-400"
                    : "bg-rose-500/15 text-rose-400"
                }`}
              >
                {result.success ? <CheckCircle2 size={18} /> : <AlertTriangle size={18} />}
              </div>
              <div>
                <h4 className="text-sm font-semibold text-white">
                  {result.success ? "File converted" : "Conversion did not complete"}
                </h4>
                <p className="mt-0.5 text-xs text-zinc-400">
                  {formatLabel(result.sourceFormat || sourceFormat)} to{" "}
                  {formatLabel(result.targetFormat || selectedTarget)}
                  {" · "}
                  {formatBytes(result.outputSizeBytes)}
                  {result.family ? ` · ${familyLabel(result.family)}` : ""}
                </p>
              </div>
            </div>
            <span className="rounded-lg border border-sky-500/30 bg-sky-500/10 px-2.5 py-1 text-xs font-medium text-sky-300">
              {result.backend || "universal"}
            </span>
          </div>

          {result.success && (
            <>
              <div className="mt-3 rounded-xl border border-white/[0.06] bg-black/20 p-3.5">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-xs font-semibold text-white">
                    .{result.targetFormat || selectedTarget} output
                  </span>
                  <span className="text-xs font-semibold text-emerald-200">
                    {formatBytes(result.outputSizeBytes)}
                  </span>
                </div>
                <div className="mt-2 break-all font-mono text-[11px] text-zinc-400">
                  {result.outputPath || "Not written"}
                </div>
                <div className="mt-2 flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    disabled={!result.outputPath}
                    onClick={() => void handleOpenFile(result.outputPath)}
                    className="subtle-button flex items-center gap-1.5 px-2.5 py-1 text-[11px] text-cyan-300 hover:border-cyan-500/40 disabled:opacity-40"
                  >
                    <Play size={11} />
                    Open File
                  </button>
                  <button
                    type="button"
                    disabled={!result.outputPath}
                    onClick={() => void handleOpenFolder(result.outputPath)}
                    className="subtle-button flex items-center gap-1.5 px-2.5 py-1 text-[11px] disabled:opacity-40"
                  >
                    <FolderOpen size={11} />
                    Open Folder
                  </button>
                  <button
                    type="button"
                    disabled={!result.outputPath}
                    onClick={() => handleCopyPath(result.outputPath)}
                    className="subtle-button flex items-center gap-1.5 px-2.5 py-1 text-[11px] disabled:opacity-40"
                  >
                    {copiedPath === result.outputPath ? (
                      <Check size={11} className="text-emerald-400" />
                    ) : (
                      <Copy size={11} />
                    )}
                    {copiedPath === result.outputPath ? "Copied" : "Copy Path"}
                  </button>
                </div>
              </div>

              <div className="mt-3 grid grid-cols-2 gap-2.5 sm:grid-cols-3">
                <div className="rounded-xl border border-white/[0.06] bg-black/20 p-3">
                  <div className="text-[11px] text-zinc-500">Backend</div>
                  <div className="mt-1 text-sm font-semibold text-white">
                    {result.backend || "universal"}
                  </div>
                </div>
                <div className="rounded-xl border border-white/[0.06] bg-black/20 p-3">
                  <div className="text-[11px] text-zinc-500">Output size</div>
                  <div className="mt-1 text-sm font-semibold text-white">
                    {formatBytes(result.outputSizeBytes)}
                  </div>
                </div>
                <div className="rounded-xl border border-white/[0.06] bg-black/20 p-3">
                  <div className="text-[11px] text-zinc-500">Family</div>
                  <div className="mt-1 text-sm font-semibold text-white">
                    {familyLabel(result.family || family || "")}
                  </div>
                </div>
              </div>
            </>
          )}

          {result.error && (
            <div
              role="alert"
              className="mt-3 flex items-center gap-2 rounded-xl border border-rose-500/30 bg-rose-500/10 p-3 text-[11px] text-rose-300"
            >
              <AlertCircle size={13} className="shrink-0 text-rose-400" />
              <span className="break-all">{result.error}</span>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
