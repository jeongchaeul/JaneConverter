import { memo, useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  ArrowLeft,
  Check,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Clock,
  Copy,
  ExternalLink,
  FileAudio,
  FileText,
  Folder,
  FolderInput,
  FolderOpen,
  GripVertical,
  HardDrive,
  History,
  ImageIcon,
  Play,
  RefreshCw,
  Trash2,
  Video,
  XCircle,
} from "lucide-react";
import type { ConversionHistoryItem, ConverterSettings, LibraryEntry } from "../bridge";
import { bridge } from "../bridge";
import { detectCategoryFromPath, formatBytes, formatElapsedMs } from "../options";
import { baseName, isInside, joinPath, parentPath, pathKey } from "../utils/paths";

const HISTORY_PAGE_SIZE = 20;
const RECENT_PAGE_SIZE = 20;
const MAX_PREVIEW_ENTRIES = 96;
type LibrarySection = "explorer" | "recent" | "history";
type MediaFilter = "all" | "audio" | "video" | "image" | "metadata";
type PreviewSetter = (update: (current: Record<string, string>) => Record<string, string>) => void;

export function setBoundedPreviewEntry(
  map: Record<string, string>,
  key: string,
  value: string,
  maxEntries = MAX_PREVIEW_ENTRIES,
): Record<string, string> {
  const entries = new Map<string, string>(Object.entries(map));
  entries.delete(key);
  entries.set(key, value);
  while (entries.size > maxEntries) {
    const oldest = entries.keys().next().value;
    if (oldest === undefined) break;
    entries.delete(oldest);
  }
  return Object.fromEntries(entries);
}

const MEDIA_FILTERS: Array<{ id: MediaFilter; label: string }> = [
  { id: "all", label: "All" },
  { id: "audio", label: "Audios" },
  { id: "video", label: "Videos" },
  { id: "image", label: "Images" },
  { id: "metadata", label: "Metadata" },
];

function isMetadataEntry(entry: LibraryEntry) {
  return entry.path.split(/[\\/]+/).some((part) => part.toLowerCase() === "metadata");
}

function matchesMediaFilter(entry: LibraryEntry, filter: MediaFilter) {
  if (filter === "all" || entry.isDirectory) return true;
  const inMetadataFolder = isMetadataEntry(entry);
  if (filter === "metadata") return inMetadataFolder;
  if (inMetadataFolder) return false;
  const category = detectCategoryFromPath(entry.path);
  if (filter === "audio") return category === "Audio";
  if (filter === "video") return category === "Video";
  return category === "Image";
}

type PendingAction =
  | { kind: "move"; destination: string }
  | { kind: "delete"; entry: LibraryEntry };

function mediaIcon(entry: LibraryEntry) {
  if (isMetadataEntry(entry)) {
    return <FileText size={17} />;
  }
  const category = detectCategoryFromPath(entry.path);
  if (category === "Image") return <ImageIcon size={17} />;
  if (category === "Video") return <Video size={17} />;
  return <FileAudio size={17} />;
}

interface LibraryEntryRowProps {
  entry: LibraryEntry;
  preview?: string;
  elapsed?: number;
  isSelected: boolean;
  showParent: boolean;
  onSelect: (path: string) => void;
  onNavigate: (path: string) => void;
  onOpenFile: (path: string) => void;
  onOpenPath: (path: string) => void;
  onRemove: (entry: LibraryEntry) => void;
  onDragFile: (event: React.DragEvent, entry: LibraryEntry) => void;
  onContextMenu: (e: React.MouseEvent, entry: LibraryEntry) => void;
  onRemovePreview: (path: string) => void;
  onClearSelectedIfMatch: (path: string) => void;
}

