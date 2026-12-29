import { act } from "react";
import { createRoot } from "react-dom/client";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { UniversalFilesView } from "./UniversalFilesView";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const bridge = vi.hoisted(() => ({
  chooseUniversalFile: vi.fn(),
  chooseFolder: vi.fn(),
  universalCapabilities: vi.fn(),
  universalConvert: vi.fn(),
  openPath: vi.fn(),
  openFile: vi.fn(),
}));

vi.mock("../bridge", () => ({ bridge }));

const capabilities = {
  families: ["documents", "data", "archives", "fonts"],
  pandoc: { available: true, path: "C:\\Tools\\pandoc.exe", version: "3.1.9" },
  libreoffice: { available: false, path: "", version: "" },
  fonttools: true,
  brotli: true,
  py7zr: true,
  zstandard: true,
};

describe("UniversalFilesView", () => {
  let container: HTMLDivElement;
  let clipboardWriteText: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    container = document.createElement("div");
    document.body.appendChild(container);
    vi.clearAllMocks();
    bridge.universalCapabilities.mockResolvedValue(capabilities);
    bridge.chooseFolder.mockResolvedValue(null);
    bridge.openFile.mockResolvedValue(undefined);
    bridge.openPath.mockResolvedValue(undefined);
    clipboardWriteText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText: clipboardWriteText },
      configurable: true,
    });
  });

  it("renders built-in families and detected optional tool badges", async () => {
    const root = createRoot(container);
    await act(async () => {
      root.render(<UniversalFilesView onStatus={vi.fn()} />);
    });

    expect(bridge.universalCapabilities).toHaveBeenCalled();
    expect(container.textContent).toContain("Documents & Files Studio");
    expect(container.querySelector('[data-family="documents"]')?.textContent).toContain("Documents");
    expect(container.querySelector('[data-family="data"]')?.textContent).toContain("Data");
    expect(container.querySelector('[data-family="archives"]')?.textContent).toContain("Archives");
    expect(container.querySelector('[data-family="fonts"]')?.textContent).toContain("Fonts");
    expect(container.textContent).toContain("Pandoc 3.1.9");
    expect(container.textContent).toContain("LibreOffice missing");
    expect(container.textContent).toContain("fontTools ready");

    await act(async () => {
      root.unmount();
    });
    container.remove();
  });

  it("converts a chosen .csv file to JSON and renders the result card with open buttons", async () => {
    bridge.chooseUniversalFile.mockResolvedValue("D:\\Data\\sales.csv");
    bridge.universalConvert.mockResolvedValue({
      success: true,
      family: "data",
      sourcePath: "D:\\Data\\sales.csv",
      outputPath: "D:\\Data\\sales.json",
      sourceFormat: "csv",
      targetFormat: "json",
      backend: "native",
      outputSizeBytes: 2048,
      error: null,
    });

    const root = createRoot(container);
    await act(async () => {
      root.render(<UniversalFilesView onStatus={vi.fn()} />);
    });

    const browseBtn = Array.from(container.querySelectorAll("button")).find((button) =>
      button.textContent?.includes("Browse file"),
    );
    expect(browseBtn).toBeDefined();
    await act(async () => {
      browseBtn?.click();
    });

    expect(bridge.chooseUniversalFile).toHaveBeenCalled();
    expect(container.textContent).toContain("D:\\Data\\sales.csv");

    const formats = Array.from(container.querySelectorAll("button[data-format]")).map((button) =>
      button.getAttribute("data-format"),
    );
    expect(formats).toEqual(expect.arrayContaining(["json", "jsonl", "tsv", "xlsx", "xml", "sqlite", "yaml", "toml"]));
    expect(formats).not.toContain("csv");

    const jsonPill = container.querySelector('button[data-format="json"]') as HTMLButtonElement | null;
    expect(jsonPill).not.toBeNull();
    await act(async () => {
      jsonPill?.click();
    });
    expect(jsonPill?.getAttribute("aria-pressed")).toBe("true");

    const convertBtn = Array.from(container.querySelectorAll("button")).find((button) =>
      button.textContent?.includes("Convert to JSON"),
    ) as HTMLButtonElement | undefined;
    expect(convertBtn).toBeDefined();
    expect(convertBtn?.disabled).toBe(false);
    await act(async () => {
      convertBtn?.click();
    });

    expect(bridge.universalConvert).toHaveBeenCalledWith("D:\\Data\\sales.csv", "json", undefined);
    expect(container.textContent).toContain("File converted");
    expect(container.textContent).toContain("native");
    expect(container.textContent).toContain("D:\\Data\\sales.json");
    expect(container.textContent).toContain("2.0 KB");

    const openFileBtn = Array.from(container.querySelectorAll("button")).find((button) =>
      button.textContent?.includes("Open File"),
    );
    const openFolderBtn = Array.from(container.querySelectorAll("button")).find((button) =>
      button.textContent?.includes("Open Folder"),
    );
    const copyBtn = Array.from(container.querySelectorAll("button")).find((button) =>
      button.textContent?.includes("Copy Path"),
    );
    expect(openFileBtn).toBeDefined();
    expect(openFolderBtn).toBeDefined();
    expect(copyBtn).toBeDefined();

    await act(async () => {
      openFileBtn?.click();
    });
    expect(bridge.openFile).toHaveBeenCalledWith("D:\\Data\\sales.json");

    await act(async () => {
      openFolderBtn?.click();
    });
    expect(bridge.openPath).toHaveBeenCalledWith("D:\\Data\\sales.json");

    await act(async () => {
      copyBtn?.click();
    });
    expect(clipboardWriteText).toHaveBeenCalledWith("D:\\Data\\sales.json");

    await act(async () => {
      root.unmount();
    });
    container.remove();
  });

  it("accepts a dropped .md file and converts it to PDF", async () => {
    bridge.universalConvert.mockResolvedValue({
      success: true,
      family: "documents",
      sourcePath: "D:\\Docs\\notes.md",
      outputPath: "D:\\Docs\\notes.pdf",
      sourceFormat: "md",
      targetFormat: "pdf",
      backend: "pandoc",
      outputSizeBytes: 40960,
      error: null,
    });

    const root = createRoot(container);
    await act(async () => {
      root.render(<UniversalFilesView onStatus={vi.fn()} />);
    });

    const dropzone = container.querySelector("div.panel.relative") as HTMLDivElement | null;
    expect(dropzone).not.toBeNull();
    await act(async () => {
      const drop = new Event("drop", { bubbles: true }) as Event & {
        dataTransfer?: { files: Array<{ name: string; path: string }> };
      };
      drop.dataTransfer = { files: [{ name: "notes.md", path: "D:\\Docs\\notes.md" }] };
      dropzone?.dispatchEvent(drop);
    });

    expect(container.textContent).toContain("D:\\Docs\\notes.md");
    const formats = Array.from(container.querySelectorAll("button[data-format]")).map((button) =>
      button.getAttribute("data-format"),
    );
    expect(formats).toEqual(expect.arrayContaining(["html", "pdf", "docx", "txt", "epub", "odt", "rtf"]));
    expect(formats).not.toContain("md");

    const pdfPill = container.querySelector('button[data-format="pdf"]') as HTMLButtonElement | null;
    expect(pdfPill).not.toBeNull();
    await act(async () => {
      pdfPill?.click();
    });

    const convertBtn = Array.from(container.querySelectorAll("button")).find((button) =>
      button.textContent?.includes("Convert to PDF"),
    ) as HTMLButtonElement | undefined;
    expect(convertBtn).toBeDefined();
    await act(async () => {
      convertBtn?.click();
    });

    expect(bridge.universalConvert).toHaveBeenCalledWith("D:\\Docs\\notes.md", "pdf", undefined);
    expect(container.textContent).toContain("D:\\Docs\\notes.pdf");
    expect(container.textContent).toContain("pandoc");

    await act(async () => {
      root.unmount();
    });
    container.remove();
  });

  it("shows a clear error box when the conversion fails", async () => {
    bridge.chooseUniversalFile.mockResolvedValue("D:\\Docs\\notes.md");
    bridge.universalConvert.mockRejectedValue(
      new Error("Pandoc is not installed. Install Pandoc to convert Markdown to PDF."),
    );

    const root = createRoot(container);
    await act(async () => {
      root.render(<UniversalFilesView onStatus={vi.fn()} />);
    });

    const browseBtn = Array.from(container.querySelectorAll("button")).find((button) =>
      button.textContent?.includes("Browse file"),
    );
    await act(async () => {
      browseBtn?.click();
    });

    const pdfPill = container.querySelector('button[data-format="pdf"]') as HTMLButtonElement | null;
    await act(async () => {
      pdfPill?.click();
    });

    const convertBtn = Array.from(container.querySelectorAll("button")).find((button) =>
      button.textContent?.includes("Convert to PDF"),
    ) as HTMLButtonElement | undefined;
    await act(async () => {
      convertBtn?.click();
    });

    const alert = container.querySelector('[role="alert"]');
    expect(alert).not.toBeNull();
    expect(alert?.textContent).toContain("Pandoc is not installed");
    expect(container.textContent).not.toContain("File converted");

    await act(async () => {
      root.unmount();
    });
    container.remove();
  });
});
