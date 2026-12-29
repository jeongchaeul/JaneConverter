import { Suspense, lazy, useEffect, useMemo, useRef, useState } from "react";
import {
  ArrowDownToLine,
  CheckCircle2,
  Clipboard,
  Copy,
  ExternalLink,
  FilePlus2,
  Files,
  FolderOpen,
  Inbox,
  Info,
  Layers,
  ListMusic,
  ListPlus,
  Music2,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  SlidersHorizontal,
  X,
} from "lucide-react";
import type { AccessStatus, Category, ConverterEvent, ConverterSettings, FetchedMedia, PlaylistCatalog, RuntimeInfo } from "../bridge";
import { bridge } from "../bridge";
import {
  applyPresetToSettings,
  audioFormats,
  detectCategoryFromPath,
  formatsFor,
  imageFormats,
  intentPresets,
  type IntentPreset,
  qualitiesFor,
  resolutions,
  videoCodecsForFormat,
  videoFormats,
} from "../options";
const PlaylistDialog = lazy(() => import("./PlaylistDialog").then((m) => ({ default: m.PlaylistDialog })));
const FlpConverterView = lazy(() => import("./FlpConverterView").then((m) => ({ default: m.FlpConverterView })));
const RenderWareConverterView = lazy(() =>
  import("./RenderWareConverterView").then((m) => ({ default: m.RenderWareConverterView })),
);
const UniversalFilesView = lazy(() =>
  import("./UniversalFilesView").then((m) => ({ default: m.UniversalFilesView })),
);
import { StoryTermsModal } from "./StoryTermsModal";
import { type QueueItem, createQueueItems } from "./converter/queueUtils";
import { ConverterQueue } from "./converter/ConverterQueue";
import { ActionBar } from "./converter/ActionBar";
import { ParametersPanel } from "./converter/ParametersPanel";
import {
  socialPhotoPlatformLabel,
  isEphemeralStoryUrl,
  extractInstagramProfileUser,
  groupIndexesByPreset,
  isFacebookPostLink,
  isInstagramVideoRoute,
  isPinterestNotificationRoute,
  socialPhotoPlatform,
  normalizeDroppedPath,
  isRenderWareDropPath,
  isUniversalDropPath,
  detectUniversalFamilyFromPath,
} from "./converter/routeUtils";

export { isEphemeralStoryUrl, groupIndexesByPreset };
export type { QueueItem };