const LibraryEntryRow = memo(function LibraryEntryRow({
  entry,
  preview,
  elapsed,
  isSelected,
  showParent,
  onSelect,
  onNavigate,
  onOpenFile,
  onOpenPath,
  onRemove,
  onDragFile,
  onContextMenu,
  onRemovePreview,
  onClearSelectedIfMatch,
}: LibraryEntryRowProps) {
  const metadata = isMetadataEntry(entry);
  const details = entry.isDirectory
    ? entry.mediaCount + " media item" + (entry.mediaCount === 1 ? "" : "s") + " - " + formatBytes(entry.totalBytes)
    : entry.extension + " - " + formatBytes(entry.totalBytes);

  return (
    <div
      draggable={!entry.isDirectory && !metadata}
      onDragStartCapture={metadata ? undefined : (event) => onDragFile(event, entry)}
      title={entry.isDirectory || metadata ? undefined : "Drag this file into another app"}
      data-selected={isSelected}
      onClick={() => {
        onSelect(entry.path);
        if (entry.isDirectory) {
          onNavigate(entry.path);
        }
      }}
      onDoubleClick={(event) => {
        onSelect(entry.path);
        if (entry.isDirectory || (event.target instanceof Element && event.target.closest("button"))) return;
        onOpenFile(entry.path);
      }}
      onContextMenu={(e) => {
        onSelect(entry.path);
        onContextMenu(e, entry);
      }}
      className={`cv-auto converted-item-card group relative flex flex-wrap items-center gap-3 px-4 py-3 select-none cursor-pointer hover:scale-[1.002] active:scale-[0.998] ${
        isSelected ? "is-last-clicked" : ""
      }`}
    >
      <div className="grid size-12 shrink-0 place-items-center overflow-hidden rounded-xl border border-white/[0.07] bg-black/15 text-zinc-500">
        {preview ? (
          <img
            src={preview}
            alt=""
            loading="lazy"
            decoding="async"
            draggable={false}
            className="size-full object-cover"
            onError={() => onRemovePreview(entry.path)}
          />
        ) : entry.isDirectory ? (
          <Folder style={entry.isPlaylist ? { color: "var(--accent-color)" } : undefined} size={17} />
        ) : (
          mediaIcon(entry)
        )}
      </div>
      <div className="min-w-0 flex-1">
        <div className="truncate text-sm text-zinc-300 group-hover:text-white transition-colors">{entry.name}</div>
        <div className="mt-1 text-[11px] text-zinc-600">
          {details}
          {entry.isPlaylist ? " - playlist" : ""}
          {elapsed !== undefined ? ` - Converted in ${formatElapsedMs(elapsed)}` : ""}
        </div>
        {showParent && <div className="mt-1 truncate font-mono text-[10px] text-zinc-700">{parentPath(entry.path)}</div>}
      </div>
      {entry.isDirectory ? (
        <button
          type="button"
          aria-label={"Open " + entry.name}
          onClick={(e) => {
            e.stopPropagation();
            onSelect(entry.path);
            onNavigate(entry.path);
          }}
          className="subtle-button flex items-center gap-1.5 px-3 py-1.5 text-xs transition-colors"
        >
          <FolderOpen className="size-3.5" style={{ color: "var(--accent-color)" }} /> Open
        </button>
      ) : (
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            aria-label={"Open " + entry.name}
            onClick={(e) => {
              e.stopPropagation();
              onSelect(entry.path);
              onOpenFile(entry.path);
            }}
            className="subtle-button flex items-center gap-1.5 px-3 py-1.5 text-xs transition-colors"
          >
            <Play className="size-3" style={{ color: "var(--accent-color)" }} /> Open
          </button>
          <button
            type="button"
            aria-label={"Show " + entry.name + " in folder"}
            onClick={(e) => {
              e.stopPropagation();
              onSelect(entry.path);
              onOpenPath(entry.path);
            }}
            className="subtle-button flex items-center gap-1.5 px-3 py-1.5 text-xs"
          >
            <FolderOpen className="size-3.5" /> Show file
          </button>
        </div>
      )}
      <button
        type="button"
        onClick={(e) => {
          e.stopPropagation();
          onClearSelectedIfMatch(entry.path);
          onRemove(entry);
        }}
        className="grid size-8 place-items-center rounded-lg text-zinc-600 transition-colors hover:bg-red-500/10 hover:text-red-300"
        aria-label={"Delete " + entry.name}
        title={"Delete " + entry.name}
      >
        <Trash2 size={14} />
      </button>
    </div>
  );
});

