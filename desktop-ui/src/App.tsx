import { Suspense, lazy, useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { AlertCircle, Bug, CheckCircle2, Clock, FolderOpen, GripVertical, HardDrive, Play, RotateCcw, X } from "lucide-react";
import { bridge, type AccessStatus, type ConversionHistoryItem, type ConverterEvent, type ConverterSettings, type FetchedMedia, type RuntimeInfo, type UpdateCheckResult } from "./bridge";
import { Sidebar, type ViewKey } from "./components/Sidebar";
import { Topbar } from "./components/Topbar";
import { ConverterView } from "./components/ConverterView";
import { ConsoleView } from "./components/ConsoleView";
const LibraryView = lazy(() => import("./components/LibraryView").then((m) => ({ default: m.LibraryView })));
const HardwarePipelineView = lazy(() => import("./components/HardwarePipelineView").then((m) => ({ default: m.HardwarePipelineView })));
const SettingsView = lazy(() => import("./components/SettingsView").then((m) => ({ default: m.SettingsView })));
const FetchedMediaView = lazy(() => import("./components/FetchedMediaView").then((m) => ({ default: m.FetchedMediaView })));
import { UpdatePromptHeader, hasAnyUpdateAvailable } from "./components/UpdatePromptHeader";
import type { BugReportDraft } from "./components/BugReportModal";
const UpdateChangesModal = lazy(() =>
  import("./components/UpdateChangesModal").then((m) => ({ default: m.UpdateChangesModal })),
);
const BugReportModal = lazy(() =>
  import("./components/BugReportModal").then((m) => ({ default: m.BugReportModal })),
);
import { detectCategoryFromPath, findPresetName, formatBytes, formatElapsedMs } from "./options";
import { appendOrCollapseProgressEvent, extractYouTubeUrlFromThumbnail } from "./components/inprogress/parser";
import { clearAppearanceStorage, dataUrlToObjectUrl, hexToRgba, isColorLight, loadAppearanceFromStorage, renderBlurredWallpaperUrl, saveAppearanceToStorage } from "./utils/appearanceStorage";
import { baseName, cleanPath, pathKey } from "./utils/paths";

const defaultSettings: ConverterSettings = {
  outputDir: "converted",
  fetchedDir: "fetched",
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
  reconstructFrequencyLoss: false,
  retries: 2,
  startTime: "",
  endTime: "",
  allowStoryExtraction: false,
  archivalFallback: false,
  playlistMode: "linear",
  concurrency: 1,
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

const HISTORY_STORAGE_KEY = "janeconverter.conversionHistory";
const LEGACY_HISTORY_STORAGE_KEY = "janecoverter.conversionHistory";
const TIMINGS_STORAGE_KEY = "janeconverter.conversionTimings";
const LEGACY_TIMINGS_STORAGE_KEY = "janecoverter.conversionTimings";
const MAX_LOG_EVENTS = 2000;
const MAX_TIMING_ENTRIES = 500;
const MAX_ACCESS_DIAGNOSTIC_IDS = 2000;
const PROGRESS_BATCH_MS = 80;

function isSameAccessStatus(a: AccessStatus, b: AccessStatus): boolean {
  return (
    a.active === b.active &&
    a.link === b.link &&
    a.browser === b.browser &&
    a.source === b.source &&
    a.bridgeConnected === b.bridgeConnected &&
    a.captureCount === b.captureCount
  );
}

function extensionFromPath(rawPath: string): string {
  const name = baseName(rawPath);
  const dot = name.lastIndexOf(".");
  if (dot <= 0 || dot === name.length - 1) return "";
  return name.slice(dot + 1).toUpperCase();
}

function extractExportedPathFromMessage(message: string): string | null {
  for (const prefix of ["DONE! Exported:", "Export Directory:", "Target Directory:"]) {
    const idx = message.indexOf(prefix);
    if (idx >= 0) {
      const value = cleanPath(message.slice(idx + prefix.length));
      if (value) return value;
    }
  }
  return null;
}

function detectFallbackNote(logs: string[], forcedVideoFallback: boolean, forcedAudioFallback: boolean = false): string | null {
  for (let i = logs.length - 1; i >= 0; i -= 1) {
    const line = logs[i];
    if (/Normalization mode: dynamic/i.test(line)) return "FFmpeg used dynamic loudness normalization to meet the requested targets.";
    if (/Normalization mode: unconfirmed/i.test(line)) return "Loudness normalization was applied; FFmpeg did not confirm whether the processing was linear or dynamic.";
    const pngMatch = line.match(/Recovered from\s+([^\s]+)\s+as\s+([^\s]+)\s+using\s+(.+?)\.?$/i);
    if (pngMatch) {
      return `Forced fallback to ${pngMatch[2].toUpperCase()} (${pngMatch[3]}) after source format recovery.`;
    }
    const recoveryMatch = line.match(/Conversion complete using\s+(.+?)\s+after bounded recovery\.?$/i);
    const rerouteMatch = line.match(/Adaptive Preset Reroute:\s+(.+?)(?:\.\.\.|\.?$)/i);
    if (rerouteMatch) return `Adaptive preset reroute: ${rerouteMatch[1]}.`;
    const audioRerouteMatch = line.match(/Adaptive Audio Reroute:\s+(.+?)(?:\.\.\.|\.?$)/i);
    if (audioRerouteMatch) return `Adaptive audio reroute: ${audioRerouteMatch[1]}.`;
    if (recoveryMatch) {
      return `Forced fallback to ${recoveryMatch[1]} to complete conversion.`;
    }
  }
  if (forcedAudioFallback) {
    return "Forced fallback from Video to Audio preset because the source contained only audio media.";
  }
  if (forcedVideoFallback) {
    return "Forced fallback from Image to Video preset because the post contained video media.";
  }
  return null;
}

function describeOutputFormatAndQuality(
  effectiveSettings: ConverterSettings,
  exportPath: string,
  fallbackNote: string | null,
): { formatLabel: string; qualityLabel: string } {
  const ext = extensionFromPath(exportPath);
  if (effectiveSettings.format === "source") {
    if (fallbackNote && /fallback to PNG/i.test(fallbackNote)) {
      return { formatLabel: "PNG (Fallback)", qualityLabel: "Lossless Image Fallback" };
    }
    return {
      formatLabel: ext ? `${ext} (Source)` : "SOURCE",
      qualityLabel: "Source Quality",
    };
  }
  const formatLabel = (ext || effectiveSettings.format || "MEDIA").toUpperCase();
  if (effectiveSettings.category === "Image") {
    const qualityLabel = formatLabel === "PNG" ? "Lossless" : `${effectiveSettings.bitrate.toUpperCase()} Quality`;
    return { formatLabel, qualityLabel };
  }
  if (effectiveSettings.category === "Video") {
    const res = effectiveSettings.resolution === "original" ? "Original Res" : effectiveSettings.resolution.toUpperCase();
    const vBitrate = effectiveSettings.bitrate === "original" ? "Original Quality" : effectiveSettings.bitrate.toUpperCase();
    const aBitrate = effectiveSettings.audioBitrate && effectiveSettings.audioBitrate !== "original" ? ` • ${effectiveSettings.audioBitrate}` : "";
    return { formatLabel, qualityLabel: `${vBitrate} • ${res}${aBitrate}` };
  }
  const khz =
    effectiveSettings.sampleRate === 0
      ? "Original SR"
      : `${(effectiveSettings.sampleRate / 1000).toFixed(1).replace(/\.0$/, "")}kHz`;
  return { formatLabel, qualityLabel: `${effectiveSettings.bitrate} • ${khz}` };
}

interface ActiveJobContext {
  startedAtMs: number;
  source: string;
  effectiveSettings: ConverterSettings;
  presetName: string;
  forcedVideoFallback: boolean;
  forcedAudioFallback?: boolean;
  logs: string[];
  exportedPath: string;
}

interface SuccessPromptState {
  fileName: string;
  formatLabel: string;
  qualityLabel: string;
  exportPath: string;
  elapsedMs: number;
  fallbackNote: string | null;
  fileSizeBytes?: number;
  status?: "succeeded" | "partial";
}

export default function App() {
  const [activeView, setActiveView] = useState<ViewKey>("converter");
  const activeViewRef = useRef<ViewKey>("converter");
  activeViewRef.current = activeView;
  const [runtime, setRuntime] = useState<RuntimeInfo | null>(null);
  const [settings, setSettings] = useState<ConverterSettings>(defaultSettings);
  const settingsRef = useRef<ConverterSettings>(defaultSettings);
  settingsRef.current = settings;
  const settingsLoadedRef = useRef(false);
  const pendingSettingsPatchRef = useRef<Partial<ConverterSettings> | null>(null);
  const settingsSaveInFlightRef = useRef(false);
  const queuedSettingsSaveRef = useRef<ConverterSettings | null>(null);
  const mountedRef = useRef(true);
  const [events, setEvents] = useState<ConverterEvent[]>([]);
  const [rawEvents, setRawEvents] = useState<ConverterEvent[]>([]);
  const rawEventsRef = useRef<ConverterEvent[]>([]);
  const [access, setAccess] = useState<AccessStatus>({ active: false, link: "", browser: "", source: null, bridgeConnected: false });
  const [selectedCapture, setSelectedCapture] = useState<FetchedMedia | null>(null);
  const [jobId, setJobId] = useState("");
  const [paused, setPaused] = useState(false);
  const [captureBusy, setCaptureBusy] = useState(false);
  const [isStartingConversion, setIsStartingConversion] = useState(false);
  const captureBusyRef = useRef(false);
  const cancelCaptureRef = useRef<(() => Promise<void>) | null>(null);
  const activeJobRef = useRef("");
  const activeJobSuggestLosslessRef = useRef(false);
  const activeJobContextRef = useRef<ActiveJobContext | null>(null);
  const lastJobContextRef = useRef<ActiveJobContext | null>(null);
  const [failure, setFailure] = useState<{
    title: string;
    message: string;
    suggestLossless: boolean;
    elapsedMs?: number;
    action?: "converter" | "settings";
  } | null>(null);
  const [success, setSuccess] = useState<SuccessPromptState | null>(null);
  const failureCloseRef = useRef<HTMLButtonElement>(null);
  const successCloseRef = useRef<HTMLButtonElement>(null);
  const accessDiagnosticIds = useRef(new Set<number>());
  const [progress, setProgress] = useState(0);
  const [status, setStatus] = useState("Ready. Paste a link or choose a file to begin.");
  const [history, setHistory] = useState<ConversionHistoryItem[]>(() => {
    if (typeof window === "undefined") return [];
    try {
      const raw = window.localStorage.getItem(HISTORY_STORAGE_KEY) ?? window.localStorage.getItem(LEGACY_HISTORY_STORAGE_KEY);
      if (!raw) return [];
      const parsed = JSON.parse(raw);
      return Array.isArray(parsed) ? parsed.filter((item) => item && typeof item.id === "string" && typeof item.timestamp === "string" && typeof item.source === "string" && typeof item.fileName === "string" && typeof item.exportPath === "string" && typeof item.presetName === "string" && typeof item.formatLabel === "string" && typeof item.qualityLabel === "string" && Number.isInteger(item.elapsedMs) && item.elapsedMs >= 0 && ["succeeded", "failed", "partial"].includes(item.status)) : [];
    } catch {
      return [];
    }
  });
  const [conversionTimings, setConversionTimings] = useState<Record<string, number>>(() => {
    if (typeof window === "undefined") return {};
    try {
      const raw = window.localStorage.getItem(TIMINGS_STORAGE_KEY) ?? window.localStorage.getItem(LEGACY_TIMINGS_STORAGE_KEY);
      if (!raw) return {};
      const parsed = JSON.parse(raw);
      return parsed && typeof parsed === "object" ? (parsed as Record<string, number>) : {};
    } catch {
      return {};
    }
  });
  const readStoredAppearance = (key: string): string | null => {
    if (typeof window === "undefined") return null;
    try {
      return window.localStorage.getItem(`janeconverter.${key}`) ?? window.localStorage.getItem(`janecoverter.${key}`);
    } catch {
      return null;
    }
  };

  const readStoredInt = (key: string, fallback: number): number => {
    const raw = readStoredAppearance(key);
    if (raw === null) return fallback;
    const val = parseInt(raw, 10);
    return isNaN(val) ? fallback : Math.min(100, Math.max(0, val));
  };

  const [theme, setTheme] = useState<"dark" | "light">(() =>
    (readStoredAppearance("theme") as "light" | null) ?? "dark",
  );
  const [accentColor, setAccentColor] = useState<string>(() => readStoredAppearance("accentColor") ?? "#c52b68");
  const [bgColor, setBgColor] = useState<string>(() => readStoredAppearance("bgColor") ?? "#02000a");
  const [bgMode, setBgMode] = useState<"color" | "wallpaper" | "transparent">(() => {
    const stored = readStoredAppearance("bgMode");
    return stored === "color" || stored === "wallpaper" || stored === "transparent" ? stored : "color";
  });
  const [wallpaper, setWallpaper] = useState<string>(() => readStoredAppearance("wallpaper") || "");
  const [wallpaperBlur, setWallpaperBlur] = useState<number>(() => readStoredInt("wallpaperBlur", 20));
  const [wallpaperMaskColor, setWallpaperMaskColor] = useState<string>(() => readStoredAppearance("wallpaperMaskColor") ?? "#000000");
  const [wallpaperMaskOpacity, setWallpaperMaskOpacity] = useState<number>(() => readStoredInt("wallpaperMaskOpacity", 50));
  const [reducedBlur, setReducedBlur] = useState<boolean>(() => readStoredAppearance("reducedBlur") === "true");
  const [sidebarColor, setSidebarColor] = useState<string>(() => readStoredAppearance("sidebarColor") || "#05040d");
  const [sidebarOpacity, setSidebarOpacity] = useState<number>(() =>
    readStoredInt("sidebarOpacity", 45),
  );
  const [transparentColor, setTransparentColor] = useState<string>(() => readStoredAppearance("transparentColor") ?? "#02000a");
  const [transparentOpacity, setTransparentOpacity] = useState<number>(() => readStoredInt("transparentOpacity", 60));

  const appearanceHydratedRef = useRef(false);
  const [wallpaperSource, setWallpaperSource] = useState<{ source: string; url: string } | null>(null);
  const [wallpaperBaked, setWallpaperBaked] = useState<{ source: string; blurPct: number; url: string } | null>(null);

  const appendRawEvents = useCallback((incoming: ConverterEvent[]) => {
    if (!incoming.length) return;
    const next = [...rawEventsRef.current, ...incoming].slice(-MAX_LOG_EVENTS);
    rawEventsRef.current = next;
    if (activeViewRef.current === "console") {
      setRawEvents(next);
    }
  }, []);

  useLayoutEffect(() => {
    if (activeView === "console") {
      setRawEvents([...rawEventsRef.current]);
    } else {
      setRawEvents((prev) => (prev.length === 0 ? prev : []));
    }
  }, [activeView]);

  useEffect(() => {
    const syncVisibility = () => {
      document.documentElement.dataset.windowHidden = document.hidden ? "true" : "false";
    };
    syncVisibility();
    document.addEventListener("visibilitychange", syncVisibility);
    return () => {
      document.removeEventListener("visibilitychange", syncVisibility);
    };
  }, []);

  useEffect(() => {
    let mounted = true;
    void loadAppearanceFromStorage().then((saved) => {
      if (!mounted || !saved) return;
      if (saved.wallpaper) setWallpaper(saved.wallpaper);
      if (saved.bgMode === "color" || saved.bgMode === "wallpaper" || saved.bgMode === "transparent") setBgMode(saved.bgMode);
      if (saved.wallpaperBlur !== undefined) setWallpaperBlur(saved.wallpaperBlur);
      if (saved.wallpaperMaskColor) setWallpaperMaskColor(saved.wallpaperMaskColor);
      if (saved.wallpaperMaskOpacity !== undefined) setWallpaperMaskOpacity(saved.wallpaperMaskOpacity);
      if (saved.sidebarColor) setSidebarColor(saved.sidebarColor);
      if (saved.sidebarOpacity !== undefined) setSidebarOpacity(saved.sidebarOpacity);
      if (saved.transparentColor) setTransparentColor(saved.transparentColor);
      if (saved.transparentOpacity !== undefined) setTransparentOpacity(Math.min(100, Math.max(0, saved.transparentOpacity)));
      if (saved.accentColor) setAccentColor(saved.accentColor);
      if (saved.bgColor) setBgColor(saved.bgColor);
      if (saved.theme) setTheme(saved.theme);
      if (saved.reducedBlur !== undefined) setReducedBlur(Boolean(saved.reducedBlur));
    }).finally(() => {
      appearanceHydratedRef.current = true;
    });
    return () => {
      mounted = false;
    };
  }, []);

  useLayoutEffect(() => {
    if (bgMode !== "wallpaper" || !wallpaper) {
      setWallpaperSource(null);
      return;
    }
    const objectUrl = dataUrlToObjectUrl(wallpaper);
    setWallpaperSource({ source: wallpaper, url: objectUrl ?? wallpaper });
    return () => {
      if (objectUrl) {
        try { URL.revokeObjectURL(objectUrl); } catch {}
      }
    };
  }, [bgMode, wallpaper]);

  useLayoutEffect(() => {
    if (bgMode !== "wallpaper" || !wallpaper || reducedBlur || wallpaperBlur <= 0) {
      setWallpaperBaked(null);
      return;
    }
    let cancelled = false;
    let createdObjectUrl: string | null = null;
    const timer = window.setTimeout(() => {
      void renderBlurredWallpaperUrl(wallpaper, wallpaperBlur).then((result) => {
        if (!result) return;
        if (cancelled) {
          if (result.isObjectUrl) {
            try { URL.revokeObjectURL(result.url); } catch {}
          }
          return;
        }
        if (result.isObjectUrl) createdObjectUrl = result.url;
        setWallpaperBaked({ source: wallpaper, blurPct: wallpaperBlur, url: result.url });
      }).catch(() => {});
    }, 120);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
      if (createdObjectUrl) {
        try { URL.revokeObjectURL(createdObjectUrl); } catch {}
      }
    };
  }, [bgMode, wallpaper, wallpaperBlur, reducedBlur]);

  const [updateResult, setUpdateResult] = useState<UpdateCheckResult | null>(null);
  const [isCheckingUpdates, setIsCheckingUpdates] = useState(false);
  const [updateDismissed, setUpdateDismissed] = useState(false);
  const [showUpdateModal, setShowUpdateModal] = useState(false);
  const [bugReportOpen, setBugReportOpen] = useState(false);
  const [bugReportDraft, setBugReportDraft] = useState<BugReportDraft | null>(null);
  const [installingUpdate, setInstallingUpdate] = useState(false);
  const [updatingEngine, setUpdatingEngine] = useState(false);
  const [deletedInProgressKeys, setDeletedInProgressKeys] = useState<Set<string>>(new Set());

  useEffect(() => {
    if (!failure) return;
    void bridge.notifyAttention();
    failureCloseRef.current?.focus();
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape") setFailure(null);
    };
    window.addEventListener("keydown", closeOnEscape);
    return () => window.removeEventListener("keydown", closeOnEscape);
  }, [failure]);

  useEffect(() => {
    if (!success) return;
    void bridge.notifyAttention();
    successCloseRef.current?.focus();
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape") setSuccess(null);
    };
    window.addEventListener("keydown", closeOnEscape);
    return () => window.removeEventListener("keydown", closeOnEscape);
  }, [success]);

  const lastTaskbarRef = useRef<{ pct?: number; status: "normal" | "paused" | "error" | "none" | "indeterminate" }>({ status: "none" });

  useEffect(() => {
    let nextPct: number | undefined = undefined;
    let nextStatus: "normal" | "paused" | "error" | "none" | "indeterminate" = "none";
    if (jobId || captureBusy || isStartingConversion) {
      nextStatus = paused ? "paused" : "normal";
      nextPct = Math.min(100, Math.max(0, Math.round(progress * 100)));
    } else if (failure) {
      nextStatus = "error";
      nextPct = 100;
    }
    if (
      lastTaskbarRef.current.pct !== nextPct ||
      lastTaskbarRef.current.status !== nextStatus
    ) {
      lastTaskbarRef.current = { pct: nextPct, status: nextStatus };
      void bridge.setTaskbarProgress(nextPct, nextStatus);
    }
  }, [jobId, captureBusy, isStartingConversion, progress, paused, failure]);

  const effectiveTheme: "dark" | "light" =
    bgMode === "wallpaper" && wallpaper
      ? isColorLight(wallpaperMaskColor) && wallpaperMaskOpacity >= 50
        ? "light"
        : "dark"
      : bgMode === "transparent"
        ? isColorLight(transparentColor) && transparentOpacity >= 50
          ? "light"
          : "dark"
        : theme;

  const appearanceSaveTimerRef = useRef<number | null>(null);

  useEffect(() => {
    const root = document.documentElement;
    root.setAttribute("data-theme", effectiveTheme);
    root.setAttribute("data-transparent", bgMode === "transparent" ? "true" : "false");
    root.setAttribute("data-bg-mode", bgMode);
    root.setAttribute("data-reduced-blur", reducedBlur ? "true" : "false");
    const clean = accentColor.replace("#", "");
    const full = clean.length === 3 ? clean.split("").map((c) => c + c).join("") : clean;
    const num = parseInt(full, 16);
    const r = isNaN(num) ? 197 : (num >> 16) & 255;
    const g = isNaN(num) ? 43 : (num >> 8) & 255;
    const b = isNaN(num) ? 104 : num & 255;

    const clamp = (v: number) => Math.min(255, Math.max(0, Math.round(v * 1.15)));
    const hoverHex = `#${clamp(r).toString(16).padStart(2, "0")}${clamp(g).toString(16).padStart(2, "0")}${clamp(b).toString(16).padStart(2, "0")}`;

    root.style.setProperty("--accent-color", accentColor);
    root.style.setProperty("--accent-hover", hoverHex);
    root.style.setProperty("--accent-glow", `rgba(${r}, ${g}, ${b}, 0.35)`);
    root.style.setProperty("--accent-subtle", `rgba(${r}, ${g}, ${b}, 0.12)`);
    root.style.setProperty("--bg-color", bgColor);

    if (!appearanceHydratedRef.current) return;
    if (appearanceSaveTimerRef.current !== null) {
      window.clearTimeout(appearanceSaveTimerRef.current);
    }
    appearanceSaveTimerRef.current = window.setTimeout(() => {
      appearanceSaveTimerRef.current = null;
      void saveAppearanceToStorage({
        theme,
        accentColor,
        bgColor,
        bgMode,
        wallpaper,
        wallpaperBlur,
        wallpaperMaskColor,
        wallpaperMaskOpacity,
        sidebarColor,
        sidebarOpacity,
        transparentColor,
        transparentOpacity,
        reducedBlur,
      });
    }, 300);
    return () => {
      if (appearanceSaveTimerRef.current !== null) {
        window.clearTimeout(appearanceSaveTimerRef.current);
        appearanceSaveTimerRef.current = null;
      }
    };
  }, [theme, accentColor, bgColor, bgMode, wallpaper, wallpaperBlur, wallpaperMaskColor, wallpaperMaskOpacity, sidebarColor, sidebarOpacity, transparentColor, transparentOpacity, reducedBlur, effectiveTheme]);

  const activeWallpaperBaked =
    bgMode === "wallpaper" &&
    Boolean(wallpaper) &&
    !reducedBlur &&
    wallpaperBlur > 0 &&
    wallpaperBaked?.source === wallpaper &&
    wallpaperBaked.blurPct === wallpaperBlur
      ? wallpaperBaked
      : null;
  const activeWallpaperSourceUrl =
    bgMode === "wallpaper" && wallpaper && wallpaperSource?.source === wallpaper ? wallpaperSource.url : wallpaper;
  const wallpaperDisplayUrl = activeWallpaperBaked ? activeWallpaperBaked.url : activeWallpaperSourceUrl;
  const wallpaperCssBlurPct = activeWallpaperBaked || reducedBlur || wallpaperBlur <= 0 ? 0 : wallpaperBlur;

  const [historyError, setHistoryError] = useState("");
  const pendingHistoryWrites = useRef<Array<() => Promise<void>>>([]);
  const writingHistory = useRef(false);
  const deletedHistoryIds = useRef<Set<string>>(new Set());
  const historyClearEpoch = useRef(0);
  function queueHistory(action: () => Promise<void>) {
    pendingHistoryWrites.current.push(action);
    void flushHistory();
  }
  async function flushHistory() {
    if (writingHistory.current) return;
    writingHistory.current = true;
    try {
      while (pendingHistoryWrites.current.length) {
        try {
          await pendingHistoryWrites.current[0]();
          pendingHistoryWrites.current.shift();
        } catch (error) {
          setHistoryError(`History could not be saved: ${String(error)}. Your media is still available.`);
          break;
        }
      }
    } finally { writingHistory.current = false; }
  }
  useEffect(() => {
    queueHistory(async () => {
      const result = await bridge.conversionHistory(history);
      setHistory(result.history);
      setHistoryError(result.warning || "");
      try {
        window.localStorage.removeItem(HISTORY_STORAGE_KEY);
        window.localStorage.removeItem(LEGACY_HISTORY_STORAGE_KEY);
      } catch { setHistoryError("History was saved, but the legacy browser cache could not be cleared."); }
    });
  }, []);
  function recordHistoryEntry(entry: ConversionHistoryItem) {
    queueHistory(async () => {
      const result = await bridge.conversionHistory([], entry);
      setHistory(result.history);
      if (result.warning) setHistoryError(result.warning);
    });
  }

  function recordTimingForPath(rawPath: string, elapsedMs: number) {
    const key = pathKey(rawPath);
    if (!key) return;
    setConversionTimings((current) => {
      const entries = Object.entries(current).filter(([k]) => k !== key);
      entries.push([key, elapsedMs]);
      const capped = entries.length > MAX_TIMING_ENTRIES
        ? entries.slice(-MAX_TIMING_ENTRIES)
        : entries;
      const next = Object.fromEntries(capped);
      try {
        window.localStorage.setItem(TIMINGS_STORAGE_KEY, JSON.stringify(next));
      } catch {}
      return next;
    });
  }

  function handleRemoveHistoryItem(id: string) {
    deletedHistoryIds.current.add(id);
    queueHistory(async () => {
      const result = await bridge.conversionHistory([], undefined, id);
      setHistory(result.history);
    });
  }
  function handleClearHistory() {
    historyClearEpoch.current += 1;
    deletedHistoryIds.current.clear();
    queueHistory(async () => {
      const result = await bridge.conversionHistory([], undefined, undefined, true);
      await bridge.clearConversionTimings();
      setHistory(result.history);
      setConversionTimings({});
      window.localStorage.removeItem(TIMINGS_STORAGE_KEY);
      window.localStorage.removeItem(LEGACY_TIMINGS_STORAGE_KEY);
      statusMessage("Cleared conversion history and timings.");
    });
  }

  function handleAccentChange(color: string) {
    setAccentColor(color);
  }

  function handleBgChange(color: string) {
    setBgColor(color);
    if (!/^#?(?:[0-9a-f]{3}|[0-9a-f]{6})$/i.test(color.trim())) return;
    const isLight = isColorLight(color);
    if (isLight && theme !== "light") {
      setTheme("light");
    } else if (!isLight && theme !== "dark") {
      setTheme("dark");
    }
  }

  function handleResetAppearance() {
    setTheme("dark");
    setAccentColor("#c52b68");
    setBgColor("#02000a");
    setBgMode("color");
    setWallpaper("");
    setWallpaperBlur(20);
    setWallpaperMaskColor("#000000");
    setWallpaperMaskOpacity(50);
    setSidebarColor("#05040d");
    setSidebarOpacity(45);
    setTransparentColor("#02000a");
    setTransparentOpacity(60);
    setReducedBlur(false);
    void clearAppearanceStorage();
    statusMessage("Appearance settings reset to default.");
  }

  function handleSaveAppearance() {
    if (appearanceSaveTimerRef.current !== null) {
      window.clearTimeout(appearanceSaveTimerRef.current);
      appearanceSaveTimerRef.current = null;
    }
    void saveAppearanceToStorage({
      theme,
      accentColor,
      bgColor,
      bgMode,
      wallpaper,
      wallpaperBlur,
      wallpaperMaskColor,
      wallpaperMaskOpacity,
      sidebarColor,
      sidebarOpacity,
      transparentColor,
      transparentOpacity,
      reducedBlur,
    });
    statusMessage("Appearance settings saved.");
  }

  function enqueueSettingsSave(snapshot: ConverterSettings) {
    if (settingsSaveInFlightRef.current) {
      queuedSettingsSaveRef.current = snapshot;
      return;
    }
    settingsSaveInFlightRef.current = true;
    void (async () => {
      let next: ConverterSettings | null = snapshot;
      try {
        while (next) {
          try {
            await bridge.settingsSave(next);
          } catch (error) {
            if (mountedRef.current) {
              errorMessage(error instanceof Error ? error.message : String(error));
            }
          }
          next = queuedSettingsSaveRef.current;
          queuedSettingsSaveRef.current = null;
        }
      } finally {
        settingsSaveInFlightRef.current = false;
      }
    })();
  }

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  useEffect(() => {
    let mounted = true;
    void bridge.settingsGet().then((nextSettings) => {
      if (!mounted) return;
      settingsLoadedRef.current = true;
      const pendingPatch = pendingSettingsPatchRef.current;
      pendingSettingsPatchRef.current = null;
      const merged = pendingPatch ? { ...nextSettings, ...pendingPatch } : nextSettings;
      settingsRef.current = merged;
      setSettings(merged);
      if (pendingPatch) {
        enqueueSettingsSave(merged);
      }
    }).catch((error) => {
      if (mounted) errorMessage(error instanceof Error ? error.message : String(error));
    });
    void bridge.runtimeInfo().then((nextRuntime) => {
      if (mounted) setRuntime(nextRuntime);
    }).catch((error) => {
      if (mounted) errorMessage(error instanceof Error ? error.message : String(error));
    });
    void bridge.accessStatus().then((nextAccess) => {
      if (mounted) setAccess(nextAccess);
    }).catch((error) => {
      if (mounted) errorMessage(error instanceof Error ? error.message : String(error));
    });
    let cleanup: (() => void) | undefined;
    let pendingProgressEvents: ConverterEvent[] = [];
    let progressFlushTimer: number | null = null;

    const applySingleEvent = (event: ConverterEvent) => {
      if (event.kind === "started" && !activeJobRef.current) {
        activeJobRef.current = event.jobId;
        setJobId(event.jobId);
        if (!activeJobContextRef.current) {
          activeJobContextRef.current = {
            startedAtMs: Date.now(),
            source: "Media source",
            effectiveSettings: settingsRef.current,
            presetName: findPresetName(settingsRef.current),
            forcedVideoFallback: false,
            logs: [],
            exportedPath: "",
          };
          lastJobContextRef.current = activeJobContextRef.current;
        }
      }
      if (event.jobId === "capture" && captureBusyRef.current) {
        if (event.progress !== undefined) setProgress(event.progress);
        if (event.message) setStatus(event.message);
      }
      if (event.jobId && event.jobId === activeJobRef.current) {
        if (event.progress !== undefined) setProgress(event.progress);
        setStatus(event.message);
        const ctx = activeJobContextRef.current;
        if (ctx) {
          if (event.message) {
            if (ctx.logs.length >= 500) ctx.logs.shift();
            ctx.logs.push(event.message);
          }
          const parsedPath = (event.output && cleanPath(event.output)) || extractExportedPathFromMessage(event.message);
          if (parsedPath) {
            ctx.exportedPath = parsedPath;
          }
        }
        if (event.kind === "finished" || event.kind === "partial") {
          const isPartial = event.kind === "partial";
          const effective = ctx?.effectiveSettings ?? settingsRef.current;
          const elapsedMs = Math.max(1, Date.now() - (ctx?.startedAtMs ?? Date.now()));
          const exportPath = cleanPath(
            event.output || extractExportedPathFromMessage(event.message) || ctx?.exportedPath || effective.outputDir,
          );
          const fallbackNote = isPartial
            ? event.message || "Partial conversion: some media items failed to convert."
            : detectFallbackNote(ctx?.logs ?? [], ctx?.forcedVideoFallback ?? false, ctx?.forcedAudioFallback ?? false);
          const { formatLabel, qualityLabel } = describeOutputFormatAndQuality(effective, exportPath, fallbackNote);
          const fileName = baseName(exportPath) || baseName(ctx?.source || "") || "Converted media";
          setFailure(null);
          setSettings((current) =>
            current.startTime || current.endTime
              ? { ...current, startTime: "", endTime: "" }
              : current,
          );
          const historyId = `${event.jobId}-${Date.now()}`;
          const historyItem: ConversionHistoryItem = {
            id: historyId,
            timestamp: new Date().toISOString(),
            source: ctx?.source || fileName,
            fileName,
            exportPath,
            presetName: ctx?.presetName || findPresetName(effective),
            formatLabel,
            qualityLabel,
            elapsedMs,
            status: isPartial ? "partial" : "succeeded",
            fallbackNote,
            errorMessage: isPartial ? event.message : undefined,
          };
          if (!captureBusyRef.current) {
            setSuccess({
              fileName,
              formatLabel,
              qualityLabel,
              exportPath,
              elapsedMs,
              fallbackNote,
              status: isPartial ? "partial" : "succeeded",
            });
          }
          const clearEpochAtStart = historyClearEpoch.current;
          recordTimingForPath(exportPath, elapsedMs);
          recordHistoryEntry(historyItem);
          void bridge.pathSize(exportPath).then((totalBytes) => {
            if (totalBytes > 0) {
              setSuccess((current) =>
                current && current.exportPath === exportPath
                  ? { ...current, fileSizeBytes: totalBytes }
                  : current,
              );
              if (
                historyClearEpoch.current === clearEpochAtStart &&
                !deletedHistoryIds.current.has(historyId)
              ) {
                recordHistoryEntry({ ...historyItem, totalBytes });
              }
            }
          }).catch(() => {});
        }
        if (event.kind === "failed") {
          const effective = ctx?.effectiveSettings ?? settingsRef.current;
          const elapsedMs = Math.max(1, Date.now() - (ctx?.startedAtMs ?? Date.now()));
          const fallbackNote = detectFallbackNote(ctx?.logs ?? [], ctx?.forcedVideoFallback ?? false, ctx?.forcedAudioFallback ?? false);
          const { formatLabel, qualityLabel } = describeOutputFormatAndQuality(effective, ctx?.exportedPath || "", fallbackNote);
          setSuccess(null);
          if (!captureBusyRef.current) {
            setFailure({
              title: "Conversion failed",
              message: event.message,
              suggestLossless: activeJobSuggestLosslessRef.current,
              elapsedMs,
            });
          }
          recordHistoryEntry({
            id: `${event.jobId}-${Date.now()}`,
            timestamp: new Date().toISOString(),
            source: ctx?.source || "Media source",
            fileName: baseName(ctx?.source || "") || "Failed conversion",
            exportPath: ctx?.exportedPath || effective.outputDir,
            presetName: ctx?.presetName || findPresetName(effective),
            formatLabel,
            qualityLabel,
            elapsedMs,
            status: "failed",
            fallbackNote,
            errorMessage: event.message,
          });
        }
        if (event.kind === "finished" || event.kind === "partial" || event.kind === "failed" || event.kind === "cancelled") {
          activeJobRef.current = "";
          activeJobSuggestLosslessRef.current = false;
          activeJobContextRef.current = null;
          setJobId("");
          setPaused(false);
        }
      }
    };

    const flushPendingProgress = () => {
      if (progressFlushTimer !== null) {
        window.clearTimeout(progressFlushTimer);
        progressFlushTimer = null;
      }
      if (!pendingProgressEvents.length || !mounted) return;
      const batch = pendingProgressEvents;
      pendingProgressEvents = [];
      setEvents((current) => {
        let next = current;
        for (const evt of batch) {
          next = appendOrCollapseProgressEvent(next, evt, MAX_LOG_EVENTS);
        }
        return next;
      });
      appendRawEvents(batch);
      const lastEvt = batch[batch.length - 1];
      let latestCaptureEvt: ConverterEvent | null = null;
      let latestActiveEvt: ConverterEvent | null = null;
      for (const evt of batch) {
        if (evt.jobId === "capture" && captureBusyRef.current) latestCaptureEvt = evt;
        if (evt.jobId && evt.jobId === activeJobRef.current) {
          latestActiveEvt = evt;
          const ctx = activeJobContextRef.current;
          if (ctx && evt.message) {
            if (ctx.logs.length >= 500) ctx.logs.shift();
            ctx.logs.push(evt.message);
          }
          if (ctx) {
            const parsedPath = (evt.output && cleanPath(evt.output)) || extractExportedPathFromMessage(evt.message);
            if (parsedPath) ctx.exportedPath = parsedPath;
          }
        }
      }
      if (latestCaptureEvt) {
        if (latestCaptureEvt.progress !== undefined) setProgress(latestCaptureEvt.progress);
        if (latestCaptureEvt.message) setStatus(latestCaptureEvt.message);
      }
      if (latestActiveEvt) {
        if (latestActiveEvt.progress !== undefined) setProgress(latestActiveEvt.progress);
        if (latestActiveEvt.message) setStatus(latestActiveEvt.message);
      } else if (lastEvt.kind !== "progress") {
        applySingleEvent(lastEvt);
      }
    };

    void bridge.subscribe((event) => {
      if (!mounted) return;
      if (event.kind === "progress") {
        pendingProgressEvents.push(event);
        if (progressFlushTimer === null) {
          progressFlushTimer = window.setTimeout(flushPendingProgress, PROGRESS_BATCH_MS);
        }
        return;
      }
      if (pendingProgressEvents.length > 0) {
        flushPendingProgress();
      }
      setEvents((current) => appendOrCollapseProgressEvent(current, event, MAX_LOG_EVENTS));
      appendRawEvents([event]);
      applySingleEvent(event);
    }).then((unlisten) => {
      if (!mounted) {
        unlisten();
      } else {
        cleanup = unlisten;
      }
    });
    return () => {
      mounted = false;
      if (progressFlushTimer !== null) {
        window.clearTimeout(progressFlushTimer);
        progressFlushTimer = null;
      }
      pendingProgressEvents = [];
      cleanup?.();
    };
  }, [appendRawEvents]);

  useEffect(() => {
    if (!access.active) return;
    let refreshInFlight = false;
    const refreshAccess = async () => {
      if (document.hidden || refreshInFlight) return;
      refreshInFlight = true;
      try {
        const [nextAccess, diagnostics] = await Promise.all([bridge.accessStatus(), bridge.accessDiagnostics()]);
        setAccess((current) => (isSameAccessStatus(current, nextAccess) ? current : nextAccess));
        const unseen = diagnostics.filter((entry) => !accessDiagnosticIds.current.has(entry.id));
        if (!unseen.length) return;
        for (const entry of unseen) {
          accessDiagnosticIds.current.add(entry.id);
        }
        while (accessDiagnosticIds.current.size > MAX_ACCESS_DIAGNOSTIC_IDS) {
          const oldest = accessDiagnosticIds.current.values().next().value;
          if (oldest === undefined) break;
          accessDiagnosticIds.current.delete(oldest);
        }
        const unseenEvents: ConverterEvent[] = unseen.map((entry) => ({
          jobId: "browser-session",
          kind: "status" as const,
          message: entry.message,
        }));
        setEvents((current) => [...current, ...unseenEvents].slice(-MAX_LOG_EVENTS));
        appendRawEvents(unseenEvents);
      } catch (error) {
        statusMessage(error instanceof Error ? error.message : String(error));
      } finally {
        refreshInFlight = false;
      }
    };
    const onVisibilityChange = () => {
      if (!document.hidden) void refreshAccess();
    };
    void refreshAccess();
    const timer = window.setInterval(() => {
      if (!document.hidden) void refreshAccess();
    }, 1500);
    document.addEventListener("visibilitychange", onVisibilityChange);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisibilityChange);
    };
  }, [access.active, appendRawEvents]);

  useEffect(() => {
    let mounted = true;
    setIsCheckingUpdates(true);
    const timer = window.setTimeout(() => {
      void bridge.checkUpdates().then((result) => {
        if (!mounted) return;
        setUpdateResult(result);
        const hasUp = hasAnyUpdateAvailable(result);
        if (hasUp) {
          setUpdateDismissed(false);
        }
        const message = result.message;
        if (!/update available|check unavailable/i.test(message)) return;
        setStatus(message);
        const updateEvent: ConverterEvent = { jobId: "ui", kind: "status", message };
        setEvents((current) => [...current.slice(-(MAX_LOG_EVENTS - 1)), updateEvent]);
        appendRawEvents([updateEvent]);
      }).catch(() => {
        // Startup checks stay quiet when the machine is offline. The Settings
        // view remains available for an explicit retry and full status text.
      }).finally(() => {
        if (mounted) setIsCheckingUpdates(false);
      });
    }, 1200);
    return () => { mounted = false; window.clearTimeout(timer); };
  }, [appendRawEvents]);

  const statusMessage = useCallback((message: string) => {
    setStatus(message);
    const statusEvent: ConverterEvent = { jobId: "ui", kind: "status", message };
    setEvents((current) => [...current.slice(-(MAX_LOG_EVENTS - 1)), statusEvent]);
    appendRawEvents([statusEvent]);
  }, [appendRawEvents]);

  const errorMessage = useCallback((message: string, action?: "converter" | "settings") => {
    statusMessage(message);
    setFailure({ title: "Something went wrong", message, suggestLossless: false, action });
  }, [statusMessage]);

  const handleCheckUpdates = useCallback(async (): Promise<UpdateCheckResult> => {
    setIsCheckingUpdates(true);
    try {
      const result = await bridge.checkUpdates();
      setUpdateResult(result);
      setUpdateDismissed(false);
      statusMessage(result.message);
      return result;
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      statusMessage(msg);
      throw error;
    } finally {
      setIsCheckingUpdates(false);
    }
  }, [statusMessage]);

  async function handleInstallUpdate() {
    const repo = updateResult?.repo;
    if (!repo?.has_update || !repo.installer_available) {
      statusMessage("This update cannot be installed automatically here. Open the published release to update manually.");
      return;
    }
    setInstallingUpdate(true);
    const revision = repo.latest_commit?.slice(0, 7);
    const startMsg = revision
      ? `Downloading and verifying JaneConverter build ${revision}...`
      : `Downloading and verifying JaneConverter v${repo.latest_version ?? "latest"}...`;
    statusMessage(startMsg);
    try {
      await bridge.installUpdate();
      statusMessage("The update is ready. JaneConverter will close and reopen to finish installing it.");
    } catch (error) {
      const failure = error instanceof Error ? error.message : String(error);
      errorMessage(`The update could not be installed: ${failure}`);
    } finally {
      setInstallingUpdate(false);
    }
  }

  async function handleUpdateEngine() {
    setUpdatingEngine(true);
    const target = updateResult?.engine?.latest_version;
    const startMsg = target
      ? `Downloading and verifying yt-dlp v${target}...`
      : "Updating yt-dlp extractor...";
    statusMessage(startMsg);
    try {
      const res = await bridge.updateEngine();
      const refreshed = await bridge.checkUpdates().catch(() => null);
      if (refreshed) {
        setUpdateResult(refreshed);
      }
      statusMessage(
        res.message ||
          (res.latest_version ? `yt-dlp Extractor updated to v${res.latest_version}.` : "yt-dlp Extractor updated.")
      );
    } catch (error) {
      const failure = error instanceof Error ? error.message : String(error);
      errorMessage(`yt-dlp could not be updated: ${failure}`, "settings");
    } finally {
      setUpdatingEngine(false);
    }
  }

  function dragExportedFile(event: React.DragEvent, exportPath: string) {
    if (!exportPath) return;
    event.preventDefault();
    event.stopPropagation();
    void bridge.dragLibraryFile(exportPath).catch((error: unknown) => {
      statusMessage(error instanceof Error ? error.message : String(error));
    });
  }

  function updateSettings(next: ConverterSettings) {
    if (!settingsLoadedRef.current) {
      const prev = settingsRef.current;
      const patch: Partial<ConverterSettings> = {};
      for (const key of Object.keys(next) as Array<keyof ConverterSettings>) {
        if (next[key] !== prev[key]) {
          (patch as Record<string, unknown>)[key] = next[key];
        }
      }
      pendingSettingsPatchRef.current = { ...(pendingSettingsPatchRef.current || {}), ...patch };
      settingsRef.current = next;
      setSettings(next);
      return;
    }
    settingsRef.current = next;
    setSettings(next);
    enqueueSettingsSave(next);
  }

  const handleNavigateToProgress = useCallback((source?: string) => {
    setActiveView("console");
    setIsStartingConversion(true);
    setProgress(0.02);
    setStatus("Starting conversion...");
    if (source) {
      const normalized = source.trim();
      activeJobContextRef.current = {
        startedAtMs: Date.now(),
        source: normalized || selectedCapture?.name || "Media source",
        effectiveSettings: settingsRef.current,
        presetName: findPresetName(settingsRef.current),
        forcedVideoFallback: false,
        forcedAudioFallback: false,
        logs: [],
        exportedPath: "",
      };
      lastJobContextRef.current = activeJobContextRef.current;
    }
  }, [selectedCapture?.name]);

  async function start(
    source: string,
    playlistIndexes?: string,
    facebookCaptureId?: string,
    socialCaptureId?: string,
    detectedMediaKind?: "photo" | "video",
    customSettings?: ConverterSettings,
  ): Promise<boolean> {
    try {
      setActiveView("console");
      setIsStartingConversion(true);
      const normalizedSource = source.trim();
      let effectiveSettings = customSettings ?? settingsRef.current;
      if (customSettings) {
        settingsRef.current = customSettings;
        setSettings(customSettings);
      }
      const accessSource = access.source?.trim() || "";
      const browserSession = accessSource && normalizedSource && accessSource === normalizedSource
        ? access.browser || undefined
        : effectiveSettings.browserSession && effectiveSettings.browserSession !== "auto"
          ? effectiveSettings.browserSession
          : undefined;
      let forcedVideoFallback = false;
      let forcedAudioFallback = false;
      const detectedCat = detectCategoryFromPath(normalizedSource);
      if (detectedMediaKind === "video" && effectiveSettings.category === "Image") {
        effectiveSettings = {
          ...effectiveSettings,
          category: "Video",
          format: effectiveSettings.format === "source" ? "source" : "mp4",
          bitrate: effectiveSettings.format === "source" ? "best" : "original",
          audioBitrate: "original",
        };
        forcedVideoFallback = true;
        setSettings(effectiveSettings);
      } else if (detectedCat === "Audio" && effectiveSettings.category === "Video") {
        effectiveSettings = {
          ...effectiveSettings,
          category: "Audio",
          format: effectiveSettings.format === "source" ? "source" : "mp3",
          bitrate: effectiveSettings.format === "source" ? "best" : "320k",
        };
        forcedAudioFallback = true;
        setSettings(effectiveSettings);
      }
      activeJobSuggestLosslessRef.current = effectiveSettings.format === "source" && effectiveSettings.category === "Image" && !forcedVideoFallback;
      activeJobContextRef.current = {
        startedAtMs: activeJobContextRef.current?.startedAtMs || Date.now(),
        source: normalizedSource || selectedCapture?.name || activeJobContextRef.current?.source || "Media source",
        effectiveSettings,
        presetName: findPresetName(effectiveSettings),
        forcedVideoFallback,
        forcedAudioFallback,
        logs: activeJobContextRef.current?.logs || [],
        exportedPath: "",
      };
      lastJobContextRef.current = activeJobContextRef.current;
      setPaused(false);
      setProgress(0.02);
      setStatus("Starting conversion...");
      const nextJob = await bridge.startConversion({
        ...effectiveSettings,
        videoCodec: effectiveSettings.videoCodec ?? "auto",
        colorDepth: effectiveSettings.colorDepth ?? "auto",
        hdrMode: effectiveSettings.hdrMode ?? "auto",
        audioTracks: effectiveSettings.audioTracks ?? "default",
        audioChannels: effectiveSettings.audioChannels ?? "preserve",
        subtitleMode: effectiveSettings.subtitleMode ?? "auto",
        fps: effectiveSettings.fps ?? "",
        rotate: effectiveSettings.rotate ?? "none",
        deinterlace: effectiveSettings.deinterlace ?? "off",
        crop: effectiveSettings.crop ?? "",
        imageLossless: effectiveSettings.imageLossless ?? false,
        imageResize: effectiveSettings.imageResize ?? "",
        stripMetadata: effectiveSettings.stripMetadata ?? false,
        source,
        playlistIndexes,
        browserSession,
        browserCapturePath: !normalizedSource ? selectedCapture?.path : undefined,
        facebookCaptureId,
        socialCaptureId,
      });
      activeJobRef.current = nextJob;
      setJobId(nextJob);
      setIsStartingConversion(false);
      return true;
    } catch (error) {
      setIsStartingConversion(false);
      const message = error instanceof Error ? error.message : String(error);
      setFailure({ title: "Conversion could not start", message, suggestLossless: false });
      activeJobSuggestLosslessRef.current = false;
      activeJobContextRef.current = null;
      statusMessage(message);
      return false;
    }
  }

  async function pauseToggle() {
    if (!jobId && !captureBusy && !isStartingConversion) return;
    try {
      if (paused) {
        await bridge.resumeConversion(jobId || undefined);
        setPaused(false);
      } else {
        await bridge.pauseConversion(jobId || undefined);
        setPaused(true);
      }
    } catch (error) {
      errorMessage(error instanceof Error ? error.message : String(error));
    }
  }

  async function cancel() {
    setPaused(false);
    setIsStartingConversion(false);
    if (cancelCaptureRef.current) {
      try {
        await cancelCaptureRef.current();
      } catch (error) {
        errorMessage(error instanceof Error ? error.message : String(error));
      }
      if (!jobId) return;
    }
    if (!jobId) return;
    try { await bridge.cancelConversion(jobId); setStatus("Aborting conversion..."); }
    catch (error) { errorMessage(error instanceof Error ? error.message : String(error)); }
  }

  async function createAccess(source: string, openBrowser = true): Promise<AccessStatus> {
    try {
      const nextAccess = await bridge.createAccessLink(source);
      accessDiagnosticIds.current.clear();
      setAccess(nextAccess);
      if (openBrowser && nextAccess.link) {
        try {
          await bridge.openUrl(nextAccess.link);
        } catch (openErr) {
          console.warn("Could not automatically open access link in browser:", openErr);
        }
      }
      statusMessage("Account session initialized. Direct extraction is ready.");
      return nextAccess;
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      errorMessage(message);
      throw error;
    }
  }

  async function clearAccess() {
    try {
      await bridge.clearAccessLink();
      accessDiagnosticIds.current.clear();
      setAccess({ active: false, link: "", browser: "", source: null, bridgeConnected: false });
      setSelectedCapture(null);
      statusMessage("Account access cleared. Public-only extraction is active.");
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      errorMessage(message);
      throw error;
    }
  }

  const handleOpenBugReport = useCallback(() => {
    setBugReportDraft(null);
    setBugReportOpen(true);
  }, []);

  const handleOpenUpdateModal = useCallback(() => {
    setShowUpdateModal(true);
  }, []);

  const handleDismissUpdate = useCallback(() => {
    setUpdateDismissed(true);
  }, []);

  const handleInstallUpdateRef = useRef(handleInstallUpdate);
  handleInstallUpdateRef.current = handleInstallUpdate;
  const handleInstallUpdateStable = useCallback(() => {
    void handleInstallUpdateRef.current();
  }, []);

  const handleUpdateEngineRef = useRef(handleUpdateEngine);
  handleUpdateEngineRef.current = handleUpdateEngine;
  const handleUpdateEngineStable = useCallback(() => {
    void handleUpdateEngineRef.current();
  }, []);

  const secondaryContent = activeView === "fetched"
    ? <FetchedMediaView access={access} settings={settings} onSettings={updateSettings} onCreateAccess={() => createAccess("", false)} onClearAccess={clearAccess} onSelect={(item) => { setSelectedCapture(item); setActiveView("converter"); statusMessage(item.name + " selected and ready to convert."); }} onDiscard={(item) => { if (selectedCapture?.path === item.path) setSelectedCapture(null); }} onStatus={statusMessage} />
    : activeView === "library"
    ? <LibraryView settings={settings} onSettings={updateSettings} onStatus={statusMessage} history={history} conversionTimings={conversionTimings} onClearHistory={handleClearHistory} onRemoveHistoryItem={handleRemoveHistoryItem} />
    : activeView === "hardware"
      ? <HardwarePipelineView runtime={runtime} settings={settings} active={Boolean(jobId) || captureBusy || isStartingConversion} progress={progress} progressMessage={status} onOpenSettings={() => setActiveView("settings")} />
    : activeView === "console"
      ? (
        <ConsoleView
          events={events}
          rawEvents={rawEvents}
          jobId={jobId || undefined}
          running={Boolean(jobId) || captureBusy || isStartingConversion}
          paused={paused}
          progress={progress}
          sourceTitle={activeJobContextRef.current?.source || selectedCapture?.name || ""}
          outputDir={activeJobContextRef.current?.exportedPath || settings.outputDir}
          category={settings.category}
          format={settings.format}
          settings={activeJobContextRef.current?.effectiveSettings || settings}
          initialMode="in_progress"
          historyItems={history}
          conversionTimings={conversionTimings}
          deletedItemKeys={deletedInProgressKeys}
          onMarkItemDeleted={(key) => setDeletedInProgressKeys((prev) => new Set(prev).add(key))}
          onPauseToggle={pauseToggle}
          onAbort={cancel}
          onClear={(targetJobId?: string) => {
            if (targetJobId) {
              setEvents((prev) => prev.filter((e) => e.jobId !== targetJobId));
              setDeletedInProgressKeys((prev) => {
                const next = new Set<string>();
                for (const k of prev) {
                  if (!k.startsWith(`${targetJobId}:`)) next.add(k);
                }
                return next;
              });
              if (jobId === targetJobId) {
                setJobId("");
                setProgress(0);
              }
            } else {
              setEvents([]);
              setDeletedInProgressKeys(new Set());
              setJobId("");
              setProgress(0);
            }
          }}
          onClearRaw={() => {
            rawEventsRef.current = [];
            setRawEvents([]);
          }}
          onStatus={statusMessage}
          onNavigateToConverter={() => setActiveView("converter")}
          onNavigateToLibrary={() => setActiveView("library")}
          onRestoreSession={(item) => {
            const syntheticEvents: ConverterEvent[] = [
              { jobId: item.id, kind: "started", message: `[*] Conversion: ${item.fileName || item.source}` },
              { jobId: item.id, kind: "log", message: `Ready! File exported to: ${item.fileName || item.exportPath}` },
              { jobId: item.id, kind: "log", message: `DONE! Exported: ${item.exportPath}` },
              { jobId: item.id, kind: "finished", message: "Conversion finished. Your media is ready.", output: item.exportPath },
            ];
            setDeletedInProgressKeys((prev) => {
              const next = new Set<string>();
              for (const k of prev) {
                if (!k.startsWith(`${item.id}:`)) next.add(k);
              }
              return next;
            });
            setEvents((prev) => [...prev, ...syntheticEvents].slice(-MAX_LOG_EVENTS));
            appendRawEvents(syntheticEvents);
          }}
          onRetryItem={async (item) => {
            const mediaUrl = item.url || extractYouTubeUrlFromThumbnail(item.thumbnail) || (item.total === 1 ? lastJobContextRef.current?.source : undefined);
            if (Boolean(jobId)) {
              try {
                const requeued = await bridge.requeueTrack(item.index, mediaUrl);
                if (requeued) {
                  statusMessage(`Requeuing #${item.index} as next conversion: ${item.title}...`);
                  const syntheticEvents: ConverterEvent[] = [
                    { jobId: jobId || item.id, kind: "log", message: `[*] Requeuing track #${item.index} as next conversion: ${item.title}` },
                  ];
                  setEvents((prev) => [...prev, ...syntheticEvents].slice(-MAX_LOG_EVENTS));
                  appendRawEvents(syntheticEvents);
                  return;
                }
              } catch (err) {
                console.warn("Could not requeue track into active engine:", err);
              }
            }
            if (mediaUrl) {
              statusMessage(`Retrying: ${item.title}...`);
              await start(mediaUrl);
            } else if (activeJobContextRef.current?.source || lastJobContextRef.current?.source) {
              const src = activeJobContextRef.current?.source || lastJobContextRef.current?.source || "";
              statusMessage(`Retrying #${item.index}: ${item.title}...`);
              await start(src, String(item.index));
            } else {
              statusMessage(`Could not resolve URL to retry ${item.title}`);
            }
          }}
        />
      )
      : activeView === "settings"
        ? (
          <SettingsView
            runtime={runtime}
            settings={settings}
            onSettings={updateSettings}
            accentColor={accentColor}
            bgColor={bgColor}
            bgMode={bgMode}
            wallpaper={wallpaper}
            wallpaperBlur={wallpaperBlur}
            wallpaperMaskColor={wallpaperMaskColor}
            wallpaperMaskOpacity={wallpaperMaskOpacity}
            sidebarColor={sidebarColor}
            sidebarOpacity={sidebarOpacity}
            transparentColor={transparentColor}
            transparentOpacity={transparentOpacity}
            reducedBlur={reducedBlur}
            onReducedBlurChange={setReducedBlur}
            onAccentColorChange={handleAccentChange}
            onBgColorChange={handleBgChange}
            onBgModeChange={setBgMode}
            onWallpaperChange={setWallpaper}
            onWallpaperBlurChange={setWallpaperBlur}
            onWallpaperMaskColorChange={setWallpaperMaskColor}
            onWallpaperMaskOpacityChange={setWallpaperMaskOpacity}
            onSidebarColorChange={setSidebarColor}
            onSidebarOpacityChange={setSidebarOpacity}
            onTransparentColorChange={setTransparentColor}
            onTransparentOpacityChange={setTransparentOpacity}
            onResetColors={handleResetAppearance}
            onResetAppearance={handleResetAppearance}
            onSaveAppearance={handleSaveAppearance}
            onStatus={statusMessage}
            updateResult={updateResult}
            onCheckUpdates={handleCheckUpdates}
            isCheckingUpdates={isCheckingUpdates}
            onOpenChangesModal={() => setShowUpdateModal(true)}
            updatingEngine={updatingEngine}
            onUpdateEngine={() => void handleUpdateEngine()}
          />
        )
        : null;

  return (
    <div
      data-theme={effectiveTheme}
      onContextMenu={(event) => event.preventDefault()}
      className="relative flex flex-col h-screen max-h-screen w-screen overflow-hidden transition-colors duration-200"
      style={{
        backgroundColor:
          bgMode === "transparent"
            ? hexToRgba(transparentColor, Math.min(100, Math.max(0, transparentOpacity)) / 100)
            : bgMode === "wallpaper" && wallpaper
              ? "transparent"
              : "var(--bg-color, #02000a)",
        color: effectiveTheme === "light" ? "#1f1222" : "#ededed",
      }}
    >
      {/* Dynamic Custom Wallpaper Background Layer */}
      {bgMode === "wallpaper" && wallpaper && (
        <div className="pointer-events-none absolute inset-0 overflow-hidden z-0">
          <div
            className="absolute inset-0 bg-cover bg-center transition-[filter,transform] duration-200"
            style={{
              backgroundImage: `url("${wallpaperDisplayUrl.replace(/"/g, '\\"')}")`,
              filter: wallpaperCssBlurPct > 0 ? `blur(${Math.round((wallpaperCssBlurPct / 100) * 40)}px)` : "none",
              transform: wallpaperCssBlurPct > 0 ? "scale(1.08)" : "scale(1)",
            }}
          />
          {/* Color Mask Overlay with custom color and adjustable opacity slider */}
          <div
            className="absolute inset-0 transition-all duration-200 pointer-events-none"
            style={{
              backgroundColor: wallpaperMaskColor,
              opacity: wallpaperMaskOpacity / 100,
            }}
          />
        </div>
      )}
      <div
        className="pointer-events-none absolute -left-32 -top-24 size-[460px] rounded-full top-left-glow ambient-orb"
        style={bgMode === "transparent" ? { opacity: Math.max(0.05, (transparentOpacity / 100) * 0.32) } : undefined}
      />
      <div
        className="pointer-events-none absolute -right-28 -top-36 h-[390px] w-[700px] rounded-full top-right-glow ambient-orb"
        style={bgMode === "transparent" ? { opacity: Math.max(0.05, (transparentOpacity / 100) * 0.32) } : undefined}
      />
      <div className="pointer-events-none absolute inset-0 bg-[linear-gradient(120deg,rgba(255,255,255,.018),transparent_35%)]" />

      {/* Custom Window Header & Controls */}
      <Topbar runtime={runtime} />

      {/* Main Workspace Frame */}
      <div className="relative flex min-h-0 flex-1 w-full overflow-hidden">
        <Sidebar
          activeView={activeView}
          onChange={setActiveView}
          onOpenBugReport={handleOpenBugReport}
          sidebarColor={sidebarColor}
          sidebarOpacity={sidebarOpacity}
        />
        <div className="relative flex min-w-0 flex-1 flex-col h-full overflow-hidden">
        <UpdatePromptHeader
          updateResult={updateResult}
          dismissed={updateDismissed}
          onOpenChanges={handleOpenUpdateModal}
          onDismiss={handleDismissUpdate}
          installing={installingUpdate}
          onInstall={handleInstallUpdateStable}
          updatingEngine={updatingEngine}
          onUpdateEngine={handleUpdateEngineStable}
        />
        <main className={`min-h-0 flex-1 px-8 py-6 ${activeView === "console" ? "flex flex-col overflow-hidden" : "overflow-y-auto"}`}>
          <div className={activeView === "converter" ? "block" : "hidden"}>
            <ConverterView
              settings={settings}
              accentColor={accentColor}
              runtime={runtime}
              events={events}
              access={access}
              selectedCapture={selectedCapture}
              running={Boolean(jobId)}
              paused={paused}
              progress={progress}
              status={status}
              onSettings={updateSettings}
              onStart={start}
              onCancel={cancel}
              onPauseToggle={pauseToggle}
              onCaptureBusyChange={(busy, cancelFn) => {
                setCaptureBusy(busy);
                captureBusyRef.current = busy;
                cancelCaptureRef.current = cancelFn ?? null;
                if (!busy) {
                  setIsStartingConversion(false);
                  if (!activeJobRef.current) setPaused(false);
                }
              }}
              onStatus={statusMessage}
              onError={errorMessage}
              onNavigateToProgress={handleNavigateToProgress}
            />
          </div>
          {activeView !== "converter" && (
            <div
              key={activeView}
              className={activeView === "console" ? "flex flex-col flex-1 min-h-0 h-full" : "h-full"}
            >
              <Suspense fallback={<div className="p-6 text-xs text-zinc-500">Loading view...</div>}>
                {secondaryContent}
              </Suspense>
            </div>
          )}
        </main>
      </div>
      </div>
      {historyError && <div role="alert" className="fixed bottom-4 left-4 right-4 z-[60] rounded-lg bg-amber-950 p-3 text-sm text-amber-100">
        {historyError} <button className="underline" onClick={() => {
          setHistoryError("");
          void flushHistory();
        }}>{pendingHistoryWrites.current.length ? "Retry saving history" : "Dismiss"}</button>
      </div>}
      {success && (
        <div className="fixed inset-0 z-50 grid place-items-center bg-black/75 p-5 backdrop-blur-md">
          <section
            className="panel relative w-full max-w-lg p-6 shadow-2xl shadow-black/70"
            style={{ backgroundColor: theme === "light" ? "#ffffff" : "#0b0914" }}
            role="dialog"
            aria-modal="true"
            aria-labelledby="conversion-success-title"
          >
            <button
              ref={successCloseRef}
              type="button"
              onClick={() => setSuccess(null)}
              className="absolute right-4 top-4 grid size-8 place-items-center rounded-lg text-zinc-500 hover:bg-white/[0.06] hover:text-zinc-200"
              aria-label="Close success dialog"
            >
              <X className="size-4" />
            </button>
            <div className={`flex items-center gap-2 ${success.status === "partial" ? "text-amber-400" : "text-emerald-400"}`}>
              {success.status === "partial" ? <AlertCircle className="size-5" /> : <CheckCircle2 className="size-5" />}
              <span className="mono-label">{success.status === "partial" ? "Partial conversion" : "Conversion complete"}</span>
            </div>
            <h2 id="conversion-success-title" className="mt-2 text-xl font-semibold text-white">
              {success.status === "partial" ? "Partial Success" : "Success"}
            </h2>
            <div className="mt-3 space-y-2.5">
              <div className="break-words text-sm font-medium text-white">
                {success.fileName}
              </div>
              <div className="flex flex-wrap items-center gap-2 text-xs text-zinc-300">
                <span className="rounded-md border border-pink-500/30 bg-pink-500/10 px-2 py-0.5 font-mono text-pink-200">
                  {success.formatLabel}
                </span>
                <span className="rounded-md border border-white/[0.10] bg-white/[0.04] px-2 py-0.5 text-zinc-300">
                  {success.qualityLabel}
                </span>
                {success.fileSizeBytes !== undefined && success.fileSizeBytes > 0 && (
                  <span className="inline-flex items-center gap-1 rounded-md border border-white/[0.08] bg-white/[0.03] px-2 py-0.5 font-mono text-zinc-400">
                    <HardDrive className="size-3 text-zinc-500" />
                    {formatBytes(success.fileSizeBytes)}
                  </span>
                )}
                <span className="inline-flex items-center gap-1 rounded-md border border-white/[0.08] bg-white/[0.03] px-2 py-0.5 font-mono text-zinc-400">
                  <Clock className="size-3 text-zinc-500" />
                  Time elapsed: {formatElapsedMs(success.elapsedMs)}
                </span>
              </div>
              {success.fallbackNote && (
                <div className="rounded-xl border border-amber-400/25 bg-amber-400/10 px-3 py-2 text-xs leading-relaxed text-amber-200">
                  {success.fallbackNote}
                </div>
              )}
              <div
                draggable
                onDragStartCapture={(e) => dragExportedFile(e, success.exportPath)}
                title="Drag this file into another app (e.g. FL Studio, Explorer, Discord)"
                className="group relative cursor-grab active:cursor-grabbing rounded-xl border border-white/[0.08] bg-white/[0.03] p-3 transition-colors hover:border-pink-500/30 hover:bg-white/[0.05]"
              >
                <div className="flex items-center justify-between text-[10px] uppercase tracking-wider text-zinc-500">
                  <span>Exported to</span>
                  <span className="flex items-center gap-1 font-mono text-[10px] text-zinc-500 group-hover:text-pink-400 transition-colors">
                    <GripVertical className="size-3" /> Draggable
                  </span>
                </div>
                <div className="mt-1 break-all font-mono text-xs text-zinc-300">
                  {success.exportPath}
                </div>
              </div>
            </div>
            <div className="mt-5 flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => {
                    setSuccess(null);
                    setActiveView("converter");
                  }}
                  className="subtle-button grid size-9 place-items-center hover:border-pink-500/40 text-zinc-300 hover:text-white"
                  title="Convert another"
                  aria-label="Convert another"
                >
                  <RotateCcw className="size-4 text-pink-400" />
                </button>
                <button
                  type="button"
                  draggable
                  onDragStartCapture={(e) => dragExportedFile(e, success.exportPath)}
                  onClick={() => statusMessage("Drag this button or the exported card directly into another app (e.g. FL Studio).")}
                  className="subtle-button grid size-9 place-items-center cursor-grab active:cursor-grabbing hover:border-pink-500/40"
                  title="Drag this file into another app (e.g. FL Studio, Explorer, Discord)"
                  aria-label="Drag this file into another app"
                >
                  <GripVertical className="size-4 text-pink-400" />
                </button>
              </div>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => void bridge.openFile(success.exportPath).catch((error) => statusMessage(error instanceof Error ? error.message : String(error)))}
                  className="primary-button flex items-center gap-1.5 px-3 py-2 text-xs"
                >
                  <Play className="size-3.5" /> Open File
                </button>
                <button
                  type="button"
                  onClick={() => void bridge.openPath(success.exportPath).catch((error) => statusMessage(error instanceof Error ? error.message : String(error)))}
                  className="subtle-button flex items-center gap-1.5 px-3 py-2 text-xs"
                >
                  <FolderOpen className="size-3.5" /> Open Path
                </button>
                <button
                  type="button"
                  onClick={() => setSuccess(null)}
                  className="subtle-button px-3 py-2 text-xs"
                >
                  Close
                </button>
              </div>
            </div>
          </section>
        </div>
      )}
      {failure && (
        <div className="fixed inset-0 z-50 grid place-items-center bg-black/75 p-5 backdrop-blur-md">
          <section
            className="panel relative w-full max-w-lg p-6 shadow-2xl shadow-black/70"
            style={{ backgroundColor: theme === "light" ? "#ffffff" : "#0b0914" }}
            role="alertdialog"
            aria-modal="true"
            aria-labelledby="conversion-failure-title"
            aria-describedby="conversion-failure-message"
          >
            <button ref={failureCloseRef} type="button" onClick={() => setFailure(null)} className="absolute right-4 top-4 grid size-8 place-items-center rounded-lg text-zinc-500 hover:bg-white/[0.06] hover:text-zinc-200" aria-label="Close error"><X className="size-4" /></button>
            <div className="flex items-center gap-2 text-rose-400"><AlertCircle className="size-5" /><span className="mono-label">Action needed</span></div>
            <h2 id="conversion-failure-title" className="mt-3 text-xl font-semibold text-white">{failure.title}</h2>
            <p id="conversion-failure-message" className="mt-3 max-h-48 overflow-y-auto whitespace-pre-wrap break-words text-sm leading-relaxed text-zinc-300">{failure.message}</p>
            {failure.elapsedMs !== undefined && (
              <div className="mt-3 inline-flex items-center gap-1.5 rounded-md border border-white/[0.08] bg-white/[0.03] px-2.5 py-1 font-mono text-xs text-zinc-400">
                <Clock className="size-3.5 text-zinc-500" />
                Time elapsed: {formatElapsedMs(failure.elapsedMs)}
              </div>
            )}
            <div className="mt-4 rounded-xl border border-white/[0.08] bg-white/[0.035] p-3 text-xs leading-relaxed text-zinc-300">
              {/returned (?:a non-image response|an unsupported image (?:type|format)) for photo \d+/i.test(failure.message)
                ? "The photo download failed before conversion. Retry the link when the public post is accessible."
                : /(?:library|fetched-folder|storage).*?(?:already running|in progress)/i.test(failure.message)
                ? "Wait for the active library or folder operation to finish, then try again."
                : /already running/i.test(failure.message)
                ? "Wait for the active operation to complete, or click Abort to stop it before starting a new conversion."
                : /timed out|capture|guest session|no public photos/i.test(failure.message)
                ? "Verify the post link is publicly viewable, or use Account Access with the Browser Capture extension if the post requires sign-in."
                : failure.action === "settings"
                ? "This is an update problem, not a conversion problem, so changing preset will not help. The installed extractor still works; retry the update from Settings when you have a connection, or update yt-dlp through the desktop build's own update check."
                : failure.suggestLossless
                ? <>Try <strong className="text-white">Image → Lossless Image</strong> in Converter, then run the conversion again.</>
                : failure.message.toLowerCase().includes("audio") || (settings.category === "Audio" || settings.category === "Music")
                ? <>Try selecting an explicit audio format (such as <strong className="text-white">Studio Master WAV</strong>, <strong className="text-white">Universal Music MP3</strong>, or <strong className="text-white">FLAC</strong>) in Converter, then run the conversion again.</>
                : "Review the message above and try again. If the conversion format is the problem, choose another compatible preset."}
            </div>
            <div className="mt-5 flex flex-wrap items-center justify-between gap-2">
              <button
                type="button"
                onClick={() => {
                  const ctx = lastJobContextRef.current;
                  const errorContext = [
                    `Failure: ${failure.title}`,
                    `Message: ${failure.message}`,
                    ctx ? `Preset: ${ctx.presetName} (${ctx.effectiveSettings.category} / ${ctx.effectiveSettings.format})` : "",
                    ctx && ctx.logs.length > 0 ? `Recent job logs:\n${ctx.logs.slice(-30).join("\n")}` : "",
                  ].filter(Boolean).join("\n");
                  setBugReportDraft({
                    category: failure.action === "settings" ? "other" : "converter",
                    title: failure.title,
                    description: `Encountered an error:\n${failure.message}\n`,
                    errorContext,
                  });
                  setFailure(null);
                  setBugReportOpen(true);
                }}
                aria-label="Report this bug"
                title="Report this bug"
                className="subtle-button inline-flex size-9 items-center justify-center text-zinc-400 hover:text-white"
              >
                <Bug className="size-4" strokeWidth={1.8} />
              </button>
              <div className="flex items-center gap-2">
              <button type="button" onClick={() => setFailure(null)} className="subtle-button px-3 py-2 text-xs">Close</button>
              <button
                type="button"
                onClick={() => {
                  const target = failure.action === "settings" ? "settings" : "converter";
                  setFailure(null);
          setSettings((current) =>
            current.startTime || current.endTime
              ? { ...current, startTime: "", endTime: "" }
              : current,
          );
                  setActiveView(target);
                }}
                className="primary-button px-3 py-2 text-xs"
              >
                {failure.action === "settings" ? "Open Settings" : "Open Converter"}
              </button>
              </div>
            </div>
          </section>
        </div>
      )}
      {showUpdateModal && (
        <Suspense fallback={null}>
          <UpdateChangesModal
            open={showUpdateModal}
            onClose={() => setShowUpdateModal(false)}
            updateResult={updateResult}
            installing={installingUpdate}
            onInstall={() => void handleInstallUpdate()}
            updatingEngine={updatingEngine}
            onUpdateEngine={() => void handleUpdateEngine()}
            theme={theme}
          />
        </Suspense>
      )}
      {bugReportOpen && (
        <Suspense fallback={null}>
          <BugReportModal
            open={bugReportOpen}
            onClose={() => setBugReportOpen(false)}
            draft={bugReportDraft}
            recentLogs={rawEventsRef.current.slice(-60).map((e) => e.message)}
            theme={effectiveTheme}
            onStatus={statusMessage}
          />
        </Suspense>
      )}
    </div>
  );
}
