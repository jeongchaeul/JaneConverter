import { act } from "react";
import { createRoot } from "react-dom/client";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { FlpConverterView } from "./FlpConverterView";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const bridge = vi.hoisted(() => ({
  chooseFlpFile: vi.fn(),
  chooseAlsFile: vi.fn(),
  flpDetectInstalled: vi.fn(),
  flpInspect: vi.fn(),
  flpDowngrade: vi.fn(),
  alsInspect: vi.fn(),
  alsMigrate: vi.fn(),
  openPath: vi.fn(),
  openFile: vi.fn(),
}));

const alsInfoSample = {
  filePath: "D:\\Projects\\TestSong.als",
  fileName: "TestSong.als",
  fileSize: 524288,
  creator: "Ableton Live 12.0.1",
  version: "12.0_12049",
  majorVersion: 12,
  schemaChangeCount: "3",
  revision: "12049",
  title: "Test Song",
  bpm: 128.0,
  tracksCount: 2,
  tracks: ["Drums", "Bass"],
  pluginsCount: 1,
  plugins: ["Serum"],
};

vi.mock("../bridge", () => ({ bridge }));

describe("FlpConverterView", () => {
  let container: HTMLDivElement;

  beforeEach(() => {
    container = document.createElement("div");
    document.body.appendChild(container);
    vi.clearAllMocks();
    bridge.flpDetectInstalled.mockResolvedValue([]);
    bridge.alsInspect.mockResolvedValue(alsInfoSample);
    bridge.alsMigrate.mockResolvedValue({
      success: true,
      sourceCreator: "Ableton Live 12.0.1",
      sourceVersion: "12.0_12049",
      sourceMajor: 12,
      targetVersion: "10.0_10000",
      targetMajor: 10,
      targetProfile: "10",
      targetLabel: "Ableton Live 10 (10.1.43)",
      outputSizeBytes: 520000,
      tracksCount: 2,
      pluginsCount: 1,
      sourcePath: "D:\\Projects\\TestSong.als",
      outputPath: "D:\\Projects\\TestSong_migrated_Live10.als",
      backupPath: null,
    });
  });

  it("renders dropzone and browse button", async () => {
    const root = createRoot(container);
    await act(async () => {
      root.render(<FlpConverterView onStatus={vi.fn()} />);
    });

    expect(container.textContent).toContain("Drag & drop an FL Studio project (.flp)");
    expect(container.textContent).toContain("Browse .flp file");
  });

  it("inspects project and renders project details", async () => {
    bridge.chooseFlpFile.mockResolvedValue("D:\\Projects\\TestProject.flp");
    bridge.flpInspect.mockResolvedValue({
      filePath: "D:\\Projects\\TestProject.flp",
      fileName: "TestProject.flp",
      fileSize: 1048576,
      version: "25.1.0.4000",
      majorVersion: 25,
      title: "Test Track",
      bpm: 175.0,
      ppq: 96,
      channels: 24,
      registered: true,
      registrationName: "Jane Cerys",
      eventsCount: 1500,
    });

    const root = createRoot(container);
    act(() => {
      root.render(<FlpConverterView onStatus={vi.fn()} />);
    });

    const browseBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Browse .flp file"),
    );
    expect(browseBtn).toBeDefined();

    await act(async () => {
      browseBtn?.click();
    });

    expect(bridge.chooseFlpFile).toHaveBeenCalled();
    expect(bridge.flpInspect).toHaveBeenCalledWith("D:\\Projects\\TestProject.flp");
    expect(container.textContent).toContain("Test Track");
    expect(container.textContent).toContain("175 BPM");
    expect(container.textContent).toContain("96 PPQ");
    expect(container.textContent).toContain("24 Channels");
    expect(container.textContent).toContain("Producer Licensed");
  });

  it("downgrades project and displays result card", async () => {
    bridge.chooseFlpFile.mockResolvedValue("D:\\Projects\\TestProject.flp");
    bridge.flpInspect.mockResolvedValue({
      filePath: "D:\\Projects\\TestProject.flp",
      fileName: "TestProject.flp",
      fileSize: 1048576,
      version: "25.1.0.4000",
      majorVersion: 25,
      title: "Test Track",
      bpm: 140.0,
      ppq: 96,
      channels: 12,
      registered: true,
      registrationName: "Jane Cerys",
      eventsCount: 1200,
    });
    bridge.flpDowngrade.mockResolvedValue({
      success: true,
      sourcePath: "D:\\Projects\\TestProject.flp",
      outputPath: "D:\\Projects\\TestProject_downgraded_FL24.flp",
      sourceVersion: "25.1.0.4000",
      sourceMajor: 25,
      targetVersion: "24.1.2.4398",
      targetProfile: "24",
      targetLabel: "FL Studio 24 (24.1.2)",
      recordsAdjusted: 10,
      eventsCount: 1200,
      outputSizeBytes: 1047000,
    });

    const root = createRoot(container);
    act(() => {
      root.render(<FlpConverterView onStatus={vi.fn()} />);
    });

    const browseBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Browse .flp file"),
    );

    await act(async () => {
      browseBtn?.click();
    });

    const downgradeBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Downgrade to FL Studio"),
    );
    expect(downgradeBtn).toBeDefined();

    await act(async () => {
      downgradeBtn?.click();
    });

    expect(bridge.flpDowngrade).toHaveBeenCalledWith(
      "D:\\Projects\\TestProject.flp",
      "21.2.3",
      4004,
      undefined,
      false,
    );
    expect(container.textContent).toContain("Downgraded to FL Studio 24 (24.1.2)");
    expect(container.textContent).toContain("Open in FL Studio");
    expect(container.textContent).toContain("Show in Folder");
  });

  it("detects and renders installed FL Studio versions for 1-click targeting", async () => {
    bridge.flpDetectInstalled.mockResolvedValue([
      {
        name: "FL Studio 21.2.3",
        fullVersion: "21.2.3.4004",
        version: "21.2.3",
        build: 4004,
        executablePath: "D:\\Programs\\FL Studio 21.2.3\\FL64.exe",
      },
      {
        name: "FL Studio 24.2.2",
        fullVersion: "24.2.2.4597",
        version: "24.2.2",
        build: 4597,
        executablePath: "D:\\Programs\\FL Studio 24.2.2\\FL64.exe",
      },
    ]);
    bridge.chooseFlpFile.mockResolvedValue("D:\\Projects\\TestProject.flp");
    bridge.flpInspect.mockResolvedValue({
      filePath: "D:\\Projects\\TestProject.flp",
      fileName: "TestProject.flp",
      fileSize: 1048576,
      version: "26.1.4.5589",
      majorVersion: 26,
      build: 5589,
      title: "Test Track",
      bpm: 150.0,
      ppq: 96,
      channels: 8,
      registered: true,
      registrationName: "Jane Cerys",
      eventsCount: 500,
    });

    const root = createRoot(container);
    await act(async () => {
      root.render(<FlpConverterView onStatus={vi.fn()} />);
    });

    const browseBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Browse .flp file"),
    );
    await act(async () => {
      browseBtn?.click();
    });

    expect(container.textContent).toContain("Detected on Your Rig");
    expect(container.textContent).toContain("FL Studio 21.2.3");
    expect(container.textContent).toContain("Build 4004");
    expect(container.textContent).toContain("FL Studio 24.2.2");
  });

  it("renders DAW selector options and switches between FL Studio and Ableton Live", async () => {
    const onStatus = vi.fn();
    const root = createRoot(container);
    await act(async () => {
      root.render(<FlpConverterView onStatus={onStatus} />);
    });

    // Check both DAW tools are offered as ready tools
    expect(container.textContent).toContain("FL Studio (.flp)");
    expect(container.textContent).toContain("Ableton Live (.als)");
    expect(container.textContent).toContain("FLP Downgrader");
    expect(container.textContent).toContain("ALS Migrator");
    expect(container.textContent).not.toContain("Under Construction");

    // Click Ableton Live DAW option
    const abletonBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Ableton Live (.als)"),
    );
    expect(abletonBtn).toBeDefined();

    await act(async () => {
      abletonBtn?.click();
    });

    // Check Ableton view contents (no placeholder roadmap cards)
    expect(container.textContent).not.toContain("Under Construction");
    expect(container.textContent).not.toContain("Gzip Stream Pipeline");
    expect(container.textContent).not.toContain("Coming Soon");
    expect(container.textContent).toContain("Drag & drop an Ableton Live project (.als)");
    expect(container.textContent).toContain("Browse .als file");

    // Switch back to FL Studio
    const flBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("FL Studio (.flp)"),
    );
    expect(flBtn).toBeDefined();

    await act(async () => {
      flBtn?.click();
    });

    expect(container.textContent).toContain("Drag & drop an FL Studio project (.flp)");
    expect(container.textContent).toContain("Browse .flp file");
  });

  it("inspects an .als project and renders creator, version, BPM, tracks and plugins", async () => {
    const onStatus = vi.fn();
    const root = createRoot(container);
    await act(async () => {
      root.render(<FlpConverterView onStatus={onStatus} />);
    });

    const abletonBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Ableton Live (.als)"),
    );
    await act(async () => {
      abletonBtn?.click();
    });

    bridge.chooseAlsFile.mockResolvedValue("D:\\Projects\\TestSong.als");
    const browseAlsBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Browse .als file"),
    );
    expect(browseAlsBtn).toBeDefined();

    await act(async () => {
      browseAlsBtn?.click();
    });

    expect(bridge.chooseAlsFile).toHaveBeenCalled();
    expect(bridge.alsInspect).toHaveBeenCalledWith("D:\\Projects\\TestSong.als");
    expect(container.textContent).toContain("Test Song");
    expect(container.textContent).toContain("TestSong.als");
    expect(container.textContent).toContain("Ableton Live 12.0.1");
    expect(container.textContent).toContain("Live 12");
    expect(container.textContent).toContain("128 BPM");
    expect(container.textContent).toContain("Tracks (2)");
    expect(container.textContent).toContain("Drums");
    expect(container.textContent).toContain("Bass");
    expect(container.textContent).toContain("Plugins / Devices (1)");
    expect(container.textContent).toContain("Serum");
    expect(onStatus).toHaveBeenCalledWith(
      expect.stringContaining("Inspected ALS"),
    );
  });

  it("migrates an .als project to a selected target version with overwrite backup", async () => {
    const onStatus = vi.fn();
    bridge.alsMigrate.mockResolvedValue({
      success: true,
      sourceCreator: "Ableton Live 12.0.1",
      sourceVersion: "12.0_12049",
      sourceMajor: 12,
      targetVersion: "10.0_10000",
      targetMajor: 10,
      targetProfile: "10",
      targetLabel: "Ableton Live 10 (10.1.43)",
      outputSizeBytes: 520000,
      tracksCount: 2,
      pluginsCount: 1,
      sourcePath: "D:\\Projects\\TestSong.als",
      outputPath: "D:\\Projects\\TestSong.als",
      backupPath: "D:\\Projects\\TestSong.als.bak",
    });

    const root = createRoot(container);
    await act(async () => {
      root.render(<FlpConverterView onStatus={onStatus} />);
    });

    const abletonBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Ableton Live (.als)"),
    );
    await act(async () => {
      abletonBtn?.click();
    });

    bridge.chooseAlsFile.mockResolvedValue("D:\\Projects\\TestSong.als");
    const browseAlsBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Browse .als file"),
    );
    await act(async () => {
      browseAlsBtn?.click();
    });

    // Select Live 10 target card
    const live10Card = Array.from(container.querySelectorAll("button")).find(
      (b) => b.textContent?.includes("Ableton Live 10") && b.textContent?.includes("schema 2"),
    );
    expect(live10Card).toBeDefined();
    await act(async () => {
      live10Card?.click();
    });

    // Toggle overwrite
    const overwriteCheckbox = container.querySelector("input[type='checkbox']") as HTMLInputElement | null;
    expect(overwriteCheckbox).not.toBeNull();
    await act(async () => {
      overwriteCheckbox?.click();
    });
    expect(overwriteCheckbox?.checked).toBe(true);

    const migrateBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Migrate to Ableton Live 10"),
    );
    expect(migrateBtn).toBeDefined();
    await act(async () => {
      migrateBtn?.click();
    });

    expect(bridge.alsMigrate).toHaveBeenCalledWith(
      "D:\\Projects\\TestSong.als",
      "10",
      undefined,
      true,
    );
    expect(container.textContent).toContain("Migrated to Ableton Live 10 (10.1.43)");
    expect(container.textContent).toContain("D:\\Projects\\TestSong.als.bak");
    expect(container.textContent).toContain("Open in Ableton Live");
    expect(container.textContent).toContain("Show in Folder");
    expect(container.textContent).toContain("Copy Path");
    expect(onStatus).toHaveBeenCalledWith(
      expect.stringContaining("Migrated Ableton Live project"),
    );

    // Open actions call the bridge
    const openBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Open in Ableton Live"),
    );
    await act(async () => {
      openBtn?.click();
    });
    expect(bridge.openFile).toHaveBeenCalledWith("D:\\Projects\\TestSong.als");

    const folderBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Show in Folder"),
    );
    await act(async () => {
      folderBtn?.click();
    });
    expect(bridge.openPath).toHaveBeenCalledWith("D:\\Projects\\TestSong.als");
  });

  it("renders .als inspection errors cleanly without crashing", async () => {
    const onStatus = vi.fn();
    bridge.alsInspect.mockRejectedValue(new Error("Not a valid gzip ALS container"));

    const root = createRoot(container);
    await act(async () => {
      root.render(<FlpConverterView onStatus={onStatus} />);
    });

    const abletonBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Ableton Live (.als)"),
    );
    await act(async () => {
      abletonBtn?.click();
    });

    bridge.chooseAlsFile.mockResolvedValue("D:\\Projects\\Broken.als");
    const browseAlsBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Browse .als file"),
    );
    await act(async () => {
      browseAlsBtn?.click();
    });

    expect(bridge.alsInspect).toHaveBeenCalledWith("D:\\Projects\\Broken.als");
    expect(container.textContent).toContain("Not a valid gzip ALS container");
    expect(container.textContent).not.toContain("Project Inspection");
    expect(onStatus).toHaveBeenCalledWith(
      expect.stringContaining("Failed to read Ableton Live project"),
    );
  });

  it("renders .als migration errors cleanly without crashing", async () => {
    const onStatus = vi.fn();
    bridge.alsMigrate.mockRejectedValue(new Error("Unsupported target profile"));

    const root = createRoot(container);
    await act(async () => {
      root.render(<FlpConverterView onStatus={onStatus} />);
    });

    const abletonBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Ableton Live (.als)"),
    );
    await act(async () => {
      abletonBtn?.click();
    });

    bridge.chooseAlsFile.mockResolvedValue("D:\\Projects\\TestSong.als");
    const browseAlsBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Browse .als file"),
    );
    await act(async () => {
      browseAlsBtn?.click();
    });

    const migrateBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Migrate to Ableton Live 11"),
    );
    expect(migrateBtn).toBeDefined();
    await act(async () => {
      migrateBtn?.click();
    });

    expect(bridge.alsMigrate).toHaveBeenCalledWith(
      "D:\\Projects\\TestSong.als",
      "11",
      undefined,
      false,
    );
    expect(container.textContent).toContain("Unsupported target profile");
    expect(onStatus).toHaveBeenCalledWith(
      expect.stringContaining("Migration error"),
    );
  });

  it("auto-selects Ableton tab and inspects when initialFilePath is an .als file", async () => {
    const onStatus = vi.fn();
    const root = createRoot(container);
    await act(async () => {
      root.render(
        <FlpConverterView
          onStatus={onStatus}
          initialFilePath={"D:\\Projects\\Initial.als"}
        />,
      );
    });

    expect(bridge.alsInspect).toHaveBeenCalledWith("D:\\Projects\\Initial.als");
    expect(container.textContent).toContain("Loaded Ableton Live Project");
    expect(container.textContent).toContain("Ableton Live 12.0.1");
    expect(container.textContent).toContain("Tracks (2)");
  });
});