export function LibraryView({
  settings,
  onSettings,
  onStatus,
  history = [],
  conversionTimings = {},
  onClearHistory,
  onRemoveHistoryItem,
}: {
  settings: ConverterSettings;
  onSettings: (settings: ConverterSettings) => void;
  onStatus: (message: string) => void;
  history?: ConversionHistoryItem[];
  conversionTimings?: Record<string, number>;
  onClearHistory?: () => void;
  onRemoveHistoryItem?: (id: string) => void;
}) {
  const [root, setRoot] = useState(settings.outputDir);
  const [currentPath, setCurrentPath] = useState(settings.outputDir);
  const [entries, setEntries] = useState<LibraryEntry[]>([]);
  const [previews, setPreviews] = useState<Record<string, string>>({});
  const [recentEntries, setRecentEntries] = useState<LibraryEntry[]>([]);
  const [recentPreviews, setRecentPreviews] = useState<Record<string, string>>({});
  const [section, setSection] = useState<LibrarySection>("explorer");
  const [historyPage, setHistoryPage] = useState(1);
  const [recentPage, setRecentPage] = useState(1);
  const [historySizes, setHistorySizes] = useState<Record<string, number>>({});
  const [mediaFilter, setMediaFilter] = useState<MediaFilter>("all");
  const [loading, setLoading] = useState(false);
  const [recentLoading, setRecentLoading] = useState(false);
  const [moving, setMoving] = useState(false);
  const [pendingAction, setPendingAction] = useState<PendingAction | null>(null);
  const [contextMenu, setContextMenu] = useState<{ x: number; y: number; entry: LibraryEntry } | null>(null);
  const refreshSequence = useRef(0);
  const recentRefreshSequence = useRef(0);
  const cancelConfirmRef = useRef<HTMLButtonElement>(null);
  const libraryDragActive = useRef(false);
  const suppressClickUntil = useRef(0);

  const [copiedSourceId, setCopiedSourceId] = useState<string | null>(null);
  const copiedSourceTimerRef = useRef<number | null>(null);
  const [lastClickedId, setLastClickedId] = useState<string | null>(null);
  const requestedRecentPreviews = useRef<Set<string>>(new Set());

  useEffect(() => {
    return () => {
      if (copiedSourceTimerRef.current !== null) {
        window.clearTimeout(copiedSourceTimerRef.current);
      }
    };
  }, []);

  function copySourcePath(id: string, source: string) {
    void navigator.clipboard.writeText(source);
    setCopiedSourceId(id);
    if (copiedSourceTimerRef.current !== null) {
      window.clearTimeout(copiedSourceTimerRef.current);
    }
    copiedSourceTimerRef.current = window.setTimeout(() => {
      setCopiedSourceId((current) => (current === id ? null : current));
      copiedSourceTimerRef.current = null;
    }, 2000);
    onStatus("Copied source path to clipboard.");
  }


  function entryElapsedMs(entry: LibraryEntry): number | undefined {
    if (entry.conversionMs !== undefined) return entry.conversionMs;
    return conversionTimings[pathKey(entry.path)];
  }

  useEffect(() => {
    if (!contextMenu) return;
    const close = () => setContextMenu(null);
    const handleKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setContextMenu(null);
    };
    window.addEventListener("click", close);
    window.addEventListener("contextmenu", close);
    window.addEventListener("keydown", handleKey);
    return () => {
      window.removeEventListener("click", close);
      window.removeEventListener("contextmenu", close);
      window.removeEventListener("keydown", handleKey);
    };
  }, [contextMenu]);

  function handleContextMenu(e: React.MouseEvent, entry: LibraryEntry) {
    e.preventDefault();
    e.stopPropagation();
    const menuWidth = 230;
    const menuHeight = 250;
    const x = Math.min(e.clientX, window.innerWidth - menuWidth - 12);
    const y = Math.min(e.clientY, window.innerHeight - menuHeight - 12);
    setContextMenu({ x, y, entry });
  }

  useEffect(() => {
    if (!pendingAction) return;
    cancelConfirmRef.current?.focus();
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setPendingAction(null);
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [pendingAction]);

  async function loadPreviews(
    scanned: LibraryEntry[],
    libraryRoot: string,
    isCurrent: () => boolean,
    setPreview: PreviewSetter,
  ) {
    const candidates = scanned.slice(0, 24);
    let nextIndex = 0;
    async function worker() {
      while (nextIndex < candidates.length) {
        const entry = candidates[nextIndex++];
        try {
          const preview = await bridge.getThumbnail(libraryRoot, entry.path);
          if (preview && isCurrent()) {
            setPreview((current) => setBoundedPreviewEntry(current, entry.path, preview));
          }
        } catch {
          // A missing cover, unsupported codec, or unavailable FFmpeg should not block browsing.
        }
      }
    }
    await Promise.all([worker(), worker(), worker()]);
  }

  async function refresh(path = currentPath, libraryRoot = root) {
    const token = ++refreshSequence.current;
    setLoading(true);
    try {
      const scanned = await bridge.scanLibrary(path);
      if (token !== refreshSequence.current) return;
      setEntries(scanned);
      setPreviews({});
      void loadPreviews(scanned, libraryRoot, () => token === refreshSequence.current, setPreviews);
    } catch (error) {
      onStatus(error instanceof Error ? error.message : String(error));
    } finally {
      if (token === refreshSequence.current) setLoading(false);
    }
  }

  async function refreshRecent(libraryRoot = root) {
    const token = ++recentRefreshSequence.current;
    setRecentLoading(true);
    try {
      const scanned = await bridge.recentConversions(libraryRoot, 5000);
      if (token !== recentRefreshSequence.current) return;
      setRecentEntries(scanned);
      setRecentPreviews({});
      requestedRecentPreviews.current = new Set();
    } catch (error) {
      onStatus(error instanceof Error ? error.message : String(error));
    } finally {
      if (token === recentRefreshSequence.current) setRecentLoading(false);
    }
  }

  useEffect(() => {
    setRoot(settings.outputDir);
    setCurrentPath(settings.outputDir);
    setRecentPage(1);
    void refresh(settings.outputDir, settings.outputDir);
    void refreshRecent(settings.outputDir);
  }, [settings.outputDir]);

  function navigate(path: string) {
    if (!isInside(root, path)) {
      onStatus("For safety, the library browser cannot leave the configured export folder.");
      return;
    }
    setCurrentPath(path);
    void refresh(path);
  }

  function goBack() {
    if (pathKey(currentPath) === pathKey(root)) return;
    const parent = parentPath(currentPath);
    navigate(isInside(root, parent) ? parent : root);
  }

  async function openPath(path: string) {
    try {
      await bridge.openPath(path);
    } catch (error) {
      onStatus(error instanceof Error ? error.message : String(error));
    }
  }

  async function openFile(path: string) {
    try {
      await bridge.openFile(path);
    } catch (error) {
      onStatus(error instanceof Error ? error.message : String(error));
    }
  }

  function dragFile(event: React.DragEvent, entry: LibraryEntry) {
    if (entry.isDirectory) return;
    event.preventDefault();
    event.stopPropagation();
    libraryDragActive.current = true;
    void bridge.dragLibraryFile(entry.path)
      .catch((error) => {
        onStatus(error instanceof Error ? error.message : String(error));
      })
      .finally(() => {
        libraryDragActive.current = false;
        suppressClickUntil.current = Date.now() + 400;
      });
  }

  function rejectLibraryDrop(event: React.DragEvent) {
    event.preventDefault();
    event.stopPropagation();
  }

  function preventClickAfterDragOut(event: React.MouseEvent) {
    if (!libraryDragActive.current && Date.now() > suppressClickUntil.current) return;
    event.preventDefault();
    event.stopPropagation();
  }

  async function moveLibrary() {
    const destinationParent = await bridge.chooseFolder();
    if (!destinationParent) return;
    const destination = joinPath(destinationParent, baseName(root));
    if (pathKey(destinationParent) === pathKey(parentPath(root))) {
      onStatus("Choose a different parent folder for the library.");
      return;
    }
    if (isInside(root, destinationParent)) {
      onStatus("The new library location cannot be inside the current library.");
      return;
    }
    setPendingAction({ kind: "move", destination });
  }

  async function confirmPendingAction() {
    const action = pendingAction;
    if (!action) return;
    setPendingAction(null);

    if (action.kind === "move") {
      setMoving(true);
      try {
        const result = await bridge.moveLibrary(root, parentPath(action.destination));
        const movedTo = result.destination;
        const nextSettings = { ...settings, outputDir: movedTo };
        onSettings(nextSettings);
        onStatus(result.cleanupWarning ?? ("Library moved to " + movedTo + "."));
      } catch (error) {
        onStatus(error instanceof Error ? error.message : String(error));
      } finally {
        setMoving(false);
      }
      return;
    }

    try {
      await bridge.deleteLibraryEntry(root, action.entry.path);
      onStatus(action.entry.name + " deleted.");
      if (section === "recent") {
        await refreshRecent();
      } else {
        await refresh(currentPath);
      }
    } catch (error) {
      onStatus(error instanceof Error ? error.message : String(error));
    }
  }

  function remove(entry: LibraryEntry) {
    setPendingAction({ kind: "delete", entry });
  }

  function handleClearTempHistory() {
    setLastClickedId(null);
    onClearHistory?.();
    setHistoryPage(1);
    void refresh(currentPath);
    void refreshRecent();
  }

  /*
   * Keep confirmation inside the Tauri surface so it matches the design
   * system instead of looking like a browser-owned localhost dialog.
   */
  function pendingActionCopy() {
    if (!pendingAction) return null;
    if (pendingAction.kind === "delete") {
      return {
        title: "Delete media?",
        message: "Delete " + pendingAction.entry.name + "? This cannot be undone.",
        confirm: "Delete file",
      };
    }
    return {
      title: "Move converted library?",
      message: "Move the converted library to " + pendingAction.destination + "? JaneConverter will keep the same library folder name.",
      confirm: "Move library",
    };
  }

  const totalHistoryPages = Math.max(1, Math.ceil(history.length / HISTORY_PAGE_SIZE));
  const safeHistoryPage = Math.min(Math.max(1, historyPage), totalHistoryPages);
  const pagedHistory = useMemo(
    () => history.slice((safeHistoryPage - 1) * HISTORY_PAGE_SIZE, safeHistoryPage * HISTORY_PAGE_SIZE),
    [history, safeHistoryPage]
  );

  const totalRecentPages = Math.max(1, Math.ceil(recentEntries.length / RECENT_PAGE_SIZE));
  const safeRecentPage = Math.min(Math.max(1, recentPage), totalRecentPages);
  const pagedRecentEntries = useMemo(
    () => recentEntries.slice((safeRecentPage - 1) * RECENT_PAGE_SIZE, safeRecentPage * RECENT_PAGE_SIZE),
    [recentEntries, safeRecentPage]
  );

  useEffect(() => {
    if (section !== "recent") return;
    const pending = pagedRecentEntries.filter((entry) => !requestedRecentPreviews.current.has(entry.path));
    if (!pending.length) return;
    for (const entry of pending) requestedRecentPreviews.current.add(entry.path);
    const token = recentRefreshSequence.current;
    void loadPreviews(pending, root, () => token === recentRefreshSequence.current, setRecentPreviews);
  }, [section, pagedRecentEntries, root]);

  const requestedHistoryIdsRef = useRef<Set<string>>(new Set());

  useEffect(() => {
    if (section !== "history") return;
    for (const item of pagedHistory) {
      if (item.totalBytes !== undefined || !item.exportPath || item.status === "failed") continue;
      if (requestedHistoryIdsRef.current.has(item.id)) continue;
      requestedHistoryIdsRef.current.add(item.id);
      void bridge.pathSize(item.exportPath).then((bytes) => {
        if (bytes > 0) {
          setHistorySizes((prev) => ({ ...prev, [item.id]: bytes }));
        }
      }).catch(() => {});
    }
  }, [section, pagedHistory]);

  const confirmation = pendingActionCopy();
  const atRoot = pathKey(currentPath) === pathKey(root);
  const visibleEntries = useMemo(
    () =>
      section === "recent"
        ? pagedRecentEntries
        : entries.filter((entry) => matchesMediaFilter(entry, mediaFilter)),
    [section, pagedRecentEntries, entries, mediaFilter],
  );
  const visiblePreviews = section === "recent" ? recentPreviews : previews;
  const activeLoading = section === "recent" ? recentLoading : loading;

  const removePreview = useCallback((path: string) => {
    const setPreview = section === "recent" ? setRecentPreviews : setPreviews;
    setPreview((current) => {
      if (!(path in current)) return current;
      const next = { ...current };
      delete next[path];
      return next;
    });
  }, [section]);

  const handleRowSelect = useCallback((path: string) => {
    setLastClickedId(path);
  }, []);

  const handleRowClearSelected = useCallback((path: string) => {
    setLastClickedId((current) => (current === path ? null : current));
  }, []);

  const handleRowOpenFile = useCallback((path: string) => {
    void openFile(path);
  }, []);

  const handleRowOpenPath = useCallback((path: string) => {
    void openPath(path);
  }, []);

  const handleRowRemove = useCallback((entry: LibraryEntry) => {
    remove(entry);
  }, []);

  const handleRowNavigate = useCallback((path: string) => {
    navigate(path);
  }, [root, onStatus]);

  const handleRowDragFile = useCallback((event: React.DragEvent, entry: LibraryEntry) => {
    dragFile(event, entry);
  }, [onStatus]);

  const handleRowContextMenu = useCallback((e: React.MouseEvent, entry: LibraryEntry) => {
    handleContextMenu(e, entry);
  }, []);

  return (
    <div
      className="mx-auto max-w-[1180px] space-y-5 pb-10"
      onClickCapture={preventClickAfterDragOut}
      onDropCapture={rejectLibraryDrop}
    >
      <div className="animate-fade-in flex flex-wrap items-end justify-between gap-4">
        <div>
          <div className="mono-label">Project library</div>
          <h1 className="mt-2 text-3xl font-semibold tracking-[-.04em] text-white">Converted media.</h1>
          <p className="mt-2 text-sm text-zinc-500">
            {section === "history"
              ? "Review conversion history, presets, quality, elapsed time, and operation outcomes."
              : section === "recent"
              ? "Find recent conversions and drag a file into another app."
              : "Browse converted media and drag a file into another app."}
          </p>
          <div className="mt-4 inline-flex rounded-xl border border-white/[0.08] bg-white/[0.025] p-1">
            <button
              type="button"
              aria-pressed={section === "explorer"}
              onClick={() => setSection("explorer")}
              className={"rounded-lg px-3 py-2 text-xs transition-colors " + (section === "explorer" ? "bg-white/[0.09] text-white" : "text-zinc-500 hover:text-zinc-300")}
            >
              Library
            </button>
            <button
              type="button"
              aria-pressed={section === "recent"}
              onClick={() => setSection("recent")}
              className={"rounded-lg px-3 py-2 text-xs transition-colors " + (section === "recent" ? "bg-white/[0.09] text-white" : "text-zinc-500 hover:text-zinc-300")}
            >
              Recents
            </button>
            <button
              type="button"
              aria-pressed={section === "history"}
              onClick={() => setSection("history")}
              className={"rounded-lg px-3 py-2 text-xs transition-colors " + (section === "history" ? "bg-white/[0.09] text-white" : "text-zinc-500 hover:text-zinc-300")}
            >
              History
            </button>
          </div>
          {section === "explorer" && (
            <div className="mt-2 inline-flex flex-wrap rounded-xl border border-white/[0.08] bg-white/[0.025] p-1" role="group" aria-label="Filter library by media type">
              {MEDIA_FILTERS.map((filter) => (
                <button
                  key={filter.id}
                  type="button"
                  aria-pressed={mediaFilter === filter.id}
                  onClick={() => setMediaFilter(filter.id)}
                  className={"rounded-lg px-3 py-2 text-xs transition-colors " + (mediaFilter === filter.id ? "bg-white/[0.09] text-white" : "text-zinc-500 hover:text-zinc-300")}
                >
                  {filter.label}
                </button>
              ))}
            </div>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {section === "history" ? (
            <button
              type="button"
              onClick={handleClearTempHistory}
              className="subtle-button flex items-center gap-2 px-3 py-2 text-xs text-rose-300 hover:border-rose-500/40"
            >
              <Trash2 className="size-3.5" /> Clear Temp History
            </button>
          ) : (
            <button type="button" onClick={() => void (section === "recent" ? refreshRecent() : refresh())} className="subtle-button flex items-center gap-2 px-3 py-2 text-xs">
              <RefreshCw className={"size-3.5 " + (activeLoading ? "animate-spin" : "")} /> Refresh
            </button>
          )}
        </div>
      </div>

      {section !== "history" && (
        <section className="panel space-y-3 p-4">
          {section === "explorer" && (
            <div className="flex flex-wrap items-center gap-2 text-xs text-zinc-500">
              <button
                type="button"
                disabled={atRoot}
                title={atRoot ? "Already at the library root" : "Go to the parent folder"}
                onClick={goBack}
                className={"subtle-button flex items-center gap-2 px-3 py-2 " + (atRoot ? "cursor-not-allowed opacity-40" : "")}
              >
                <ArrowLeft className="size-3.5" /> Back
              </button>
              <span className="truncate font-mono text-[11px] text-zinc-700">{currentPath}</span>
            </div>
          )}
          <div className={"flex flex-wrap items-center justify-between gap-3 " + (section === "explorer" ? "border-t border-white/[0.06] pt-3" : "")}>
            <div>
              <div className="text-xs text-zinc-400">Library root</div>
              <div className="mt-1 truncate font-mono text-[11px] text-zinc-600">{root}</div>
            </div>
            <div className="flex flex-wrap gap-2">
              <button type="button" onClick={() => void openPath(root)} className="subtle-button flex items-center gap-2 px-3 py-2 text-xs">
                <ExternalLink className="size-3.5" /> Open folder
              </button>
              <button type="button" disabled={moving} onClick={() => void moveLibrary()} className="subtle-button flex items-center gap-2 px-3 py-2 text-xs disabled:cursor-wait disabled:opacity-60">
                <FolderInput className={"size-3.5 " + (moving ? "animate-pulse" : "")} /> {moving ? "Moving library..." : "Move library"}
              </button>
            </div>
          </div>
        </section>
      )}

      {section === "history" ? (
        <section className="space-y-2.5">
          {!history.length && (
            <div className="panel py-14 text-center text-sm text-zinc-600">
              <History className="mx-auto mb-2 size-5 text-zinc-600" />
              No temporary conversion history recorded yet.
            </div>
          )}
          {pagedHistory.map((item) => {
            const succeeded = item.status === "succeeded";
            const isPartial = item.status === "partial";
            const hasExported = succeeded || isPartial;
            const itemBytes = item.totalBytes ?? historySizes[item.id];
            const isSelected = lastClickedId === item.id;
            return (
              <div
                key={item.id}
                data-selected={isSelected}
                onClick={() => setLastClickedId(item.id)}
                className={`cv-auto converted-item-card space-y-2.5 p-4 cursor-pointer ${
                  isSelected ? "is-last-clicked" : ""
                }`}
              >
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span
                        className={
                          "inline-flex items-center gap-1 rounded-md border px-2 py-0.5 text-[11px] font-medium " +
                          (succeeded
                            ? "border-emerald-400/30 bg-emerald-400/10 text-emerald-300"
                            : isPartial
                            ? "border-amber-400/30 bg-amber-400/10 text-amber-300"
                            : "border-rose-400/30 bg-rose-400/10 text-rose-300")
                        }
                      >
                        {succeeded ? (
                          <CheckCircle2 className="size-3" />
                        ) : isPartial ? (
                          <AlertTriangle className="size-3" />
                        ) : (
                          <XCircle className="size-3" />
                        )}
                        {succeeded ? "Succeeded" : isPartial ? "Partial" : "Failed"}
                      </span>
                      <span className="truncate text-sm font-medium text-white">{item.fileName}</span>
                    </div>
                    <div className="mt-1 flex flex-wrap items-center gap-2 font-mono text-[11px] text-zinc-500">
                      <span className="break-all">Source: {item.source}</span>
                      <button
                        type="button"
                        onClick={() => copySourcePath(item.id, item.source)}
                        className="inline-flex items-center gap-1 rounded bg-white/[0.04] px-1.5 py-0.5 text-[10px] text-zinc-400 transition-colors hover:bg-white/[0.08] hover:text-white"
                        aria-label={`Copy source path for ${item.fileName}`}
                        title={`Copy source path for ${item.fileName}`}
                      >
                        {copiedSourceId === item.id ? (
                          <>
                            <Check size={11} className="text-emerald-400" />
                            <span className="text-emerald-400">Copied</span>
                          </>
                        ) : (
                          <>
                            <Copy size={11} />
                            <span>Copy</span>
                          </>
                        )}
                      </button>
                    </div>
                  </div>
                  <div className="flex flex-wrap items-center gap-1.5 text-xs">
                    <span className="rounded-md border border-white/[0.08] bg-white/[0.03] px-2 py-0.5 text-zinc-300">
                      Preset: {item.presetName}
                    </span>
                    <span
                      className="rounded-md border px-2 py-0.5 font-mono text-xs"
                      style={{
                        borderColor: "var(--accent-glow, rgba(197, 43, 104, 0.35))",
                        backgroundColor: "var(--accent-subtle, rgba(197, 43, 104, 0.12))",
                        color: "var(--accent-color, #c52b68)",
                      }}
                    >
                      {item.formatLabel}
                    </span>
                    <span className="rounded-md border border-white/[0.08] bg-white/[0.03] px-2 py-0.5 text-zinc-300">
                      {item.qualityLabel}
                    </span>
                    {itemBytes !== undefined && itemBytes > 0 && (
                      <span className="inline-flex items-center gap-1 rounded-md border border-white/[0.08] bg-white/[0.03] px-2 py-0.5 font-mono text-zinc-400">
                        <HardDrive className="size-3 text-zinc-500" />
                        {formatBytes(itemBytes)}
                      </span>
                    )}
                    <span className="inline-flex items-center gap-1 rounded-md border border-white/[0.08] bg-white/[0.03] px-2 py-0.5 font-mono text-zinc-400">
                      <Clock className="size-3 text-zinc-500" />
                      {formatElapsedMs(item.elapsedMs)}
                    </span>
                    <button
                      type="button"
                      onClick={(e) => {
                        e.stopPropagation();
                        if (lastClickedId === item.id) setLastClickedId(null);
                        onRemoveHistoryItem?.(item.id);
                      }}
                      className="grid size-7 place-items-center rounded-lg text-zinc-500 transition-colors hover:bg-red-500/10 hover:text-red-300"
                      aria-label={`Delete history entry for ${item.fileName}`}
                      title={`Delete ${item.fileName} from history`}
                    >
                      <Trash2 size={14} />
                    </button>
                  </div>
                </div>
                {item.fallbackNote && (
                  <div className="rounded-lg border border-amber-400/25 bg-amber-400/10 px-3 py-1.5 text-xs text-amber-200">
                    {item.fallbackNote}
                  </div>
                )}
                {item.errorMessage && !succeeded && (
                  <div className="rounded-lg border border-rose-500/20 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
                    {item.errorMessage}
                  </div>
                )}
                <div className="flex flex-wrap items-center justify-between gap-2 border-t border-white/[0.06] pt-2.5">
                  <div className="min-w-0 flex-1 truncate font-mono text-[11px] text-zinc-500">
                    {hasExported ? `Exported: ${item.exportPath}` : `Source: ${item.source}`}
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    <button
                      type="button"
                      onClick={(e) => {
                        e.stopPropagation();
                        setLastClickedId(item.id);
                        copySourcePath(item.id, item.source);
                      }}
                      className="subtle-button flex items-center gap-1.5 px-3 py-1.5 text-xs"
                      aria-label={`Copy source path for ${item.fileName}`}
                      title={`Copy source path for ${item.fileName}`}
                    >
                      {copiedSourceId === item.id ? (
                        <>
                          <Check className="size-3.5 text-emerald-400" />
                          <span className="text-emerald-400">Copied Source</span>
                        </>
                      ) : (
                        <>
                          <Copy className="size-3.5 text-zinc-400" />
                          <span>Copy Source Path</span>
                        </>
                      )}
                    </button>
                    {hasExported && (
                      <>
                        <button
                          type="button"
                          draggable
                          onDragStartCapture={(event) => {
                            event.preventDefault();
                            event.stopPropagation();
                            setLastClickedId(item.id);
                            libraryDragActive.current = true;
                            void bridge.dragLibraryFile(item.exportPath)
                              .catch((error) => {
                                onStatus(error instanceof Error ? error.message : String(error));
                              })
                              .finally(() => {
                                libraryDragActive.current = false;
                                suppressClickUntil.current = Date.now() + 400;
                              });
                          }}
                          onClick={(e) => {
                            e.stopPropagation();
                            setLastClickedId(item.id);
                            onStatus("Drag this button into another app (e.g. FL Studio, Explorer, or Discord).");
                          }}
                          className="subtle-button flex items-center gap-1.5 px-3 py-1.5 text-xs cursor-grab active:cursor-grabbing"
                          title="Drag this file into another app"
                          aria-label={`Drag ${item.fileName} into another app`}
                        >
                          <GripVertical className="size-3.5" style={{ color: "var(--accent-color)" }} /> Drag File
                        </button>
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation();
                            setLastClickedId(item.id);
                            void openFile(item.exportPath);
                          }}
                          className="subtle-button flex items-center gap-1.5 px-3 py-1.5 text-xs"
                        >
                          <Play className="size-3" style={{ color: "var(--accent-color)" }} /> Open File
                        </button>
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation();
                            setLastClickedId(item.id);
                            void openPath(item.exportPath);
                          }}
                          className="subtle-button flex items-center gap-1.5 px-3 py-1.5 text-xs"
                        >
                          <FolderOpen className="size-3.5" /> Open Path
                        </button>
                      </>
                    )}
                  </div>
                </div>
              </div>
            );
          })}
          {totalHistoryPages > 1 && (
            <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-white/[0.08] bg-white/[0.025] px-4 py-3">
              <div className="text-xs text-zinc-400">
                Showing <span className="font-medium text-white">{(safeHistoryPage - 1) * HISTORY_PAGE_SIZE + 1}</span>–
                <span className="font-medium text-white">{Math.min(safeHistoryPage * HISTORY_PAGE_SIZE, history.length)}</span> of{" "}
                <span className="font-medium text-white">{history.length}</span> entries
              </div>
              <div className="flex items-center gap-1.5">
                <button
                  type="button"
                  disabled={safeHistoryPage <= 1}
                  onClick={() => setHistoryPage((prev) => Math.max(1, prev - 1))}
                  className="subtle-button flex items-center gap-1 px-2.5 py-1 text-xs disabled:pointer-events-none disabled:opacity-40"
                  aria-label="Previous history page"
                >
                  <ChevronLeft className="size-3.5" /> Previous
                </button>
                <span className="px-2 text-xs font-mono text-zinc-300">
                  {safeHistoryPage} / {totalHistoryPages}
                </span>
                <button
                  type="button"
                  disabled={safeHistoryPage >= totalHistoryPages}
                  onClick={() => setHistoryPage((prev) => Math.min(totalHistoryPages, prev + 1))}
                  className="subtle-button flex items-center gap-1 px-2.5 py-1 text-xs disabled:pointer-events-none disabled:opacity-40"
                  aria-label="Next history page"
                >
                  Next <ChevronRight className="size-3.5" />
                </button>
              </div>
            </div>
          )}
        </section>
      ) : (
        <section className="space-y-2">
          {!visibleEntries.length && <div className="panel py-14 text-center text-sm text-zinc-600">{activeLoading ? "Scanning converted media..." : section === "recent" ? "No recent conversions found in this library." : mediaFilter === "all" ? "No converted media found in this folder." : `No ${MEDIA_FILTERS.find((filter) => filter.id === mediaFilter)?.label.toLowerCase()} found in this folder.`}</div>}
          {visibleEntries.slice(0, 500).map((entry) => (
            <LibraryEntryRow
              key={entry.path}
              entry={entry}
              preview={visiblePreviews[entry.path]}
              elapsed={entryElapsedMs(entry)}
              isSelected={lastClickedId === entry.path}
              showParent={section === "recent"}
              onSelect={handleRowSelect}
              onNavigate={handleRowNavigate}
              onOpenFile={handleRowOpenFile}
              onOpenPath={handleRowOpenPath}
              onRemove={handleRowRemove}
              onDragFile={handleRowDragFile}
              onContextMenu={handleRowContextMenu}
              onRemovePreview={removePreview}
              onClearSelectedIfMatch={handleRowClearSelected}
            />
          ))}
          {section === "recent" && totalRecentPages > 1 && (
            <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-white/[0.08] bg-white/[0.025] px-4 py-3">
              <div className="text-xs text-zinc-400">
                Showing <span className="font-medium text-white">{(safeRecentPage - 1) * RECENT_PAGE_SIZE + 1}</span>–
                <span className="font-medium text-white">{Math.min(safeRecentPage * RECENT_PAGE_SIZE, recentEntries.length)}</span> of{" "}
                <span className="font-medium text-white">{recentEntries.length}</span> items
              </div>
              <div className="flex items-center gap-1.5">
                <button
                  type="button"
                  disabled={safeRecentPage <= 1}
                  onClick={() => setRecentPage((prev) => Math.max(1, prev - 1))}
                  className="subtle-button flex items-center gap-1 px-2.5 py-1 text-xs disabled:pointer-events-none disabled:opacity-40"
                  aria-label="Previous recent page"
                >
                  <ChevronLeft className="size-3.5" /> Previous
                </button>
                <span className="px-2 text-xs font-mono text-zinc-300">
                  {safeRecentPage} / {totalRecentPages}
                </span>
                <button
                  type="button"
                  disabled={safeRecentPage >= totalRecentPages}
                  onClick={() => setRecentPage((prev) => Math.min(totalRecentPages, prev + 1))}
                  className="subtle-button flex items-center gap-1 px-2.5 py-1 text-xs disabled:pointer-events-none disabled:opacity-40"
                  aria-label="Next recent page"
                >
                  Next <ChevronRight className="size-3.5" />
                </button>
              </div>
            </div>
          )}
          {visibleEntries.length > 500 && <div className="text-center text-[11px] text-zinc-700">Showing the first 500 items to keep the library responsive.</div>}
          {!activeLoading && visibleEntries.length > 0 && Object.keys(visiblePreviews).length === 0 && (
            <div className="flex items-center justify-center gap-2 pt-2 text-[11px] text-zinc-700">
              <ImageIcon size={13} /> Covers and previews appear when embedded artwork or a supported video frame is available.
            </div>
          )}
        </section>
      )}

      {contextMenu && (
        <div
          style={{
            position: "fixed",
            left: `${contextMenu.x}px`,
            top: `${contextMenu.y}px`,
            zIndex: 9999,
          }}
          className="context-menu min-w-[220px] rounded-xl border border-white/[0.12] bg-[#0c0914]/95 p-1.5 shadow-2xl shadow-black/80 backdrop-blur-md animate-in fade-in zoom-in-95 duration-100"
          onClick={(e) => e.stopPropagation()}
        >
          <div className="border-b border-white/[0.06] px-3 py-2">
            <div className="truncate text-xs font-semibold text-white">{contextMenu.entry.name}</div>
            <div className="text-[10px] text-zinc-500">
              {contextMenu.entry.isDirectory ? "Folder" : `${contextMenu.entry.extension} File`}
            </div>
            <div className="mt-1.5 flex items-center justify-between rounded-lg border border-white/[0.06] bg-white/[0.03] px-2 py-1 text-[11px]">
              <span className="inline-flex items-center gap-1 text-zinc-400">
                <Clock size={11} style={{ color: "var(--accent-color)" }} /> Conversion time
              </span>
              <span className="font-mono text-zinc-200">
                {formatElapsedMs(entryElapsedMs(contextMenu.entry))}
              </span>
            </div>
          </div>

          <div className="mt-1 space-y-0.5">
            {contextMenu.entry.isDirectory ? (
              <>
                <button
                  type="button"
                  onClick={() => {
                    navigate(contextMenu.entry.path);
                    setContextMenu(null);
                  }}
                  className="flex w-full items-center gap-2.5 rounded-lg px-2.5 py-1.5 text-left text-xs text-zinc-200 transition-colors hover:bg-[var(--accent-subtle)] hover:text-white"
                >
                  <FolderOpen size={13} style={{ color: "var(--accent-color)" }} /> Open folder
                </button>
                <button
                  type="button"
                  onClick={() => {
                    void openPath(contextMenu.entry.path);
                    setContextMenu(null);
                  }}
                  className="flex w-full items-center gap-2.5 rounded-lg px-2.5 py-1.5 text-left text-xs text-zinc-200 transition-colors hover:bg-white/[0.06]"
                >
                  <ExternalLink size={13} className="text-zinc-400" /> Show in File Explorer
                </button>
              </>
            ) : (
              <>
                <button
                  type="button"
                  onClick={() => {
                    void openFile(contextMenu.entry.path);
                    setContextMenu(null);
                  }}
                  className="flex w-full items-center gap-2.5 rounded-lg px-2.5 py-1.5 text-left text-xs text-zinc-200 transition-colors hover:bg-[var(--accent-subtle)] hover:text-white"
                >
                  <Play size={13} style={{ color: "var(--accent-color)" }} /> Open / Play file
                </button>
                <button
                  type="button"
                  onClick={() => {
                    void openPath(contextMenu.entry.path);
                    setContextMenu(null);
                  }}
                  className="flex w-full items-center gap-2.5 rounded-lg px-2.5 py-1.5 text-left text-xs text-zinc-200 transition-colors hover:bg-white/[0.06]"
                >
                  <FolderOpen size={13} className="text-zinc-400" /> Show in File Explorer
                </button>
              </>
            )}

            <button
              type="button"
              onClick={() => {
                void navigator.clipboard.writeText(contextMenu.entry.path);
                onStatus(`Copied path for ${contextMenu.entry.name}`);
                setContextMenu(null);
              }}
              className="flex w-full items-center gap-2.5 rounded-lg px-2.5 py-1.5 text-left text-xs text-zinc-200 transition-colors hover:bg-white/[0.06]"
            >
              <Copy size={13} className="text-zinc-400" /> Copy full path
            </button>

            <div className="my-1 border-t border-white/[0.06]" />

            <button
              type="button"
              onClick={() => {
                const target = contextMenu.entry;
                setContextMenu(null);
                remove(target);
              }}
              className="flex w-full items-center gap-2.5 rounded-lg px-2.5 py-1.5 text-left text-xs text-red-400 transition-colors hover:bg-red-500/15 hover:text-red-300"
            >
              <Trash2 size={13} /> {contextMenu.entry.isDirectory ? "Delete folder" : "Delete file"}
            </button>
          </div>
        </div>
      )}

      {pendingAction && confirmation && (
        <div
          className="animate-fade-in fixed inset-0 z-[80] grid place-items-center bg-black/70 p-4 backdrop-blur-sm"
          role="presentation"
          onMouseDown={(event) => {
            if (event.target === event.currentTarget) setPendingAction(null);
          }}
        >
          <div
            role="dialog"
            aria-modal="true"
            aria-labelledby="library-confirm-title"
            aria-describedby="library-confirm-description"
            className="panel w-full max-w-md border border-white/[0.10] bg-[#090812]/95 p-5 shadow-2xl shadow-black/60"
            onMouseDown={(event) => event.stopPropagation()}
          >
            <div className="flex items-start gap-3">
              <div className={"grid size-10 shrink-0 place-items-center rounded-xl border " + (pendingAction.kind === "delete" ? "border-red-400/20 bg-red-400/10 text-red-300" : "border-[var(--accent-glow)] bg-[var(--accent-subtle)] text-[var(--accent-color)]")}>
                {pendingAction.kind === "delete" ? <Trash2 size={17} /> : <AlertTriangle size={17} />}
              </div>
              <div className="min-w-0">
                <h2 id="library-confirm-title" className="text-base font-medium text-white">{confirmation.title}</h2>
                <p id="library-confirm-description" className="mt-2 break-words text-sm leading-6 text-zinc-400">{confirmation.message}</p>
              </div>
            </div>
            <div className="mt-6 flex justify-end gap-2">
              <button ref={cancelConfirmRef} type="button" onClick={() => setPendingAction(null)} className="subtle-button px-3 py-2 text-xs">
                Cancel
              </button>
              <button type="button" onClick={() => void confirmPendingAction()} className={"rounded-lg border px-3 py-2 text-xs transition-colors " + (pendingAction.kind === "delete" ? "border-red-400/25 bg-red-400/10 text-red-200 hover:bg-red-400/20" : "border-[var(--accent-glow)] bg-[var(--accent-subtle)] text-white hover:brightness-110")}>
                {confirmation.confirm}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
