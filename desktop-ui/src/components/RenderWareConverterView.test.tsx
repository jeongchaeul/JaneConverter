import { act } from "react";
import { createRoot } from "react-dom/client";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { RenderWareConverterView } from "./RenderWareConverterView";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const bridge = vi.hoisted(() => ({
  choose3dModelFile: vi.fn(),
  choose3dModelFolder: vi.fn(),
  choose3dModelFiles: vi.fn(),
  chooseFolder: vi.fn(),
  rwDiscoverBatchSources: vi.fn(),
  chooseRwFile: vi.fn(),
  rwDetectBlender: vi.fn(),
  rwInspect: vi.fn(),
  rwConvert: vi.fn(),
  rwSetupAddons: vi.fn(),
  mesh3dConvert: vi.fn(),
  openPath: vi.fn(),
  openFile: vi.fn(),
}));

vi.mock("../bridge", () => ({ bridge }));

const readyBlender = {
  available: true,
  path: "C:\\Program Files\\Blender Foundation\\Blender 4.2\\blender.exe",
  version: "4.2.3 LTS",
  mmdTools: true,
  dragonff: true,
};

const dffInspection = {
  path: "D:\\Projects\\hero.dff",
  fileType: "dff",
  sizeBytes: 1932735,
  rwVersionHex: "0x36003",
  rwVersionLabel: "RenderWare 3.6.0.3",
  isGtasaCompatible: true,
  platformId: 0,
  clumpCount: 1,
  frameCount: 12,
  geometryCount: 1,
  atomicCount: 1,
  vertexCount: 4661,
  triangleCount: 3120,
  materialNames: ["hero_body"],
  textureNames: ["hero_body"],
  textures: [
    {
      name: "hero_body",
      maskName: "",
      width: 512,
      height: 512,
      depth: 32,
      mipmapCount: 9,
      d3dFormat: "DXT1",
      hasAlpha: false,
      isPowerOfTwo: true,
    },
  ],
  warnings: [],
  errors: [],
};

