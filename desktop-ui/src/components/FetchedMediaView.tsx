import { useEffect, useRef, useState } from "react";
import { AlertCircle, AlertTriangle, ArrowRight, Box, Check, CheckCircle2, Copy, ExternalLink, FileAudio, FileImage, FileVideo, FolderOpen, HelpCircle, Info, LoaderCircle, LockKeyhole, Radio, RefreshCw, ShieldCheck, Trash2, X } from "lucide-react";
import type { AccessStatus, ConverterSettings, FetchedMedia } from "../bridge";
import { bridge } from "../bridge";
import { formatBytes } from "../options";
import { baseName, isInside, joinPath, parentPath, pathKey } from "../utils/paths";

function MediaIcon({ kind }: { kind: FetchedMedia["mediaKind"] }) {
  if (kind === "image") return <FileImage className="size-5 text-sky-300" />;
  if (kind === "audio") return <FileAudio className="size-5 text-emerald-300" />;
  if (kind === "stream") return <Radio className="size-5 text-amber-300" />;
  if (kind === "model") return <Box className="size-5 text-purple-300" />;
  return <FileVideo className="size-5 text-[#d75b88]" />;
}

export function FetchedMediaView({ access, settings, onSettings, onSelect, onDiscard, onStatus, onCreateAccess, onClearAccess }: {
  access: AccessStatus;
  settings: ConverterSettings;
  onSettings: (next: ConverterSettings) => void;
  onSelect: (item: FetchedMedia) => void;
  onDiscard: (item: FetchedMedia) => void;
  onStatus: (message: string) => void;
  onCreateAccess?: () => Promise<AccessStatus>;
  onClearAccess?: () => Promise<void>;
}) {
  const [items, setItems] = useState<FetchedMedia[]>([]);
  const [thumbnails, setThumbnails] = useState<Record<string, string>>({});
  const [discarding, setDiscarding] = useState<string | null>(null);
  const [moving, setMoving] = useState(false);
  const [pendingMove, setPendingMove] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const [accessBusy, setAccessBusy] = useState(false);
  const [accessNotice, setAccessNotice] = useState<string | null>(null);
  const [accessNoticeTone, setAccessNoticeTone] = useState<"info" | "success" | "error">("info");
  const [showGuide, setShowGuide] = useState(false);
  const [copiedPath, setCopiedPath] = useState(false);
  const copiedPathTimerRef = useRef<number | null>(null);
  const refreshInFlight = useRef(false);
  const mountedRef = useRef(true);
  const thumbnailPaths = useRef(new Set<string>());

  useEffect(() => {
    return () => {
      if (copiedPathTimerRef.current !== null) {
        window.clearTimeout(copiedPathTimerRef.current);
      }
    };
  }, []);

  useEffect(() => {
    if (!pendingMove) return;
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setPendingMove(null);
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [pendingMove]);

  const refresh = async (manual = false) => {
    if (refreshInFlight.current) return;
    refreshInFlight.current = true;
    if (manual) setRefreshing(true);
    try {
      const next = await bridge.fetchedMedia();
      if (!mountedRef.current) return;
      setItems((current) => {
        if (
          current.length === next.length &&
          current.every((item, idx) => {
            const other = next[idx];
            return (
              item.path === other.path &&
              item.size === other.size &&
              item.name === other.name &&
              item.title === other.title &&
              item.mediaKind === other.mediaKind &&
              item.captureMode === other.captureMode &&
              item.captureMethod === other.captureMethod
            );
          })
        ) {
          return current;
        }
        return next;
      });
      const validPaths = new Set(next.map((item) => item.path));
      setThumbnails((current) => {
        const keys = Object.keys(current);
        let pruned = false;
        for (const key of keys) {
          if (!validPaths.has(key)) {
            pruned = true;
            break;
          }
        }
        if (!pruned) return current;
        return Object.fromEntries(
          Object.entries(current).filter(([path]) => validPaths.has(path)),
        );
      });
      for (const path of Array.from(thumbnailPaths.current)) {
        if (!validPaths.has(path)) thumbnailPaths.current.delete(path);
      }
      const pending = next.filter((item) => !thumbnailPaths.current.has(item.path));
      if (pending.length === 0) return;
      const previews: Array<readonly [string, string | null]> = [];
      let cursor = 0;
      const workerCount = Math.min(3, pending.length);
      await Promise.all(
        Array.from({ length: workerCount }, async () => {
          while (cursor < pending.length) {
            const index = cursor++;
            const item = pending[index];
            if (!item) break;
            try {
              previews.push([item.path, await bridge.fetchedMediaThumbnail(item.path)] as const);
            } catch (_) {
              previews.push([item.path, null] as const);
            }
          }
        }),
      );
      if (mountedRef.current) {
        setThumbnails((current) => {
          let changed = false;
          const updated = { ...current };
          for (const [path, preview] of previews) {
            thumbnailPaths.current.add(path);
            if (preview && updated[path] !== preview) {
              updated[path] = preview;
              changed = true;
            }
          }
          return changed ? updated : current;
        });
      }
    } catch (error) {
      if (mountedRef.current) onStatus(error instanceof Error ? error.message : String(error));
    } finally {
      refreshInFlight.current = false;
      if (mountedRef.current && manual) setRefreshing(false);
    }
  };

  useEffect(() => {
    mountedRef.current = true;
    void refresh();
    if (!access.active) {
      return () => {
        mountedRef.current = false;
      };
    }
    const timer = window.setInterval(() => {
      if (!document.hidden) void refresh();
    }, 2000);
    const onVisibilityChange = () => {
      if (!document.hidden) void refresh();
    };
    document.addEventListener("visibilitychange", onVisibilityChange);
    return () => {
      mountedRef.current = false;
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisibilityChange);
    };
  }, [access.active, access.captureCount]);

  async function chooseMoveFolder() {
    const destinationParent = await bridge.chooseFolder();
    if (!destinationParent) return;
    if (pathKey(destinationParent) === pathKey(parentPath(settings.fetchedDir))) {
      onStatus("Choose a different parent folder for the media capturer folder.");
      return;
    }
    if (isInside(settings.fetchedDir, destinationParent)) {
      onStatus("The new media capturer location cannot be inside the current folder.");
      return;
    }
    setPendingMove(destinationParent);
  }

  async function confirmMove() {
    const destinationParent = pendingMove;
    if (!destinationParent) return;
    setPendingMove(null);
    setMoving(true);
    try {
      const result = await bridge.moveFetchedFolder(settings.fetchedDir, destinationParent);
      const movedTo = result.destination;
      onSettings({ ...settings, fetchedDir: movedTo });
      onStatus(result.cleanupWarning ?? ("Media capturer folder moved to " + movedTo + "."));
    } catch (error) {
      onStatus(error instanceof Error ? error.message : String(error));
    } finally {
      setMoving(false);
    }
  }

  const discard = async (item: FetchedMedia) => {
    setDiscarding(item.path);
    try {
      await bridge.discardFetchedMedia(item.path);
      setItems((current) => current.filter((entry) => entry.path !== item.path));
      setThumbnails((current) => {
        const updated = { ...current };
        delete updated[item.path];
        return updated;
      });
      thumbnailPaths.current.delete(item.path);
      onDiscard(item);
      onStatus(item.name + " discarded.");
    } catch (error) {
      onStatus(error instanceof Error ? error.message : String(error));
    } finally {
      setDiscarding(null);
    }
  };

  async function handleCreateAccess() {
    if (accessBusy) return;
    setAccessBusy(true);
    setAccessNotice(null);
    try {
      let nextAccess: AccessStatus | undefined;
      if (onCreateAccess) {
        nextAccess = await onCreateAccess();
      } else {
        nextAccess = await bridge.createAccessLink("");
      }
      if (nextAccess?.link) {
        try {
          await bridge.openUrl(nextAccess.link);
        } catch {
          // Best effort if access handler opened link
        }
      }
      setAccessNoticeTone("success");
      setAccessNotice("Access page opened in your browser. Complete pairing in the extension.");
      onStatus("Access page opened. Complete pairing in the browser extension.");
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      setAccessNoticeTone("error");
      setAccessNotice(msg);
      onStatus(msg);
    } finally {
      setAccessBusy(false);
    }
  }

  async function handleClearAccess() {
    if (accessBusy) return;
    setAccessBusy(true);
    setAccessNotice(null);
    try {
      if (onClearAccess) {
        await onClearAccess();
      } else {
        await bridge.clearAccessLink();
      }
      setAccessNoticeTone("info");
      setAccessNotice("Browser access session cleared.");
      onStatus("Browser access session cleared.");
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      setAccessNoticeTone("error");
      setAccessNotice(msg);
      onStatus(msg);
    } finally {
      setAccessBusy(false);
    }
  }

  return (
    <section className="space-y-5">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <div className="mono-label">BROWSER MEDIA CAPTURER</div>
          <h1 className="mt-3 text-3xl font-semibold tracking-tight text-white">Media Capturer</h1>
          <p className="mt-2 max-w-2xl text-sm leading-relaxed text-zinc-500">Automatically captures media from your browser and saves it temporarily. The files remain here until you choose what to save, convert, or discard.</p>
        </div>
        <div className="flex items-center gap-2 text-xs text-zinc-500">
          <button
            type="button"
            onClick={() => setShowGuide(true)}
            className="subtle-button flex items-center gap-1.5 px-3 py-1.5 text-xs text-pink-300 border-[#c52b68]/30 hover:border-[#c52b68]/60"
            title="How to install and use the browser extension"
          >
            <HelpCircle className="size-3.5 text-[#d75b88]" />
            Extension guide
          </button>
          <button type="button" aria-label="Refresh media capturer" title="Refresh media capturer" disabled={refreshing} onClick={() => void refresh(true)} className="subtle-button grid size-7 place-items-center rounded-full disabled:cursor-wait disabled:opacity-60"><RefreshCw className={"size-3.5 " + (refreshing ? "animate-spin" : "")} /></button>
          {items.length + (access.active ? " item" : " saved item") + (items.length === 1 ? "" : "s")}
        </div>
      </div>

      {/* Browser Extension Bridge & Session Pairing Card */}
      <div className="panel p-5">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-2 text-sm font-medium text-zinc-200">
              <LockKeyhole className="size-4 text-zinc-400" />
              <span>Browser Extension Bridge</span>
              <span
                className={`rounded-md border px-2 py-0.5 font-mono text-[10px] uppercase ${
                  access.bridgeConnected
                    ? "border-emerald-400/30 bg-emerald-400/10 text-emerald-300"
                    : access.browser
                    ? "border-emerald-400/30 bg-emerald-400/10 text-emerald-300"
                    : access.active
                    ? "border-amber-400/30 bg-amber-400/10 text-amber-300"
                    : "border-white/[0.10] bg-white/[0.03] text-zinc-400"
                }`}
              >
                {access.bridgeConnected
                  ? `Connected (${access.browser || "Active"})`
                  : access.browser
                  ? `Access in ${access.browser}`
                  : access.active
                  ? "Access page open"
                  : "Standby"}
              </span>
            </div>
            <p className="mt-1.5 text-xs leading-relaxed text-zinc-400">
              {access.bridgeConnected
                ? `Browser Capture extension is connected through ${access.browser || "your browser"}. Captured items stream directly into this tab.`
                : access.active
                ? "The authorization page is open in your browser. Open the JaneConverter Browser Capture extension and click confirm to begin sending media."
                : "For websites with DRM or visual-only players that cannot be fetched by URL, pair the JaneConverter Browser Bridge extension to capture media from active browser tabs."}
            </p>
          </div>
          <div className="flex items-center gap-2">
            {access.active ? (
              <>
                {access.link ? (
                  <button
                    type="button"
                    disabled={accessBusy}
                    onClick={() => void bridge.openUrl(access.link)}
                    className="subtle-button flex items-center gap-1.5 px-3 py-2 text-xs text-zinc-300 hover:text-white disabled:cursor-not-allowed disabled:opacity-50"
                  >
                    <ExternalLink className="size-3.5" />
                    Open access page
                  </button>
                ) : null}
                <button
                  type="button"
                  disabled={accessBusy}
                  onClick={() => void handleClearAccess()}
                  className="subtle-button px-3 py-2 text-xs text-zinc-300 hover:text-white disabled:cursor-not-allowed disabled:opacity-50"
                >
                  {accessBusy ? "Disconnecting..." : "Clear access"}
                </button>
              </>
            ) : (
              <button
                type="button"
                disabled={accessBusy}
                onClick={() => void handleCreateAccess()}
                className="primary-button flex items-center gap-2 px-3.5 py-2 text-xs disabled:cursor-not-allowed disabled:opacity-50"
              >
                {accessBusy ? <LoaderCircle className="size-3.5 animate-spin" /> : <ShieldCheck className="size-3.5" />}
                {accessBusy ? "Opening access page..." : "Create access link"}
              </button>
            )}
          </div>
        </div>
        {accessNotice && (
          <div
            role="status"
            aria-live="polite"
            className={`mt-3 flex items-start gap-2 rounded-lg border px-3 py-2.5 text-[11px] leading-relaxed ${
              accessNoticeTone === "success"
                ? "border-emerald-400/20 bg-emerald-400/[0.05] text-emerald-300"
                : accessNoticeTone === "error"
                ? "border-rose-400/20 bg-rose-400/[0.05] text-rose-300"
                : "border-white/[0.08] bg-white/[0.025] text-zinc-400"
            }`}
          >
            {accessNoticeTone === "success" ? (
              <CheckCircle2 className="mt-0.5 size-3.5 shrink-0" />
            ) : accessNoticeTone === "error" ? (
              <AlertCircle className="mt-0.5 size-3.5 shrink-0" />
            ) : (
              <Info className="mt-0.5 size-3.5 shrink-0" />
            )}
            <span>{accessNotice}</span>
          </div>
        )}
      </div>

      <div className="panel p-5">
        <div className="flex items-center gap-2 text-sm font-medium text-zinc-200"><FolderOpen className="size-4 text-zinc-500" /> Media Capturer folder</div>
        <p className="mt-2 text-xs leading-relaxed text-zinc-600">New browser captures are saved here instead of a disposable session folder. You can change this location at any time; new access sessions will use the selected folder.</p>
        <div className="mt-3 flex gap-2">
          <input aria-label="Media Capturer folder" value={settings.fetchedDir} onChange={(event) => onSettings({ ...settings, fetchedDir: event.target.value })} className="field min-w-0 flex-1 px-3 py-2.5 text-sm" />
          <button type="button" className="subtle-button px-3 text-xs" onClick={async () => { const path = await bridge.chooseFolder(); if (path) onSettings({ ...settings, fetchedDir: path }); }}>Browse</button>
          <button type="button" className="subtle-button flex items-center gap-2 px-3 text-xs" onClick={() => void bridge.openPath(settings.fetchedDir)}><FolderOpen className="size-3.5" /> Open folder</button>
          <button type="button" disabled={moving || access.active} title={access.active ? "Clear browser access before moving this folder" : "Move the media capturer folder"} className="subtle-button flex items-center gap-2 px-3 text-xs disabled:cursor-not-allowed disabled:opacity-50" onClick={() => void chooseMoveFolder()}><FolderOpen className={"size-3.5 " + (moving ? "animate-pulse" : "")} /> {moving ? "Moving folder..." : "Move capturer folder"}</button>
        </div>
      </div>
      {!items.length ? (
        <div className="panel p-10 text-center text-sm text-zinc-500">{access.active ? "Your Media Capturer is ready. Capture media from the active browser page and it will appear here automatically." : "No captured media is saved yet. Pair your browser extension above and capture media from any active tab to begin."}</div>
      ) : (
        <div className="space-y-2">
          {items.map((item, index) => (
            <div key={item.path} className="panel flex flex-wrap items-center gap-4 p-4">
              <div className="grid size-16 shrink-0 place-items-center overflow-hidden rounded-xl border border-white/[0.08] bg-black/20">
                {thumbnails[item.path]
                  ? <img src={thumbnails[item.path]} alt={item.title || item.name} className="size-full object-cover" />
                  : <MediaIcon kind={item.mediaKind} />}
              </div>
              <div className="min-w-0 flex-1">
                <div className="truncate text-sm text-zinc-200">{item.title || item.name || ("Capture " + (index + 1))}</div>
                {item.captureMethod && <div className="text-xs text-zinc-500">{item.captureMethod === "rendered" ? "Captured from playback; original quality is not guaranteed." : `Source capture: ${item.captureMethod}`}</div>}
                <div className="mt-1 truncate text-xs text-zinc-600">{item.name} · {item.mediaKind === "stream" ? "Stream Manifest" : item.mediaKind === "model" ? "3D Model Asset" : item.mediaKind} · {formatBytes(item.size)} · {item.captureMode === "sequence" ? "Story sequence" : item.captureMode === "collect" ? "Collect mode" : item.captureMode === "network" ? "Network compatibility" : "Saved file"}</div>
              </div>
              <div className="flex shrink-0 items-center gap-2">
                <button type="button" className="subtle-button px-3 py-2 text-xs" onClick={() => void bridge.openFile(item.path)}>{item.mediaKind === "model" ? "Open 3D model" : "Open file"}</button>
                <button type="button" className="subtle-button flex items-center gap-2 px-3 py-2 text-xs" onClick={() => void bridge.openPath(item.path)}><FolderOpen className="size-3.5" /> Open path</button>
                <button type="button" className="primary-button flex items-center gap-2 px-3 py-2 text-xs" onClick={() => onSelect(item)}>{item.mediaKind === "stream" ? "Remux to MP4" : "Use for conversion"} <ArrowRight className="size-3.5" /></button>
                <button type="button" className="subtle-button px-3 py-2 text-xs text-rose-300" aria-label={"Discard " + item.name} disabled={discarding === item.path} onClick={() => void discard(item)}>
                  <Trash2 className="size-3.5" />
                </button>
              </div>
            </div>
          ))}
        </div>
      )}
      {pendingMove && (
        <div className="fixed inset-0 z-50 grid place-items-center bg-black/60 p-6" role="presentation">
          <div className="panel w-full max-w-md p-5" role="dialog" aria-modal="true" aria-labelledby="fetched-folder-move-title" aria-describedby="fetched-folder-move-description">
            <div className="flex items-start gap-3">
              <div className="grid size-10 shrink-0 place-items-center rounded-xl border border-[#d75b88]/20 bg-[#d75b88]/10 text-[#e68aae]"><AlertTriangle size={17} /></div>
              <div>
                <h2 id="fetched-folder-move-title" className="text-base font-medium text-white">Move media capturer folder?</h2>
                <p id="fetched-folder-move-description" className="mt-2 break-words text-sm leading-6 text-zinc-400">Move this folder to {joinPath(pendingMove, baseName(settings.fetchedDir))}? New captures will use the new location.</p>
              </div>
            </div>
            <div className="mt-5 flex justify-end gap-2">
              <button type="button" className="subtle-button px-3 py-2 text-xs" onClick={() => setPendingMove(null)}>Cancel</button>
              <button type="button" disabled={moving} className="primary-button px-3 py-2 text-xs disabled:cursor-wait disabled:opacity-60" onClick={() => void confirmMove()}>{moving ? "Moving..." : "Move folder"}</button>
            </div>
          </div>
        </div>
      )}
      {showGuide && (
        <div className="fixed inset-0 z-50 grid place-items-center bg-black/65 p-6" role="presentation" onMouseDown={(e) => { if (e.target === e.currentTarget) setShowGuide(false); }}>
          <div className="panel relative w-full max-w-xl p-6" role="dialog" aria-modal="true" aria-labelledby="extension-guide-title">
            <button type="button" onClick={() => setShowGuide(false)} className="absolute right-4 top-4 grid size-8 place-items-center rounded-lg text-zinc-500 hover:bg-white/[0.06] hover:text-zinc-200" aria-label="Close guide"><X className="size-4" /></button>
            <div className="mono-label">LOOPBACK BROWSER BRIDGE</div>
            <h2 id="extension-guide-title" className="mt-2 text-xl font-semibold text-white">How to Install & Use the Browser Extension</h2>
            <p className="mt-2 text-xs leading-relaxed text-zinc-400">
              The JaneConverter Browser Bridge lets you capture media directly from your active browser tabs as a companion tool. It operates with strict loopback privacy: <strong>the extension captures media streams directly from the tab and never accesses passwords or writes files to disk</strong>.
            </p>
            <div className="mt-4 space-y-3 text-xs leading-relaxed text-zinc-300">
              <div className="rounded-xl border border-white/[0.06] bg-black/25 p-3">
                <div className="font-semibold text-pink-300">1. Open Extension Management in Your Browser</div>
                <div className="mt-1 text-zinc-400">Works in Chrome, Microsoft Edge, Brave, Vivaldi, or Opera:</div>
                <div className="mt-1 font-mono text-[11px] text-zinc-300">chrome://extensions &nbsp;|&nbsp; edge://extensions &nbsp;|&nbsp; vivaldi://extensions</div>
              </div>
              <div className="rounded-xl border border-white/[0.06] bg-black/25 p-3">
                <div className="font-semibold text-pink-300">2. Turn On Developer Mode</div>
                <div className="mt-1 text-zinc-400">Toggle the <strong>Developer mode</strong> switch in the top-right corner of the extensions page.</div>
              </div>
              <div className="rounded-xl border border-white/[0.06] bg-black/25 p-3">
                <div className="font-semibold text-pink-300">3. Click "Load Unpacked"</div>
                <div className="mt-1 text-zinc-400">Click the <strong>Load unpacked</strong> button and select the <code className="rounded bg-white/10 px-1 py-0.5 font-mono text-zinc-200">browser-extension</code> directory in your JaneConverter root.</div>
                <div className="mt-2">
                  <button
                    type="button"
                    onClick={async () => {
                      try {
                        await navigator.clipboard.writeText("browser-extension");
                        setCopiedPath(true);
                        if (copiedPathTimerRef.current !== null) {
                          window.clearTimeout(copiedPathTimerRef.current);
                        }
                        copiedPathTimerRef.current = window.setTimeout(() => {
                          setCopiedPath(false);
                          copiedPathTimerRef.current = null;
                        }, 2000);
                        onStatus("Copied 'browser-extension' folder name to clipboard.");
                      } catch {}
                    }}
                    className="subtle-button flex items-center gap-1.5 px-3 py-1.5 text-[11px]"
                  >
                    {copiedPath ? <Check className="size-3 text-emerald-400" /> : <Copy className="size-3 text-zinc-400" />}
                    {copiedPath ? "Copied folder name" : "Copy folder name: browser-extension"}
                  </button>
                </div>
              </div>
              <div className="rounded-xl border border-white/[0.06] bg-black/25 p-3">
                <div className="font-semibold text-pink-300">4. Capture Media with Zero Cookie Leakage</div>
                <div className="mt-1 text-zinc-400">Navigate to your media page, click the JaneConverter extension icon, and select <strong>Capture current media</strong>. Raw binary bytes transfer directly into Media Capturer!</div>
              </div>
            </div>
            <div className="mt-5 flex justify-end">
              <button type="button" onClick={() => setShowGuide(false)} className="primary-button px-5 py-2 text-xs">Got it</button>
            </div>
          </div>
        </div>
      )}
    </section>
  );
}
