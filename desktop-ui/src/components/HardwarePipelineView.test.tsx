import { act } from "react";
import { createRoot } from "react-dom/client";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { HardwarePipelineView } from "./HardwarePipelineView";
import type { ConverterSettings, HardwareSnapshot, RuntimeInfo } from "../bridge";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const sampled = vi.hoisted(() => ({ run: vi.fn() }));
const relaunched = vi.hoisted(() => ({ run: vi.fn() }));
vi.mock("../bridge", () => ({
  bridge: {
    hardwareSnapshot: sampled.run,
    relaunch: relaunched.run,
  },
}));

const baseSettings: ConverterSettings = {
  outputDir: "converted",
  fetchedDir: "fetched",
  category: "Music",
  format: "mp3",
  bitrate: "320k",
  sampleRate: 48000,
  resolution: "original",
  normalize: false,
  useGpu: false,
  saveCover: true,
  saveMetadata: true,
  retries: 2,
  enablePerformanceMonitor: false,
};

const baseRuntime: RuntimeInfo = {
  mode: "tauri",
  pythonReady: true,
  ffmpegReady: true,
  ffmpegPath: "/usr/bin/ffmpeg",
  pythonPath: "/usr/bin/python3",
  dataRoot: "/tmp/data",
  projectRoot: "/tmp/project",
  gpuAvailable: true,
  gpuLabel: "NVIDIA GeForce RTX 5060",
  packaged: false,
  performanceMonitorActive: false,
};

const snapshot: HardwareSnapshot = {
  cpuName: "AMD Ryzen 5 5600G",
  logicalCores: 12,
  cpuSystemPct: 12.5,
  cpuAppPct: 1.5,
  ramSystemPct: 40,
  ramUsedGb: 16,
  ramTotalGb: 48,
  ramAppMb: 256,
  gpuSystemPct: 8,
  gpuVramUsedMb: 512,
  gpuVramTotalMb: 8192,
  gpuAppVramMb: 128,
  gpuTempC: 45,
  gpuName: "NVIDIA GeForce RTX 5060",
  telemetrySource: "nvidia-smi",
};

async function renderView(overrides: {
  runtime?: RuntimeInfo | null;
  settings?: ConverterSettings;
  onOpenSettings?: () => void;
} = {}) {
  const container = document.createElement("div");
  document.body.appendChild(container);
  const root = createRoot(container);
  await act(async () => {
    root.render(
      <HardwarePipelineView
        runtime={overrides.runtime === undefined ? baseRuntime : overrides.runtime}
        settings={overrides.settings ?? baseSettings}
        active={false}
        progress={0}
        progressMessage="Ready"
        onOpenSettings={overrides.onOpenSettings}
      />,
    );
    await Promise.resolve();
    await Promise.resolve();
  });
  return { container, root };
}

describe("HardwarePipelineView performance monitor opt-in", () => {
  beforeEach(() => {
    sampled.run.mockReset();
    relaunched.run.mockReset();
    sampled.run.mockResolvedValue(snapshot);
    relaunched.run.mockResolvedValue(undefined);
  });

  it("never polls hardware telemetry when performanceMonitorActive is false", async () => {
    const { container, root } = await renderView();
    expect(sampled.run).not.toHaveBeenCalled();
    expect(container.textContent).toContain("Live hardware monitoring is turned off to save RAM and CPU.");
    expect(container.textContent).not.toContain("Detecting processor");
    expect(container.textContent).toContain("NVIDIA GeForce RTX 5060");
    expect(container.textContent).toContain("Disabled");

    await act(async () => { root.unmount(); });
    container.remove();
  });

  it("polls hardware telemetry when performanceMonitorActive is true", async () => {
    const { container, root } = await renderView({
      runtime: { ...baseRuntime, performanceMonitorActive: true },
    });
    expect(sampled.run).toHaveBeenCalledTimes(1);
    expect(container.textContent).toContain("AMD Ryzen 5 5600G");
    expect(container.textContent).toContain("nvidia-smi");

    await act(async () => { root.unmount(); });
    container.remove();
  });

  it("shows the restart notice and relaunch action when the saved setting differs from the active session", async () => {
    const onOpenSettings = vi.fn();
    const { container, root } = await renderView({
      runtime: { ...baseRuntime, performanceMonitorActive: false },
      settings: { ...baseSettings, enablePerformanceMonitor: true },
      onOpenSettings,
    });
    expect(sampled.run).not.toHaveBeenCalled();
    expect(container.textContent).toContain("enabled in Settings and is waiting for an app restart");
    expect(container.textContent).toContain("Restart required");

    const openSettings = Array.from(container.querySelectorAll("button")).find((button) =>
      button.textContent?.includes("Open Settings"),
    );
    expect(openSettings).toBeDefined();
    await act(async () => {
      openSettings?.click();
      await Promise.resolve();
    });
    expect(onOpenSettings).toHaveBeenCalledTimes(1);

    const relaunchButton = Array.from(container.querySelectorAll("button")).find((button) =>
      button.textContent?.includes("Relaunch now"),
    );
    expect(relaunchButton).toBeDefined();
    await act(async () => {
      relaunchButton?.click();
      await Promise.resolve();
    });
    expect(relaunched.run).toHaveBeenCalledTimes(1);

    await act(async () => { root.unmount(); });
    container.remove();
  });

  it("shows an amber stop note when the monitor is active but turned off in settings", async () => {
    const { container, root } = await renderView({
      runtime: { ...baseRuntime, performanceMonitorActive: true },
      settings: { ...baseSettings, enablePerformanceMonitor: false },
    });
    expect(sampled.run).toHaveBeenCalledTimes(1);
    expect(container.textContent).toContain("was turned off in Settings. It will stop completely after restarting JaneConverter.");

    await act(async () => { root.unmount(); });
    container.remove();
  });
});
