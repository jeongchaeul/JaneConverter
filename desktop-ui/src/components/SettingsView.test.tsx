import { act } from "react";
import { createRoot } from "react-dom/client";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { SettingsView } from "./SettingsView";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const updateCheck = vi.hoisted(() => ({ run: vi.fn() }));
const installUpdate = vi.hoisted(() => ({ run: vi.fn() }));
const updateEngine = vi.hoisted(() => ({ run: vi.fn() }));
const relaunch = vi.hoisted(() => ({ run: vi.fn() }));
const chooseFolder = vi.hoisted(() => ({ run: vi.fn() }));
const setDataRoot = vi.hoisted(() => ({ run: vi.fn() }));
const matugenExtract = vi.hoisted(() => ({ run: vi.fn() }));
const sourceRuntime = { mode: "tauri", pythonReady: true, ffmpegReady: true, ffmpegPath: "/usr/bin/ffmpeg", pythonPath: ".venv/bin/python3", dataRoot: ".", projectRoot: ".", gpuAvailable: false, gpuLabel: "CPU mode", packaged: false, performanceMonitorActive: false } as const;
vi.mock("../bridge", () => ({
  bridge: {
    checkUpdates: updateCheck.run,
    installUpdate: installUpdate.run,
    updateEngine: updateEngine.run,
    relaunch: relaunch.run,
    chooseFolder: chooseFolder.run,
    setDataRoot: setDataRoot.run,
  },
}));
vi.mock("../utils/matugen", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../utils/matugen")>();
  return {
    ...actual,
    extractMatugenPaletteFromImage: matugenExtract.run,
  };
});

