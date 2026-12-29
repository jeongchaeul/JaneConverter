import { act } from "react";
import { createRoot } from "react-dom/client";
import { describe, expect, it, vi } from "vitest";
import { UpdateChangesModal } from "./UpdateChangesModal";
import type { UpdateCheckResult } from "../bridge";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

describe("UpdateChangesModal", () => {
  it("displays brief changes with commit hashes and messages", async () => {
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    const onClose = vi.fn();
    const onInstall = vi.fn();

    const mockResult: UpdateCheckResult = {
      message: "Update available",
      repo: {
        has_update: true,
        current_commit: "1111111",
        latest_commit: "4328840",
        commits_behind: 2,
        installer_available: true,
        commits: [
          "4328840 fix(desktop-ui): prevent browse dialog loop",
          "de813ce feat(theme): add dynamic highlight glow",
        ],
      },
      engine: {
        has_update: true,
        current_version: "2026.08.19",
        latest_version: "2026.09.01",
      },
    };

    await act(async () => {
      root.render(
        <UpdateChangesModal
          open={true}
          onClose={onClose}
          updateResult={mockResult}
          onInstall={onInstall}
        />
      );
    });

    const dialog = container.querySelector('[role="dialog"]');
    expect(dialog).not.toBeNull();
    expect(dialog?.textContent).toContain("Push updates & changes");
    expect(dialog?.textContent).toContain("4328840");
    expect(dialog?.textContent).toContain("prevent browse dialog loop");
    expect(dialog?.textContent).toContain("de813ce");
    expect(dialog?.textContent).toContain("add dynamic highlight glow");
    expect(dialog?.textContent).toContain("Extractor engine upgrade ready");

    const updateBtn = Array.from(dialog?.querySelectorAll("button") ?? []).find((b) =>
      b.textContent?.includes("Update now")
    );
    expect(updateBtn).toBeDefined();
    await act(async () => {
      updateBtn?.click();
    });
    expect(onInstall).toHaveBeenCalledTimes(1);

    const closeBtn = Array.from(dialog?.querySelectorAll("button") ?? []).find((b) =>
      b.textContent?.trim() === "Close"
    );
    await act(async () => {
      closeBtn?.click();
    });
    expect(onClose).toHaveBeenCalledTimes(1);

    await act(async () => { root.unmount(); });
    container.remove();
  });

  it("displays up-to-date changelog without Update now button when on current build", async () => {
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    const mockResultUpToDate: UpdateCheckResult = {
      message: "Up to date",
      repo: {
        has_update: false,
        current_commit: "c51251b",
        latest_commit: "c51251b",
        commits: [
          "c51251b ci: optimize workflows with static macOS ffmpeg",
          "bf55fd4 docs: document version bump in REBUILD.md",
        ],
      },
    };

    await act(async () => {
      root.render(
        <UpdateChangesModal
          open={true}
          onClose={vi.fn()}
          updateResult={mockResultUpToDate}
        />
      );
    });

    const dialog = container.querySelector('[role="dialog"]');
    expect(dialog).not.toBeNull();
    expect(dialog?.textContent).toContain("JaneConverter Changelog");
    expect(dialog?.textContent).toContain("Up to date");
    expect(dialog?.textContent).toContain("build c51251b");
    expect(dialog?.textContent).toContain("Recent Build Changes");
    expect(dialog?.textContent).toContain("c51251b");
    expect(dialog?.textContent).toContain("optimize workflows with static macOS ffmpeg");

    const updateBtn = Array.from(dialog?.querySelectorAll("button") ?? []).find((b) =>
      b.textContent?.includes("Update now")
    );
    expect(updateBtn).toBeUndefined();

    await act(async () => { root.unmount(); });
    container.remove();
  });

  it("displays component update UI and Update yt-dlp button for engine-only updates", async () => {
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    const onUpdateEngine = vi.fn();

    const mockEngineOnly: UpdateCheckResult = {
      message: "Extractor engine update available",
      repo: {
        has_update: false,
        current_commit: "4b4fa16",
        latest_commit: "4b4fa16",
        commits: ["4b4fa16 fix(ui): latest app build"],
      },
      engine: {
        has_update: true,
        current_version: "2026.10.26",
        latest_version: "2026.11.23",
      },
    };

    await act(async () => {
      root.render(
        <UpdateChangesModal
          open={true}
          onClose={vi.fn()}
          updateResult={mockEngineOnly}
          onUpdateEngine={onUpdateEngine}
        />
      );
    });

    const dialog = container.querySelector('[role="dialog"]');
    expect(dialog).not.toBeNull();
    expect(dialog?.textContent).toContain("Component updates available");
    expect(dialog?.textContent).toContain("JaneConverter Update");
    expect(dialog?.textContent).toContain("App up to date");
    expect(dialog?.textContent).toContain("yt-dlp: v2026.10.26 → v2026.11.23");

    const updateBtn = Array.from(dialog?.querySelectorAll("button") ?? []).find((b) =>
      b.textContent?.includes("Update yt-dlp")
    );
    expect(updateBtn).toBeDefined();
    await act(async () => {
      updateBtn?.click();
    });
    expect(onUpdateEngine).toHaveBeenCalledTimes(1);

    await act(async () => { root.unmount(); });
    container.remove();
  });

  it("highlights the newest commit in a Latest update card and lists additional changes below it", async () => {
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    const mockResult: UpdateCheckResult = {
      message: "Update available",
      repo: {
        has_update: true,
        current_commit: "9999999",
        latest_commit: "aaa1111",
        commits_behind: 1,
        installer_available: true,
        commits: [
          "aaa1111 feat(desktop-ui): new accent highlight card",
          "bbb2222 fix(engine): repair audio probe",
        ],
      },
    };

    await act(async () => {
      root.render(
        <UpdateChangesModal open={true} onClose={vi.fn()} updateResult={mockResult} />
      );
    });

    const dialog = container.querySelector('[role="dialog"]');
    expect(dialog).not.toBeNull();
    const text = dialog?.textContent ?? "";

    expect(text).toContain("Latest update");
    expect(text).toContain("aaa1111");
    expect(text).toContain("new accent highlight card");
    expect(text).toContain("Also included in this update");
    expect(text).toContain("bbb2222");
    expect(text).toContain("repair audio probe");
    expect(text).toContain("Includes 1 additional change since 9999999.");
    expect(text).not.toContain("Show earlier installed history");
    expect(text).not.toContain("Installed");

    await act(async () => { root.unmount(); });
    container.remove();
  });

  it("separates already-installed commits into a collapsed toggle and shows the true commits-behind count", async () => {
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    const mockResult: UpdateCheckResult = {
      message: "Update available",
      repo: {
        has_update: true,
        current_commit: "2222222",
        latest_commit: "1111111",
        // Deliberately stale count from the checker; UI must show the real new-commit count.
        commits_behind: 1,
        installer_available: true,
        commits: [
          "1111111 feat(theme): add accent glow",
          "aaaaaaa fix(ui): repair card spacing",
          "2222222 docs: update readme",
          "3333333 chore: old installed change",
        ],
      },
    };

    await act(async () => {
      root.render(
        <UpdateChangesModal open={true} onClose={vi.fn()} updateResult={mockResult} />
      );
    });

    const dialog = container.querySelector('[role="dialog"]');
    expect(dialog).not.toBeNull();

    expect(dialog?.textContent).toContain("Latest update");
    expect(dialog?.textContent).toContain("1111111");
    expect(dialog?.textContent).toContain("add accent glow");
    expect(dialog?.textContent).toContain("Also included in this update");
    expect(dialog?.textContent).toContain("aaaaaaa");
    expect(dialog?.textContent).toContain("repair card spacing");
    expect(dialog?.textContent).toContain("2 commits behind");

    // Earlier installed commits are collapsed by default and do not clutter the modal.
    expect(dialog?.textContent).not.toContain("update readme");
    expect(dialog?.textContent).not.toContain("old installed change");
    expect(dialog?.textContent).not.toContain("3333333");

    const historyBtn = Array.from(dialog?.querySelectorAll("button") ?? []).find((b) =>
      b.textContent?.includes("Show earlier installed history (2)")
    );
    expect(historyBtn).toBeDefined();
    expect(historyBtn?.getAttribute("aria-expanded")).toBe("false");

    await act(async () => {
      historyBtn?.click();
    });

    expect(historyBtn?.getAttribute("aria-expanded")).toBe("true");
    expect(dialog?.textContent).toContain("update readme");
    expect(dialog?.textContent).toContain("old installed change");
    expect(dialog?.textContent).toContain("3333333");
    expect(dialog?.textContent).toContain("Installed");

    await act(async () => { root.unmount(); });
    container.remove();
  });
});