describe("RenderWareConverterView", () => {
  let container: HTMLDivElement;

  beforeEach(() => {
    container = document.createElement("div");
    document.body.appendChild(container);
    vi.clearAllMocks();
    bridge.rwDetectBlender.mockResolvedValue(readyBlender);
    // Defaults for the batch bridge surface so an unset mock never leaks a
    // stale implementation from an earlier test into the single-model flow.
    bridge.choose3dModelFiles.mockResolvedValue([]);
    bridge.rwDiscoverBatchSources.mockImplementation(async (path: string) => [path]);
  });

  it("renders the 3D dropzone, budget control and target preset", async () => {
    const root = createRoot(container);
    await act(async () => {
      root.render(<RenderWareConverterView onStatus={vi.fn()} />);
    });

    expect(container.textContent).toContain("Convert 3D to DFF / TXD");
    expect(container.textContent).toContain("Inspect existing DFF / TXD");
    expect(container.textContent).toContain("Drop a 3D model, .zip pack, or model folder");
    expect(container.textContent).toContain(
      "Point at a .zip archive or the whole model folder to keep tex/ images together automatically.",
    );
    expect(container.textContent).toContain("Browse 3D model / .zip");
    expect(container.textContent).toContain("Choose folder");
    expect(container.textContent).toContain("Convert to DFF / TXD");
    expect(container.textContent).toContain("3D / RenderWare Studio");
    expect(container.textContent).toContain("GTA: San Andreas · RW 3.6.0.3");
    expect(container.textContent).toContain("Target preset");
    expect(container.textContent).toContain("GTA: Vice City");
    expect(container.textContent).toContain("GTA III");
    expect(container.textContent).toContain("Generic RenderWare 3.6");
    expect(container.textContent).toContain("GTA SA / SA-MP Ped Skin");

    const budget = container.querySelector('input[type="number"]') as HTMLInputElement | null;
    expect(budget).not.toBeNull();
    expect(budget?.value).toBe("3.2");
  });

  it("shows a detected Blender environment with its add-ons", async () => {
    const root = createRoot(container);
    await act(async () => {
      root.render(<RenderWareConverterView onStatus={vi.fn()} />);
    });

    expect(bridge.rwDetectBlender).toHaveBeenCalled();
    // The initial probe leaves the Rust session cache enabled; only manual
    // re-detection forces a fresh scan.
    expect(bridge.rwDetectBlender).toHaveBeenCalledWith();
    expect(container.textContent).toContain("Blender ready");
    expect(container.textContent).toContain("4.2.3 LTS");
    expect(container.textContent).toContain("mmd_tools installed");
    expect(container.textContent).toContain("DragonFF installed");
  });

  it("shows a scanning indicator while Blender detection is pending, then the ready state", async () => {
    let resolveDetect: (info: typeof readyBlender) => void = () => {};
    bridge.rwDetectBlender.mockImplementation(
      () =>
        new Promise<typeof readyBlender>((resolve) => {
          resolveDetect = resolve;
        }),
    );

    const root = createRoot(container);
    await act(async () => {
      root.render(<RenderWareConverterView onStatus={vi.fn()} />);
    });

    expect(bridge.rwDetectBlender).toHaveBeenCalled();
    expect(container.textContent).toContain("Scanning for Blender...");
    expect(container.textContent).toContain("Scanning local installs, BLENDER_PATH, and add-ons...");
    const redetectBtn = Array.from(container.querySelectorAll("button")).find((button) =>
      button.textContent?.includes("Scanning..."),
    ) as HTMLButtonElement | undefined;
    expect(redetectBtn).toBeDefined();
    expect(redetectBtn?.disabled).toBe(true);
    expect(container.textContent).not.toContain("Blender not detected");
    expect(container.textContent).not.toContain("Set BLENDER_PATH or point at blender.exe below.");

    await act(async () => {
      resolveDetect(readyBlender);
    });

    expect(container.textContent).toContain("Blender ready");
    expect(container.textContent).toContain("4.2.3 LTS");
    expect(container.textContent).toContain("mmd_tools installed");
    expect(container.textContent).toContain("DragonFF installed");
    expect(
      Array.from(container.querySelectorAll("button")).some((button) =>
        button.textContent?.includes("Re-detect"),
      ),
    ).toBe(true);
  });

  it("reports a missing Blender instead of pretending it is ready", async () => {
    bridge.rwDetectBlender.mockResolvedValue({
      available: false,
      path: "",
      version: "",
      mmdTools: false,
      dragonff: false,
    });

    const root = createRoot(container);
    await act(async () => {
      root.render(<RenderWareConverterView onStatus={vi.fn()} />);
    });

    expect(container.textContent).toContain("Blender not detected");
    expect(container.textContent).not.toContain("Blender ready");
  });

  it("forces a fresh Blender scan on manual Re-detect and Use this Blender", async () => {
    const root = createRoot(container);
    await act(async () => {
      root.render(<RenderWareConverterView onStatus={vi.fn()} />);
    });

    expect(bridge.rwDetectBlender).toHaveBeenCalledTimes(1);
    expect(bridge.rwDetectBlender).toHaveBeenLastCalledWith();

    bridge.rwDetectBlender.mockClear();

    const redetectBtn = Array.from(container.querySelectorAll("button")).find((button) =>
      button.textContent?.includes("Re-detect"),
    ) as HTMLButtonElement | undefined;
    expect(redetectBtn).toBeDefined();
    await act(async () => {
      redetectBtn?.click();
    });

    expect(bridge.rwDetectBlender).toHaveBeenCalledTimes(1);
    expect(bridge.rwDetectBlender).toHaveBeenCalledWith(undefined, true);

    bridge.rwDetectBlender.mockClear();

    const togglePathBtn = Array.from(container.querySelectorAll("button")).find((button) =>
      button.textContent?.includes("Custom Blender path"),
    );
    expect(togglePathBtn).toBeDefined();
    await act(async () => {
      togglePathBtn?.click();
    });

    const pathInput = container.querySelector('input[type="text"]') as HTMLInputElement | null;
    expect(pathInput).not.toBeNull();
    const customPath = "C:\\Program Files\\Blender Foundation\\Blender 4.2\\blender.exe";
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set?.call(
        pathInput,
        customPath,
      );
      pathInput?.dispatchEvent(new Event("input", { bubbles: true }));
    });

    const useBtn = Array.from(container.querySelectorAll("button")).find((button) =>
      button.textContent?.includes("Use this Blender"),
    );
    expect(useBtn).toBeDefined();
    await act(async () => {
      useBtn?.click();
    });

    expect(bridge.rwDetectBlender).toHaveBeenCalledTimes(1);
    expect(bridge.rwDetectBlender).toHaveBeenCalledWith(customPath, true);
  });

  it("converts a chosen 3D model and renders the DFF/TXD outcome cards", async () => {
    bridge.choose3dModelFile.mockResolvedValue("D:\\Projects\\hero.pmx");
    bridge.rwConvert.mockResolvedValue({
      success: true,
      inputPath: "D:\\Projects\\hero.pmx",
      dffPath: "D:\\Projects\\converted\\hero.dff",
      txdPath: "D:\\Projects\\converted\\hero.txd",
      dffSizeBytes: 1932735,
      txdSizeBytes: 1048576,
      maxSizeBytes: 3355443,
      withinSizeBudget: true,
      vertexCount: 4661,
      triangleCount: 3120,
      textureCount: 4,
      decimationRatio: 0.65,
      textureMaxDim: 512,
      backendUsed: "blender-mmd_tools",
      verified: true,
      previewVerified: true,
      warnings: [],
      error: null,
    });

    const root = createRoot(container);
    await act(async () => {
      root.render(<RenderWareConverterView onStatus={vi.fn()} />);
    });

    const browseBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Browse 3D model"),
    );
    expect(browseBtn).toBeDefined();

    await act(async () => {
      browseBtn?.click();
    });

    expect(bridge.choose3dModelFile).toHaveBeenCalled();
    expect(container.textContent).toContain("Loaded 3D model");

    const convertBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Convert to DFF / TXD"),
    );
    expect(convertBtn).toBeDefined();

    await act(async () => {
      convertBtn?.click();
    });

    expect(bridge.rwConvert).toHaveBeenCalledWith(
      "D:\\Projects\\hero.pmx",
      undefined,
      3.2,
      undefined,
      true,
      "gtasa",
    );
    expect(container.textContent).toContain("RenderWare pair written");
    expect(container.textContent).toContain(".dff model");
    expect(container.textContent).toContain(".txd texture dictionary");
    expect(container.textContent).toContain("Within 3.20 MB budget");
    expect(container.textContent).toContain("D:\\Projects\\converted\\hero.dff");
    expect(container.textContent).toContain("D:\\Projects\\converted\\hero.txd");
    expect(container.textContent).toContain("Polycount");
    expect(container.textContent).toContain("blender-mmd_tools");
    expect(container.textContent).toContain("Structure verified");
  });

  it("switches the target preset, resets the budget and forwards the preset", async () => {
    bridge.choose3dModelFile.mockResolvedValue("D:\\Projects\\hero.pmx");
    bridge.rwConvert.mockResolvedValue({
      success: true,
      inputPath: "D:\\Projects\\hero.pmx",
      dffPath: "D:\\Projects\\converted\\hero.dff",
      txdPath: "D:\\Projects\\converted\\hero.txd",
      dffSizeBytes: 1932735,
      txdSizeBytes: 1048576,
      maxSizeBytes: 8388608,
      withinSizeBudget: true,
      vertexCount: 4661,
      triangleCount: 3120,
      textureCount: 4,
      decimationRatio: 0.65,
      textureMaxDim: 512,
      backendUsed: "blender-mmd_tools",
      preset: "rw36",
      verified: true,
      previewVerified: true,
      warnings: [],
      error: null,
    });

    const root = createRoot(container);
    await act(async () => {
      root.render(<RenderWareConverterView onStatus={vi.fn()} />);
    });

    const budgetValue = () =>
      (container.querySelector('input[type="number"]') as HTMLInputElement | null)?.value;
    const presetButton = (label: string) =>
      Array.from(container.querySelectorAll("button")).find((button) =>
        button.textContent?.includes(label),
      );

    await act(async () => {
      presetButton("GTA: Vice City")?.click();
    });
    expect(budgetValue()).toBe("3.2");
    expect(presetButton("GTA: Vice City")?.getAttribute("aria-pressed")).toBe("true");
    expect(container.textContent).toContain("GTA: Vice City · RW 3.4.0.3");
    expect(container.textContent).toContain("RenderWare 3.4.0.3 · D3D8");

    // The numeric budget stays editable after a preset switch.
    const budgetInput = container.querySelector('input[type="number"]') as HTMLInputElement;
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set?.call(
        budgetInput,
        "4.5",
      );
      budgetInput.dispatchEvent(new Event("input", { bubbles: true }));
    });
    expect(budgetValue()).toBe("4.5");

    await act(async () => {
      presetButton("Generic RenderWare 3.6")?.click();
    });
    expect(budgetValue()).toBe("8");
    expect(container.textContent).toContain("8.0 MB default");
    expect(presetButton("Generic RenderWare 3.6")?.getAttribute("aria-pressed")).toBe("true");

    const browseBtn = Array.from(container.querySelectorAll("button")).find((button) =>
      button.textContent?.includes("Browse 3D model"),
    );
    await act(async () => {
      browseBtn?.click();
    });

    const convertBtn = Array.from(container.querySelectorAll("button")).find((button) =>
      button.textContent?.includes("Convert to DFF / TXD"),
    );
    await act(async () => {
      convertBtn?.click();
    });

    expect(bridge.rwConvert).toHaveBeenCalledWith(
      "D:\\Projects\\hero.pmx",
      undefined,
      8,
      undefined,
      true,
      "rw36",
    );
    expect(container.textContent).toContain("Target: Generic RenderWare 3.6");
  });

  it("selects the samp_skin preset with its 8.0 MB budget and forwards it", async () => {
    bridge.choose3dModelFile.mockResolvedValue("D:\\Projects\\ped.pmx");
    bridge.rwConvert.mockResolvedValue({
      success: true,
      inputPath: "D:\\Projects\\ped.pmx",
      dffPath: "D:\\Projects\\converted\\ped.dff",
      txdPath: "D:\\Projects\\converted\\ped.txd",
      dffSizeBytes: 512000,
      txdSizeBytes: 256000,
      maxSizeBytes: 8388608,
      withinSizeBudget: true,
      vertexCount: 1200,
      triangleCount: 900,
      textureCount: 1,
      decimationRatio: 1.0,
      textureMaxDim: 256,
      backendUsed: "native",
      preset: "samp_skin",
      verified: true,
      previewVerified: true,
      warnings: [],
      error: null,
    });

    const root = createRoot(container);
    await act(async () => {
      root.render(<RenderWareConverterView onStatus={vi.fn()} />);
    });

    const presetButton = Array.from(container.querySelectorAll("button")).find((button) =>
      button.textContent?.includes("GTA SA / SA-MP Ped Skin"),
    );
    expect(presetButton).toBeDefined();
    await act(async () => {
      presetButton?.click();
    });
    expect(presetButton?.getAttribute("aria-pressed")).toBe("true");
    expect(container.textContent).toContain("RenderWare 3.6.0.3 · D3D9 · Rigged");
    expect(container.textContent).toContain("8.0 MB default");
    const budget = container.querySelector('input[type="number"]') as HTMLInputElement | null;
    expect(budget?.value).toBe("8");

    const browseBtn = Array.from(container.querySelectorAll("button")).find((button) =>
      button.textContent?.includes("Browse 3D model"),
    );
    await act(async () => {
      browseBtn?.click();
    });
    const convertBtn = Array.from(container.querySelectorAll("button")).find((button) =>
      button.textContent?.includes("Convert to DFF / TXD"),
    );
    await act(async () => {
      convertBtn?.click();
    });
    expect(bridge.rwConvert).toHaveBeenCalledWith(
      "D:\\Projects\\ped.pmx",
      undefined,
      8,
      undefined,
      true,
      "samp_skin",
    );
  });

  it("auto-installs missing Blender add-ons and refreshes the add-on chips", async () => {    bridge.rwDetectBlender.mockResolvedValue({
      available: true,
      path: "C:\\Program Files\\Blender Foundation\\Blender 4.2\\blender.exe",
      version: "4.2.3 LTS",
      mmdTools: false,
      dragonff: false,
    });
    bridge.rwSetupAddons.mockResolvedValue({
      success: true,
      installed: ["mmd_tools", "DragonFF"],
      errors: [],
      message: "Add-ons installed and enabled",
      blender: readyBlender,
    });

    const root = createRoot(container);
    await act(async () => {
      root.render(<RenderWareConverterView onStatus={vi.fn()} />);
    });

    expect(container.textContent).toContain("mmd_tools missing");
    expect(container.textContent).toContain("DragonFF missing");

    const setupBtn = Array.from(container.querySelectorAll("button")).find((button) =>
      button.textContent?.includes("Auto-setup add-ons"),
    );
    expect(setupBtn).toBeDefined();

    await act(async () => {
      setupBtn?.click();
    });

    expect(bridge.rwSetupAddons).toHaveBeenCalledWith(undefined);
    expect(container.textContent).toContain("Add-ons ready");
    expect(container.textContent).toContain("mmd_tools installed");
    expect(container.textContent).toContain("DragonFF installed");
    expect(
      Array.from(container.querySelectorAll("button")).some((button) =>
        button.textContent?.includes("Reload add-ons"),
      ),
    ).toBe(true);
  });

  it("surfaces the missing texture folder callout above the output cards", async () => {
    bridge.choose3dModelFile.mockResolvedValue("D:\\Projects\\hero.pmx");
    const missingWarning =
      "Missing texture folder(s): 'tex/' (2 referenced texture file(s) not found next to the model, e.g. 'tex/Face.png', 'tex/Body.png'). Place the model's texture folder next to the source file and reconvert, or the .txd will only contain 64x64 fallback colour swatches.";
    bridge.rwConvert.mockResolvedValue({
      success: true,
      inputPath: "D:\\Projects\\hero.pmx",
      dffPath: "D:\\Projects\\converted\\hero.dff",
      txdPath: "D:\\Projects\\converted\\hero.txd",
      dffSizeBytes: 900000,
      txdSizeBytes: 12000,
      maxSizeBytes: 3355443,
      withinSizeBudget: true,
      vertexCount: 4661,
      triangleCount: 3120,
      textureCount: 2,
      decimationRatio: 0.65,
      textureMaxDim: 64,
      backendUsed: "native",
      verified: true,
      previewVerified: true,
      warnings: [missingWarning],
      error: null,
    });

    const root = createRoot(container);
    await act(async () => {
      root.render(<RenderWareConverterView onStatus={vi.fn()} />);
    });

    const browseBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Browse 3D model"),
    );
    await act(async () => {
      browseBtn?.click();
    });

    const convertBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Convert to DFF / TXD"),
    );
    await act(async () => {
      convertBtn?.click();
    });

    const banner = container.querySelector('[role="alert"]');
    expect(banner).not.toBeNull();
    expect(banner?.textContent).toContain("Missing texture folder or image files");
    expect(banner?.textContent).toContain("'tex/'");
    expect(container.textContent).toContain("3D mesh & bones");
    expect(container.textContent).toContain("textures");

    // The callout must sit above the two output cards.
    const dffLabel = Array.from(container.querySelectorAll("span")).find(
      (span) => span.textContent === ".dff model",
    );
    const cards = dffLabel?.closest(".grid") ?? null;
    expect(cards).not.toBeNull();
    const bannerPosition = banner?.compareDocumentPosition(cards as Node) ?? 0;
    expect(bannerPosition & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("inspects an existing DFF and renders version, compatibility and textures", async () => {
    bridge.chooseRwFile.mockResolvedValue("D:\\Projects\\hero.dff");
    bridge.rwInspect.mockResolvedValue(dffInspection);

    const root = createRoot(container);
    await act(async () => {
      root.render(<RenderWareConverterView onStatus={vi.fn()} />);
    });

    const inspectTab = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Inspect existing DFF / TXD"),
    );
    expect(inspectTab).toBeDefined();

    await act(async () => {
      inspectTab?.click();
    });

    expect(container.textContent).toContain("Drag & drop a RenderWare file");

    const browseBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Browse .dff / .txd"),
    );
    expect(browseBtn).toBeDefined();

    await act(async () => {
      browseBtn?.click();
    });

    expect(bridge.rwInspect).toHaveBeenCalledWith("D:\\Projects\\hero.dff");
    expect(container.textContent).toContain("RenderWare inspection");
    expect(container.textContent).toContain("RenderWare 3.6.0.3");
    expect(container.textContent).toContain("0x36003");
    expect(container.textContent).toContain("GTA SA compatible");
    expect(container.textContent).toContain("Polycount");
    expect(container.textContent).toContain("hero_body");
    expect(container.textContent).toContain("512×512 · 32bpp");
    expect(container.textContent).toContain("DXT1");
  });

  it("surfaces an inspection failure instead of an empty panel", async () => {
    bridge.chooseRwFile.mockResolvedValue("D:\\Projects\\broken.txd");
    bridge.rwInspect.mockRejectedValue(new Error("Unsupported RenderWare chunk"));

    const root = createRoot(container);
    await act(async () => {
      root.render(<RenderWareConverterView onStatus={vi.fn()} />);
    });

    const inspectTab = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Inspect existing DFF / TXD"),
    );
    await act(async () => {
      inspectTab?.click();
    });

    const browseBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Browse .dff / .txd"),
    );
    await act(async () => {
      browseBtn?.click();
    });

    expect(container.textContent).toContain("Unsupported RenderWare chunk");
  });

  it("chooses a whole model folder and converts that folder path", async () => {
    bridge.choose3dModelFolder.mockResolvedValue("D:\\Projects\\MikuModel");
    bridge.rwConvert.mockResolvedValue({
      success: true,
      inputPath: "D:\\Projects\\MikuModel",
      dffPath: "D:\\Projects\\converted\\MikuModel.dff",
      txdPath: "D:\\Projects\\converted\\MikuModel.txd",
      dffSizeBytes: 1500000,
      txdSizeBytes: 524288,
      maxSizeBytes: 3355443,
      withinSizeBudget: true,
      vertexCount: 8000,
      triangleCount: 6000,
      textureCount: 12,
      decimationRatio: 0.7,
      textureMaxDim: 512,
      backendUsed: "blender-mmd_tools",
      preset: "gtasa",
      verified: true,
      previewVerified: true,
      warnings: [],
      error: null,
    });

    const onStatus = vi.fn();
    const root = createRoot(container);
    await act(async () => {
      root.render(<RenderWareConverterView onStatus={onStatus} />);
    });

    const folderBtn = Array.from(container.querySelectorAll("button")).find((button) =>
      button.textContent?.includes("Choose folder"),
    );
    expect(folderBtn).toBeDefined();

    await act(async () => {
      folderBtn?.click();
    });

    expect(bridge.choose3dModelFolder).toHaveBeenCalledTimes(1);
    expect(container.textContent).toContain("D:\\Projects\\MikuModel");
    expect(onStatus).toHaveBeenCalledWith("Loaded 3D model folder: MikuModel");

    const convertBtn = Array.from(container.querySelectorAll("button")).find((button) =>
      button.textContent?.includes("Convert to DFF / TXD"),
    ) as HTMLButtonElement | undefined;
    expect(convertBtn).toBeDefined();
    // A folder path carries no extension, so the button must not stay disabled.
    expect(convertBtn?.disabled).toBe(false);

    await act(async () => {
      convertBtn?.click();
    });

    expect(bridge.rwConvert).toHaveBeenCalledWith(
      "D:\\Projects\\MikuModel",
      undefined,
      3.2,
      undefined,
      true,
      "gtasa",
    );
    expect(container.textContent).toContain("RenderWare pair written");
  });

  it("accepts a .zip model pack and converts it", async () => {
    bridge.choose3dModelFile.mockResolvedValue("D:\\Projects\\MikuPack.zip");
    bridge.rwConvert.mockResolvedValue({
      success: true,
      inputPath: "D:\\Projects\\MikuPack.zip",
      dffPath: "D:\\Projects\\converted\\MikuPack.dff",
      txdPath: "D:\\Projects\\converted\\MikuPack.txd",
      dffSizeBytes: 1200000,
      txdSizeBytes: 400000,
      maxSizeBytes: 3355443,
      withinSizeBudget: true,
      vertexCount: 5000,
      triangleCount: 4000,
      textureCount: 8,
      decimationRatio: 0.8,
      textureMaxDim: 512,
      backendUsed: "blender-mmd_tools",
      preset: "gtasa",
      verified: true,
      previewVerified: true,
      warnings: [],
      error: null,
    });

    const root = createRoot(container);
    await act(async () => {
      root.render(<RenderWareConverterView onStatus={vi.fn()} />);
    });

    const accept = container.querySelector('input[type="file"]') as HTMLInputElement | null;
    expect(accept?.accept).toContain(".zip");

    const browseBtn = Array.from(container.querySelectorAll("button")).find((button) =>
      button.textContent?.includes("Browse 3D model / .zip"),
    );
    expect(browseBtn).toBeDefined();

    await act(async () => {
      browseBtn?.click();
    });

    expect(bridge.choose3dModelFile).toHaveBeenCalled();
    expect(container.textContent).toContain("D:\\Projects\\MikuPack.zip");

    const convertBtn = Array.from(container.querySelectorAll("button")).find((button) =>
      button.textContent?.includes("Convert to DFF / TXD"),
    ) as HTMLButtonElement | undefined;
    expect(convertBtn?.disabled).toBe(false);

    await act(async () => {
      convertBtn?.click();
    });

    expect(bridge.rwConvert).toHaveBeenCalledWith(
      "D:\\Projects\\MikuPack.zip",
      undefined,
      3.2,
      undefined,
      true,
      "gtasa",
    );
    expect(container.textContent).toContain("RenderWare pair written");
  });

  it("keeps a .zip path that is dropped on the convert dropzone", async () => {
    const root = createRoot(container);
    await act(async () => {
      root.render(<RenderWareConverterView onStatus={vi.fn()} />);
    });

    const dropzone = container.querySelector("div.panel.relative") as HTMLDivElement | null;
    expect(dropzone).not.toBeNull();

    await act(async () => {
      const drop = new Event("drop", { bubbles: true }) as Event & {
        dataTransfer?: { files: Array<{ name: string; path: string }> };
      };
      drop.dataTransfer = { files: [{ name: "HeroPack.zip", path: "D:\\Projects\\HeroPack.zip" }] };
      dropzone?.dispatchEvent(drop);
    });

    expect(container.textContent).toContain("D:\\Projects\\HeroPack.zip");
    const convertBtn = Array.from(container.querySelectorAll("button")).find((button) =>
      button.textContent?.includes("Convert to DFF / TXD"),
    ) as HTMLButtonElement | undefined;
    expect(convertBtn?.disabled).toBe(false);
  });

  it("queues two multi-selected models and converts both sequentially", async () => {
    bridge.choose3dModelFiles.mockResolvedValue([
      "D:\\Projects\\hero.pmx",
      "D:\\Projects\\rival.pmx",
    ]);
    bridge.rwConvert.mockImplementation(async (source: string) => ({
      success: true,
      inputPath: source,
      dffPath: source.replace(/\.pmx$/i, ".dff"),
      txdPath: source.replace(/\.pmx$/i, ".txd"),
      dffSizeBytes: 1000000,
      txdSizeBytes: 400000,
      maxSizeBytes: 3355443,
      withinSizeBudget: true,
      vertexCount: 4000,
      triangleCount: 3000,
      textureCount: 4,
      decimationRatio: 0.7,
      textureMaxDim: 512,
      backendUsed: "blender-mmd_tools",
      preset: "gtasa",
      verified: true,
      previewVerified: true,
      warnings: [],
      error: null,
    }));

    const root = createRoot(container);
    await act(async () => {
      root.render(<RenderWareConverterView onStatus={vi.fn()} />);
    });

    const browseBtn = Array.from(container.querySelectorAll("button")).find((button) =>
      button.textContent?.includes("Browse 3D model"),
    );
    await act(async () => {
      browseBtn?.click();
    });

    expect(bridge.choose3dModelFiles).toHaveBeenCalledTimes(1);
    expect(container.textContent).toContain("Batch queue (2 models)");
    expect(container.textContent).toContain("hero.pmx");
    expect(container.textContent).toContain("rival.pmx");
    expect(container.textContent).toContain("Convert 2 models to DFF / TXD");

    const batchBtn = Array.from(container.querySelectorAll("button")).find((button) =>
      button.textContent?.includes("Convert 2 models"),
    ) as HTMLButtonElement | undefined;
    await act(async () => {
      batchBtn?.click();
    });

    expect(bridge.rwConvert).toHaveBeenCalledTimes(2);
    expect(bridge.rwConvert).toHaveBeenNthCalledWith(
      1,
      "D:\\Projects\\hero.pmx",
      undefined,
      3.2,
      undefined,
      true,
      "gtasa",
    );
    expect(bridge.rwConvert).toHaveBeenNthCalledWith(
      2,
      "D:\\Projects\\rival.pmx",
      undefined,
      3.2,
      undefined,
      true,
      "gtasa",
    );
    expect(container.textContent).toContain("2 of 2 converted");
  });

  it("expands a parent folder into a three item batch via rwDiscoverBatchSources", async () => {
    bridge.choose3dModelFolder.mockResolvedValue("D:\\Projects\\Pack");
    bridge.rwDiscoverBatchSources.mockResolvedValue([
      "D:\\Projects\\Pack\\a_hero.zip",
      "D:\\Projects\\Pack\\b_rival.zip",
      "D:\\Projects\\Pack\\Miku",
    ]);

    const root = createRoot(container);
    await act(async () => {
      root.render(<RenderWareConverterView onStatus={vi.fn()} />);
    });

    const folderBtn = Array.from(container.querySelectorAll("button")).find((button) =>
      button.textContent?.includes("Choose folder"),
    );
    await act(async () => {
      folderBtn?.click();
    });

    expect(bridge.rwDiscoverBatchSources).toHaveBeenCalledWith("D:\\Projects\\Pack");
    expect(container.textContent).toContain("Batch queue (3 models)");
    expect(container.textContent).toContain("a_hero.zip");
    expect(container.textContent).toContain("b_rival.zip");
    expect(container.textContent).toContain("Miku");
    expect(container.textContent).toContain("Convert 3 models to DFF / TXD");
  });

  it("keeps converting after the first model of a batch fails", async () => {
    bridge.choose3dModelFiles.mockResolvedValue([
      "D:\\Projects\\broken.pmx",
      "D:\\Projects\\good.pmx",
    ]);
    bridge.rwConvert.mockImplementation(async (source: string) => {
      if (source.includes("broken")) {
        throw new Error("Blender could not import this mesh");
      }
      return {
        success: true,
        inputPath: source,
        dffPath: "D:\\Projects\\converted\\good.dff",
        txdPath: "D:\\Projects\\converted\\good.txd",
        dffSizeBytes: 1000000,
        txdSizeBytes: 400000,
        maxSizeBytes: 3355443,
        withinSizeBudget: true,
        vertexCount: 4000,
        triangleCount: 3000,
        textureCount: 4,
        decimationRatio: 0.7,
        textureMaxDim: 512,
        backendUsed: "blender-mmd_tools",
        preset: "gtasa",
        verified: true,
        previewVerified: true,
        warnings: [],
        error: null,
      };
    });

    const root = createRoot(container);
    await act(async () => {
      root.render(<RenderWareConverterView onStatus={vi.fn()} />);
    });

    const browseBtn = Array.from(container.querySelectorAll("button")).find((button) =>
      button.textContent?.includes("Browse 3D model"),
    );
    await act(async () => {
      browseBtn?.click();
    });

    const batchBtn = Array.from(container.querySelectorAll("button")).find((button) =>
      button.textContent?.includes("Convert 2 models"),
    ) as HTMLButtonElement | undefined;
    await act(async () => {
      batchBtn?.click();
    });

    expect(bridge.rwConvert).toHaveBeenCalledTimes(2);
    expect(container.textContent).toContain("1 succeeded, 1 failed");
    expect(container.textContent).toContain("Blender could not import this mesh");
    expect(container.textContent).toContain("Failed");
    expect(container.textContent).toContain("Done");
  });

  it("removes one item and clears the whole batch queue", async () => {
    bridge.choose3dModelFiles.mockResolvedValue([
      "D:\\Projects\\hero.pmx",
      "D:\\Projects\\rival.pmx",
      "D:\\Projects\\villain.pmx",
    ]);

    const root = createRoot(container);
    await act(async () => {
      root.render(<RenderWareConverterView onStatus={vi.fn()} />);
    });

    const browseBtn = Array.from(container.querySelectorAll("button")).find((button) =>
      button.textContent?.includes("Browse 3D model"),
    );
    await act(async () => {
      browseBtn?.click();
    });
    expect(container.textContent).toContain("Batch queue (3 models)");

    const removeBtn = Array.from(container.querySelectorAll("button")).find(
      (button) => button.getAttribute("aria-label") === "Remove rival.pmx from the batch queue",
    );
    expect(removeBtn).toBeDefined();
    await act(async () => {
      removeBtn?.click();
    });

    expect(container.textContent).toContain("Batch queue (2 models)");
    expect(container.textContent).not.toContain("rival.pmx");

    const clearBtn = Array.from(container.querySelectorAll("button")).find(
      (button) => button.textContent?.trim() === "Clear",
    );
    await act(async () => {
      clearBtn?.click();
    });

    expect(container.textContent).not.toContain("Batch queue");
    expect(bridge.rwConvert).not.toHaveBeenCalled();
  });

  it("switches to General 3D Interchange and converts a chosen model to GLB", async () => {
    bridge.choose3dModelFile.mockResolvedValue("D:\\Projects\\hero.obj");
    bridge.mesh3dConvert.mockResolvedValue({
      success: true,
      sourcePath: "D:\\Projects\\hero.obj",
      outputPath: "D:\\Projects\\hero.glb",
      sourceFormat: "obj",
      targetFormat: "glb",
      backend: "native",
      vertexCount: 4661,
      triangleCount: 3120,
      outputSizeBytes: 1048576,
      error: null,
    });

    const root = createRoot(container);
    await act(async () => {
      root.render(<RenderWareConverterView onStatus={vi.fn()} />);
    });

    const interchangeTab = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("General 3D Interchange"),
    );
    expect(interchangeTab).toBeDefined();
    await act(async () => {
      interchangeTab?.click();
    });

    expect(container.textContent).toContain("Drop a 3D model for interchange");
    expect(container.textContent).toContain(
      "OBJ, STL, PLY and GLB run natively with zero Blender wait when decimation and texture packing are off.",
    );

    const browseBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Browse 3D model"),
    );
    expect(browseBtn).toBeDefined();
    await act(async () => {
      browseBtn?.click();
    });
    expect(bridge.choose3dModelFile).toHaveBeenCalled();
    expect(container.textContent).toContain("D:\\Projects\\hero.obj");

    const glbPill = Array.from(container.querySelectorAll("button")).find(
      (b) => b.getAttribute("data-format") === "glb",
    ) as HTMLButtonElement | undefined;
    expect(glbPill).toBeDefined();
    await act(async () => {
      glbPill?.click();
    });
    expect(glbPill?.getAttribute("aria-pressed")).toBe("true");

    const convertBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Convert to GLB"),
    ) as HTMLButtonElement | undefined;
    expect(convertBtn).toBeDefined();
    expect(convertBtn?.disabled).toBe(false);
    await act(async () => {
      convertBtn?.click();
    });

    expect(bridge.mesh3dConvert).toHaveBeenCalledWith(
      "D:\\Projects\\hero.obj",
      "glb",
      undefined,
      undefined,
      false,
      undefined,
    );
    expect(container.textContent).toContain("Native fast path");
    expect(container.textContent).toContain("3,120");
    expect(container.textContent).toContain("D:\\Projects\\hero.glb");
    expect(container.textContent).toContain("Copy Path");
    expect(container.textContent).toContain("Open Folder");
  });

  it("accepts a dropped model in General 3D Interchange and reports the Blender backend", async () => {
    bridge.mesh3dConvert.mockResolvedValue({
      success: true,
      sourcePath: "D:\\Projects\\mech.fbx",
      outputPath: "D:\\Projects\\out\\mech.gltf",
      sourceFormat: "fbx",
      targetFormat: "gltf",
      backend: "blender",
      vertexCount: 1200,
      triangleCount: 900,
      outputSizeBytes: 204800,
      error: null,
    });

    const root = createRoot(container);
    await act(async () => {
      root.render(<RenderWareConverterView onStatus={vi.fn()} />);
    });

    const interchangeTab = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("General 3D Interchange"),
    );
    await act(async () => {
      interchangeTab?.click();
    });

    const dropzone = container.querySelector("div.panel.relative") as HTMLDivElement | null;
    expect(dropzone).not.toBeNull();
    await act(async () => {
      const drop = new Event("drop", { bubbles: true }) as Event & {
        dataTransfer?: { files: Array<{ name: string; path: string }> };
      };
      drop.dataTransfer = { files: [{ name: "mech.fbx", path: "D:\\Projects\\mech.fbx" }] };
      dropzone?.dispatchEvent(drop);
    });
    expect(container.textContent).toContain("D:\\Projects\\mech.fbx");

    const gltfPill = Array.from(container.querySelectorAll("button")).find(
      (b) => b.getAttribute("data-format") === "gltf",
    );
    await act(async () => {
      gltfPill?.click();
    });

    const convertBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Convert to GLTF"),
    ) as HTMLButtonElement | undefined;
    expect(convertBtn).toBeDefined();
    await act(async () => {
      convertBtn?.click();
    });

    expect(bridge.mesh3dConvert).toHaveBeenCalledWith(
      "D:\\Projects\\mech.fbx",
      "gltf",
      undefined,
      undefined,
      false,
      undefined,
    );
    expect(container.textContent).toContain("Blender");
    expect(container.textContent).toContain("D:\\Projects\\out\\mech.gltf");
  });
});
