import { act } from "react";
import { createRoot } from "react-dom/client";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ConsoleView } from "./ConsoleView";
import { appendOrCollapseProgressEvent, parseConversionEvents } from "./inprogress/parser";
import { bridge, type ConverterEvent } from "../bridge";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const exportLogMock = vi.hoisted(() => ({ run: vi.fn() }));

vi.mock("../bridge", () => ({
  bridge: {
    exportLogFile: exportLogMock.run,
    getThumbnail: vi.fn().mockResolvedValue(null),
    openPath: vi.fn().mockResolvedValue(undefined),
    openFile: vi.fn().mockResolvedValue(undefined),
    dragLibraryFile: vi.fn().mockResolvedValue(undefined),
    deleteLibraryEntry: vi.fn().mockResolvedValue(undefined),
  },
}));

describe("ConsoleView", () => {
  const sampleEvents: ConverterEvent[] = [
    { jobId: "j1", kind: "started", message: "[*] Starting conversion batch..." },
    { jobId: "j1", kind: "progress", message: "Transcoding MP3: 25%" },
    { jobId: "j1", kind: "progress", message: "Transcoding MP3: 50%" },
    { jobId: "j1", kind: "progress", message: "Transcoding MP3: 100%" },
    { jobId: "j1", kind: "finished", message: "[+] Converted: track1.mp3" },
    { jobId: "j1", kind: "failed", message: "[!] Error converting track2: Video unavailable" },
  ];

  beforeEach(() => {
    exportLogMock.run.mockReset();
    exportLogMock.run.mockResolvedValue("C:\\Exports\\janeconverter-session.txt");
  });

  it("renders log lines and filters errors properly", async () => {
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    await act(async () => {
      root.render(
        <ConsoleView
          events={sampleEvents}
          initialMode="raw"
          onClear={vi.fn()}
          onStatus={vi.fn()}
        />
      );
    });

    expect(container.textContent).toContain("Starting conversion batch...");
    expect(container.textContent).toContain("Converted: track1.mp3");

    // Click "Errors" filter
    const errorBtn = Array.from(container.querySelectorAll("button")).find(
      (b) => b.textContent?.trim() === "Errors"
    );
    expect(errorBtn).toBeDefined();

    await act(async () => {
      errorBtn?.click();
    });

    expect(container.textContent).toContain("Error converting track2");
    expect(container.textContent).not.toContain("Converted: track1.mp3");

    await act(async () => {
      root.unmount();
    });
    container.remove();
  });

  it("calls exportLogFile when clicking Export logs", async () => {
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);
    const onStatus = vi.fn();

    await act(async () => {
      root.render(
        <ConsoleView
          events={sampleEvents}
          initialMode="raw"
          onClear={vi.fn()}
          onStatus={onStatus}
        />
      );
    });

    const exportBtn = Array.from(container.querySelectorAll("button")).find(
      (b) => b.textContent?.includes("Export logs")
    );
    expect(exportBtn).toBeDefined();

    await act(async () => {
      exportBtn?.click();
      await Promise.resolve();
    });

    expect(exportLogMock.run).toHaveBeenCalledTimes(1);
    const [content, defaultName] = exportLogMock.run.mock.calls[0];
    expect(content).toContain("JaneConverter Diagnostics Log");
    expect(content).toContain("Starting conversion batch...");
    expect(defaultName).toMatch(/^janeconverter-session-.*\.txt$/);
    expect(onStatus).toHaveBeenCalledWith(
      "Exported logs to: C:\\Exports\\janeconverter-session.txt"
    );

    await act(async () => {
      root.unmount();
    });
    container.remove();
  });

  it("copies logs to clipboard when clicking Copy logs", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.assign(navigator, {
      clipboard: {
        writeText,
      },
    });

    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);
    const onStatus = vi.fn();

    await act(async () => {
      root.render(
        <ConsoleView
          events={sampleEvents}
          initialMode="raw"
          onClear={vi.fn()}
          onStatus={onStatus}
        />
      );
    });

    const copyBtn = Array.from(container.querySelectorAll("button")).find(
      (b) => b.textContent?.includes("Copy logs")
    );
    expect(copyBtn).toBeDefined();

    await act(async () => {
      copyBtn?.click();
      await Promise.resolve();
    });

    expect(writeText).toHaveBeenCalledTimes(1);
    expect(onStatus).toHaveBeenCalledWith("Console copied to clipboard.");

    await act(async () => {
      root.unmount();
    });
    container.remove();
  });

  it("renders In Progress View by default and toggles between grid, list, and raw console", async () => {
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    const playlistEvents: ConverterEvent[] = [
      { jobId: "j2", kind: "started", message: "[*] Found 3 tracks in 'Dariacore EP'. Converting 3..." },
      { jobId: "j2", kind: "progress", message: "[1/3] #1: hyperpoop 2026 — Transcoding MP3: 90% (speed 85.0x)" },
      { jobId: "j2", kind: "finished", message: "[+] Converted: 1. hyperpoop 2026.mp3" },
      { jobId: "j2", kind: "progress", message: "[2/3] #2: runaway with peace — [download]  50.0% of 4.0MiB at 4.2MiB/s ETA 00:01" },
    ];

    await act(async () => {
      root.render(
        <ConsoleView
          events={playlistEvents}
          initialMode="in_progress"
          onClear={vi.fn()}
          onStatus={vi.fn()}
        />
      );
    });

    // In Progress View should be active
    expect(container.textContent).toContain("In Progress View.");
    expect(container.textContent).toContain("Dariacore EP");
    expect(container.textContent).toContain("hyperpoop 2026");
    expect(container.textContent).toContain("runaway with peace");

    // Toggle to List mode
    const listBtn = container.querySelector<HTMLButtonElement>('button[aria-label="List layout"]');
    expect(listBtn).not.toBeNull();
    await act(async () => {
      listBtn?.click();
    });

    // Check list view renders rows
    expect(container.textContent).toContain("#1");
    expect(container.textContent).toContain("#2");

    // Click Raw Console switch button
    const rawConsoleBtn = Array.from(container.querySelectorAll("button")).find(
      (b) => b.textContent?.includes("Raw Console")
    );
    expect(rawConsoleBtn).toBeDefined();

    await act(async () => {
      rawConsoleBtn?.click();
    });

    // Should now be on Raw Console
    expect(container.textContent).toContain("Raw console.");
    expect(container.textContent).toContain("Clean");
    expect(container.textContent).toContain("Transcoding MP3: 90%");

    // Click back to In Progress View
    const backBtn = Array.from(container.querySelectorAll("button")).find(
      (b) => b.textContent?.includes("In Progress View")
    );
    expect(backBtn).toBeDefined();

    await act(async () => {
      backBtn?.click();
    });

    expect(container.textContent).toContain("In Progress View.");

    await act(async () => {
      root.unmount();
    });
    container.remove();
  });

  it("calls onClear and renders photo album batches properly", async () => {
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);
    const onClearMock = vi.fn();

    const photoEvents: ConverterEvent[] = [
      { jobId: "j2", kind: "started", message: "[*] Starting conversion batch..." },
      { jobId: "j2", kind: "log", message: "Found 4 photos in 'Summer 2026 Trip'. Starting download..." },
      { jobId: "j2", kind: "progress", message: "Downloading Facebook photo 1 of 4..." },
      { jobId: "j2", kind: "log", message: "[+] Saved photo: 1. Summer 2026 Trip_001.jpg" },
      { jobId: "j2", kind: "progress", message: "Downloading Facebook photo 2 of 4..." },
      { jobId: "j2", kind: "finished", message: "DONE! Exported: C:\\Photos\\Summer 2026 Trip" },
    ];

    await act(async () => {
      root.render(
        <ConsoleView
          events={photoEvents}
          jobId="j2"
          running={false}
          initialMode="in_progress"
          onClear={onClearMock}
          onStatus={vi.fn()}
        />
      );
    });

    expect(container.textContent).toContain("Summer 2026 Trip");
    expect(container.textContent).toContain("Photo #1");
    expect(container.textContent).toContain("Photo #2");

    // Click Clear button
    const clearBtn = Array.from(container.querySelectorAll("button")).find(
      (b) => b.textContent?.trim().includes("Clear")
    );
    expect(clearBtn).toBeDefined();

    await act(async () => {
      clearBtn?.click();
    });

    expect(onClearMock).toHaveBeenCalled();

    await act(async () => {
      root.unmount();
    });
    container.remove();
  });

  it("renders live source media thumbnails without batch cover cross-contamination", async () => {
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    const liveEvents: ConverterEvent[] = [
      { jobId: "j3", kind: "started", message: "[*] Starting conversion batch..." },
      { jobId: "j3", kind: "log", message: "[*] Track #1 Manifest: Donut's New Groove\tKotomi\thttps://cdn.example.com/donut.jpg" },
      { jobId: "j3", kind: "log", message: "[*] Track #2 Manifest: Angel\tKotomi\thttps://cdn.example.com/angel.jpg" },
      { jobId: "j3", kind: "log", message: "[*] Playlist Cover Art: C:\\Exports\\cover.jpg" },
      { jobId: "j3", kind: "progress", message: "[1/2] Fetching #1: Donut's New Groove..." },
    ];

    await act(async () => {
      root.render(
        <ConsoleView
          events={liveEvents}
          jobId="j3"
          running={true}
          initialMode="in_progress"
          onClear={vi.fn()}
          onStatus={vi.fn()}
        />
      );
    });

    expect(container.textContent).toContain("Donut's New Groove");
    expect(container.textContent).toContain("Angel");

    // Images should point to their individual live thumbnails
    const images = Array.from(container.querySelectorAll<HTMLImageElement>("img"));
    const donutImg = images.find((img) => img.src === "https://cdn.example.com/donut.jpg");
    const angelImg = images.find((img) => img.src === "https://cdn.example.com/angel.jpg");

    expect(donutImg).toBeDefined();
    expect(angelImg).toBeDefined();

    await act(async () => {
      root.unmount();
    });
    container.remove();
  });

  it("transitions single media conversion from transcoding to ready when operation finishes", async () => {
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    const singleEvents: ConverterEvent[] = [
      { jobId: "j4", kind: "started", message: "[*] Starting conversion..." },
      { jobId: "j4", kind: "progress", message: "Transcoding MP4: 50% (speed 14.7x)" },
      { jobId: "j4", kind: "log", message: "Ready! File exported to: Japanese Food Review.mp4" },
      { jobId: "j4", kind: "log", message: "DONE! Exported: D:\\Exports\\Japanese Food Review.mp4" },
      { jobId: "j4", kind: "finished", message: "Conversion finished. Your media is ready.", output: "D:\\Exports\\Japanese Food Review.mp4" },
    ];

    await act(async () => {
      root.render(
        <ConsoleView
          events={singleEvents}
          jobId="j4"
          running={false}
          initialMode="in_progress"
          onClear={vi.fn()}
          onStatus={vi.fn()}
        />
      );
    });

    expect(container.textContent).toContain("Japanese Food Review");
    expect(container.textContent).toContain("1 of 1 completed");
    expect(container.textContent).toContain("Ready");
    expect(container.textContent).not.toContain("Transcoding");

    await act(async () => {
      root.unmount();
    });
    container.remove();
  });

  it("shuffles through past and live conversion sessions via carousel controls", async () => {
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    const onNavigateToHistory = vi.fn();
    const onClear = vi.fn();

    const multiSessionEvents: ConverterEvent[] = [
      // Session 1: Music playlist
      { jobId: "session-1", kind: "started", message: "[*] Found 2 tracks in 'Hyperpop EP'. Converting 2..." },
      { jobId: "session-1", kind: "progress", message: "[1/2] #1: Track One — Transcoding MP3: 100%" },
      { jobId: "session-1", kind: "finished", message: "[+] Converted: 1. Track One.mp3" },
      { jobId: "session-1", kind: "progress", message: "[2/2] #2: Track Two — Transcoding MP3: 100%" },
      { jobId: "session-1", kind: "finished", message: "[+] Converted: 2. Track Two.mp3" },

      // Session 2: Facebook photo album
      { jobId: "session-2", kind: "started", message: "[*] Starting conversion batch..." },
      { jobId: "session-2", kind: "log", message: "Found 2 photos in 'Summer Trip'. Starting download..." },
      { jobId: "session-2", kind: "progress", message: "Downloading Facebook photo 1 of 2..." },
      { jobId: "session-2", kind: "log", message: "[+] Saved photo: 1. Summer Trip_001.jpg" },
      { jobId: "session-2", kind: "progress", message: "Downloading Facebook photo 2 of 2..." },
    ];

    await act(async () => {
      root.render(
        <ConsoleView
          events={multiSessionEvents}
          jobId="session-2"
          running={true}
          initialMode="in_progress"
          onClear={onClear}
          onStatus={vi.fn()}
          onNavigateToHistory={onNavigateToHistory}
        />
      );
    });

    // Default view is on active session-2 (Session 2 / 2, Live)
    expect(container.textContent).toContain("Session 2 / 2");
    expect(container.textContent).toContain("Live");
    expect(container.textContent).toContain("Summer Trip");
    expect(container.textContent).toContain("Photo #1");

    // Click previous session button (<)
    const prevBtn = container.querySelector<HTMLButtonElement>("button[aria-label='Previous session']");
    expect(prevBtn).toBeDefined();

    await act(async () => {
      prevBtn?.click();
    });

    // Now viewing session-1 (Session 1 / 2, History)
    expect(container.textContent).toContain("Session 1 / 2");
    expect(container.textContent).toContain("History");
    expect(container.textContent).toContain("Hyperpop EP");
    expect(container.textContent).toContain("Track One");
    expect(container.textContent).not.toContain("Summer Trip");

    // Because session-2 is currently running in background, "Jump to Live" button appears
    const jumpToLiveBtn = Array.from(container.querySelectorAll("button")).find(
      (b) => b.textContent?.includes("Jump to Live")
    );
    expect(jumpToLiveBtn).toBeDefined();

    // Click Jump to Live
    await act(async () => {
      jumpToLiveBtn?.click();
    });

    // Returns to active live session
    expect(container.textContent).toContain("Session 2 / 2");
    expect(container.textContent).toContain("Live");
    expect(container.textContent).toContain("Summer Trip");

    // Click History button to open session history modal
    const historyBtn = Array.from(container.querySelectorAll("button")).find(
      (b) => b.textContent?.includes("History") && b.getAttribute("title")?.includes("conversion session history")
    );
    expect(historyBtn).toBeDefined();
    await act(async () => {
      historyBtn?.click();
    });

    // Modal is opened
    expect(container.textContent).toContain("Conversion Sessions");
    expect(container.textContent).toContain("Active Workspace Sessions (2)");

    // Click on Session 1 in modal to switch rack
    const session1Row = Array.from(container.querySelectorAll("div")).find(
      (d) => d.textContent?.includes("Hyperpop EP") && d.textContent?.includes("View in Rack")
    );
    expect(session1Row).toBeDefined();
    const viewBtn = session1Row?.querySelector("button");
    await act(async () => {
      viewBtn?.click();
    });

    // Switched to Session 1
    expect(container.textContent).toContain("Session 1 / 2");
    expect(container.textContent).toContain("Hyperpop EP");

    await act(async () => {
      root.unmount();
    });
    container.remove();
  });

  it("ensures a brand new conversion starts with a fresh blank page without leaking previous items", async () => {
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    const pastEvents: ConverterEvent[] = [
      { jobId: "old-session", kind: "started", message: "[*] Found 40 tracks in 'Massive Album'..." },
      { jobId: "old-session", kind: "finished", message: "[+] Converted: 1. Track.mp3" },
    ];

    // New conversion starts for a facebook album link
    await act(async () => {
      root.render(
        <ConsoleView
          events={pastEvents}
          jobId="new-facebook-session"
          running={true}
          sourceTitle="https://www.facebook.com/share/p/1KB8BpDr8r/"
          initialMode="in_progress"
          onClear={vi.fn()}
          onStatus={vi.fn()}
        />
      );
    });

    // Content should show the new source and fresh blank/starting state, NOT the 40 tracks from old-session
    expect(container.textContent).toContain("https://www.facebook.com/share/p/1KB8BpDr8r/");
    expect(container.textContent).not.toContain("Massive Album");
    expect(container.textContent).not.toContain("Track #1");

    await act(async () => {
      root.unmount();
    });
    container.remove();
  });

  it("renders carousel arrow buttons even on single session and keeps photo thumbnails alive upon finish", async () => {
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    const photoEvents: ConverterEvent[] = [
      { jobId: "single-photo-batch", kind: "started", message: "[*] Starting conversion batch..." },
      { jobId: "single-photo-batch", kind: "log", message: "Found 2 photos in 'AHYEON_BABYMONSTER'. Starting download..." },
      { jobId: "single-photo-batch", kind: "log", message: "[*] Photo #1 Source: https://scontent.example.com/photo1.jpg" },
      { jobId: "single-photo-batch", kind: "log", message: "[*] Photo #2 Source: https://scontent.example.com/photo2.jpg" },
      { jobId: "single-photo-batch", kind: "progress", message: "Downloading Facebook photo 1 of 2..." },
      { jobId: "single-photo-batch", kind: "log", message: "[*] Photo #1 Saved: D:\\Exports\\AHYEON_BABYMONSTER\\1. AHYEON_BABYMONSTER_001.png" },
      { jobId: "single-photo-batch", kind: "log", message: "[+] Saved photo: 1. AHYEON_BABYMONSTER_001.png" },
      { jobId: "single-photo-batch", kind: "progress", message: "Downloading Facebook photo 2 of 2..." },
      { jobId: "single-photo-batch", kind: "log", message: "[*] Photo #2 Saved: D:\\Exports\\AHYEON_BABYMONSTER\\2. AHYEON_BABYMONSTER_002.png" },
      { jobId: "single-photo-batch", kind: "log", message: "[+] Saved photo: 2. AHYEON_BABYMONSTER_002.png" },
      { jobId: "single-photo-batch", kind: "finished", message: "DONE! Exported: D:\\Exports\\AHYEON_BABYMONSTER" },
    ];

    await act(async () => {
      root.render(
        <ConsoleView
          events={photoEvents}
          jobId="single-photo-batch"
          running={false}
          initialMode="in_progress"
          onClear={vi.fn()}
          onStatus={vi.fn()}
        />
      );
    });

    // 1. Carousel arrow buttons (< and >) must be visible even for a single session
    const prevBtn = container.querySelector<HTMLButtonElement>("button[aria-label='Previous session']");
    const nextBtn = container.querySelector<HTMLButtonElement>("button[aria-label='Next session']");
    expect(prevBtn).toBeDefined();
    expect(nextBtn).toBeDefined();
    expect(prevBtn?.disabled).toBe(true);
    expect(nextBtn?.disabled).toBe(true);
    expect(container.textContent).toContain("Session 1 / 1");

    // 2. Photos must keep their live CDN thumbnails intact and NOT die or revert to placeholder icons
    const images = Array.from(container.querySelectorAll<HTMLImageElement>("img"));
    const photo1 = images.find((img) => img.src === "https://scontent.example.com/photo1.jpg");
    const photo2 = images.find((img) => img.src === "https://scontent.example.com/photo2.jpg");
    expect(photo1).toBeDefined();
    expect(photo2).toBeDefined();

    // Verify ready badges are active
    expect(container.textContent).toContain("2 of 2 completed");
    expect(container.textContent).toContain("Ready");

    await act(async () => {
      root.unmount();
    });
    container.remove();
  });

  it("shows clean empty state without ghost downloading card when events only have UI messages", async () => {
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    const onNavigateToConverter = vi.fn();
    // Only UI status events remain after clearing conversion jobs
    const uiOnlyEvents: ConverterEvent[] = [
      { jobId: "ui", kind: "status", message: "Applied Fast MP3 preset: High-bitrate 320k MP3 without loudness normalization for faster conversion." },
    ];

    await act(async () => {
      root.render(
        <ConsoleView
          events={uiOnlyEvents}
          jobId={undefined}
          running={false}
          initialMode="in_progress"
          onClear={vi.fn()}
          onStatus={vi.fn()}
          onNavigateToConverter={onNavigateToConverter}
        />
      );
    });

    // Must show empty state, not a ghost "Downloading 0%" or "Media file" card
    expect(container.textContent).toContain("No active conversions");
    expect(container.textContent).not.toContain("Downloading 0%");

    // Close Page button must be rendered in empty state header and disabled/blacked out when <= 1 page
    const closePageBtn = Array.from(container.querySelectorAll("button")).find(
      (b) => b.textContent?.includes("Close Page")
    );
    expect(closePageBtn).toBeDefined();
    expect(closePageBtn?.disabled).toBe(true);
    expect(closePageBtn?.className).toContain("opacity-25");
    expect(closePageBtn?.className).toContain("cursor-not-allowed");
    await act(async () => {
      closePageBtn?.click();
    });
    expect(onNavigateToConverter).not.toHaveBeenCalled();

    await act(async () => {
      root.unmount();
    });
    container.remove();
  });

  it("renders Close Page button, card action buttons (drag, play, folder), and right click context menu", async () => {
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    const onNavigateToConverter = vi.fn();
    const readyEvents: ConverterEvent[] = [
      { jobId: "test-job-ready", kind: "started", message: "[*] Starting conversion..." },
      { jobId: "test-job-ready", kind: "log", message: "[+] Converted: Summer Hit.mp3" },
      { jobId: "test-job-ready", kind: "finished", message: "Conversion finished.", output: "D:\\Exports\\Summer Hit.mp3" },
    ];

    await act(async () => {
      root.render(
        <ConsoleView
          events={readyEvents}
          jobId="test-job-ready"
          running={false}
          initialMode="in_progress"
          outputDir="D:\\Exports"
          conversionTimings={{ "d:/exports/summer hit.mp3": 2400 }}
          onClear={vi.fn()}
          onStatus={vi.fn()}
          onNavigateToConverter={onNavigateToConverter}
        />
      );
    });

    // 1. Close Page button in active header is enabled even when 1 session page exists (allows closing to reach 0 sessions)
    const closePageBtn = Array.from(container.querySelectorAll("button")).find(
      (b) => b.textContent?.includes("Close Page")
    );
    expect(closePageBtn).toBeDefined();
    expect(closePageBtn?.disabled).toBe(false);

    // 2. Conversion time badge on card
    expect(container.textContent).toContain("2.4s");

    // 3. Small icon action buttons: Drag, Play, Show in folder
    const dragBtn = container.querySelector<HTMLButtonElement>("button[aria-label='Drag Summer Hit']");
    const openBtn = container.querySelector<HTMLButtonElement>("button[aria-label='Open Summer Hit']");
    const folderBtn = container.querySelector<HTMLButtonElement>("button[aria-label='Show in folder for Summer Hit']");
    expect(dragBtn).toBeDefined();
    expect(openBtn).toBeDefined();
    expect(folderBtn).toBeDefined();

    // 4. Right click context menu on the card
    const card = container.querySelector(".group.relative.flex.flex-col");
    expect(card).toBeDefined();

    await act(async () => {
      const event = new MouseEvent("contextmenu", {
        bubbles: true,
        cancelable: true,
        clientX: 200,
        clientY: 200,
      });
      card?.dispatchEvent(event);
    });

    // Context menu is visible with status, time, and action options
    expect(container.textContent).toContain("Open / Play file");
    expect(container.textContent).toContain("Show in File Explorer");
    expect(container.textContent).toContain("Copy full path");
    expect(container.textContent).toContain("Conversion time");

    await act(async () => {
      root.unmount();
    });
    container.remove();
  });

  it("renders Retry button and Copy URL on failed items, right-click menu, and excludes empty ghost sessions", async () => {
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    const onRetryItem = vi.fn();
    const onStatus = vi.fn();

    // Event stream with 1 ghost/empty job and 1 real job with a failed track
    const testEvents: ConverterEvent[] = [
      { jobId: "ghost-empty-job", kind: "started", message: "[*] Starting ghost empty job..." },
      { jobId: "real-job", kind: "started", message: "[*] JANECONVERTER PLAYLIST BATCH PIPELINE" },
      { jobId: "real-job", kind: "log", message: "[*] Track #1 Manifest: Broken Stream\tUnknown Artist\thttps://i.ytimg.com/vi/1Zeut24kgLw/hqdefault.jpg\thttps://www.youtube.com/watch?v=1Zeut24kgLw" },
      { jobId: "real-job", kind: "failed", message: "[!] Error converting track #1 'Broken Stream': Video unavailable" },
      { jobId: "real-job", kind: "finished", message: "DONE! Exported: D:\\Music", output: "D:\\Music" },
    ];

    await act(async () => {
      root.render(
        <ConsoleView
          events={testEvents}
          jobId="real-job"
          running={false}
          initialMode="in_progress"
          outputDir="D:\\Music"
          onClear={vi.fn()}
          onStatus={onStatus}
          onRetryItem={onRetryItem}
        />
      );
    });

    // 1. Ghost job with 0 items is filtered out, so there is only 1 session (Session 1 / 1)
    expect(container.textContent).toContain("Session 1 / 1");
    expect(container.textContent).not.toContain("Session 2 / 2");

    // 2. Retry button and Copy link button are rendered on the failed track card
    const retryBtn = container.querySelector<HTMLButtonElement>("button[aria-label='Retry Broken Stream']");
    const copyLinkBtn = container.querySelector<HTMLButtonElement>("button[aria-label='Copy link for Broken Stream']");
    expect(retryBtn).toBeDefined();
    expect(copyLinkBtn).toBeDefined();

    // 3. Clicking Retry invokes onRetryItem
    await act(async () => {
      retryBtn?.click();
    });
    expect(onRetryItem).toHaveBeenCalledTimes(1);
    expect(onRetryItem).toHaveBeenCalledWith(expect.objectContaining({
      title: "Broken Stream",
      status: "failed",
      url: "https://www.youtube.com/watch?v=1Zeut24kgLw",
    }));

    // 4. Right-click context menu shows Retry conversion and Copy media URL
    const card = container.querySelector(".group.relative.flex.flex-col");
    await act(async () => {
      card?.dispatchEvent(new MouseEvent("contextmenu", { bubbles: true, cancelable: true, clientX: 200, clientY: 200 }));
    });

    expect(container.textContent).toContain("Retry conversion");
    expect(container.textContent).toContain("Copy media URL");

    await act(async () => {
      root.unmount();
    });
    container.remove();
  });

  it("handles Close Page enablement across multiple sessions and ongoing status, and tests drag file handler", async () => {
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);
    const onClear = vi.fn();
    const onStatus = vi.fn();

    const multiSessionEvents: ConverterEvent[] = [
      { jobId: "session-1", kind: "started", message: "[*] Starting session 1..." },
      { jobId: "session-1", kind: "finished", message: "Finished session 1.", output: "D:\\Music\\Track1.mp3" },
      { jobId: "session-2", kind: "started", message: "[*] Starting session 2..." },
      { jobId: "session-2", kind: "finished", message: "Finished session 2.", output: "D:\\Music\\Track2.mp3" },
    ];

    // 1. With 2 finished sessions and running=false: Close Page MUST be enabled
    await act(async () => {
      root.render(
        <ConsoleView
          events={multiSessionEvents}
          jobId="session-2"
          running={false}
          initialMode="in_progress"
          outputDir="D:\\Music"
          onClear={onClear}
          onStatus={onStatus}
        />
      );
    });

    let closePageBtn = Array.from(container.querySelectorAll("button")).find(
      (b) => b.textContent?.includes("Close Page")
    );
    expect(closePageBtn).toBeDefined();
    expect(closePageBtn?.disabled).toBe(false);

    // Clicking Close Page closes the session
    await act(async () => {
      closePageBtn?.click();
    });
    expect(onClear).toHaveBeenCalled();

    // 2. When ongoing (running=true) even with 2 sessions: Close Page MUST be disabled & blacked out
    await act(async () => {
      root.render(
        <ConsoleView
          events={multiSessionEvents}
          jobId="session-2"
          running={true}
          initialMode="in_progress"
          outputDir="D:\\Music"
          onClear={onClear}
          onStatus={onStatus}
        />
      );
    });

    closePageBtn = Array.from(container.querySelectorAll("button")).find(
      (b) => b.textContent?.includes("Close Page")
    );
    expect(closePageBtn?.disabled).toBe(true);
    expect(closePageBtn?.className).toContain("opacity-25");

    // 3. When paused=true: Close Page MUST also be disabled (ongoing unless aborted)
    await act(async () => {
      root.render(
        <ConsoleView
          events={multiSessionEvents}
          jobId="session-2"
          running={false}
          paused={true}
          initialMode="in_progress"
          outputDir="D:\\Music"
          onClear={onClear}
          onStatus={onStatus}
        />
      );
    });

    closePageBtn = Array.from(container.querySelectorAll("button")).find(
      (b) => b.textContent?.includes("Close Page")
    );
    expect(closePageBtn?.disabled).toBe(true);
    expect(closePageBtn?.className).toContain("opacity-25");

    // 4. While live session-2 is running, navigating to finished historical session-1 enables Close Page for session-1 only
    onClear.mockClear();
    await act(async () => {
      root.render(
        <ConsoleView
          events={multiSessionEvents}
          jobId="session-2"
          running={true}
          paused={false}
          initialMode="in_progress"
          outputDir="D:\\Music"
          onClear={onClear}
          onStatus={onStatus}
        />
      );
    });

    const prevSessionBtn = container.querySelector<HTMLButtonElement>("button[aria-label='Previous session']");
    expect(prevSessionBtn).toBeDefined();
    await act(async () => {
      prevSessionBtn?.click();
    });

    expect(container.textContent).toContain("Session 1 / 2");
    expect(container.textContent).toContain("History");
    closePageBtn = Array.from(container.querySelectorAll("button")).find(
      (b) => b.textContent?.includes("Close Page")
    );
    expect(closePageBtn?.disabled).toBe(false);
    await act(async () => {
      closePageBtn?.click();
    });
    expect(onClear).toHaveBeenCalledWith("session-1");

    await act(async () => {
      root.unmount();
    });
    container.remove();
  });

  it("triggers open file, show in folder, and drag with verified resolved path", async () => {
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    const openFileSpy = vi.spyOn(bridge, "openFile").mockResolvedValue();
    const openPathSpy = vi.spyOn(bridge, "openPath").mockResolvedValue();
    const dragSpy = vi.spyOn(bridge, "dragLibraryFile").mockResolvedValue();

    const events: ConverterEvent[] = [
      { jobId: "job-album-1", kind: "started", message: "[*] JANECONVERTER PLAYLIST BATCH PIPELINE" },
      { jobId: "job-album-1", kind: "log", message: "Target Directory: I:\\Music\\Album" },
      { jobId: "job-album-1", kind: "log", message: "[*] Track #1 Manifest: Donut's New Groove" },
      { jobId: "job-album-1", kind: "log", message: "[+] Converted: 1. Donut's New Groove.mp3" },
      { jobId: "job-album-1", kind: "finished", message: "DONE! Exported: I:\\Music\\Album", output: "I:\\Music\\Album" },
    ];

    const historyItems = [
      {
        id: "hist-1",
        timestamp: "2026-10-30T00:00:00Z",
        source: "https://youtube.com/playlist?list=xyz",
        fileName: "Album",
        exportPath: "I:\\Music\\Album",
        presetName: "Studio Master",
        formatLabel: "MP3",
        qualityLabel: "320k",
        elapsedMs: 2500,
        status: "succeeded" as const,
      },
    ];

    await act(async () => {
      root.render(
        <ConsoleView
          events={events}
          jobId="job-album-1"
          running={false}
          initialMode="in_progress"
          outputDir="I:\\Music\\Album"
          historyItems={historyItems}
          onClear={vi.fn()}
          onStatus={vi.fn()}
        />
      );
    });

    // 1. Play button
    const playBtn = Array.from(container.querySelectorAll("button")).find(
      (b) => b.getAttribute("aria-label")?.includes("Open Donut's New Groove")
    );
    expect(playBtn).toBeDefined();
    await act(async () => {
      playBtn?.click();
    });
    expect(openFileSpy).toHaveBeenCalledWith("I:\\Music\\Album\\1. Donut's New Groove.mp3");

    // 2. Folder button
    const folderBtn = Array.from(container.querySelectorAll("button")).find(
      (b) => b.getAttribute("aria-label")?.includes("Show in folder for Donut's New Groove")
    );
    expect(folderBtn).toBeDefined();
    await act(async () => {
      folderBtn?.click();
    });
    expect(openPathSpy).toHaveBeenCalledWith("I:\\Music\\Album\\1. Donut's New Groove.mp3");

    // 3. Drag button
    const dragBtn = Array.from(container.querySelectorAll("button")).find(
      (b) => b.getAttribute("aria-label")?.includes("Drag Donut's New Groove")
    );
    expect(dragBtn).toBeDefined();
    await act(async () => {
      dragBtn?.dispatchEvent(new Event("dragstart", { bubbles: true, cancelable: true }));
    });
    expect(dragSpy).toHaveBeenCalledWith("I:\\Music\\Album\\1. Donut's New Groove.mp3");

    openFileSpy.mockRestore();
    openPathSpy.mockRestore();
    dragSpy.mockRestore();

    await act(async () => {
      root.unmount();
    });
    container.remove();
  });

  it("does not display a phantom downloading card when events are cleared and not running", async () => {
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    // Only UI status events (no job events) and running=false
    const events: ConverterEvent[] = [
      { jobId: "ui", kind: "status", message: "Applied Fast MP3 preset: High-bitrate 320k MP3 without loudness normalization for faster conversion." },
    ];

    await act(async () => {
      root.render(
        <ConsoleView
          events={events}
          running={false}
          initialMode="in_progress"
          sourceTitle="Media file"
          onClear={vi.fn()}
          onStatus={vi.fn()}
        />
      );
    });

    // Should display empty state ("No active conversions"), NOT "Downloading 0%" or "1 converting"
    expect(container.textContent).toContain("No active conversions");
    expect(container.textContent).not.toContain("Downloading 0%");
    expect(container.textContent).not.toContain("1 converting");

    await act(async () => {
      root.unmount();
    });
    container.remove();
  });

  it("renders the 4 action buttons in order (Drag - Delete - Open - Open File path), deletes item when clicked, and displays conversion settings preset", async () => {
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    const deleteSpy = vi.spyOn(bridge, "deleteLibraryEntry").mockResolvedValue();

    const events: ConverterEvent[] = [
      { jobId: "job-album-1", kind: "started", message: "[*] JANECONVERTER PLAYLIST BATCH PIPELINE" },
      { jobId: "job-album-1", kind: "log", message: "Target Directory: I:\\Music\\Album" },
      { jobId: "job-album-1", kind: "log", message: "[*] Track #1 Manifest: Donut's New Groove" },
      { jobId: "job-album-1", kind: "log", message: "[+] Converted: 1. Donut's New Groove.mp3" },
      { jobId: "job-album-1", kind: "finished", message: "DONE! Exported: I:\\Music\\Album", output: "I:\\Music\\Album" },
    ];

    const settings = {
      outputDir: "I:\\Music\\Album",
      fetchedDir: "fetched",
      tempDir: "",
      category: "Music" as const,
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
    };

    await act(async () => {
      root.render(
        <ConsoleView
          events={events}
          jobId="job-album-1"
          running={false}
          initialMode="in_progress"
          outputDir="I:\\Music\\Album"
          settings={settings}
          onClear={vi.fn()}
          onStatus={vi.fn()}
        />
      );
    });

    // Verify preset and conversion settings in hero batch summary
    expect(container.textContent).toContain("MP3");
    expect(container.textContent).toContain("320 kbps • 48kHz");
    expect(container.textContent).toContain("Preset: Fast MP3");
    expect(container.textContent).toContain("1 of 1 completed");

    // Verify the 4 action buttons order: Drag - Delete - Open - Open File path
    const dragBtn = container.querySelector('button[aria-label="Drag Donut\'s New Groove"]');
    const deleteBtn = container.querySelector('button[aria-label="Delete Donut\'s New Groove"]');
    const playBtn = container.querySelector('button[aria-label="Open Donut\'s New Groove"]');
    const folderBtn = container.querySelector('button[aria-label="Show in folder for Donut\'s New Groove"]');

    expect(dragBtn).not.toBeNull();
    expect(deleteBtn).not.toBeNull();
    expect(playBtn).not.toBeNull();
    expect(folderBtn).not.toBeNull();

    const buttonContainer = dragBtn!.parentElement!;
    const buttons = Array.from(buttonContainer.querySelectorAll("button"));
    expect(buttons).toHaveLength(4);
    expect(buttons[0]).toBe(dragBtn);
    expect(buttons[1]).toBe(deleteBtn);
    expect(buttons[2]).toBe(playBtn);
    expect(buttons[3]).toBe(folderBtn);

    // Click delete
    await act(async () => {
      deleteBtn?.dispatchEvent(new MouseEvent("click", { bubbles: true }));
      await Promise.resolve();
    });

    expect(deleteSpy).toHaveBeenCalledWith("I:\\Music\\Album", "I:\\Music\\Album\\1. Donut's New Groove.mp3");

    // Item card is removed from view and count is 0 of 0
    expect(container.querySelector('button[aria-label="Delete Donut\'s New Groove"]')).toBeNull();
    expect(container.textContent).toContain("0 of 0 completed");

    deleteSpy.mockRestore();

    await act(async () => {
      root.unmount();
    });
    container.remove();
  });

  it("preserves raw console logs when in-progress rack events are cleared", async () => {
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);
    const onClearRaw = vi.fn();

    const persistentLogs: ConverterEvent[] = [
      { jobId: "j1", kind: "started", message: "[*] Starting conversion: secret_log.mp3" },
      { jobId: "j1", kind: "log", message: "Connecting to stream provider..." },
      { jobId: "j1", kind: "finished", message: "DONE! Exported: C:\\secret_log.mp3" },
    ];

    // InProgress rack events are already cleared (empty), but rawEvents has logs
    await act(async () => {
      root.render(
        <ConsoleView
          events={[]}
          rawEvents={persistentLogs}
          initialMode="raw"
          onClear={vi.fn()}
          onClearRaw={onClearRaw}
          onStatus={vi.fn()}
        />
      );
    });

    expect(container.textContent).toContain("Starting conversion: secret_log.mp3");
    expect(container.textContent).toContain("Connecting to stream provider...");
    expect(container.textContent).toContain("DONE! Exported: C:\\secret_log.mp3");

    // Click Clear button in Raw Console
    const clearBtn = Array.from(container.querySelectorAll("button")).find(
      (b) => b.textContent?.trim().includes("Clear")
    );
    expect(clearBtn).toBeDefined();

    await act(async () => {
      clearBtn?.click();
    });

    expect(onClearRaw).toHaveBeenCalledTimes(1);

    await act(async () => {
      root.unmount();
    });
    container.remove();
  });

  it("keeps Failed filter tab visible at zero count and shows empty filter message", async () => {
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    const events: ConverterEvent[] = [
      { jobId: "j-failed-tab", kind: "started", message: "[*] Found 2 tracks in 'Test Mix'. Converting 2..." },
      { jobId: "j-failed-tab", kind: "log", message: "[*] Track #1 Manifest: Track One\tArtist A" },
      { jobId: "j-failed-tab", kind: "log", message: "[*] Track #2 Manifest: Track Two\tArtist B" },
      { jobId: "j-failed-tab", kind: "log", message: "[+] Converted: 1. Track One.mp3" },
      { jobId: "j-failed-tab", kind: "progress", message: "[1%] [1/2] #2: Track Two — Verifying media signatures..." },
    ];

    await act(async () => {
      root.render(
        <ConsoleView
          events={events}
          jobId="j-failed-tab"
          running={true}
          initialMode="in_progress"
          onClear={vi.fn()}
          onStatus={vi.fn()}
        />
      );
    });

    const failedTab = Array.from(container.querySelectorAll("button")).find(
      (b) => b.textContent?.includes("Failed (0)")
    );
    expect(failedTab).toBeDefined();

    await act(async () => {
      failedTab?.click();
    });
    expect(container.textContent).toContain("No failed items in this session.");

    await act(async () => {
      root.unmount();
    });
    container.remove();
  });

  it("parses playlist tracks with (Free Download), hyphens, em-dashes, and Verifying steps without regressing Ready or Failed", () => {
    const rawEvents: ConverterEvent[] = [
      { jobId: "pl-1", kind: "started", message: "[*] Found 5 tracks in 'TikTok Remix'. Converting 5..." },
      { jobId: "pl-1", kind: "log", message: "[*] Track #1 Manifest: Artist A - Intro\tArtist A" },
      { jobId: "pl-1", kind: "log", message: "[*] Track #2 Manifest: Artist B - Ready or Not\tArtist B" },
      { jobId: "pl-1", kind: "log", message: "[*] Track #3 Manifest: Shaboozey - A Bar Song (YUSSI Remix) (Free Download)\tRELEVANT DNB" },
      { jobId: "pl-1", kind: "log", message: "[*] Track #4 Manifest: Artist — Song [1/2]\tArtist" },
      { jobId: "pl-1", kind: "log", message: "[*] Track #5 Manifest: Eloise - Pretty Little Baby (Lyric Video)\tEloise" },

      // Track 1 finishes normally
      { jobId: "pl-1", kind: "log", message: "[+] Converted: 1. Artist A - Intro.mp3" },
      { jobId: "pl-1", kind: "log", message: "[20%] [1/5] Converted #1: Artist A - Intro" },

      // Track 2 fails and must stay failed even with "Ready" in title
      { jobId: "pl-1", kind: "log", message: "[!] Error converting track #2 'Artist B - Ready or Not': Video unavailable" },
      { jobId: "pl-1", kind: "log", message: "[40%] [2/5] Failed #2: Artist B - Ready or Not" },

      // Track 3 downloads, transcodes at 74.9x, emits Ready + Converted with (Free Download) in title
      { jobId: "pl-1", kind: "log", message: "[40%] [2/5] Fetching #3: Shaboozey - A Bar Song (YUSSI Remix) (Free Download)..." },
      { jobId: "pl-1", kind: "progress", message: "[45%] [2/5] #3: Shaboozey - A Bar Song (YUSSI Remix) (Free Download) — Transcoding MP3: 75% (speed 74.9x)" },
      { jobId: "pl-1", kind: "log", message: "[60%] [2/5] #3: Shaboozey - A Bar Song (YUSSI Remix) (Free Download) — Ready: 3. Shaboozey - A Bar Song (YUSSI Remix) (Free Download).mp3" },
      { jobId: "pl-1", kind: "log", message: "[+] Converted: 3. Shaboozey - A Bar Song (YUSSI Remix) (Free Download).mp3" },
      { jobId: "pl-1", kind: "log", message: "[60%] [3/5] Converted #3: Shaboozey - A Bar Song (YUSSI Remix) (Free Download)" },

      // Track 4 has em-dash and [1/2] in title, finishes out-of-order when done=4
      { jobId: "pl-1", kind: "log", message: "[60%] [3/5] #4: Artist — Song [1/2] — Ready: 4. Artist — Song [1/2].mp3" },
      { jobId: "pl-1", kind: "log", message: "[+] Converted: 4. Artist — Song [1/2].mp3" },
      { jobId: "pl-1", kind: "log", message: "[80%] [4/5] Converted #4: Artist — Song [1/2]" },

      // Track 5 enters Verifying media signatures directly without Fetching line
      { jobId: "pl-1", kind: "log", message: "[80%] [4/5] #5: Eloise - Pretty Little Baby (Lyric Video) — Verifying media signatures..." },
    ];

    let collapsed: ConverterEvent[] = [];
    for (const evt of rawEvents) {
      collapsed = appendOrCollapseProgressEvent(collapsed, evt);
    }

    const parsed = parseConversionEvents(collapsed, "Music", "mp3", undefined, "pl-1", true);
    expect(parsed.items).toHaveLength(5);

    expect(parsed.items[0].status).toBe("ready");
    expect(parsed.items[1].status).toBe("failed");
    expect(parsed.items[1].errorMessage).toBe("Video unavailable");
    expect(parsed.items[2].status).toBe("ready");
    expect(parsed.items[2].progress).toBe(1);
    expect(parsed.items[2].speed).toBeUndefined();
    expect(parsed.items[3].status).toBe("ready");
    expect(parsed.items[3].outputPath).toBe("4. Artist — Song [1/2].mp3");
    expect(parsed.items[4].status).toBe("downloading");
    expect(parsed.items[4].detailMessage).toBe("Verifying media signatures...");

    expect(parsed.summary.completed).toBe(3);
    expect(parsed.summary.failed).toBe(1);
    expect(parsed.summary.active).toBe(1);
    expect(parsed.summary.queued).toBe(0);
  });

  it("shows an inline error notice when delete fails and ignores unrelated history directories for item path resolution", async () => {
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    const deleteSpy = vi
      .spyOn(bridge, "deleteLibraryEntry")
      .mockRejectedValue(new Error("That library item is unavailable: file missing"));

    const events: ConverterEvent[] = [
      { jobId: "job-img-1", kind: "started", message: "[*] JANECONVERTER PIPELINE" },
      { jobId: "job-img-1", kind: "log", message: "Target Directory: I:\\Converted\\Images\\youtube" },
      { jobId: "job-img-1", kind: "log", message: "Ready! File exported to: kpop jersey club mix playlist vol. 2.png" },
      { jobId: "job-img-1", kind: "finished", message: "Conversion finished. Your media is ready." },
    ];

    const unrelatedHistory = [
      {
        id: "old-album-job-999",
        timestamp: "2026-11-18T10:00:00Z",
        source: "https://example.com/old-album",
        fileName: "Old Album",
        exportPath: "I:\\Converted\\Music\\Old Album",
        presetName: "Fast MP3",
        formatLabel: "MP3",
        qualityLabel: "320 kbps",
        elapsedMs: 5000,
        status: "succeeded" as const,
      },
    ];

    const settings = {
      outputDir: "I:\\Converted",
      fetchedDir: "I:\\Fetched",
      tempDir: "",
      category: "Image" as const,
      format: "png",
      bitrate: "best",
      sampleRate: 48000,
      resolution: "original",
      normalize: false,
      useGpu: false,
      saveCover: false,
      saveMetadata: false,
      allowPngFallback: false,
      reconstructFrequencyLoss: false,
      retries: 2,
      startTime: "",
    };

    await act(async () => {
      root.render(
        <ConsoleView
          events={events}
          jobId="job-img-1"
          running={false}
          initialMode="in_progress"
          outputDir="I:\\Converted"
          settings={settings}
          historyItems={unrelatedHistory}
          onClear={vi.fn()}
          onStatus={vi.fn()}
        />
      );
    });

    const deleteBtn = container.querySelector('button[aria-label="Delete kpop jersey club mix playlist vol. 2"]');
    expect(deleteBtn).not.toBeNull();

    await act(async () => {
      deleteBtn?.dispatchEvent(new MouseEvent("click", { bubbles: true }));
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(deleteSpy).toHaveBeenCalledWith(
      "I:\\Converted",
      "I:\\Converted\\Images\\youtube\\kpop jersey club mix playlist vol. 2.png"
    );

    expect(container.textContent).toContain("Could not delete file: That library item is unavailable: file missing");
    const removeFromViewBtn = Array.from(container.querySelectorAll("button")).find(
      (b) => b.textContent?.trim() === "Remove from view"
    );
    expect(removeFromViewBtn).toBeDefined();

    await act(async () => {
      removeFromViewBtn?.click();
    });

    expect(container.querySelector('button[aria-label="Delete kpop jersey club mix playlist vol. 2"]')).toBeNull();
    expect(container.textContent).toContain("All items in this session were deleted.");

    deleteSpy.mockRestore();

    await act(async () => {
      root.unmount();
    });
    container.remove();
  });

  it("extracts Facebook album title without '. Starting', keeps Overall Progress pinned on long URLs, and syncs 100% progress bar width", async () => {
    const longUrl = "https://web.facebook.com/permalink.php?story_fbid=pfbid031hr6kG78XnBLJtTdy9fzqUTyj7Ab6BE3NGV8Qty2dQWQgb2qW2ZVgKXk1DTpZhdwl&id=615883643101234";
    const parsedFromHeader = parseConversionEvents(
      [
        { jobId: "fb-10", kind: "started", message: "[*] Starting conversion..." },
        { jobId: "fb-10", kind: "log", message: "[*] Found 10 photos in 'Facebook Post'" },
        { jobId: "fb-10", kind: "log", message: "[+] Saved photo: 1. Facebook Post_001.png" },
      ],
      "Image",
      "png",
      longUrl,
      "fb-10",
      true
    );
    expect(parsedFromHeader.summary.title).toBe("Facebook Post");
    expect(parsedFromHeader.summary.total).toBe(10);

    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    // Even when title is still a long unbroken URL and live progress lags at 0.95 while all items are ready,
    // the header row stays single-line (no flex-wrap) with Overall Progress shrink-0 and bar width at 100%.
    await act(async () => {
      root.render(
        <ConsoleView
          events={[
            { jobId: "fb-live", kind: "log", message: "[+] Saved photo: 1. Facebook Post_001.png" },
            { jobId: "fb-live", kind: "log", message: "[+] Saved photo: 2. Facebook Post_002.png" },
          ]}
          jobId="fb-live"
          running={true}
          progress={0.95}
          sourceTitle={longUrl}
          initialMode="in_progress"
          onClear={vi.fn()}
          onStatus={vi.fn()}
        />
      );
    });

    const heading = container.querySelector("h2");
    expect(heading?.textContent).toBe(longUrl);
    expect(heading?.getAttribute("title")).toBe(longUrl);

    const overallRow = heading?.closest(".panel")?.firstElementChild;
    expect(overallRow?.className).not.toContain("flex-wrap");
    expect(overallRow?.lastElementChild?.className).toContain("shrink-0");

    expect(container.textContent).toContain("100%");
    const barFill = container.querySelector<HTMLDivElement>(".h-2.w-full > div");
    expect(barFill?.style.width).toBe("100%");

    await act(async () => {
      root.unmount();
    });
    container.remove();
  });

  it("renders Copy Source Link / Path button beside Overall Progress and copies session source", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText },
      configurable: true,
    });
    const onStatus = vi.fn();

    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    const historyUrl = "https://www.instagram.com/p/C9exampleCarousel/";
    await act(async () => {
      root.render(
        <ConsoleView
          events={[
            { jobId: "ig-job-1", kind: "started", message: "[*] Starting conversion..." },
            { jobId: "ig-job-1", kind: "log", message: "[+] Saved photo: 1. Photo_001.png" },
            { jobId: "ig-job-1", kind: "log", message: "[+] Saved photo: 2. Photo_002.png" },
            { jobId: "ig-job-1", kind: "finished", message: "Conversion finished. Your media is ready." },
          ]}
          historyItems={[
            {
              id: "ig-job-1-1700000000000",
              timestamp: "2026-12-09T09:00:00.000Z",
              source: historyUrl,
              fileName: "Photo Carousel",
              exportPath: "D:\\Exports\\Photo Carousel",
              presetName: "Lossless Image",
              formatLabel: "PNG",
              qualityLabel: "Lossless",
              elapsedMs: 1200,
              status: "succeeded",
            },
          ]}
          initialMode="in_progress"
          onClear={vi.fn()}
          onStatus={onStatus}
        />
      );
    });

    const copyBtn = container.querySelector<HTMLButtonElement>("button[aria-label='Copy source link']");
    expect(copyBtn).not.toBeNull();
    expect(copyBtn?.textContent).toContain("Copy Source Link");

    await act(async () => {
      copyBtn?.click();
      await Promise.resolve();
    });

    expect(writeText).toHaveBeenCalledWith(historyUrl);
    expect(onStatus).toHaveBeenCalledWith("Copied source link to clipboard.");
    expect(copyBtn?.textContent).toContain("Copied Link");

    // Local file path source shows Copy Source Path
    const localPath = "D:\\Media\\sample-track.wav";
    await act(async () => {
      root.render(
        <ConsoleView
          events={[
            { jobId: "local-1", kind: "started", message: "[*] Starting conversion..." },
            { jobId: "local-1", kind: "log", message: "[+] Exported: sample-track.mp3" },
          ]}
          jobId="local-1"
          running={true}
          sourceTitle={localPath}
          initialMode="in_progress"
          onClear={vi.fn()}
          onStatus={onStatus}
        />
      );
    });

    const copyPathBtn = container.querySelector<HTMLButtonElement>("button[aria-label='Copy source path']");
    expect(copyPathBtn).not.toBeNull();
    expect(copyPathBtn?.textContent).toContain("Copy Source Path");

    await act(async () => {
      copyPathBtn?.click();
      await Promise.resolve();
    });

    expect(writeText).toHaveBeenCalledWith(localPath);
    expect(onStatus).toHaveBeenCalledWith("Copied source path to clipboard.");

    await act(async () => {
      root.unmount();
    });
    container.remove();
  });
});
