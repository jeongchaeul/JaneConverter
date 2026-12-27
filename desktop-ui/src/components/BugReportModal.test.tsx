import { act } from "react";
import { createRoot } from "react-dom/client";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { bridge } from "../bridge";
import { BugReportModal } from "./BugReportModal";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

function setInputValue(el: HTMLInputElement | HTMLTextAreaElement, value: string) {
  const proto = el instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
  const setter = Object.getOwnPropertyDescriptor(proto, "value")?.set;
  setter?.call(el, value);
  el.dispatchEvent(new Event("input", { bubbles: true }));
  el.dispatchEvent(new Event("change", { bubbles: true }));
}

describe("BugReportModal", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(bridge, "collectBugReportDiagnostics").mockResolvedValue({
      appVersion: "2.3.7",
      buildCommit: "abc1234",
      platform: "windows-x86_64",
      packaged: true,
      selfCheckReport: "platform=windows\nffmpeg_ready=true",
      nativeLogTail: "launch ok",
    });
  });

  it("validates required fields before submitting", async () => {
    const submitSpy = vi.spyOn(bridge, "submitBugReport");
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    await act(async () => {
      root.render(
        <BugReportModal open onClose={vi.fn()} recentLogs={[]} />,
      );
    });

    await act(async () => {
      container.querySelector<HTMLButtonElement>('button[type="submit"]')?.click();
    });

    expect(submitSpy).not.toHaveBeenCalled();
    expect(container.querySelector('[role="alert"]')?.textContent).toContain("at least 3 characters");

    await act(async () => { root.unmount(); });
    container.remove();
  });

  it("submits with optional reporter, attachments, and diagnostics then shows receipt", async () => {
    vi.spyOn(bridge, "chooseBugReportAttachments").mockResolvedValue([
      { path: "C:\\tmp\\shot.png", name: "shot.png", sizeBytes: 2048 },
    ]);
    const submitSpy = vi.spyOn(bridge, "submitBugReport").mockResolvedValue({
      reportId: "JC-20261227-BEEF",
      issueNumber: 99,
      issueUrl: "https://github.com/jeongchaeul/JaneConverter/issues/99",
    });
    const onStatus = vi.fn();

    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    await act(async () => {
      root.render(
        <BugReportModal
          open
          onClose={vi.fn()}
          recentLogs={["[status] Started job"]}
          onStatus={onStatus}
        />,
      );
    });

    const summary = container.querySelector<HTMLInputElement>("#bug-report-summary")!;
    const description = container.querySelector<HTMLTextAreaElement>("#bug-report-description")!;
    await act(async () => {
      setInputValue(summary, "Export stalls on FLAC");
      setInputValue(description, "Stays at 99% forever when exporting FLAC.");
    });

    const addBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Add files"),
    );
    await act(async () => {
      addBtn?.click();
    });
    expect(container.textContent).toContain("shot.png");

    await act(async () => {
      container.querySelector<HTMLButtonElement>('button[type="submit"]')?.click();
    });

    expect(submitSpy).toHaveBeenCalledTimes(1);
    const payload = submitSpy.mock.calls[0][0];
    expect(payload.title).toBe("Export stalls on FLAC");
    expect(payload.reporter).toBeUndefined();
    expect(payload.attachmentPaths).toEqual(["C:\\tmp\\shot.png"]);
    expect(payload.diagnostics).toContain("version=2.3.7");
    expect(payload.diagnostics).toContain("Started job");

    expect(container.textContent).toContain("JC-20261227-BEEF");
    expect(container.textContent).toContain("Issue #99");
    expect(onStatus).toHaveBeenCalledWith("Bug report submitted (JC-20261227-BEEF).");

    await act(async () => { root.unmount(); });
    container.remove();
  });

  it("preserves form inputs when submission fails and pre-fills draft", async () => {
    vi.spyOn(bridge, "submitBugReport").mockRejectedValue(new Error("Rate limited"));

    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    await act(async () => {
      root.render(
        <BugReportModal
          open
          onClose={vi.fn()}
          draft={{
            category: "daw",
            title: "FLP parse error",
            description: "Failed reading header.",
            errorContext: "Preset: FL 21",
          }}
          recentLogs={[]}
        />,
      );
    });

    const summary = container.querySelector<HTMLInputElement>("#bug-report-summary")!;
    expect(summary.value).toBe("FLP parse error");

    const previewBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Preview"),
    );
    await act(async () => {
      previewBtn?.click();
    });
    expect(container.querySelector("pre")?.textContent).toContain("Preset: FL 21");

    await act(async () => {
      container.querySelector<HTMLButtonElement>('button[type="submit"]')?.click();
    });

    expect(container.querySelector('[role="alert"]')?.textContent).toContain("Rate limited");
    expect(container.querySelector<HTMLInputElement>("#bug-report-summary")?.value).toBe("FLP parse error");

    await act(async () => { root.unmount(); });
    container.remove();
  });
});