export function ConverterView({
  settings,
  runtime,
  events,
  access,
  selectedCapture,
  running,
  paused = false,
  progress,
  status,
  onSettings,
  onStart,
  onCancel,
  onPauseToggle,
  onCaptureBusyChange,
  accentColor = "#c52b68",
  onStatus,
  onError,
  onNavigateToProgress,
}: {
  accentColor?: string;
  settings: ConverterSettings;
  runtime: RuntimeInfo | null;
  events: ConverterEvent[];
  access: AccessStatus;
  selectedCapture?: FetchedMedia | null;
  running: boolean;
  paused?: boolean;
  progress: number;
  status: string;
  onSettings: (next: ConverterSettings) => void;
  onStart: (
    source: string,
    playlistIndexes?: string,
    facebookCaptureId?: string,
    socialCaptureId?: string,
    detectedMediaKind?: "photo" | "video",
    customSettings?: ConverterSettings,
  ) => Promise<void | boolean>;
  onCancel: () => Promise<void>;
  onPauseToggle?: () => Promise<void> | void;
  onCaptureBusyChange?: (busy: boolean, cancelCapture?: (() => Promise<void>) | null) => void;
  onStatus: (message: string) => void;
  onError: (message: string) => void;
  onNavigateToProgress?: (source?: string) => void;
}) {
  const [source, setSource] = useState("");
  const [converterTab, setConverterTab] = useState<"media" | "flp" | "renderware" | "universal">("media");
  const [showStoryTermsModal, setShowStoryTermsModal] = useState(false);
  const [droppedFlpPath, setDroppedFlpPath] = useState<string>("");
  const [droppedRwPath, setDroppedRwPath] = useState<string>("");
  const [droppedUniversalPath, setDroppedUniversalPath] = useState<string>("");
  const [playlist, setPlaylist] = useState<PlaylistCatalog | null>(null);
  const [loadingPlaylist, setLoadingPlaylist] = useState(false);
  const [notesOpen, setNotesOpen] = useState(false);
  const [showAdvanced, setShowAdvanced] = useState(false);
  // Batch, playlist and queue are deliberately hidden until asked for. The
  // default view is one URL field and a convert button, which is what a first
  // time user needs; the extra surface stays one click away and the choice is
  // remembered in settings so it does not have to be re-made every launch.
  const [sourceAdvancedOpen, setSourceAdvancedOpen] = useState(Boolean(settings.advancedMode));
  const advancedMode = sourceAdvancedOpen;
  const [selectedPresetId, setSelectedPresetId] = useState<string | null>(null);
  const presetBaselineRef = useRef<ConverterSettings | null>(null);
  const [facebookCaptureBusy, setFacebookCaptureBusy] = useState(false);
  const facebookCaptureIdRef = useRef<string | null>(null);
  const [socialCaptureBusy, setSocialCaptureBusy] = useState(false);
  const socialCaptureIdRef = useRef<string | null>(null);
  const [localPaused, setLocalPaused] = useState(false);
  const effectivePaused = paused || localPaused;
  // Queue and completion state
  const [queue, setQueue] = useState<QueueItem[]>([]);
  const [queueRunning, setQueueRunning] = useState(false);
  const activeQueueItemIdRef = useRef<string | null>(null);
  const isStartingQueueRef = useRef(false);
  const [configuringQueueItem, setConfiguringQueueItem] = useState<QueueItem | null>(null);
  const [loadingQueueConfig, setLoadingQueueConfig] = useState(false);
  const [completedItem, setCompletedItem] = useState<{ name: string; path?: string } | null>(null);
  const [copiedCompleted, setCopiedCompleted] = useState(false);
  const copiedCompletedTimerRef = useRef<number | null>(null);
  const [isDraggingOver, setIsDraggingOver] = useState(false);

  useEffect(() => {
    return () => {
      if (copiedCompletedTimerRef.current !== null) {
        window.clearTimeout(copiedCompletedTimerRef.current);
      }
    };
  }, []);
  const isOperationActive = running || effectivePaused || facebookCaptureBusy || socialCaptureBusy || queueRunning;

  const capturedCategory = selectedCapture?.mediaKind
    ? selectedCapture.mediaKind === "image"
      ? "Image"
      : selectedCapture.mediaKind === "audio"
      ? "Audio"
      : "Video"
    : null;
  const capturedFormat = selectedCapture?.mediaKind
    ? selectedCapture.mediaKind === "image"
      ? "jpg"
      : selectedCapture.mediaKind === "audio"
      ? "mp3"
      : "mp4"
    : null;

  const captureKey = selectedCapture ? `${selectedCapture.path}:${selectedCapture.mediaKind}` : null;
  const [userEditedCaptureKey, setUserEditedCaptureKey] = useState<string | null>(null);
  const applyCaptureDefaults = Boolean(captureKey && userEditedCaptureKey !== captureKey && !source.trim());

  const activeCategory = ((applyCaptureDefaults ? capturedCategory : null) || settings.category) === "Music"
    ? "Audio"
    : ((applyCaptureDefaults ? capturedCategory : null) || settings.category);
  const activeFormat = (applyCaptureDefaults ? capturedFormat : null) || settings.format;
  const formats = useMemo(() => formatsFor(activeCategory), [activeCategory]);
  const qualities = useMemo(() => qualitiesFor(activeFormat, activeCategory), [activeFormat, activeCategory]);
  const isSourceFormat = activeFormat === "source";
  const isVideo = isSourceFormat
    ? activeCategory === "Video"
    : videoFormats.includes(activeFormat) && activeCategory !== "Image";
  const isImage = isSourceFormat
    ? activeCategory === "Image"
    : imageFormats.includes(activeFormat) && (activeCategory === "Image" || !videoFormats.includes(activeFormat));
  const isAudio = audioFormats.includes(activeFormat) || (isSourceFormat && (activeCategory === "Audio" || activeCategory === "Music"));
  const presetCategory = activeCategory === "Video" || activeCategory === "Image" ? activeCategory : "Audio";
  const visiblePresets = intentPresets.filter((preset) => preset.group === (presetCategory === "Audio" ? "Music" : presetCategory) || preset.group === "Other");
  const hardwareAccelerationDisabled = !isVideo || isSourceFormat || activeFormat === "gif" || (runtime !== null && runtime !== undefined && !runtime.gpuAvailable);
  const lastProcessedEventRef = useRef<ConverterEvent | null>(null);
  const lastEvent = events.length ? events[events.length - 1] : null;

  useEffect(() => {
    if (!formats.includes(settings.format)) {
      onSettings({
        ...settings,
        format: formats[0],
        bitrate: qualitiesFor(formats[0], activeCategory)[0],
        videoCodec: "auto",
      });
    }
  }, [formats, settings, onSettings]);

  useEffect(() => {
    if (!selectedCapture?.mediaKind) return;
    setUserEditedCaptureKey(null);
    const nextCategory = selectedCapture.mediaKind === "image" ? "Image" : selectedCapture.mediaKind === "audio" ? "Audio" : "Video";
    const nextFormat = selectedCapture.mediaKind === "image" ? "jpg" : selectedCapture.mediaKind === "audio" ? "mp3" : "mp4";
    if (settings.category !== nextCategory || settings.format !== nextFormat) {
      onSettings({ ...settings, category: nextCategory, format: nextFormat, bitrate: qualitiesFor(nextFormat)[0] });
    }
  }, [selectedCapture?.mediaKind, selectedCapture?.path]);

  // Track finished completions and queue progress scanning all unprocessed events
  useEffect(() => {
    if (events.length === 0) {
      lastProcessedEventRef.current = null;
      return;
    }
    const lastSeen = lastProcessedEventRef.current;
    let startIndex = 0;
    if (lastSeen) {
      const lastIdx = events.lastIndexOf(lastSeen);
      if (lastIdx === events.length - 1) return;
      startIndex = lastIdx >= 0 ? lastIdx + 1 : 0;
    }
    const unprocessed = events.slice(startIndex);
    lastProcessedEventRef.current = events[events.length - 1];

    for (const evt of unprocessed) {
      if (evt.kind === "finished" || (evt.kind as string) === "partial") {
        let outName = "media file";
        let outPath = evt.output;

        if (!outPath) {
          for (let i = events.length - 1; i >= 0; i--) {
            const msg = events[i]?.message?.trim() || "";
            const match = /(?:DONE!\s*Exported:\s*|Export Directory:\s*|Target Directory:\s*)(.*)/i.exec(msg);
            if (match && match[1]?.trim()) {
              outPath = match[1].trim();
              break;
            }
          }
        }

        if (evt.message.startsWith("Conversion complete: ")) {
          outName = evt.message.replace("Conversion complete: ", "").trim();
        } else if (outPath) {
          outName = outPath.replace(/^.*[\\/]/, "");
        } else if (evt.output) {
          outName = evt.output.replace(/^.*[\\/]/, "");
        }
        if (!outPath && settings.outputDir) {
          outPath = `${settings.outputDir.replace(/[\\/]+$/, "")}/${outName}`;
        }
        setCompletedItem({ name: outName, path: outPath });

        const activeId = activeQueueItemIdRef.current;
        if (activeId || queue.some((it) => it.status === "converting")) {
          setQueue((curr) =>
            curr.map((item) => {
              if (item.id === activeId || (item.status === "converting" && !activeId)) {
                return { ...item, status: "completed", progress: 1.0, outputPath: outPath };
              }
              return item;
            })
          );
          activeQueueItemIdRef.current = null;
        }
      } else if (evt.kind === "failed") {
        const activeId = activeQueueItemIdRef.current;
        if (activeId || queue.some((it) => it.status === "converting")) {
          setQueue((curr) =>
            curr.map((item) => {
              if (item.id === activeId || (item.status === "converting" && !activeId)) {
                return { ...item, status: "failed", errorMessage: evt.message };
              }
              return item;
            })
          );
          activeQueueItemIdRef.current = null;
        }
      } else if (evt.kind === "cancelled") {
        if (queueRunning) {
          setQueueRunning(false);
        }
        isStartingQueueRef.current = false;
        const abortedId = activeQueueItemIdRef.current;
        activeQueueItemIdRef.current = null;
        setQueue((curr) =>
          curr.map((item) =>
            item.id === abortedId || item.status === "converting"
              ? { ...item, status: "queued", progress: 0 }
              : item
          )
        );
      }
    }
  }, [events, queueRunning, settings.outputDir]);

  // Live progress updates for currently converting queue item
  useEffect(() => {
    const activeId = activeQueueItemIdRef.current;
    if (progress > 0) {
      setQueue((curr) =>
        curr.map((item) =>
          (activeId ? item.id === activeId : item.status === "converting") && item.status === "converting"
            ? { ...item, progress }
            : item
        )
      );
    }
  }, [progress]);

  async function executeConversion(
    sourceToConvert: string,
    indexesToConvert?: string,
    customPreset?: IntentPreset,
    overrideSettings?: ConverterSettings
  ): Promise<boolean> {
    const trimmedSource = sourceToConvert.trim();
    if (!trimmedSource && !selectedCapture && !access.bridgeConnected) return false;
    if (trimmedSource && isEphemeralStoryUrl(trimmedSource) && !settings.allowStoryExtraction) {
      setShowStoryTermsModal(true);
      onStatus("Ephemeral story extraction requires accepting the Terms of Usage and legal compliance agreement.");
      return false;
    }
    setCompletedItem(null);

    const effectiveBaseSettings = overrideSettings || settings;
    const customSettings: ConverterSettings | undefined = customPreset
      ? applyPresetToSettings(effectiveBaseSettings, customPreset)
      : overrideSettings;

    const invokeStart = (
      startSource: string,
      startIndexes?: string,
      startFbId?: string,
      startSocialId?: string,
      startMediaKind?: "photo" | "video",
    ) => {
      if (customPreset && customSettings) {
        return onStart(startSource, startIndexes, startFbId, startSocialId, startMediaKind, customSettings);
      }
      if (startMediaKind !== undefined) {
        return onStart(startSource, startIndexes, startFbId, startSocialId, startMediaKind);
      }
      if (startSocialId !== undefined) {
        return onStart(startSource, startIndexes, startFbId, startSocialId);
      }
      if (startFbId !== undefined) {
        return onStart(startSource, startIndexes, startFbId);
      }
      return onStart(startSource, startIndexes);
    };

    if (isPinterestNotificationRoute(trimmedSource)) {
      onStatus("Reading Pinterest collection using your browser session...");
      const started = await invokeStart(trimmedSource, indexesToConvert);
      return started !== false;
    }
    if (settings.openInBrowser && /^https?:\/\//i.test(trimmedSource)) {
      void bridge.openUrl(trimmedSource).catch(() => {});
    }
    const photoPlatform = trimmedSource ? socialPhotoPlatform(trimmedSource) : null;
    const categoryToCheck = customSettings ? customSettings.category : activeCategory;
    const formatToCheck = customSettings ? customSettings.format : activeFormat;
    const isSourceToCheck = formatToCheck === "source";
    const isVideoToCheck = isSourceToCheck
      ? categoryToCheck === "Video"
      : videoFormats.includes(formatToCheck) && categoryToCheck !== "Image";
    const explicitVideoFormat = categoryToCheck === "Video" && isVideoToCheck && !isSourceToCheck;
    if (explicitVideoFormat && (isFacebookPostLink(trimmedSource) || isInstagramVideoRoute(trimmedSource) || photoPlatform === "twitter")) {
      const platformLabel = isFacebookPostLink(trimmedSource)
        ? "Facebook"
        : photoPlatform === "twitter"
          ? "X/Twitter"
          : "Instagram";
      onStatus(`Sending this ${platformLabel} post to the video converter...`);
      const started = await invokeStart(trimmedSource, indexesToConvert);
      return started !== false;
    }
    if (isFacebookPostLink(trimmedSource)) {
      if (trimmedSource.toLowerCase().includes("/media/set") || access.active || settings.readBrowserCookies === true) {
        if (access.active || settings.readBrowserCookies === true) {
          onStatus("Reading Facebook post using your active browser session...");
        } else {
          onStatus("Reading Facebook album / post...");
        }
        const started = await invokeStart(trimmedSource, indexesToConvert);
        return started !== false;
      }
      const captureId = crypto.randomUUID();
      facebookCaptureIdRef.current = captureId;
      setFacebookCaptureBusy(true);
      onCaptureBusyChange?.(true, handleAbort);
      onStatus("Reading the public Facebook post in a hidden guest session...");
      let sessionTransferredToConversion = false;
      try {
        const capture = await bridge.captureFacebookAlbum(trimmedSource, captureId);
        let started: void | boolean;
        if (capture.mediaKind === "video") {
          onStatus("This Facebook post contains video. Starting the video conversion...");
          started = await invokeStart(trimmedSource, indexesToConvert, undefined, undefined, "video");
        } else {
          onStatus(`Found ${capture.photoCount} photos. Starting the local download...`);
          started = await invokeStart(trimmedSource, undefined, capture.captureId);
        }
        sessionTransferredToConversion = started !== false;
      } catch (error) {
        const message = error instanceof Error ? error.message : String(error);
        if (/cancelled|canceled/i.test(message)) {
          onStatus(message);
        } else {
          onStatus("Facebook guest session unavailable or restricted. Adapting with browser session...");
          try {
            const started = await invokeStart(trimmedSource, indexesToConvert);
            sessionTransferredToConversion = started !== false;
          } catch (fallbackError) {
            onError(fallbackError instanceof Error ? fallbackError.message : String(fallbackError));
          }
        }
      } finally {
        if (!sessionTransferredToConversion && facebookCaptureIdRef.current === captureId) {
          try {
            await bridge.cancelFacebookAlbum(captureId);
          } catch {
            // Preserve the original conversion error; the capture expires automatically.
          }
        }
        facebookCaptureIdRef.current = null;
        setFacebookCaptureBusy(false);
      }
      return sessionTransferredToConversion;
    }
    if (photoPlatform) {
      if (photoPlatform === "instagram" && isInstagramVideoRoute(trimmedSource)) {
        onStatus("Sending this Instagram post to the video converter...");
        const started = await invokeStart(trimmedSource, indexesToConvert, undefined, undefined, "video");
        return started !== false;
      }
      if (photoPlatform === "instagram" && (access.active || settings.readBrowserCookies === true)) {
        onStatus("Reading Instagram post using your active browser session...");
        const started = await invokeStart(trimmedSource, indexesToConvert);
        return started !== false;
      }
      if (photoPlatform === "pinterest" && (access.active || settings.readBrowserCookies === true)) {
        onStatus("Reading Pinterest using your active browser session...");
        const started = await invokeStart(trimmedSource, indexesToConvert);
        return started !== false;
      }
      if (photoPlatform === "twitter" && (access.active || settings.readBrowserCookies === true)) {
        onStatus("Reading X/Twitter post using your active browser session...");
        const started = await invokeStart(trimmedSource, indexesToConvert);
        return started !== false;
      }
      const captureId = crypto.randomUUID();
      socialCaptureIdRef.current = captureId;
      setSocialCaptureBusy(true);
      onCaptureBusyChange?.(true, handleAbort);
      const platformLabel = socialPhotoPlatformLabel(photoPlatform);
      onStatus(`Reading the public ${platformLabel} post in a hidden guest session...`);
      let sessionTransferredToConversion = false;
      try {
        const capture = await bridge.captureSocialPostPhotos(trimmedSource, captureId);
        let started: void | boolean;
        if (capture.mediaKind === "video") {
          onStatus(`This ${platformLabel} post contains video. Starting the video conversion...`);
          started = await invokeStart(trimmedSource, indexesToConvert, undefined, undefined, "video");
        } else {
          onStatus(`Found ${capture.photoCount} photos. Starting the local download...`);
          started = await invokeStart(trimmedSource, undefined, undefined, capture.captureId);
        }
        sessionTransferredToConversion = started !== false;
      } catch (error) {
        const message = error instanceof Error ? error.message : String(error);
        if (/cancelled|canceled/i.test(message)) {
          onStatus(message);
        } else {
          onStatus(`Guest session for ${platformLabel} unavailable or restricted. Adapting with media engine...`);
          try {
            const started = await invokeStart(trimmedSource, indexesToConvert);
            sessionTransferredToConversion = started !== false;
          } catch (fallbackError) {
            onError(fallbackError instanceof Error ? fallbackError.message : String(fallbackError));
          }
        }
      } finally {
        if (!sessionTransferredToConversion && socialCaptureIdRef.current === captureId) {
          try {
            await bridge.cancelSocialPostPhotos(captureId);
          } catch {
            // Preserve the original conversion error; the capture expires automatically.
          }
        }
        socialCaptureIdRef.current = null;
        setSocialCaptureBusy(false);
      }
      return sessionTransferredToConversion;
    }
    const started = await invokeStart(trimmedSource, indexesToConvert);
    return started !== false;
  }

  // Sequential queue runner
  useEffect(() => {
    if (!queueRunning) return;
    if (running || effectivePaused || facebookCaptureBusy || socialCaptureBusy) return;
    if (isStartingQueueRef.current) return;

    // Do not start next item if an item is already converting
    const currentlyConverting = queue.some((item) => item.status === "converting");
    if (currentlyConverting) return;

    const nextIdx = queue.findIndex((item) => item.status === "queued");
    if (nextIdx === -1) {
      setQueueRunning(false);
      activeQueueItemIdRef.current = null;
      onStatus("Batch conversion queue completed.");
      return;
    }

    const targetItem = queue[nextIdx];
    activeQueueItemIdRef.current = targetItem.id;
    isStartingQueueRef.current = true;

    setQueue((curr) =>
      curr.map((item) => (item.id === targetItem.id ? { ...item, status: "converting", progress: 0.05 } : item))
    );

    executeConversion(targetItem.source, targetItem.playlistIndexes, undefined, targetItem.settingsSnapshot)
      .then((started) => {
        if (!started) {
          activeQueueItemIdRef.current = null;
          setQueue((curr) =>
            curr.map((it) =>
              it.id === targetItem.id ? { ...it, status: "failed", errorMessage: "Failed to start conversion." } : it
            )
          );
        }
      })
      .catch((err) => {
        activeQueueItemIdRef.current = null;
        setQueue((curr) =>
          curr.map((it) =>
            it.id === targetItem.id
              ? { ...it, status: "failed", errorMessage: err instanceof Error ? err.message : String(err) }
              : it
          )
        );
      })
      .finally(() => {
        isStartingQueueRef.current = false;
      });
  }, [queueRunning, running, effectivePaused, facebookCaptureBusy, socialCaptureBusy, queue, onStart, onStatus, onSettings]);

  function addToQueue(
    customSource?: string,
    customIndexes?: string,
    customCatalog?: PlaylistCatalog,
    customPreset?: IntentPreset,
  ) {
    const raw = customSource !== undefined ? customSource : source;
    const clean = raw.trim();
    if (!clean) {
      onStatus("Enter a source URL or choose a file before adding to queue.");
      return;
    }
    if (isEphemeralStoryUrl(clean) && !settings.allowStoryExtraction) {
      setShowStoryTermsModal(true);
      onStatus("Ephemeral story extraction requires accepting the Terms of Usage and legal compliance agreement.");
      return;
    }

    const detected = detectCategoryFromPath(clean);
    const itemCategory = customPreset ? customPreset.category : ((customCatalog ? "Audio" : detected) || activeCategory);
    const itemName = customCatalog?.title || clean.replace(/^.*[\\/]/, "") || clean;
    const presetName = customPreset
      ? customPreset.name
      : (selectedPresetId ? intentPresets.find((p) => p.id === selectedPresetId)?.name : undefined);

    const snapshotSettings: ConverterSettings = customPreset
      ? applyPresetToSettings(settings, customPreset)
      : { ...settings };

    const newItem: QueueItem = {
      id: `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
      source: clean,
      name: itemName,
      category: itemCategory,
      status: "queued",
      progress: 0,
      playlistIndexes: customIndexes,
      playlistCatalog: customCatalog,
      presetName,
      settingsSnapshot: snapshotSettings,
    };

    setQueue((curr) => [...curr, newItem]);
    if (!customSource || customSource === source.trim()) {
      setSource("");
    }
    const isStory = isEphemeralStoryUrl(clean);
    const itemLabel = isStory ? "items" : "tracks";
    const trackNote = customIndexes ? ` (${customIndexes.split(",").length} ${itemLabel} selected)` : "";
    onStatus(`Added "${itemName}"${trackNote} to conversion queue.`);
  }

  async function handleConfigureQueueItem(item: QueueItem) {
    if (item.playlistCatalog) {
      setConfiguringQueueItem(item);
      return;
    }
    setLoadingQueueConfig(true);
    onStatus(`Loading playlist catalog for ${item.name}...`);
    try {
      const catalog = await bridge.loadPlaylist(item.source);
      setQueue((curr) =>
        curr.map((it) => (it.id === item.id ? { ...it, playlistCatalog: catalog } : it))
      );
      setConfiguringQueueItem({ ...item, playlistCatalog: catalog });
      onStatus(`Loaded ${catalog.items.length} tracks for ${catalog.title}.`);
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      onError(`Could not read playlist tracks for ${item.name}: ${message}`);
    } finally {
      setLoadingQueueConfig(false);
    }
  }

  const update = (patch: Partial<ConverterSettings>) => {
    if (captureKey && ("category" in patch || "format" in patch)) {
      setUserEditedCaptureKey(captureKey);
    }
    presetBaselineRef.current = null;
    setSelectedPresetId(null);
    const next = { ...settings, ...patch };
    if ("category" in patch && !("format" in patch)) {
      const nextCategory = next.category === "Music" ? "Audio" : next.category;
      const nextFormats = formatsFor(nextCategory);
      if (!nextFormats.includes(next.format)) {
        next.format = nextFormats[0];
        next.bitrate = qualitiesFor(nextFormats[0], nextCategory)[0];
      }
    }
    if (
      next.format !== settings.format &&
      next.videoCodec &&
      next.videoCodec !== "auto" &&
      !videoCodecsForFormat(next.format).includes(next.videoCodec)
    ) {
      next.videoCodec = "auto";
    }
    onSettings(next);
  };

  // Opening the extra controls is a preference, so it is written back to
  // settings rather than kept in component state alone. Closing it stays a
  // session gesture: a user who tidied the view once should not have their
  // saved preference flipped by every collapse.
  function toggleAdvanced() {
    const next = !advancedMode;
    setSourceAdvancedOpen(next);
    update({ advancedMode: next });
  }

  function handleSourceInput(val: string) {
    setSource(val);
    const detected = detectCategoryFromPath(val);
    const currentCat = settings.category === "Music" ? "Audio" : settings.category;
    if (detected && detected !== currentCat) {
      update({ category: detected });
    }
  }

  async function paste() {
    try {
      const value = await navigator.clipboard.readText();
      handleSourceInput(value.trim());
      onStatus("Source pasted from clipboard.");
    } catch {
      onStatus("Clipboard access was unavailable. Paste directly into the source field.");
    }
  }

  const isBrowsingRef = useRef(false);

  async function browseFile() {
    if (isBrowsingRef.current) return;
    isBrowsingRef.current = true;
    try {
      if (bridge.chooseFiles) {
        const paths = await bridge.chooseFiles();
        if (!paths || paths.length === 0) {
          // User closed or cancelled the file dialog
          return;
        }
        if (paths.length > 1) {
          const newItems = createQueueItems(paths, activeCategory, undefined, settings);
          setQueue((curr) => [...curr, ...newItems]);
          onStatus(`Added ${paths.length} items to conversion queue.`);
          return;
        }
        if (paths.length === 1) {
          handleSourceInput(paths[0]);
          onStatus("Local media file selected.");
          return;
        }
      } else {
        const path = await bridge.chooseFile();
        if (path) {
          handleSourceInput(path);
          onStatus("Local media file selected.");
        }
      }
    } catch {
      try {
        const path = await bridge.chooseFile();
        if (path) {
          handleSourceInput(path);
          onStatus("Local media file selected.");
        }
      } catch (err) {
        onError(err instanceof Error ? err.message : "Failed to open file dialog.");
      }
    } finally {
      isBrowsingRef.current = false;
    }
  }

  async function browseBatch() {
    if (isBrowsingRef.current) return;
    isBrowsingRef.current = true;
    try {
      const paths = bridge.chooseFiles ? await bridge.chooseFiles() : [];
      if (!paths || paths.length === 0) return;
      const newItems = createQueueItems(paths, activeCategory, undefined, settings);
      setQueue((curr) => [...curr, ...newItems]);
      onStatus(`Added ${paths.length} items to conversion queue.`);
    } catch (error) {
      onError(error instanceof Error ? error.message : String(error));
    } finally {
      isBrowsingRef.current = false;
    }
  }

  function handleSingleSource(rawInput: string) {
    let clean = rawInput.trim();
    if (clean.startsWith("file://")) {
      try {
        clean = decodeURIComponent(clean.replace(/^file:\/\/\/?/, ""));
        if (/^[a-zA-Z]:/.test(clean)) {
          clean = clean.replace(/\//g, "\\");
        }
      } catch {}
    }
    handleSourceInput(clean);
    onStatus(`Source set to: ${clean.replace(/^.*[\\/]/, "") || clean}`);
  }

  const lastProcessedDropRef = useRef<{ signature: string; timestamp: number }>({ signature: "", timestamp: 0 });

  async function handleDroppedPaths(paths: string[]) {
    if (!paths || paths.length === 0) return;
    const signature = paths.slice().sort().join("|||");
    const now = Date.now();
    if (signature === lastProcessedDropRef.current.signature && now - lastProcessedDropRef.current.timestamp < 600) {
      return;
    }
    lastProcessedDropRef.current = { signature, timestamp: now };

    let inspectedPaths: Array<{ path: string; isLibraryPath: boolean }>;
    try {
      inspectedPaths = await Promise.all(paths.map(async (path) => {
        const normalizedPath = normalizeDroppedPath(path);
        return {
          path: normalizedPath,
          isLibraryPath: await bridge.isConvertedLibraryPath(normalizedPath),
        };
      }));
    } catch (error) {
      onError(error instanceof Error ? error.message : "JaneConverter could not verify the dropped file location, so it was ignored.");
      return;
    }

    const rejectedCount = inspectedPaths.filter((item) => item.isLibraryPath).length;
    const acceptedPaths = inspectedPaths.filter((item) => !item.isLibraryPath).map((item) => item.path);
    if (rejectedCount > 0) {
      onStatus("Converted-library files can be dragged out to other apps, but can't be dropped back into JaneConverter.");
    }
    if (acceptedPaths.length === 0) return;

    if (acceptedPaths.length === 1 && isUniversalDropPath(acceptedPaths[0])) {
      const universalPath = acceptedPaths[0];
      setDroppedUniversalPath(universalPath);
      setConverterTab("universal");
      onStatus(`Opened ${universalPath.replace(/^.*[\\/]/, "")} in Documents & Files.`);
      return;
    }

    if (acceptedPaths.length === 1) {
      handleSingleSource(acceptedPaths[0]);
    } else {
      const newItems = createQueueItems(acceptedPaths, activeCategory, undefined, settings);
      setQueue((curr) => [...curr, ...newItems]);
      onStatus(`Added ${acceptedPaths.length} items to conversion queue.`);
    }
  }

  function handleDragOver(e: React.DragEvent) {
    e.preventDefault();
    e.stopPropagation();
    setIsDraggingOver(true);
  }

  function handleDragLeave(e: React.DragEvent) {
    e.preventDefault();
    e.stopPropagation();
    if (e.currentTarget.contains(e.relatedTarget as Node)) return;
    setIsDraggingOver(false);
  }

  function handleDropEvent(e: React.DragEvent) {
    e.preventDefault();
    e.stopPropagation();
    setIsDraggingOver(false);

    // 1. Files dropped via browser/webview
    if (e.dataTransfer.files && e.dataTransfer.files.length > 0) {
      const fileList = Array.from(e.dataTransfer.files);
      const filePaths = fileList
        .map((f) => (f as any).path || (f as any).webkitRelativePath || f.name)
        .filter(Boolean);
      if (filePaths.length > 0) {
        handleDroppedPaths(filePaths);
        return;
      }
    }

    // 2. URLs or plain text dragged from browser
    const uriList = e.dataTransfer.getData("text/uri-list");
    const plainText = e.dataTransfer.getData("text/plain") || e.dataTransfer.getData("text");
    const droppedText = (uriList || plainText || "").trim();

    if (droppedText) {
      const lines = droppedText.split(/[\r\n]+/).map((l) => l.trim()).filter(Boolean);
      if (lines.length > 1) {
        void handleDroppedPaths(lines);
      } else {
        void handleDroppedPaths([lines[0]]);
      }
    }
  }

  const converterTabRef = useRef(converterTab);
  converterTabRef.current = converterTab;

  const onStatusRef = useRef(onStatus);
  onStatusRef.current = onStatus;

  const handleDroppedPathsRef = useRef(handleDroppedPaths);
  handleDroppedPathsRef.current = handleDroppedPaths;

  // Native Tauri drag-and-drop listener
  useEffect(() => {
    let isMounted = true;
    let unlistenFn: (() => void) | undefined;
    if (typeof window !== "undefined" && "__TAURI_INTERNALS__" in window) {
      void import("@tauri-apps/api/webview")
        .then(({ getCurrentWebview }) => {
          if (!isMounted) return;
          return getCurrentWebview().onDragDropEvent((event) => {
            if (!isMounted) return;
            if (event.payload.type === "over" || event.payload.type === "enter") {
              setIsDraggingOver(true);
            } else if (event.payload.type === "leave") {
              setIsDraggingOver(false);
            } else if (event.payload.type === "drop") {
              setIsDraggingOver(false);
              if (event.payload.paths && event.payload.paths.length > 0) {
                if (converterTabRef.current === "flp") {
                  const daw = event.payload.paths.find((p) => {
                    const lower = p.toLowerCase();
                    return lower.endsWith(".flp") || lower.endsWith(".als");
                  });
                  if (daw) {
                    setDroppedFlpPath(daw);
                  } else {
                    onStatusRef.current("Please drop a valid .flp or .als project file.");
                  }
                } else if (converterTabRef.current === "renderware") {
                  const renderware = event.payload.paths.find((p) => isRenderWareDropPath(p));
                  if (renderware) {
                    setDroppedRwPath(renderware);
                  } else {
                    onStatusRef.current("Please drop a 3D model or a .dff/.txd RenderWare file.");
                  }
                } else if (converterTabRef.current === "universal") {
                  const universal = event.payload.paths.find((p) => detectUniversalFamilyFromPath(p) !== null);
                  if (universal) {
                    setDroppedUniversalPath(universal);
                  } else {
                    onStatusRef.current("Please drop a document, data file, archive or font file.");
                  }
                } else {
                  // 3D sources and RenderWare containers have their own tab, so a
                  // drop of either one switches there instead of queueing media.
                  const renderware = event.payload.paths.find((p) => isRenderWareDropPath(p));
                  if (renderware) {
                    setDroppedRwPath(renderware);
                    setConverterTab("renderware");
                    onStatusRef.current(`Opened ${renderware.replace(/^.*[\\/]/, "")} in the 3D / RenderWare tools.`);
                  } else {
                    // Documents, data, archives and fonts route to the
                    // Documents & Files tab. `.zip` is left out of that check
                    // so an archive dropped here still queues as media.
                    const universal = event.payload.paths.find((p) => isUniversalDropPath(p));
                    if (universal) {
                      setDroppedUniversalPath(universal);
                      setConverterTab("universal");
                      onStatusRef.current(`Opened ${universal.replace(/^.*[\\/]/, "")} in Documents & Files.`);
                    } else {
                      void handleDroppedPathsRef.current(event.payload.paths);
                    }
                  }
                }
              }
            }
          });
        })
        .then((unlisten) => {
          if (!isMounted) {
            unlisten?.();
          } else {
            unlistenFn = unlisten;
          }
        })
        .catch(() => {});
    }
    return () => {
      isMounted = false;
      unlistenFn?.();
    };
  }, []);

  async function browseOutput() {
    if (isBrowsingRef.current) return;
    isBrowsingRef.current = true;
    try {
      const path = await bridge.chooseFolder();
      if (path) update({ outputDir: path });
    } finally {
      isBrowsingRef.current = false;
    }
  }

  async function browseTempDir() {
    if (isBrowsingRef.current) return;
    isBrowsingRef.current = true;
    try {
      const path = await bridge.chooseFolder();
      if (path) update({ tempDir: path });
    } finally {
      isBrowsingRef.current = false;
    }
  }

  async function loadPlaylist() {
    if (!source.trim()) {
      onStatus("Paste a playlist, album, or story URL first.");
      return;
    }
    const isStory = isEphemeralStoryUrl(source.trim());
    if (isStory && !settings.allowStoryExtraction) {
      setShowStoryTermsModal(true);
      onStatus("Ephemeral story extraction requires accepting the Terms of Usage and legal compliance agreement.");
      return;
    }
    setLoadingPlaylist(true);
    try {
      const catalog = await bridge.loadPlaylist(source.trim());
      setPlaylist(catalog);
      const itemLabel = isStory ? "items" : "tracks";
      onStatus(`Loaded ${catalog.items.length} ${itemLabel} from ${catalog.title}.`);
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      if (/cancelled/i.test(message)) onStatus(isStory ? "Story loading cancelled." : "Playlist loading cancelled.");
      else onError(message);
    } finally {
      setLoadingPlaylist(false);
    }
  }

  async function convert(indexes?: string, customPreset?: IntentPreset) {
    if (isOperationActive) {
      if (!source.trim() && !selectedCapture && !access.bridgeConnected) {
        onStatus("Paste a source URL, choose a local file, or capture media in the browser first.");
        return;
      }
      addToQueue(source.trim(), indexes, undefined, customPreset);
      setQueueRunning(true);
      onNavigateToProgress?.(source.trim() || selectedCapture?.name || "");
      return;
    }
    if (queue.length > 0 && queue.some((item) => item.status === "queued" || item.status === "converting")) {
      if (source.trim()) {
        addToQueue(source.trim(), indexes, undefined, customPreset);
      } else if (!running) {
        setQueue((curr) =>
          curr.map((it) => (it.status === "converting" ? { ...it, status: "queued", progress: 0 } : it))
        );
      }
      setQueueRunning(true);
      onNavigateToProgress?.(source.trim() || selectedCapture?.name || queue.find((it) => it.status === "queued")?.source || "");
      return;
    }
    const trimmedSource = source.trim();
    if (!trimmedSource && !selectedCapture && !access.bridgeConnected) {
      onStatus("Paste a source URL, choose a local file, or capture media in the browser first.");
      return;
    }
    if (trimmedSource && isEphemeralStoryUrl(trimmedSource) && !settings.allowStoryExtraction) {
      setShowStoryTermsModal(true);
      onStatus("Ephemeral story extraction requires accepting the Terms of Usage and legal compliance agreement.");
      return;
    }
    onNavigateToProgress?.(trimmedSource || selectedCapture?.name || "");
    await executeConversion(source, indexes, customPreset);
  }

  async function cancelFacebookCapture() {
    const captureId = facebookCaptureIdRef.current;
    if (!captureId) return;
    facebookCaptureIdRef.current = null;
    try {
      await bridge.cancelFacebookAlbum(captureId);
      onStatus("Facebook photo capture aborted.");
    } catch (error) {
      onError(error instanceof Error ? error.message : String(error));
    }
  }

  async function cancelSocialPhotoCapture() {
    const captureId = socialCaptureIdRef.current;
    if (!captureId) return;
    socialCaptureIdRef.current = null;
    try {
      await bridge.cancelSocialPostPhotos(captureId);
      onStatus("Public photo capture aborted.");
    } catch (error) {
      onError(error instanceof Error ? error.message : String(error));
    }
  }

  async function handlePauseToggle() {
    if (!isOperationActive) return;
    if (onPauseToggle) {
      await onPauseToggle();
      return;
    }
    try {
      if (effectivePaused) {
        await bridge.resumeConversion();
        setLocalPaused(false);
        onStatus("Resumed conversion.");
      } else {
        await bridge.pauseConversion();
        setLocalPaused(true);
        onStatus("Paused conversion.");
      }
    } catch (error) {
      onError(error instanceof Error ? error.message : String(error));
    }
  }

  async function handleAbort() {
    setLocalPaused(false);
    if (queueRunning) {
      setQueueRunning(false);
    }
    isStartingQueueRef.current = false;
    const abortedId = activeQueueItemIdRef.current;
    activeQueueItemIdRef.current = null;
    setQueue((curr) =>
      curr.map((item) =>
        item.id === abortedId || item.status === "converting"
          ? { ...item, status: "queued", progress: 0 }
          : item
      )
    );
    if (facebookCaptureBusy) {
      await cancelFacebookCapture();
    }
    if (socialCaptureBusy) {
      await cancelSocialPhotoCapture();
    }
    if (running) {
      await onCancel();
    } else if (!facebookCaptureBusy && !socialCaptureBusy) {
      onStatus("Operation aborted.");
    }
  }

  useEffect(() => {
    const busy = facebookCaptureBusy || socialCaptureBusy || queueRunning;
    onCaptureBusyChange?.(busy, busy ? handleAbort : null);
  }, [facebookCaptureBusy, socialCaptureBusy, queueRunning]);

  function applyPreset(preset: IntentPreset) {
    if (selectedPresetId === preset.id) {
      const previous = presetBaselineRef.current;
      if (previous) {
        onSettings({
          ...settings,
          category: previous.category,
          format: previous.format,
          bitrate: previous.bitrate,
          audioBitrate: previous.audioBitrate,
          sampleRate: previous.sampleRate,
          resolution: previous.resolution,
          normalize: previous.normalize,
          useGpu: previous.useGpu,
          archivalFallback: previous.archivalFallback,
          videoCodec: previous.videoCodec,
          colorDepth: previous.colorDepth,
          hdrMode: previous.hdrMode,
        });
      }
      presetBaselineRef.current = null;
      setSelectedPresetId(null);
      onStatus(`${preset.name} unselected. Your previous conversion settings were restored.`);
      return;
    }
    if (selectedPresetId === null) presetBaselineRef.current = settings;

    const isImagePreset = (preset.preserveQuality ? activeCategory : preset.category) === "Image";
    const autoMode = isImagePreset ? "concurrent" : "linear";
    const autoConcurrency = isImagePreset ? 4 : 1;

    if (preset.preserveQuality) {
      onSettings({
        ...settings,
        category: (["Audio", "Music", "Video", "Image", "Miscellaneous"].includes(activeCategory) ? activeCategory : settings.category) as Category,
        format: preset.format,
        resolution: "original",
        normalize: false,
        useGpu: settings.useGpu,
        bitrate: qualitiesFor(preset.format)[0],
        archivalFallback: preset.archivalFallback ?? false,
        videoCodec: "auto",
        colorDepth: "auto",
        hdrMode: "auto",
        playlistMode: autoMode,
        concurrency: autoConcurrency,
      });
      setSelectedPresetId(preset.id);
      onStatus(`Applied ${preset.name} preset: ${preset.description}.`);
      return;
    }
    onSettings({
      ...applyPresetToSettings(settings, preset),
      useGpu: settings.useGpu || preset.useGpu,
      archivalFallback: preset.archivalFallback ?? false,
      playlistMode: autoMode,
      concurrency: autoConcurrency,
    });
    setSelectedPresetId(preset.id);
    onStatus(`Applied ${preset.name} preset: ${preset.description}.`);
  }

  return (
    <div className="mx-auto max-w-[1180px] space-y-3.5 pb-2">
      <div className="animate-fade-in flex items-end justify-between gap-5">
        <div>
          <div className="mono-label">Universal media studio</div>
          <h1 className="mt-1 text-2xl font-semibold tracking-[-.04em] text-white">Convert with less friction.</h1>
          <p className="mt-1 max-w-2xl text-xs leading-relaxed text-zinc-500">Keep the source behavior you already trust, with a calmer workspace around it.</p>
        </div>
        <div className="hidden rounded-full border border-white/[0.07] bg-white/[0.025] px-3 py-1.5 text-[11px] text-zinc-500 md:block">
          <span className={`mr-2 inline-block size-1.5 rounded-full ${runtime?.pythonReady ? "bg-emerald-400" : "bg-amber-400"}`} />
          {runtime?.pythonReady ? "Python engine ready" : "Engine setup required"}
        </div>
      </div>

      {/* Converter Type Sub-Navigation Switcher */}
      <div className="flex flex-wrap items-center gap-2">
        <div className="inline-flex items-center gap-1 rounded-xl border border-white/[0.08] bg-white/[0.025] p-1">
          <button
            type="button"
            aria-pressed={converterTab === "media"}
            onClick={() => setConverterTab("media")}
            className={"rounded-lg px-3 py-1.5 text-xs font-medium transition-colors " + (converterTab === "media" ? "bg-white/[0.09] text-white" : "text-zinc-500 hover:text-zinc-300")}
          >
            Media & Streams
          </button>
          <button
            type="button"
            aria-pressed={converterTab === "universal"}
            onClick={() => setConverterTab("universal")}
            className={"inline-flex items-center gap-2 rounded-lg px-3 py-1.5 text-xs font-medium transition-colors " + (converterTab === "universal" ? "bg-white/[0.09] text-white" : "text-zinc-500 hover:text-zinc-300")}
          >
            <span>Documents &amp; Files</span>
            <span className="rounded px-1.5 py-0.5 text-[9px] font-semibold uppercase tracking-wider border border-sky-500/30 bg-sky-500/10 text-sky-300">
              PDF · CSV · TTF
            </span>
          </button>
          <button
            type="button"
            aria-pressed={converterTab === "renderware"}
            onClick={() => setConverterTab("renderware")}
            className={"inline-flex items-center gap-2 rounded-lg px-3 py-1.5 text-xs font-medium transition-colors " + (converterTab === "renderware" ? "bg-white/[0.09] text-white" : "text-zinc-500 hover:text-zinc-300")}
          >
            <span>3D / RenderWare</span>
            <span className="rounded px-1.5 py-0.5 text-[9px] font-semibold uppercase tracking-wider border border-cyan-500/30 bg-cyan-500/10 text-cyan-300">
              DFF / TXD
            </span>
          </button>
        </div>
        {/* DAW tools sit on the far side of the bar and stay muted: they are
            archived (experimental) utilities, reachable without competing with
            the primary media and 3D surfaces. */}
        <button
          type="button"
          aria-pressed={converterTab === "flp"}
          onClick={() => setConverterTab("flp")}
          title="FL Studio .flp downgrader and Ableton .als migrator (archived, experimental)"
          className={
            "ml-auto inline-flex items-center gap-2 rounded-lg border px-3 py-1.5 text-xs font-medium transition-colors " +
            (converterTab === "flp"
              ? "border-white/[0.12] bg-white/[0.04] text-zinc-300"
              : "border-white/[0.06] bg-transparent text-zinc-500 hover:border-white/[0.1] hover:text-zinc-400")
          }
        >
          <span>DAW Tools</span>
          <span className="rounded px-1.5 py-0.5 text-[9px] font-semibold uppercase tracking-wider border border-white/[0.08] bg-white/[0.03] text-zinc-500">
            Archived
          </span>
        </button>
      </div>

      {converterTab === "universal" ? (
        <Suspense fallback={<div className="p-6 text-xs text-zinc-500">Loading Documents &amp; Files...</div>}>
          <UniversalFilesView onStatus={onStatus} initialFilePath={droppedUniversalPath} />
        </Suspense>
      ) : converterTab === "renderware" ? (
        <Suspense fallback={<div className="p-6 text-xs text-zinc-500">Loading 3D tools...</div>}>
          <RenderWareConverterView onStatus={onStatus} initialFilePath={droppedRwPath} />
        </Suspense>
      ) : converterTab === "flp" ? (
        <Suspense fallback={<div className="p-6 text-xs text-zinc-500">Loading DAW tools...</div>}>
          <FlpConverterView onStatus={onStatus} initialFilePath={droppedFlpPath} />
        </Suspense>
      ) : (
        <>
          {/* Source Input Section */}
          <section
        onDragOver={handleDragOver}
        onDragEnter={handleDragOver}
        onDragLeave={handleDragLeave}
        onDrop={handleDropEvent}
        className={`panel p-4 relative transition-all duration-200 ${
          isDraggingOver
            ? "border-[#c52b68] bg-[#c52b68]/[0.08] shadow-[0_0_30px_rgba(197,43,104,0.22)] ring-1 ring-[#c52b68]"
            : ""
        }`}
      >
        {isDraggingOver && (
          <div className="pointer-events-none absolute inset-0 z-20 flex flex-col items-center justify-center rounded-2xl border-2 border-dashed border-[#c52b68] bg-black/65 backdrop-blur-sm">
            <ArrowDownToLine className="size-8 animate-bounce text-pink-400" />
            <div className="mt-2 text-sm font-semibold text-white">Drop media or web links here</div>
            <div className="mt-0.5 text-xs text-pink-300">Drop a file or URL to set source, or multiple files for batch queue</div>
          </div>
        )}
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <div className="text-sm font-medium text-zinc-200">Source media</div>
            <div className="mt-1 text-xs text-zinc-600">Paste or drag a public URL, choose or drop files, or queue a batch.</div>
          </div>
          <div className="flex items-center gap-3">
            <span className="text-[11px] text-zinc-600">{queue.length > 0 ? `${queue.length} items queued` : source ? "Source provided" : "Ready for URL, drop, or path"}</span>
            <button
              type="button"
              onClick={() => void toggleAdvanced()}
              aria-expanded={advancedMode}
              aria-controls="source-advanced-controls"
              title={advancedMode ? "Hide batch, playlist and queue controls" : "Show batch, playlist and queue controls"}
              className={`subtle-button flex items-center gap-1.5 px-2.5 py-1 text-[11px] ${
                advancedMode ? "text-pink-300 hover:text-pink-200" : "text-zinc-500 hover:text-zinc-300"
              }`}
            >
              <SlidersHorizontal className="size-3" aria-hidden="true" />
              {advancedMode ? "Fewer options" : "More options"}
            </button>
          </div>
        </div>
        <div className="mt-4 flex gap-2">
          <input
            aria-label="Source media URL or local path"
            value={source}
            onChange={(event) => handleSourceInput(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter") void convert();
            }}
            onDragOver={handleDragOver}
            onDrop={handleDropEvent}
            placeholder="Paste a media or Facebook post link, or drop local files..."
            className="field min-w-0 flex-1 px-3.5 py-3 text-sm placeholder:text-zinc-700 disabled:cursor-not-allowed disabled:opacity-60"
          />
          <button type="button" onClick={() => void paste()} className="subtle-button flex items-center gap-2 px-3 text-xs disabled:cursor-not-allowed disabled:opacity-50">
            <Clipboard className="size-3.5" /> Paste
          </button>
          <button type="button" onClick={() => void browseFile()} className="subtle-button flex items-center gap-2 px-3 text-xs disabled:cursor-not-allowed disabled:opacity-50">
            <FilePlus2 className="size-3.5" /> Browse
          </button>
          {source.trim().startsWith("http") && (
            <button
              type="button"
              disabled={facebookCaptureBusy || socialCaptureBusy}
              onClick={() => void bridge.openUrl(source.trim())}
              className="subtle-button flex items-center gap-1.5 px-3 text-xs text-zinc-300 hover:text-white"
              title="Open this link in your default browser to view or warm up session cookies"
            >
              <ExternalLink className="size-3.5 text-zinc-400" /> Open in browser
            </button>
          )}
        </div>

        {advancedMode && (
          <div id="source-advanced-controls" className="mt-2 flex flex-wrap gap-2 rounded-xl border border-white/[0.06] bg-white/[0.02] p-2">
            <button type="button" onClick={() => void browseBatch()} className="subtle-button flex items-center gap-2 px-3 text-xs disabled:cursor-not-allowed disabled:opacity-50">
              <Files className="size-3.5" /> Batch
            </button>
            {isEphemeralStoryUrl(source.trim()) ? (
              <button
                type="button"
                disabled={loadingPlaylist || facebookCaptureBusy || socialCaptureBusy}
                onClick={() => void loadPlaylist()}
                className="subtle-button flex items-center gap-2 px-3 text-xs text-pink-300 hover:text-pink-200 border-pink-500/25 bg-pink-500/[0.04] disabled:cursor-not-allowed disabled:opacity-50"
                title="Read all active realtime stories for this user"
              >
                <Layers className="size-3.5 text-pink-400" /> {loadingPlaylist ? "Reading stories..." : "Story items"}
              </button>
            ) : (
              <button
                type="button"
                disabled={loadingPlaylist || facebookCaptureBusy || socialCaptureBusy}
                onClick={() => void loadPlaylist()}
                className="subtle-button flex items-center gap-2 px-3 text-xs disabled:cursor-not-allowed disabled:opacity-50"
                title="Load playlist tracks and inspect catalog"
              >
                <ListMusic className="size-3.5" /> {loadingPlaylist ? "Loading..." : "Playlist tracks"}
              </button>
            )}
            <button
              type="button"
              disabled={!source.trim()}
              onClick={() => addToQueue()}
              className="subtle-button flex items-center gap-1.5 px-3 text-xs text-pink-300 hover:text-pink-200 border-pink-500/25 bg-pink-500/[0.04] disabled:cursor-not-allowed disabled:opacity-40"
              title="Add this source to conversion queue"
            >
              <ListPlus className="size-3.5" /> Queue
            </button>
          </div>
        )}

        {extractInstagramProfileUser(source) && (
          <div className="mt-3 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-sky-500/30 bg-sky-500/10 p-3.5 text-xs text-sky-200">
            <div className="flex items-start gap-2.5 min-w-0 flex-1">
              <Info className="size-4 shrink-0 text-sky-400 mt-0.5" />
              <div>
                <div className="font-semibold text-sky-100">
                  Instagram Profile Detected (@{extractInstagramProfileUser(source)})
                </div>
                <p className="mt-0.5 text-[11px] leading-relaxed text-sky-300/80">
                  Instagram profile links do not contain direct media streams. If you are looking for active 24-hour stories posted by this user, switch to the story tray route.
                </p>
              </div>
            </div>
            <button
              type="button"
              onClick={() => {
                const user = extractInstagramProfileUser(source);
                if (user) {
                  handleSourceInput(`https://www.instagram.com/stories/${user}/`);
                }
              }}
              className="shrink-0 rounded-xl px-3.5 py-1.5 text-xs font-semibold text-white shadow-md transition-all hover:brightness-110 active:scale-95"
              style={{
                backgroundColor: accentColor,
                boxShadow: `0 2px 8px ${accentColor}40`,
              }}
            >
              Fetch Story (@{extractInstagramProfileUser(source)})
            </button>
          </div>
        )}

        {isEphemeralStoryUrl(source) && !settings.allowStoryExtraction && (
          <div className="mt-3 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-amber-500/30 bg-amber-500/10 p-3.5 text-xs text-amber-200">
            <div className="flex items-start gap-2.5 min-w-0 flex-1">
              <ShieldAlert className="size-4 shrink-0 text-amber-400 mt-0.5" />
              <div>
                <div className="font-semibold text-amber-100">
                  Ephemeral Story Link Detected (Instagram / Facebook Stories)
                </div>
                <p className="mt-0.5 text-[11px] leading-relaxed text-amber-300/80">
                  Stories expire in 24 hours and carry strict privacy boundaries (Friends Only / Close Friends). Ephemeral extraction is disabled by default under statutory compliance rules. You must review and accept the Terms of Usage to enable conversion.
                </p>
              </div>
            </div>
            <button
              type="button"
              onClick={() => setShowStoryTermsModal(true)}
              className="shrink-0 rounded-xl px-3.5 py-1.5 text-xs font-semibold text-white shadow-md transition-all hover:brightness-110 active:scale-95"
              style={{
                backgroundColor: accentColor,
                boxShadow: `0 2px 8px ${accentColor}40`,
              }}
            >
              Review Terms & Enable
            </button>
          </div>
        )}
        {isEphemeralStoryUrl(source) && settings.allowStoryExtraction && (
          <div className="mt-3 flex items-center justify-between gap-3 rounded-xl border border-emerald-500/20 bg-emerald-500/5 px-3.5 py-2 text-xs text-emerald-300">
            <div className="flex items-center gap-2">
              <ShieldCheck className="size-4 shrink-0 text-emerald-400" />
              <span>Ephemeral story extraction is active. Terms of Usage acknowledged.</span>
            </div>
            <button
              type="button"
              onClick={() => setShowStoryTermsModal(true)}
              className="text-[11px] underline text-emerald-400/80 hover:text-emerald-200 transition-colors"
            >
              Review Policy
            </button>
          </div>
        )}
        <button
          type="button"
          onClick={() => setNotesOpen((value) => !value)}
          className="mt-4 flex items-center gap-2 text-xs text-zinc-500 transition-colors hover:text-zinc-300"
        >
          <Info className="size-3.5" /> Source notes and fallback engine <span className="text-zinc-700">{notesOpen ? "Hide" : "Show"}</span>
        </button>
        {notesOpen && (
          <div className="mt-3 grid gap-3 rounded-xl border border-white/[0.06] bg-black/15 p-4 text-[11px] leading-relaxed text-zinc-500 md:grid-cols-3">
            <div>
              <div className="mb-1 flex items-center gap-1.5 font-medium text-zinc-300">
                <Music2 className="size-3.5 text-pink-400" /> Apple Music (Adaptive Fallback)
              </div>
              Direct audio extraction requires an active Apple Music subscription in your browser session. If you are not signed in, the initial direct stream fetch is expected to fail—JaneConverter automatically falls back to parse playlist metadata and match lossless audio across other public platforms.
            </div>
            <div>
              <div className="mb-1 flex items-center gap-1.5 font-medium text-zinc-300">
                <ShieldCheck className="size-3.5 text-emerald-400" /> Spotify & Private Media
              </div>
              Spotify tracklists are parsed into metadata; JaneConverter finds matching public streams automatically. For friends-only or login-gated posts (Facebook, Instagram, YouTube), JaneConverter reads your default browser's active session. Opening the link once in your browser freshens tokens.
            </div>
            <div>
              <div className="mb-1 flex items-center gap-1.5 font-medium text-zinc-300">
                <Inbox className="size-3.5 text-sky-400" /> Media Capturer Extension
              </div>
              For streams locked behind DRM or players without direct audio/video URLs, use the JaneConverter Browser Bridge in the Media Capturer tab to record playback streams directly into your local library.
            </div>
          </div>
        )}
      </section>

      {/* Conversion Queue Section */}
      <ConverterQueue
        queue={queue}
        queueRunning={queueRunning}
        onStartQueue={() => {
          if (!running) {
            setQueue((curr) =>
              curr.map((it) => (it.status === "converting" ? { ...it, status: "queued", progress: 0 } : it))
            );
          }
          setQueueRunning(true);
        }}
        onPauseQueue={() => setQueueRunning(false)}
        onClearCompleted={() => setQueue((curr) => curr.filter((it) => it.status !== "completed"))}
        onClearAll={() => {
          if (queueRunning) {
            setQueueRunning(false);
          }
          isStartingQueueRef.current = false;
          activeQueueItemIdRef.current = null;
          setQueue([]);
        }}
        onRetryItem={(id) => {
          setQueue((curr) =>
            curr.map((it) => (it.id === id ? { ...it, status: "queued", errorMessage: undefined } : it))
          );
          if (!queueRunning) setQueueRunning(true);
        }}
        onRemoveItem={(id) => setQueue((curr) => curr.filter((it) => it.id !== id))}
        onConfigureItem={(item) => void handleConfigureQueueItem(item)}
        onOpenFile={(path) => void bridge.openFile(path)}
      />

      {/* Output & Presets Parameters */}
      <ParametersPanel
        settings={settings}
        runtime={runtime}
        presetCategory={presetCategory}
        activeCategory={activeCategory}
        activeFormat={activeFormat}
        formats={formats}
        qualities={qualities}
        resolutions={resolutions}
        selectedPresetId={selectedPresetId}
        visiblePresets={visiblePresets}
        showAdvanced={showAdvanced}
        setShowAdvanced={setShowAdvanced}
        applyPreset={applyPreset}
        update={update}
        isAudio={isAudio}
        isVideo={isVideo}
        isImage={isImage}
        isSourceFormat={isSourceFormat}
        hardwareAccelerationDisabled={hardwareAccelerationDisabled}
      />

      {/* 1-Click Completion Banner */}
      {completedItem && (
        <div
          className="animate-fade-in rounded-xl border border-emerald-500/20 bg-emerald-500/[0.06] p-3.5 text-xs text-zinc-200"
        >
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-2.5">
              <CheckCircle2 className="size-4 text-emerald-400 shrink-0" />
              <div>
                <div className="font-medium text-white">{completedItem.name}</div>
                <div className="text-[11px] text-zinc-400">Conversion finished and verified via ffprobe.</div>
              </div>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              {completedItem.path && (
                <button
                  type="button"
                  onClick={() => void bridge.openFile(completedItem.path!)}
                  className="subtle-button flex items-center gap-1.5 px-3 py-1.5 text-xs text-emerald-300 hover:text-white"
                >
                  <ExternalLink className="size-3.5" /> Open file
                </button>
              )}
              <button
                type="button"
                onClick={() => void bridge.openPath(completedItem.path || settings.outputDir)}
                className="subtle-button flex items-center gap-1.5 px-3 py-1.5 text-xs"
              >
                <FolderOpen className="size-3.5" /> Open folder
              </button>
              {completedItem.path && (
                <button
                  type="button"
                  onClick={async () => {
                    await navigator.clipboard.writeText(completedItem.path!);
                    setCopiedCompleted(true);
                    if (copiedCompletedTimerRef.current !== null) {
                      window.clearTimeout(copiedCompletedTimerRef.current);
                    }
                    copiedCompletedTimerRef.current = window.setTimeout(() => {
                      setCopiedCompleted(false);
                      copiedCompletedTimerRef.current = null;
                    }, 2000);
                  }}
                  className="subtle-button flex items-center gap-1.5 px-3 py-1.5 text-xs"
                >
                  <Copy className="size-3.5" /> {copiedCompleted ? "Copied!" : "Copy path"}
                </button>
              )}
              {completedItem.path && (
                <button
                  type="button"
                  onClick={() => {
                    handleSourceInput(completedItem.path!);
                    setCompletedItem(null);
                    onStatus("Output file loaded as new conversion source.");
                  }}
                  className="subtle-button flex items-center gap-1.5 px-3 py-1.5 text-xs"
                >
                  Use as source
                </button>
              )}
              <button
                type="button"
                onClick={() => setCompletedItem(null)}
                className="flex size-7 items-center justify-center rounded-lg border border-red-500/20 bg-red-500/10 text-red-400 transition-colors hover:border-red-500/40 hover:bg-red-500/20 hover:text-red-300"
                title="Close completion prompt"
                aria-label="Close completion prompt"
              >
                <X className="size-3.5" />
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Unified Export Destination & Convert Action Panel */}
      <ActionBar
        outputDir={settings.outputDir}
        onOutputDirChange={(outputDir) => update({ outputDir })}
        onBrowseOutput={() => void browseOutput()}
        onOpenOutput={() => void bridge.openPath(settings.outputDir)}
        tempDir={settings.tempDir}
        showTempDir={showAdvanced}
        onTempDirChange={(tempDir) => update({ tempDir })}
        onBrowseTempDir={() => void browseTempDir()}
        isOperationActive={isOperationActive}
        queueLength={queue.length}
        queueRunning={queueRunning}
        pendingQueueCount={queue.filter((it) => it.status === "queued").length}
        onConvert={() => void convert()}
        source={source}
        onAddToQueue={() => addToQueue()}
        effectivePaused={effectivePaused}
        onPauseToggle={() => void handlePauseToggle()}
        onAbort={() => void handleAbort()}
        status={status}
        progress={progress}
        lastEvent={lastEvent}
      />
        </>
      )}

      {playlist && (
        <Suspense fallback={null}>
        <PlaylistDialog
          catalog={playlist}
          onClose={() => setPlaylist(null)}
          onConfirm={(indexes, preset, itemOverrides) => {
            setPlaylist(null);
            const groups = groupIndexesByPreset(indexes, preset, itemOverrides);
            if (groups.length <= 1) {
              const single = groups[0] || { indexes, preset };
              void convert(single.indexes, single.preset);
            } else {
              for (const group of groups) {
                addToQueue(source.trim(), group.indexes, playlist, group.preset);
              }
              setQueueRunning(true);
              onStatus(`Queued ${groups.length} batches with distinct presets and started conversion queue.`);
            }
          }}
          onQueue={(indexes, catalog, preset, itemOverrides) => {
            setPlaylist(null);
            const groups = groupIndexesByPreset(indexes, preset, itemOverrides);
            for (const group of groups) {
              addToQueue(source.trim(), group.indexes, catalog, group.preset);
            }
          }}
        />
        </Suspense>
      )}
      {configuringQueueItem && configuringQueueItem.playlistCatalog && (
        <Suspense fallback={null}>
        <PlaylistDialog
          catalog={configuringQueueItem.playlistCatalog}
          initialIndexes={configuringQueueItem.playlistIndexes}
          isQueuedItem={true}
          onClose={() => setConfiguringQueueItem(null)}
          onQueue={(indexes, catalog, preset, itemOverrides) => {
            const groups = groupIndexesByPreset(indexes, preset, itemOverrides);
            if (groups.length <= 1) {
              const single = groups[0] || { indexes, preset };
              setQueue((curr) =>
                curr.map((it) =>
                  it.id === configuringQueueItem.id
                    ? {
                        ...it,
                        playlistIndexes: single.indexes,
                        playlistCatalog: catalog,
                        ...(single.preset
                          ? {
                              category: single.preset.category,
                              presetName: single.preset.name,
                              settingsSnapshot: applyPresetToSettings(it.settingsSnapshot ?? settings, single.preset),
                            }
                          : {}),
                      }
                    : it
                )
              );
            } else {
              const newItems: QueueItem[] = groups.map((g, idx) => ({
                id: idx === 0 ? configuringQueueItem.id : crypto.randomUUID(),
                source: configuringQueueItem.source,
                name: `${configuringQueueItem.name} (${g.preset?.name || "Default"})`,
                category: g.preset ? g.preset.category : configuringQueueItem.category,
                status: "queued" as const,
                progress: 0,
                playlistIndexes: g.indexes,
                playlistCatalog: catalog,
                presetName: g.preset ? g.preset.name : configuringQueueItem.presetName,
                settingsSnapshot: g.preset
                  ? applyPresetToSettings(configuringQueueItem.settingsSnapshot ?? settings, g.preset)
                  : configuringQueueItem.settingsSnapshot,
              }));
              setQueue((curr) => {
                const targetIdx = curr.findIndex((it) => it.id === configuringQueueItem.id);
                if (targetIdx < 0) return curr;
                const next = [...curr];
                next.splice(targetIdx, 1, ...newItems);
                return next;
              });
            }
            setConfiguringQueueItem(null);
            const isStory = isEphemeralStoryUrl(configuringQueueItem.source);
            const itemLabel = isStory ? "items" : "tracks";
            onStatus(`Saved selection for "${configuringQueueItem.name}" (${indexes.split(",").length} ${itemLabel} selected).`);
          }}
        />
        </Suspense>
      )}
      {(loadingPlaylist || loadingQueueConfig) && (
        <div className="fixed inset-0 z-40 grid place-items-center bg-black/45 backdrop-blur-sm">
          <div className="panel flex items-center gap-3 px-5 py-4 text-sm text-zinc-300">
            <RefreshCw className="size-4 animate-spin text-zinc-500" /> {isEphemeralStoryUrl(source.trim()) ? "Reading live story collection..." : "Reading playlist catalog..."}
            <button
              type="button"
              className="subtle-button px-3 py-1"
              onClick={() => {
                setLoadingPlaylist(false);
                setLoadingQueueConfig(false);
                void bridge.cancelPlaylist().catch((error) => onError(String(error)));
              }}
            >
              Cancel
            </button>
          </div>
        </div>
      )}
      <StoryTermsModal
        isOpen={showStoryTermsModal}
        accentColor={accentColor}
        onClose={() => setShowStoryTermsModal(false)}
        onConfirm={() => {
          onSettings({ ...settings, allowStoryExtraction: true });
          onStatus("Ephemeral stories extraction enabled. You can now convert this story.");
        }}
      />
    </div>
  );
}