describe("Settings updates", () => {
  beforeEach(() => {
    updateCheck.run.mockReset();
    installUpdate.run.mockReset();
    updateEngine.run.mockReset();
    matugenExtract.run.mockReset();
    updateCheck.run.mockResolvedValue({ message: "Update check complete. JaneConverter is up to date." });
    updateEngine.run.mockResolvedValue({ success: true, updated: true, latest_version: "2026.11.23", message: "yt-dlp Extractor updated to v2026.11.23." });
    relaunch.run.mockResolvedValue(undefined);
    chooseFolder.run.mockReset();
    setDataRoot.run.mockReset();
  });

  it("shows the update result inside Settings", async () => {
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    await act(async () => {
      root.render(<SettingsView runtime={sourceRuntime} onStatus={vi.fn()} initialTab="system" />);
    });

    const check = Array.from(container.querySelectorAll("button")).find((button) => button.textContent?.includes("Check now"));
    expect(check).toBeDefined();
    await act(async () => {
      check?.click();
      await Promise.resolve();
    });

    expect(container.querySelector('[role="status"]')?.textContent).toContain("Update check complete");

    await act(async () => { root.unmount(); });
    container.remove();
  });

  it("lets the user dismiss an application update and check again", async () => {
    const available = {
      message: "Update check complete. JaneConverter update available: v2.2.0 -> v2.3.0.",
      repo: {
        has_update: true,
        current_version: "2.2.0",
        latest_version: "2.3.0",
        installer_available: true,
        release_url: "https://github.com/janecerys/JaneConverter/releases/tag/v2.3.0",
      },
    };
    updateCheck.run.mockReset();
    updateCheck.run.mockResolvedValue(available);
    installUpdate.run.mockResolvedValue(undefined);

    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);
    await act(async () => { root.render(<SettingsView runtime={sourceRuntime} onStatus={vi.fn()} initialTab="system" />); });

    const check = () => Array.from(container.querySelectorAll("button")).find((button) => button.textContent?.includes("Check now"));
    await act(async () => { check()?.click(); await Promise.resolve(); });
    expect(container.textContent).toContain("JaneConverter v2.3.0 is available");
    expect(container.textContent).toContain("Update now");
    expect(container.textContent).toContain("Not now");

    await act(async () => {
      Array.from(container.querySelectorAll("button")).find((button) => button.textContent?.trim() === "Not now")?.click();
      await Promise.resolve();
    });
    expect(container.textContent).not.toContain("JaneConverter v2.3.0 is available");

    await act(async () => { check()?.click(); await Promise.resolve(); });
    expect(container.textContent).toContain("Update now");
    await act(async () => {
      Array.from(container.querySelectorAll("button")).find((button) => button.textContent?.trim() === "Update now")?.click();
      await Promise.resolve();
    });
    expect(installUpdate.run).toHaveBeenCalledWith();

    await act(async () => { root.unmount(); });
    container.remove();
  });

  it("offers a relaunch action for the current desktop application", async () => {
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    await act(async () => {
      root.render(<SettingsView runtime={sourceRuntime} onStatus={vi.fn()} initialTab="hardware" />);
    });

    const relaunchButton = Array.from(container.querySelectorAll("button")).find((button) => button.textContent?.includes("Relaunch now"));
    expect(relaunchButton).toBeDefined();
    await act(async () => {
      relaunchButton?.click();
      await Promise.resolve();
    });

    expect(relaunch.run).toHaveBeenCalled();

    await act(async () => { root.unmount(); });
    container.remove();
  });

  it("changes the application data root and relaunches", async () => {
    chooseFolder.run.mockResolvedValue("E:/JaneConverterData");
    setDataRoot.run.mockResolvedValue("E:/JaneConverterData");

    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    await act(async () => {
      root.render(<SettingsView runtime={{ ...sourceRuntime, dataRoot: "C:/Users/User/AppData/Local/JaneConverter" }} onStatus={vi.fn()} initialTab="hardware" />);
    });

    await act(async () => {
      Array.from(container.querySelectorAll("button")).find((button) => button.textContent?.trim() === "Browse")?.click();
      await Promise.resolve();
    });
    expect(chooseFolder.run).toHaveBeenCalled();

    await act(async () => {
      Array.from(container.querySelectorAll("button")).find((button) => button.textContent?.includes("Apply and relaunch"))?.click();
      await Promise.resolve();
    });

    expect(setDataRoot.run).toHaveBeenCalledWith("E:/JaneConverterData");
    expect(relaunch.run).toHaveBeenCalled();
    expect(container.textContent).toContain("Data root changed to E:/JaneConverterData.");

    await act(async () => { root.unmount(); });
    container.remove();
  });

  it("identifies production packages and keeps relaunch available", async () => {
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    await act(async () => {
      root.render(<SettingsView runtime={{ mode: "tauri", pythonReady: true, ffmpegReady: true, ffmpegPath: "resources/runtime/bin/ffmpeg", pythonPath: "resources/runtime/engine/JaneConverterEngine", dataRoot: "/home/user/.local/share/JaneConverter", projectRoot: "resources/runtime", gpuAvailable: false, gpuLabel: "CPU mode", packaged: true, performanceMonitorActive: false }} onStatus={vi.fn()} initialTab="hardware" />);
    });

    expect(container.textContent).toContain("Running from a production package");
    expect(container.textContent).toContain("Relaunch now");
    expect(container.textContent).toContain("OS user-data directory");

    await act(async () => { root.unmount(); });
    container.remove();
  });

  it("triggers accent and background color changes from pickers and reset button", async () => {
    const onAccentColorChange = vi.fn();
    const onBgColorChange = vi.fn();
    const onResetColors = vi.fn();
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    await act(async () => {
      root.render(
        <SettingsView
          runtime={sourceRuntime}
          accentColor="#c52b68"
          bgColor="#02000a"
          onAccentColorChange={onAccentColorChange}
          onBgColorChange={onBgColorChange}
          onResetColors={onResetColors}
          onStatus={vi.fn()}
          initialTab="theme"
        />,
      );
    });

    const setNativeValue = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;

    const accentPicker = container.querySelector<HTMLInputElement>('input[aria-label="Accent color picker"]');
    expect(accentPicker).toBeDefined();
    await act(async () => {
      if (accentPicker) {
        setNativeValue?.call(accentPicker, "#06b6d4");
        accentPicker.dispatchEvent(new Event("change", { bubbles: true }));
      }
      await Promise.resolve();
    });
    expect(onAccentColorChange).toHaveBeenCalledWith("#06b6d4");

    const bgPicker = container.querySelector<HTMLInputElement>('input[aria-label="Theme background color picker"]');
    expect(bgPicker).toBeDefined();
    await act(async () => {
      if (bgPicker) {
        setNativeValue?.call(bgPicker, "#09090b");
        bgPicker.dispatchEvent(new Event("change", { bubbles: true }));
      }
      await Promise.resolve();
    });
    expect(onBgColorChange).toHaveBeenCalledWith("#09090b");

    // Also test swatch click
    const cyanSwatch = Array.from(container.querySelectorAll("button")).find((button) => button.getAttribute("title")?.includes("Cyber Cyan"));
    expect(cyanSwatch).toBeDefined();
    await act(async () => {
      cyanSwatch?.click();
      await Promise.resolve();
    });
    expect(onAccentColorChange).toHaveBeenCalledWith("#06b6d4");

    const saveButton = Array.from(container.querySelectorAll("button")).find((button) => button.textContent?.includes("Save Appearance"));
    expect(saveButton).toBeDefined();

    const resetButton = Array.from(container.querySelectorAll("button")).find((button) => button.textContent?.includes("Reset Appearance"));
    expect(resetButton).toBeDefined();
    await act(async () => {
      resetButton?.click();
      await Promise.resolve();
    });
    expect(onResetColors).toHaveBeenCalled();

    await act(async () => { root.unmount(); });
    container.remove();
  });
  it("toggles Adaptive GPU Acceleration and shows the foolproof explanation", async () => {
    const onSettings = vi.fn();
    const onStatus = vi.fn();
    const initialSettings = {
      category: "Audio" as const,
      format: "MP3",
      bitrate: "320k",
      sampleRate: 48000,
      resolution: "original",
      outputDir: "./converted",
      fetchedDir: "./fetched",
      retries: 2,
      useGpu: false,
      saveCover: false,
      saveMetadata: true,
      normalize: false,
      cookiesBrowser: "none",
      cookiesFile: "",
      cookies: "",
    };
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    await act(async () => {
      root.render(
        <SettingsView
          runtime={{ ...sourceRuntime, gpuAvailable: true, gpuLabel: "NVIDIA GeForce RTX 5060" }}
          settings={initialSettings}
          onSettings={onSettings}
          onStatus={onStatus}
          initialTab="hardware"
        />,
      );
    });

    expect(container.textContent).toContain("Adaptive GPU Acceleration");
    expect(container.textContent).toContain("1. Speeds up video encoding");
    expect(container.textContent).toContain("2. Skips when not needed");
    expect(container.textContent).toContain("3. Automatic CPU safety net");

    const toggle = container.querySelector<HTMLButtonElement>('button[aria-label="Adaptive GPU Acceleration"]');
    expect(toggle).toBeDefined();
    expect(toggle?.getAttribute("aria-checked")).toBe("false");

    await act(async () => {
      toggle?.click();
      await Promise.resolve();
    });

    expect(onSettings).toHaveBeenCalledWith({ ...initialSettings, useGpu: true });
    expect(onStatus).toHaveBeenCalledWith(expect.stringContaining("Adaptive GPU Acceleration enabled"));

    await act(async () => { root.unmount(); });
    container.remove();
  });

  it("defaults Live Performance Monitor off and shows the restart notice after toggling", async () => {
    const onSettings = vi.fn();
    const onStatus = vi.fn();
    const initialSettings = {
      category: "Audio" as const,
      format: "MP3",
      bitrate: "320k",
      sampleRate: 48000,
      resolution: "original",
      outputDir: "./converted",
      fetchedDir: "./fetched",
      retries: 2,
      useGpu: false,
      saveCover: false,
      saveMetadata: true,
      normalize: false,
      enablePerformanceMonitor: false,
    };
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    await act(async () => {
      root.render(
        <SettingsView
          runtime={{ ...sourceRuntime, performanceMonitorActive: false }}
          settings={initialSettings}
          onSettings={onSettings}
          onStatus={onStatus}
          initialTab="hardware"
        />,
      );
    });

    expect(container.textContent).toContain("Live Performance Monitor");
    expect(container.textContent).toContain("Disabled by default to reduce memory and background overhead.");
    expect(container.textContent).not.toContain("Restart required");

    const toggle = container.querySelector<HTMLButtonElement>('button[aria-label="Enable Performance Monitor"]');
    expect(toggle).toBeDefined();
    expect(toggle?.getAttribute("aria-checked")).toBe("false");

    await act(async () => {
      toggle?.click();
      await Promise.resolve();
    });

    expect(onSettings).toHaveBeenCalledWith({ ...initialSettings, enablePerformanceMonitor: true });
    expect(onStatus).toHaveBeenCalledWith(expect.stringContaining("Restart JaneConverter"));

    await act(async () => {
      root.render(
        <SettingsView
          runtime={{ ...sourceRuntime, performanceMonitorActive: false }}
          settings={{ ...initialSettings, enablePerformanceMonitor: true }}
          onSettings={onSettings}
          onStatus={onStatus}
          initialTab="hardware"
        />,
      );
    });

    const updatedToggle = container.querySelector<HTMLButtonElement>('button[aria-label="Enable Performance Monitor"]');
    expect(updatedToggle?.getAttribute("aria-checked")).toBe("true");
    expect(container.textContent).toContain("Restart required");
    expect(container.textContent).toContain("Restart JaneConverter to start the Live Performance Monitor.");

    const restartButtons = Array.from(container.querySelectorAll("button")).filter(
      (button) => button.textContent?.includes("Relaunch now"),
    );
    expect(restartButtons.length).toBe(2);
    await act(async () => {
      restartButtons[0]?.click();
      await Promise.resolve();
    });
    expect(relaunch.run).toHaveBeenCalled();

    await act(async () => {
      root.render(
        <SettingsView
          runtime={{ ...sourceRuntime, performanceMonitorActive: true }}
          settings={{ ...initialSettings, enablePerformanceMonitor: false }}
          onSettings={onSettings}
          onStatus={onStatus}
          initialTab="hardware"
        />,
      );
    });
    expect(container.textContent).toContain("Restart required");
    expect(container.textContent).toContain("Restart JaneConverter to stop the Live Performance Monitor completely.");

    await act(async () => { root.unmount(); });
    container.remove();
  });

  it("toggles readBrowserCookies and shows detailed explanations for ON and OFF states", async () => {
    const onSettings = vi.fn();
    const onStatus = vi.fn();
    const initialSettings = {
      category: "Audio" as const,
      format: "MP3",
      bitrate: "320k",
      sampleRate: 48000,
      resolution: "original",
      outputDir: "./converted",
      fetchedDir: "./fetched",
      retries: 2,
      useGpu: false,
      saveCover: false,
      saveMetadata: true,
      normalize: false,
      readBrowserCookies: false,
    };
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    await act(async () => {
      root.render(
        <SettingsView
          runtime={sourceRuntime}
          settings={initialSettings}
          onSettings={onSettings}
          onStatus={onStatus}
        />,
      );
    });

    expect(container.textContent).toContain("Read Browser Cookies (Session Recovery)");
    expect(container.textContent).toContain("Disabled (Air-Gap Mode)");
    expect(container.textContent).toContain("What works when disabled");
    expect(container.textContent).toContain("What won't work when disabled");
    expect(container.textContent).toContain("Friends-only Facebook Reels & posts");

    const toggle = container.querySelector<HTMLButtonElement>('button[aria-label="Read browser cookies for session recovery"]');
    expect(toggle).toBeDefined();
    expect(toggle?.getAttribute("aria-checked")).toBe("false");

    await act(async () => {
      toggle?.click();
      await Promise.resolve();
    });

    expect(onSettings).toHaveBeenCalledWith({ ...initialSettings, readBrowserCookies: true });
    expect(onStatus).toHaveBeenCalledWith(expect.stringContaining("Browser session cookie reading enabled"));

    // Now render with readBrowserCookies: true
    await act(async () => {
      root.render(
        <SettingsView
          runtime={sourceRuntime}
          settings={{ ...initialSettings, readBrowserCookies: true }}
          onSettings={onSettings}
          onStatus={onStatus}
        />,
      );
    });

    expect(container.textContent).toContain("Enabled (Session Recovery)");
    expect(container.textContent).toContain("What works when enabled");
    expect(container.textContent).toContain("Local-only privacy guarantees");
    expect(container.textContent).toContain("RAM only (ephemeral)");

    await act(async () => { root.unmount(); });
    container.remove();
  });

  it('renders the User Manual guide and allows tab navigation', async () => {
    const container = document.createElement('div');
    document.body.appendChild(container);
    const root = createRoot(container);

    await act(async () => {
      root.render(<SettingsView runtime={sourceRuntime} onStatus={vi.fn()} initialTab="guide" />);
      await Promise.resolve();
    });

    expect(container.textContent).toContain('User Manual & Quick Reference');
    expect(container.textContent).toContain('Quick Start: Convert in 3 Steps');
    expect(container.textContent).toContain('Supported Platforms & What They Do');
    expect(container.textContent).toContain('Getting Started');
    expect(container.textContent).toContain('Story Capturer');

    // Navigate to FL Studio Downgrader sub-page
    const flpTab = Array.from(container.querySelectorAll('button')).find((b) => b.textContent?.includes('FL Studio Downgrader'));
    expect(flpTab).toBeTruthy();
    await act(async () => {
      flpTab?.dispatchEvent(new MouseEvent('click', { bubbles: true }));
      await Promise.resolve();
    });
    expect(container.textContent).toContain('FL Studio (.flp) Project Downgrader');

    // Navigate to Presets & FAQ sub-page
    const faqTab = Array.from(container.querySelectorAll('button')).find((b) => b.textContent?.includes('Presets & FAQ'));
    expect(faqTab).toBeTruthy();
    await act(async () => {
      faqTab?.dispatchEvent(new MouseEvent('click', { bubbles: true }));
      await Promise.resolve();
    });
    expect(container.textContent).toContain('Presets & Format Cheat Sheet');
    expect(container.textContent).toContain('Quick Troubleshooting & FAQ');

    await act(async () => { root.unmount(); });
    container.remove();
  });

  it('manages custom wallpaper, blur slider, color mask, and mask opacity in appearance settings', async () => {
    const onBgModeChange = vi.fn();
    const onWallpaperChange = vi.fn();
    const onWallpaperBlurChange = vi.fn();
    const onWallpaperMaskColorChange = vi.fn();
    const onWallpaperMaskOpacityChange = vi.fn();
    const onSaveAppearance = vi.fn();
    const onResetAppearance = vi.fn();
    const onStatus = vi.fn();
    const container = document.createElement('div');
    document.body.appendChild(container);
    const root = createRoot(container);

    await act(async () => {
      root.render(
        <SettingsView
          runtime={sourceRuntime}
          accentColor="#c52b68"
          bgColor="#02000a"
          bgMode="wallpaper"
          wallpaper="data:image/svg+xml;utf8,<svg></svg>"
          wallpaperBlur={35}
          wallpaperMaskColor="#12071a"
          wallpaperMaskOpacity={65}
          onBgModeChange={onBgModeChange}
          onWallpaperChange={onWallpaperChange}
          onWallpaperBlurChange={onWallpaperBlurChange}
          onWallpaperMaskColorChange={onWallpaperMaskColorChange}
          onWallpaperMaskOpacityChange={onWallpaperMaskOpacityChange}
          onSaveAppearance={onSaveAppearance}
          onResetAppearance={onResetAppearance}
          onStatus={onStatus}
          initialTab="theme"
        />,
      );
      await Promise.resolve();
    });

    // 1. Verify Wallpaper mode is active and elements exist
    expect(container.textContent).toContain('Custom Wallpaper Image');
    expect(container.textContent).toContain('Blur Effect');
    expect(container.textContent).toContain('35%');
    expect(container.textContent).toContain('Color Mask Overlay');
    expect(container.textContent).toContain('Mask Opacity');
    expect(container.textContent).toContain('65%');

    // 2. Test switching to Solid Colors
    const solidButton = Array.from(container.querySelectorAll('button')).find((b) => b.textContent?.includes('Solid Colors'));
    expect(solidButton).toBeDefined();
    await act(async () => {
      solidButton?.click();
      await Promise.resolve();
    });
    expect(onBgModeChange).toHaveBeenCalledWith('color');

    // 3. Test Blur Slider
    const blurSlider = container.querySelector<HTMLInputElement>('input[aria-label="Wallpaper blur slider"]');
    expect(blurSlider).toBeDefined();
    const setNativeValue = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set;
    await act(async () => {
      if (blurSlider) {
        setNativeValue?.call(blurSlider, '80');
        blurSlider.dispatchEvent(new Event('change', { bubbles: true }));
      }
      await Promise.resolve();
    });
    expect(onWallpaperBlurChange).toHaveBeenCalledWith(80);

    // 4. Test Mask Opacity Slider
    const opacitySlider = container.querySelector<HTMLInputElement>('input[aria-label="Color mask opacity slider"]');
    expect(opacitySlider).toBeDefined();
    await act(async () => {
      if (opacitySlider) {
        setNativeValue?.call(opacitySlider, '40');
        opacitySlider.dispatchEvent(new Event('change', { bubbles: true }));
      }
      await Promise.resolve();
    });
    expect(onWallpaperMaskOpacityChange).toHaveBeenCalledWith(40);

    // 5. Test Color Mask Picker
    const maskPicker = container.querySelector<HTMLInputElement>('input[aria-label="Color mask picker"]');
    expect(maskPicker).toBeDefined();
    await act(async () => {
      if (maskPicker) {
        setNativeValue?.call(maskPicker, '#070b19');
        maskPicker.dispatchEvent(new Event('change', { bubbles: true }));
      }
      await Promise.resolve();
    });
    expect(onWallpaperMaskColorChange).toHaveBeenCalledWith('#070b19');

    // 6. Test Preset Wallpaper selection
    const presetBtn = Array.from(container.querySelectorAll('button')).find((b) => b.getAttribute('title')?.includes('Deep Nebula'));
    expect(presetBtn).toBeDefined();
    await act(async () => {
      presetBtn?.click();
      await Promise.resolve();
    });
    expect(onWallpaperChange).toHaveBeenCalled();
    expect(onStatus).toHaveBeenCalledWith(expect.stringContaining('Applied preset wallpaper: Deep Nebula'));

    // 7. Test Save Appearance button
    const saveBtn = Array.from(container.querySelectorAll('button')).find((b) => b.textContent?.includes('Save Appearance'));
    expect(saveBtn).toBeDefined();
    await act(async () => {
      saveBtn?.click();
      await Promise.resolve();
    });
    expect(onSaveAppearance).toHaveBeenCalled();
    expect(onStatus).toHaveBeenCalledWith(expect.stringContaining('Appearance settings saved'));

    // 8. Test Reset Appearance button
    const resetBtn = Array.from(container.querySelectorAll('button')).find((b) => b.textContent?.includes('Reset Appearance'));
    expect(resetBtn).toBeDefined();
    await act(async () => {
      resetBtn?.click();
      await Promise.resolve();
    });
    expect(onResetAppearance).toHaveBeenCalled();

    // 9. Verify helper text is placed directly under accent swatches
    expect(container.textContent).toContain('Accent highlight applies to progress bars');

    await act(async () => { root.unmount(); });
    container.remove();
  });

  it("opens Update Available modal on engine-only update and triggers updateEngine", async () => {
    const engineOnlyAvailable = {
      message: "Update check complete. Extractor engine update available: v2026.10.26 -> v2026.11.23.",
      repo: {
        has_update: false,
        current_commit: "4b4fa16",
        latest_commit: "4b4fa16",
        commits: ["4b4fa16 fix(ui): current app build"],
      },
      engine: {
        has_update: true,
        current_version: "2026.10.26",
        latest_version: "2026.11.23",
      },
    };
    const refreshedUpToDate = {
      message: "Update check complete. Extractor engine is up to date.",
      repo: engineOnlyAvailable.repo,
      engine: {
        has_update: false,
        current_version: "2026.11.23",
        latest_version: "2026.11.23",
      },
    };
    updateCheck.run.mockReset();
    updateCheck.run
      .mockResolvedValueOnce(engineOnlyAvailable)
      .mockResolvedValueOnce(refreshedUpToDate);

    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);
    await act(async () => { root.render(<SettingsView runtime={sourceRuntime} onStatus={vi.fn()} initialTab="system" />); });

    const checkBtn = Array.from(container.querySelectorAll("button")).find((button) => button.textContent?.includes("Check now"));
    await act(async () => { checkBtn?.click(); await Promise.resolve(); });

    expect(container.textContent).toContain("yt-dlp Extractor v2026.11.23 is available");
    const dialog = container.querySelector('[role="dialog"]');
    expect(dialog).not.toBeNull();
    expect(dialog?.textContent).toContain("Component updates available");

    const updateBtn = Array.from(dialog?.querySelectorAll("button") ?? []).find((b) =>
      b.textContent?.includes("Update yt-dlp")
    );
    expect(updateBtn).toBeDefined();
    await act(async () => {
      updateBtn?.click();
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(updateEngine.run).toHaveBeenCalledTimes(1);
    expect(container.querySelector('[role="status"]')?.textContent).toContain("yt-dlp Extractor updated to v2026.11.23.");

    await act(async () => { root.unmount(); });
    container.remove();
  });

  it("switches to transparent window mode and adjusts tint color, swatches, and opacity", async () => {
    const onBgModeChange = vi.fn();
    const onTransparentColorChange = vi.fn();
    const onTransparentOpacityChange = vi.fn();
    const onStatus = vi.fn();
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    const renderWithMode = async (bgMode: "color" | "transparent") => {
      await act(async () => {
        root.render(
          <SettingsView
            runtime={sourceRuntime}
            accentColor="#c52b68"
            bgColor="#02000a"
            bgMode={bgMode}
            transparentColor="#02000a"
            transparentOpacity={60}
            onBgModeChange={onBgModeChange}
            onTransparentColorChange={onTransparentColorChange}
            onTransparentOpacityChange={onTransparentOpacityChange}
            onStatus={onStatus}
            initialTab="theme"
          />,
        );
        await Promise.resolve();
      });
    };

    await renderWithMode("color");

    const transparentButton = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Transparent"),
    );
    expect(transparentButton).toBeDefined();
    expect(transparentButton?.getAttribute("aria-pressed")).toBe("false");
    await act(async () => {
      transparentButton?.click();
      await Promise.resolve();
    });
    expect(onBgModeChange).toHaveBeenCalledWith("transparent");
    expect(onStatus).toHaveBeenCalledWith("Switched background style to transparent window mode.");

    await renderWithMode("transparent");

    expect(container.textContent).toContain("Transparent Window Tint & Opacity");
    expect(container.textContent).toContain("60%");
    expect(container.textContent).toContain("0% (Clear Glass)");
    expect(container.textContent).toContain("50% (Smoked Tint)");
    expect(container.textContent).toContain("100% (Solid)");
    expect(container.textContent).toContain("Transparent Window");

    const setNativeValue = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;

    const tintPicker = container.querySelector<HTMLInputElement>('input[aria-label="Window tint color picker"]');
    expect(tintPicker).toBeDefined();
    await act(async () => {
      if (tintPicker) {
        setNativeValue?.call(tintPicker, "#12071a");
        tintPicker.dispatchEvent(new Event("change", { bubbles: true }));
      }
      await Promise.resolve();
    });
    expect(onTransparentColorChange).toHaveBeenCalledWith("#12071a");

    const swatch = Array.from(container.querySelectorAll("button")).find((b) =>
      b.getAttribute("title")?.includes("Deep Obsidian"),
    );
    expect(swatch).toBeDefined();
    await act(async () => {
      swatch?.click();
      await Promise.resolve();
    });
    expect(onTransparentColorChange).toHaveBeenCalledWith("#09090b");

    const opacitySlider = container.querySelector<HTMLInputElement>('input[aria-label="Window tint opacity slider"]');
    expect(opacitySlider).toBeDefined();
    await act(async () => {
      if (opacitySlider) {
        setNativeValue?.call(opacitySlider, "35");
        opacitySlider.dispatchEvent(new Event("change", { bubbles: true }));
      }
      await Promise.resolve();
    });
    expect(onTransparentOpacityChange).toHaveBeenCalledWith(35);

    await act(async () => { root.unmount(); });
    container.remove();
  });

  it("renders the Matugen palette generator and applies generated colors from wallpaper", async () => {
    window.localStorage.removeItem("janeconverter.matugenAutoSync");
    matugenExtract.run.mockReset();
    const mockPalette = {
      sourceColor: "#06b6d4",
      accentColor: "#00d4ea",
      bgColor: "#081318",
      maskColor: "#04090d",
      sidebarColor: "#0d1c22",
      secondaryColor: "#4fd8e8",
      tertiaryColor: "#7bc4ff",
      tone: "dark" as const,
      scheme: "tonal-spot" as const,
    };
    matugenExtract.run.mockResolvedValue({
      palette: mockPalette,
      candidates: ["#06b6d4", "#3b82f6", "#8b5cf6"],
    });

    const onAccentColorChange = vi.fn();
    const onBgColorChange = vi.fn();
    const onWallpaperMaskColorChange = vi.fn();
    const onSidebarColorChange = vi.fn();
    const onStatus = vi.fn();
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    await act(async () => {
      root.render(
        <SettingsView
          runtime={sourceRuntime}
          accentColor="#c52b68"
          bgColor="#02000a"
          bgMode="wallpaper"
          wallpaper="data:image/svg+xml;utf8,<svg></svg>"
          wallpaperMaskColor="#12071a"
          sidebarColor="#05040d"
          onAccentColorChange={onAccentColorChange}
          onBgColorChange={onBgColorChange}
          onWallpaperMaskColorChange={onWallpaperMaskColorChange}
          onSidebarColorChange={onSidebarColorChange}
          onStatus={onStatus}
          initialTab="theme"
        />,
      );
      await Promise.resolve();
    });

    expect(container.textContent).toContain("Matugen Palette");
    expect(container.textContent).toContain("Material You");
    for (const label of ["Tonal Spot", "Vibrant", "Expressive", "Neutral", "Mono"]) {
      const pill = Array.from(container.querySelectorAll("button")).find(
        (b) => b.textContent?.trim() === label,
      );
      expect(pill).toBeDefined();
    }

    const darkToggle = Array.from(container.querySelectorAll("button")).find(
      (b) => b.textContent?.trim() === "Dark",
    );
    const lightToggle = Array.from(container.querySelectorAll("button")).find(
      (b) => b.textContent?.trim() === "Light",
    );
    expect(darkToggle).toBeDefined();
    expect(lightToggle).toBeDefined();
    expect(darkToggle?.getAttribute("aria-pressed")).toBe("true");

    const vibrant = Array.from(container.querySelectorAll("button")).find(
      (b) => b.textContent?.trim() === "Vibrant",
    );
    await act(async () => {
      vibrant?.click();
      await Promise.resolve();
    });
    expect(vibrant?.getAttribute("aria-pressed")).toBe("true");

    const autoSync = container.querySelector<HTMLButtonElement>(
      'button[aria-label="Auto-sync Matugen palette with wallpaper"]',
    );
    expect(autoSync).toBeDefined();
    expect(autoSync?.getAttribute("aria-checked")).toBe("false");
    await act(async () => {
      autoSync?.click();
      await Promise.resolve();
    });
    expect(autoSync?.getAttribute("aria-checked")).toBe("true");
    expect(window.localStorage.getItem("janeconverter.matugenAutoSync")).toBe("true");

    const generate = Array.from(container.querySelectorAll("button")).find(
      (b) => b.textContent?.includes("Generate & Apply"),
    );
    expect(generate).toBeDefined();
    await act(async () => {
      generate?.click();
      await new Promise((resolve) => setTimeout(resolve, 0));
    });

    await vi.waitFor(() => {
      expect(matugenExtract.run).toHaveBeenCalledWith(
        "data:image/svg+xml;utf8,<svg></svg>",
        "vibrant",
        "dark",
      );
      expect(onAccentColorChange).toHaveBeenCalledWith("#00d4ea");
    });
    expect(onBgColorChange).toHaveBeenCalledWith("#081318");
    expect(onWallpaperMaskColorChange).toHaveBeenCalledWith("#04090d");
    expect(onSidebarColorChange).toHaveBeenCalledWith("#0d1c22");
    expect(container.textContent).toContain("Accent");
    expect(container.textContent).toContain("#00d4ea");
    expect(container.textContent).toContain("#081318");

    const candidateDots = container.querySelectorAll<HTMLButtonElement>(
      'button[aria-label^="Apply seed"]',
    );
    expect(candidateDots.length).toBe(3);
    onAccentColorChange.mockClear();
    await act(async () => {
      candidateDots[1]?.click();
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    await vi.waitFor(() => {
      expect(onAccentColorChange).toHaveBeenCalledTimes(1);
    });
    expect(onAccentColorChange).toHaveBeenCalledWith(expect.stringMatching(/^#[0-9a-f]{6}$/));

    matugenExtract.run.mockClear();
    const preset = Array.from(container.querySelectorAll("button")).find(
      (b) => b.getAttribute("title") === "Deep Nebula",
    );
    expect(preset).toBeDefined();
    await act(async () => {
      preset?.click();
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    await vi.waitFor(() => {
      expect(matugenExtract.run).toHaveBeenCalledTimes(1);
    });
    expect(matugenExtract.run.mock.calls[0][0]).toContain("data:image/svg+xml");
    expect(matugenExtract.run.mock.calls[0][1]).toBe("vibrant");
    expect(matugenExtract.run.mock.calls[0][2]).toBe("dark");

    window.localStorage.removeItem("janeconverter.matugenAutoSync");
    await act(async () => { root.unmount(); });
    container.remove();
  });

  it("toggles Reduced Blur (Low-Power UI) from Appearance settings", async () => {
    const onReducedBlurChange = vi.fn();
    const onStatus = vi.fn();
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    await act(async () => {
      root.render(
        <SettingsView
          runtime={sourceRuntime}
          onReducedBlurChange={onReducedBlurChange}
          onStatus={onStatus}
          initialTab="theme"
        />,
      );
      await Promise.resolve();
    });

    expect(container.textContent).toContain("Reduced Blur (Low-Power UI)");
    const toggle = container.querySelector<HTMLButtonElement>(
      'button[aria-label="Reduced blur low-power mode"]',
    );
    expect(toggle).toBeDefined();
    expect(toggle?.getAttribute("aria-checked")).toBe("false");

    await act(async () => {
      toggle?.click();
      await Promise.resolve();
    });

    expect(onReducedBlurChange).toHaveBeenCalledWith(true);
    expect(onStatus).toHaveBeenCalledWith(expect.stringContaining("Reduced Blur enabled"));

    await act(async () => { root.unmount(); });
    container.remove();
  });
});
