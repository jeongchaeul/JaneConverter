import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import { bridge, type ConverterEvent } from "./bridge";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

describe("Application shell", () => {
  it("shows a failed history save and retries without clearing legacy data", async () => {
    const history = [{ id: "legacy", timestamp: "2026-10-04", source: "local", fileName: "song", exportPath: "out", presetName: "music", formatLabel: "MP3", qualityLabel: "high", elapsedMs: 1, status: "succeeded" }];
    window.localStorage.setItem("janecoverter.conversionHistory", JSON.stringify(history));
    const save = vi.spyOn(bridge, "conversionHistory").mockRejectedValueOnce(new Error("disk full"))
      .mockResolvedValueOnce({ history: [] });
    const container = document.createElement("div");
    const root = createRoot(container);
    await act(async () => { root.render(<App />); });
    expect(container.querySelector('[role="alert"]')?.textContent).toContain("disk full");
    expect(window.localStorage.getItem("janecoverter.conversionHistory")).not.toBeNull();
    await act(async () => { container.querySelector<HTMLButtonElement>('[role="alert"] button')?.click(); });
    expect(save).toHaveBeenCalledTimes(2);
    expect(window.localStorage.getItem("janecoverter.conversionHistory")).toBeNull();
    await act(async () => { root.unmount(); });
  });
  afterEach(() => {
    window.localStorage.clear();
    vi.restoreAllMocks();
  });

  it("suppresses the native webview context menu", async () => {
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    await act(async () => {
      root.render(<App />);
    });

    const event = new MouseEvent("contextmenu", { bubbles: true, cancelable: true });
    container.firstElementChild?.dispatchEvent(event);

    expect(event.defaultPrevented).toBe(true);

    await act(async () => { root.unmount(); });
    container.remove();
  });

  it("serializes and coalesces rapid settings saves while the first save is pending", async () => {
    const pending: Array<() => void> = [];
    vi.spyOn(bridge, "settingsGet").mockResolvedValue({
      outputDir: "converted", fetchedDir: "fetched", category: "Music", format: "mp3",
      bitrate: "320k", sampleRate: 48000, resolution: "original", normalize: false,
      useGpu: false, saveCover: true, saveMetadata: true, retries: 2,
    });
    const saveSpy = vi.spyOn(bridge, "settingsSave").mockImplementation(
      () => new Promise<void>((resolve) => { pending.push(resolve); })
    );

    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);
    await act(async () => { root.render(<App />); });

    const clickCategory = async (label: string) => {
      const button = Array.from(
        container.querySelectorAll<HTMLButtonElement>('[aria-label="Preset categories"] button')
      ).find((item) => item.textContent?.trim() === label);
      expect(button).toBeDefined();
      await act(async () => { button?.click(); });
    };

    await clickCategory("Image");
    expect(saveSpy).toHaveBeenCalledTimes(1);
    await clickCategory("Video");
    await clickCategory("Audio");
    expect(saveSpy).toHaveBeenCalledTimes(1);

    await act(async () => {
      pending.shift()?.();
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(saveSpy).toHaveBeenCalledTimes(2);
    expect(saveSpy).toHaveBeenLastCalledWith(expect.objectContaining({ category: "Audio" }));

    await act(async () => {
      pending.shift()?.();
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(saveSpy).toHaveBeenCalledTimes(2);

    await act(async () => { root.unmount(); });
    container.remove();
  });

  it("shows a photo download failure with time elapsed without suggesting another preset", async () => {
    let deliverEvent: ((event: ConverterEvent) => void) | undefined;
    vi.spyOn(bridge, "settingsGet").mockResolvedValue({
      outputDir: "converted", fetchedDir: "fetched", category: "Image", format: "source",
      bitrate: "best", sampleRate: 48000, resolution: "original", normalize: false,
      useGpu: false, saveCover: true, saveMetadata: true, retries: 2,
    });
    vi.spyOn(bridge, "subscribe").mockImplementation(async (listener) => {
      deliverEvent = listener;
      return () => {};
    });
    vi.spyOn(bridge, "startConversion").mockResolvedValue("test-job");
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    await act(async () => { root.render(<App />); });
    const input = container.querySelector<HTMLInputElement>('input[aria-label="Source media URL or local path"]');
    await act(async () => {
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;
      setter?.call(input, "C:\\photos\\example.jpg");
      input?.dispatchEvent(new Event("input", { bubbles: true }));
    });
    const convert = Array.from(container.querySelectorAll("button")).find((button) => button.textContent?.includes("Convert media"));
    await act(async () => { convert?.click(); await Promise.resolve(); });
    await act(async () => {
      deliverEvent?.({ jobId: "test-job", kind: "failed", message: "Conversion failed: Facebook returned an unsupported image type for photo 21." });
    });

    const dialog = container.querySelector('[role="alertdialog"]');
    expect(dialog?.textContent).toContain("Conversion failed");
    expect(dialog?.textContent).toContain("unsupported image type for photo 21");
    expect(dialog?.textContent).toContain("Time elapsed:");
    expect(dialog?.textContent).toContain("photo download failed before conversion");
    expect(dialog?.textContent).not.toContain("Image → Lossless Image");

    await act(async () => { root.unmount(); });
    container.remove();
  });

  it("shows the Success modal with file details, fallback note, elapsed time, and Open File / Open Path / Close actions", async () => {
    let deliverEvent: ((event: ConverterEvent) => void) | undefined;
    vi.spyOn(bridge, "settingsGet").mockResolvedValue({
      outputDir: "D:\\JaneConverter\\converted", fetchedDir: "fetched", category: "Image", format: "source",
      bitrate: "best", sampleRate: 48000, resolution: "original", normalize: false,
      useGpu: false, saveCover: true, saveMetadata: true, retries: 2,
    });
    vi.spyOn(bridge, "subscribe").mockImplementation(async (listener) => {
      deliverEvent = listener;
      return () => {};
    });
    vi.spyOn(bridge, "startConversion").mockResolvedValue("job-success");
    const openFileSpy = vi.spyOn(bridge, "openFile").mockResolvedValue();
    const openPathSpy = vi.spyOn(bridge, "openPath").mockResolvedValue();
    const notifyAttentionSpy = vi.spyOn(bridge, "notifyAttention").mockResolvedValue();
    vi.spyOn(bridge, "pathSize").mockResolvedValue(1572864);

    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    await act(async () => { root.render(<App />); });
    const input = container.querySelector<HTMLInputElement>('input[aria-label="Source media URL or local path"]');
    await act(async () => {
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;
      setter?.call(input, "C:\\photos\\sample.avif");
      input?.dispatchEvent(new Event("input", { bubbles: true }));
    });
    const convert = Array.from(container.querySelectorAll("button")).find((button) => button.textContent?.includes("Convert media"));
    await act(async () => { convert?.click(); await Promise.resolve(); });
    await act(async () => {
      deliverEvent?.({
        jobId: "job-success",
        kind: "log",
        message: "[!] Recovered from AVIF as PNG using Lossless Image fallback.",
      });
      deliverEvent?.({
        jobId: "job-success",
        kind: "finished",
        message: "Conversion finished. Your media is ready.",
        output: "\\\\?\\D:\\JaneConverter\\converted\\Images\\Local Files\\sample.png",
      });
    });

    expect(notifyAttentionSpy).toHaveBeenCalledTimes(1);
    const dialog = container.querySelector('[role="dialog"]');
    expect(dialog?.textContent).toContain("Success");
    expect(dialog?.textContent).toContain("sample.png");
    expect(dialog?.textContent).toContain("PNG (Fallback)");
    expect(dialog?.textContent).toContain("Lossless Image Fallback");
    expect(dialog?.textContent).toContain("Forced fallback to PNG");
    expect(dialog?.textContent).toContain("Time elapsed:");
    expect(dialog?.textContent).toContain("1.5 MB");
    expect(dialog?.textContent).toContain("D:\\JaneConverter\\converted\\Images\\Local Files\\sample.png");

    const dragLibraryFileSpy = vi.spyOn(bridge, "dragLibraryFile").mockResolvedValue();
    const openFileBtn = Array.from(dialog?.querySelectorAll("button") ?? []).find((b) => b.textContent?.includes("Open File"));
    const openPathBtn = Array.from(dialog?.querySelectorAll("button") ?? []).find((b) => b.textContent?.includes("Open Path"));
    const dragFileBtn = Array.from(dialog?.querySelectorAll("button") ?? []).find((b) => b.getAttribute("aria-label")?.includes("Drag this file"));

    expect(dragFileBtn?.draggable).toBe(true);
    const exportedCard = dialog?.querySelector('[title*="Drag this file into another app"]');
    expect(exportedCard?.getAttribute("draggable")).toBe("true");

    await act(async () => {
      dragFileBtn?.dispatchEvent(new Event("dragstart", { bubbles: true, cancelable: true }));
      openFileBtn?.click();
      openPathBtn?.click();
      await Promise.resolve();
    });
    expect(dragLibraryFileSpy).toHaveBeenCalledWith("D:\\JaneConverter\\converted\\Images\\Local Files\\sample.png");
    expect(openFileSpy).toHaveBeenCalledWith("D:\\JaneConverter\\converted\\Images\\Local Files\\sample.png");
    expect(openPathSpy).toHaveBeenCalledWith("D:\\JaneConverter\\converted\\Images\\Local Files\\sample.png");

    const convertAnotherBtn = Array.from(dialog?.querySelectorAll("button") ?? []).find((b) => b.getAttribute("aria-label")?.includes("Convert another"));
    expect(convertAnotherBtn).toBeDefined();

    await act(async () => {
      convertAnotherBtn?.click();
      await Promise.resolve();
    });
    expect(container.querySelector('[role="dialog"]')).toBeNull();
    expect(container.querySelector('input[aria-label="Source media URL or local path"]')).not.toBeNull();

    await act(async () => { root.unmount(); });
    container.remove();
  });

  it("allows queuing via Convert media and supports Pause/Resume and Abort while a Facebook photo capture is running", async () => {
    let rejectCapture: ((err: Error) => void) | undefined;
    vi.spyOn(bridge, "settingsGet").mockResolvedValue({
      outputDir: "converted", fetchedDir: "fetched", category: "Image", format: "png",
      bitrate: "best", sampleRate: 48000, resolution: "original", normalize: false,
      useGpu: false, saveCover: true, saveMetadata: true, retries: 2,
    });
    vi.spyOn(bridge, "subscribe").mockResolvedValue(() => {});
    vi.spyOn(bridge, "captureFacebookAlbum").mockImplementation(
      () => new Promise((_resolve, reject) => { rejectCapture = reject; }),
    );
    const cancelFbSpy = vi.spyOn(bridge, "cancelFacebookAlbum").mockImplementation(async () => {
      rejectCapture?.(new Error("Facebook photo capture cancelled."));
    });
    const pauseSpy = vi.spyOn(bridge, "pauseConversion").mockResolvedValue();
    const resumeSpy = vi.spyOn(bridge, "resumeConversion").mockResolvedValue();

    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    await act(async () => { root.render(<App />); });
    const input = container.querySelector<HTMLInputElement>('input[aria-label="Source media URL or local path"]');
    await act(async () => {
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;
      setter?.call(input, "https://www.facebook.com/share/p/1CM6D95MyA/");
      input?.dispatchEvent(new Event("input", { bubbles: true }));
    });

    const convertBtn = Array.from(container.querySelectorAll("button")).find((button) => button.textContent?.includes("Convert media"));
    await act(async () => {
      convertBtn?.click();
      await Promise.resolve();
    });

    // Clicking Convert media while operation is active queues the media instead of overriding
    expect(convertBtn?.disabled).toBe(false);
    await act(async () => {
      convertBtn?.click();
      await Promise.resolve();
    });
    expect(container.textContent).toContain("Conversion Queue");

    // Switch to Console tab and back to Converter tab
    const consoleNav = Array.from(container.querySelectorAll("button")).find((button) => button.textContent?.includes("Console"));
    await act(async () => { consoleNav?.click(); await Promise.resolve(); });

    const converterNav = Array.from(container.querySelectorAll("button")).find((button) => button.textContent?.includes("Converter"));
    await act(async () => { converterNav?.click(); await Promise.resolve(); });

    // With queue added and source cleared, convert button is disabled until next source is entered
    expect(convertBtn?.disabled).toBe(true);

    // Pause and Resume
    const pauseBtn = container.querySelector<HTMLButtonElement>('button[aria-label="Pause operation"]');
    expect(pauseBtn).not.toBeNull();
    await act(async () => { pauseBtn?.click(); await Promise.resolve(); });
    expect(pauseSpy).toHaveBeenCalledTimes(1);

    const resumeBtn = container.querySelector<HTMLButtonElement>('button[aria-label="Resume operation"]');
    expect(resumeBtn).not.toBeNull();
    await act(async () => { resumeBtn?.click(); await Promise.resolve(); });
    expect(resumeSpy).toHaveBeenCalledTimes(1);

    // Abort operation
    const abortBtn = container.querySelector<HTMLButtonElement>('button[aria-label="Abort operation"]');
    expect(abortBtn).not.toBeNull();
    await act(async () => { abortBtn?.click(); await Promise.resolve(); });
    expect(cancelFbSpy).toHaveBeenCalledTimes(1);

    // Once aborted, Convert media becomes clickable again
    expect(convertBtn?.disabled).toBe(false);

    await act(async () => { root.unmount(); });
    container.remove();
  });

  it("instantly reacts to Convert media click by transitioning to the progress view without waiting for capture or engine startup", async () => {
    vi.spyOn(bridge, "settingsGet").mockResolvedValue({
      outputDir: "converted", fetchedDir: "fetched", category: "Image", format: "png",
      bitrate: "best", sampleRate: 48000, resolution: "original", normalize: false,
      useGpu: false, saveCover: true, saveMetadata: true, retries: 2,
    });
    vi.spyOn(bridge, "subscribe").mockResolvedValue(() => {});
    // Pending promise simulates a long-running guest session
    vi.spyOn(bridge, "captureFacebookAlbum").mockImplementation(() => new Promise(() => {}));

    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    await act(async () => { root.render(<App />); });
    const input = container.querySelector<HTMLInputElement>('input[aria-label="Source media URL or local path"]');
    await act(async () => {
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;
      setter?.call(input, "https://www.facebook.com/share/p/19Tme8WSPx/");
      input?.dispatchEvent(new Event("input", { bubbles: true }));
    });

    const convertBtn = Array.from(container.querySelectorAll("button")).find((button) => button.textContent?.includes("Convert media"));
    expect(convertBtn).toBeDefined();

    // Prior to clicking Convert media, the converter view is active
    expect(container.querySelector('[aria-label="Source media URL or local path"]')).not.toBeNull();

    await act(async () => {
      convertBtn?.click();
    });

    // The progress view (InProgressView / ConsoleView) must be visible immediately
    // Sidebar active item or main content displays In Progress / Console content
    const inProgressElements = Array.from(container.querySelectorAll("button, h2, span")).map((el) => el.textContent || "");
    const showsProgressView = inProgressElements.some((text) =>
      text.includes("Raw Console") || text.includes("Converting Media") || text.includes("Reading the public Facebook post")
    );
    expect(showsProgressView).toBe(true);

    await act(async () => { root.unmount(); });
    container.remove();
  });

  it("loads saved export and scratch folders even if runtimeInfo rejects and never overwrites them before hydration", async () => {
    let resolveSettings!: (value: Awaited<ReturnType<typeof bridge.settingsGet>>) => void;
    vi.spyOn(bridge, "settingsGet").mockImplementation(
      () => new Promise((resolve) => { resolveSettings = resolve; })
    );
    vi.spyOn(bridge, "runtimeInfo").mockRejectedValue(new Error("probe failed"));
    const saveSpy = vi.spyOn(bridge, "settingsSave").mockResolvedValue();

    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    await act(async () => { root.render(<App />); });

    // Trigger a category change via source input BEFORE settingsGet resolves
    const sourceInput = container.querySelector<HTMLInputElement>('input[aria-label="Source media URL or local path"]');
    await act(async () => {
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;
      setter?.call(sourceInput, "C:\\photos\\sample.png");
      sourceInput?.dispatchEvent(new Event("input", { bubbles: true }));
    });

    // Must NOT save defaultSettings ("converted" / "") over disk while settingsGet is still pending
    expect(saveSpy).not.toHaveBeenCalled();

    // Now resolve real saved settings; pending category patch merges onto saved outputDir & tempDir
    await act(async () => {
      resolveSettings({
        outputDir: "Z:\\My Drive\\Desktop Main\\JaneConverter Library Outputs",
        fetchedDir: "fetched",
        tempDir: "G:\\temp jc",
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
      });
      await Promise.resolve();
    });

    const exportInput = container.querySelector<HTMLInputElement>('input[aria-label="Export folder"]');
    expect(exportInput?.value).toBe("Z:\\My Drive\\Desktop Main\\JaneConverter Library Outputs");
    expect(container.querySelector<HTMLInputElement>('input[aria-label="Temporary scratch folder"]')).toBeNull();

    const advancedDisclosure = container.querySelector<HTMLButtonElement>(
      'button[aria-controls="advanced-conversion-parameters"]',
    );
    await act(async () => {
      advancedDisclosure?.click();
      await Promise.resolve();
    });

    const tempInput = container.querySelector<HTMLInputElement>('input[aria-label="Temporary scratch folder"]');
    expect(tempInput?.value).toBe("G:\\temp jc");
    expect(saveSpy).toHaveBeenCalledWith(
      expect.objectContaining({
        outputDir: "Z:\\My Drive\\Desktop Main\\JaneConverter Library Outputs",
        tempDir: "G:\\temp jc",
        category: "Image",
      })
    );

    await act(async () => { root.unmount(); });
    container.remove();
  });

  it("resets trim timestamps after a conversion completes so subsequent jobs are not trimmed", async () => {
    let deliverEvent: ((event: ConverterEvent) => void) | undefined;
    vi.spyOn(bridge, "settingsGet").mockResolvedValue({
      outputDir: "converted", fetchedDir: "fetched", category: "Music", format: "mp3",
      bitrate: "320k", sampleRate: 48000, resolution: "original", normalize: false,
      useGpu: false, saveCover: true, saveMetadata: true, retries: 2,
      startTime: "0:19", endTime: "1:03",
    });
    vi.spyOn(bridge, "subscribe").mockImplementation(async (listener) => {
      deliverEvent = listener;
      return () => {};
    });
    const startConversion = vi.spyOn(bridge, "startConversion").mockResolvedValue("trim-job");
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    await act(async () => { root.render(<App />); });
    expect(container.textContent).toContain("Trim: 0:19 - 1:03");

    const input = container.querySelector<HTMLInputElement>('input[aria-label="Source media URL or local path"]');
    await act(async () => {
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;
      setter?.call(input, "https://bandcamp.com/track/example");
      input?.dispatchEvent(new Event("input", { bubbles: true }));
    });
    const convert = Array.from(container.querySelectorAll("button")).find((button) => button.textContent?.includes("Convert media"));
    await act(async () => { convert?.click(); await Promise.resolve(); });
    expect(startConversion).toHaveBeenCalledWith(expect.objectContaining({ startTime: "0:19", endTime: "1:03" }));

    await act(async () => {
      deliverEvent?.({ jobId: "trim-job", kind: "finished", message: "converted\\example.mp3" });
    });

    expect(container.textContent).not.toContain("Trim: 0:19 - 1:03");
    const close = Array.from(container.querySelectorAll("button")).find((button) => button.textContent?.trim() === "Close");
    await act(async () => { close?.click(); await Promise.resolve(); });

    await act(async () => { convert?.click(); await Promise.resolve(); });
    expect(startConversion).toHaveBeenLastCalledWith(expect.objectContaining({ startTime: "", endTime: "" }));

    await act(async () => { root.unmount(); });
    container.remove();
  });

  it("applies transparent window mode attributes and translucent rgba background", async () => {
    window.localStorage.setItem("janeconverter.bgMode", "transparent");
    window.localStorage.setItem("janeconverter.transparentColor", "#123456");
    window.localStorage.setItem("janeconverter.transparentOpacity", "40");
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    await act(async () => { root.render(<App />); });

    expect(document.documentElement.getAttribute("data-transparent")).toBe("true");
    expect(container.firstElementChild?.getAttribute("data-theme")).toBe("dark");
    expect(container.firstElementChild?.getAttribute("style")).toContain("rgba(18, 52, 86, 0.4)");

    await act(async () => { root.unmount(); });
    document.documentElement.removeAttribute("data-transparent");
    document.documentElement.removeAttribute("data-theme");
    container.remove();
  });

  it("applies reduced blur low-power mode attribute from stored appearance", async () => {
    window.localStorage.setItem("janeconverter.reducedBlur", "true");
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    await act(async () => { root.render(<App />); });

    expect(document.documentElement.getAttribute("data-reduced-blur")).toBe("true");

    await act(async () => { root.unmount(); });
    document.documentElement.removeAttribute("data-reduced-blur");
    container.remove();
  });
});
