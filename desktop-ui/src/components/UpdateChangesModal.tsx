import { useEffect, useRef, useState } from "react";
import { Check, ChevronDown, ExternalLink, GitCommit, Loader2, RefreshCw, Sparkles, X, Zap } from "lucide-react";
import type { UpdateCheckResult } from "../bridge";
import { bridge } from "../bridge";
import {
  isAppUpdateAvailable,
  isEngineUpdateAvailable,
  isFfmpegUpdateAvailable,
} from "./UpdatePromptHeader";

interface UpdateChangesModalProps {
  open: boolean;
  onClose: () => void;
  updateResult: UpdateCheckResult | null;
  installing?: boolean;
  onInstall?: () => void;
  updatingEngine?: boolean;
  onUpdateEngine?: () => void;
  theme?: string;
}

export interface CommitSummary {
  hash?: string;
  scope?: string;
  summary: string;
}

const CONVENTIONAL_SCOPE_LABELS: Record<string, string> = {
  fix: "Fix",
  fixup: "Fix",
  hotfix: "Fix",
  feat: "Feature",
  feature: "Feature",
  ci: "CI",
  docs: "Docs",
  doc: "Docs",
  chore: "Chore",
  refactor: "Refactor",
  perf: "Performance",
  test: "Tests",
  tests: "Tests",
  style: "Style",
  build: "Build",
  release: "Release",
  revert: "Revert",
};

function inferScope(summary: string): string | undefined {
  const lower = summary.toLowerCase();
  if (/\b(fix|fixed|fixes|prevent|prevented|avoid|repair|resolve|resolved|correct|bug)\b/.test(lower)) {
    return "Fix";
  }
  if (/\b(optimi[sz]e|optimi[sz]ed|faster|speed|perf|performance)\b/.test(lower)) {
    return "Performance";
  }
  if (/\b(ci|workflow|workflows|github actions|pipeline|pipelines)\b/.test(lower)) {
    return "CI";
  }
  if (/\b(doc|docs|readme|document|documented|documentation)\b/.test(lower)) {
    return "Docs";
  }
  if (/\b(build|bump|bumped|release|package|packaging)\b/.test(lower)) {
    return "Build";
  }
  if (/\b(refactor|cleanup|clean up|simplify)\b/.test(lower)) {
    return "Refactor";
  }
  if (/\b(add|added|introduce|introduced|support|implement|enable)\b/.test(lower)) {
    return "Feature";
  }
  return undefined;
}

function cleanSummary(message: string): string {
  // Keep the original casing intact so commit text stays verbatim and readable.
  return message.replace(/\s+/g, " ").trim().replace(/[.!?]+$/, "");
}

export function summarizeCommit(line: string): CommitSummary {
  const trimmed = line.replace(/\s+/g, " ").trim();
  let hash: string | undefined;
  let rest = trimmed;

  // Match lines like "4328840 fix(desktop-ui): message" or "4328840 - message"
  const hashMatch = trimmed.match(/^([0-9a-f]{7,40})\s+[-:]?\s*(.+)$/i);
  if (hashMatch) {
    hash = hashMatch[1].slice(0, 7);
    rest = hashMatch[2].trim();
  }

  let scope: string | undefined;
  const conventional = rest.match(/^([a-zA-Z]+)(?:\([^)]+\))?!?:\s*(.+)$/);
  if (conventional) {
    const label = CONVENTIONAL_SCOPE_LABELS[conventional[1].toLowerCase()];
    if (label) {
      scope = label;
      rest = conventional[2];
    }
  }

  const summary = cleanSummary(rest);
  if (!scope) {
    scope = inferScope(summary);
  }

  return { hash, scope, summary };
}

export function UpdateChangesModal({
  open,
  onClose,
  updateResult,
  installing = false,
  onInstall,
  updatingEngine = false,
  onUpdateEngine,
  theme = "dark",
}: UpdateChangesModalProps) {
  const closeButtonRef = useRef<HTMLButtonElement>(null);
  const [remoteCommits, setRemoteCommits] = useState<string[]>([]);
  const [loadingRemote, setLoadingRemote] = useState(false);
  const [showInstalledHistory, setShowInstalledHistory] = useState(false);

  const repo = updateResult?.repo;
  const engine = updateResult?.engine;
  const ffmpeg = updateResult?.ffmpeg;
  const isAppUpdate = isAppUpdateAvailable(repo);
  const hasEngineUpdate = isEngineUpdateAvailable(engine);
  const hasFfmpegUpdate = isFfmpegUpdateAvailable(ffmpeg);
  const hasAnyUpdate = isAppUpdate || hasEngineUpdate || hasFfmpegUpdate;

  const rawCommits = repo?.commits ?? [];
  const meaningfulRaw = rawCommits.filter(
    (c) => !/full changelog/i.test(c) && !c.trim().startsWith("http")
  );

  useEffect(() => {
    if (!open) {
      setShowInstalledHistory(false);
    }
  }, [open]);

  useEffect(() => {
    if (!open) return;
    closeButtonRef.current?.focus();
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [open, onClose]);

  useEffect(() => {
    if (!open) return;
    if (meaningfulRaw.length > 0) return;

    let active = true;
    setLoadingRemote(true);
    fetch("https://api.github.com/repos/jeongchaeul/JaneConverter/commits?per_page=10")
      .then((res) => (res.ok ? res.json() : []))
      .then((data: unknown) => {
        if (!active || !Array.isArray(data)) return;
        const lines = data
          .map((item: { sha?: string; commit?: { message?: string } }) => {
            const hash = item.sha?.slice(0, 7) || "";
            const msg = item.commit?.message?.split("\n")[0]?.trim() || "";
            return hash && msg ? `${hash} ${msg}` : msg;
          })
          .filter(Boolean);
        if (lines.length > 0) {
          setRemoteCommits(lines);
        }
      })
      .catch(() => {})
      .finally(() => {
        if (active) setLoadingRemote(false);
      });

    return () => {
      active = false;
    };
  }, [open, meaningfulRaw.length]);

  if (!open) return null;

  const commits = meaningfulRaw.length > 0 ? meaningfulRaw : remoteCommits;
  const latestRev = repo?.latest_commit?.slice(0, 7) || repo?.latest_version;
  const currentRev = repo?.current_commit?.slice(0, 7) || repo?.current_version;

  const parsedCommits = commits.map(summarizeCommit);
  const currentIdx = currentRev
    ? parsedCommits.findIndex(
        (c) => c.hash && c.hash.toLowerCase().startsWith(currentRev.toLowerCase())
      )
    : -1;
  const splitInstalled = isAppUpdate && currentIdx > 0;
  const newCommits = splitInstalled ? parsedCommits.slice(0, currentIdx) : parsedCommits;
  const earlierCommits = splitInstalled ? parsedCommits.slice(currentIdx) : [];
  const featured = newCommits[0];
  const restNew = newCommits.slice(1);
  const effectiveBehind =
    isAppUpdate && newCommits.length > 0
      ? Math.max(repo?.commits_behind ?? 0, currentIdx > 0 ? newCommits.length : 0)
      : repo?.commits_behind ?? 0;

  return (
    <div
      className="fixed inset-0 z-50 grid place-items-center bg-black/75 p-5 backdrop-blur-md animate-in fade-in duration-200"
      role="presentation"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <section
        className="panel relative w-full max-w-lg p-6 shadow-2xl shadow-black/70 animate-in zoom-in-95 duration-200 border"
        style={{
          backgroundColor: theme === "light" ? "#ffffff" : "#0c0a15",
          borderColor: "var(--accent-glow, rgba(197, 43, 104, 0.3))",
          boxShadow: "0 0 35px var(--accent-subtle, rgba(197, 43, 104, 0.15))",
        }}
        role="dialog"
        aria-modal="true"
        aria-labelledby="update-modal-title"
      >
        <button
          ref={closeButtonRef}
          type="button"
          onClick={onClose}
          className="absolute right-4 top-4 grid size-8 place-items-center rounded-lg text-zinc-500 hover:bg-white/[0.06] hover:text-zinc-200 transition-colors"
          aria-label="Close update changes window"
        >
          <X className="size-4" />
        </button>

        <div className="flex items-center gap-2">
          <Sparkles className="size-4" style={{ color: "var(--accent-color, #c52b68)" }} />
          <span className="mono-label">
            {isAppUpdate
              ? "Push updates & changes"
              : hasAnyUpdate
                ? "Component updates available"
                : "Changelog & build history"}
          </span>
        </div>

        <h2 id="update-modal-title" className="mt-2 text-xl font-semibold text-white">
          {hasAnyUpdate ? "JaneConverter Update" : "JaneConverter Changelog"}
        </h2>

        {/* Version progression pill or Up-to-date badge */}
        {isAppUpdate ? (
          <div className="mt-3 flex flex-wrap items-center gap-2 text-xs text-zinc-300">
            <span className="inline-flex items-center gap-1.5 rounded-md border border-white/[0.10] bg-white/[0.04] px-2.5 py-1 font-mono text-zinc-300">
              <span className="text-zinc-500">Current:</span> {currentRev || "installed"}
            </span>
            <span className="text-zinc-500">→</span>
            <span
              className="inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1 font-mono font-medium"
              style={{
                borderColor: "var(--accent-glow, rgba(197, 43, 104, 0.4))",
                backgroundColor: "var(--accent-subtle, rgba(197, 43, 104, 0.15))",
                color: "var(--accent-color, #c52b68)",
              }}
            >
              <span className="text-zinc-400">Latest:</span> {latestRev || "new build"}
            </span>
            {effectiveBehind > 0 ? (
              <span className="rounded-md border border-white/[0.08] bg-white/[0.03] px-2 py-1 text-[11px] text-zinc-400">
                {effectiveBehind} {effectiveBehind === 1 ? "commit" : "commits"} behind
              </span>
            ) : null}
          </div>
        ) : hasAnyUpdate ? (
          <div className="mt-3 flex flex-wrap items-center gap-2 text-xs">
            <span className="inline-flex items-center gap-1.5 rounded-md border border-emerald-500/30 bg-emerald-500/10 px-2.5 py-1 font-mono text-emerald-300 font-medium">
              <Check className="size-3.5 text-emerald-400" />
              <span>App up to date</span>
              <span className="text-emerald-400/60">•</span>
              <span>{currentRev ? `build ${currentRev}` : (repo?.current_version ? `v${repo.current_version}` : "latest build")}</span>
            </span>
            {hasEngineUpdate && (
              <span
                className="inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1 font-mono font-medium"
                style={{
                  borderColor: "var(--accent-glow, rgba(197, 43, 104, 0.4))",
                  backgroundColor: "var(--accent-subtle, rgba(197, 43, 104, 0.15))",
                  color: "var(--accent-color, #c52b68)",
                }}
              >
                yt-dlp: v{engine?.current_version || "bundled"} → v{engine?.latest_version}
              </span>
            )}
            {hasFfmpegUpdate && (
              <span className="inline-flex items-center gap-1.5 rounded-md border border-cyan-400/30 bg-cyan-400/10 px-2.5 py-1 font-mono font-medium text-cyan-200">
                FFmpeg: v{ffmpeg?.current_version || "installed"} → v{ffmpeg?.latest_version}
              </span>
            )}
          </div>
        ) : (
          <div className="mt-3 flex flex-wrap items-center gap-2 text-xs">
            <span className="inline-flex items-center gap-1.5 rounded-md border border-emerald-500/30 bg-emerald-500/10 px-2.5 py-1 font-mono text-emerald-300 font-medium">
              <Check className="size-3.5 text-emerald-400" />
              <span>Up to date</span>
              <span className="text-emerald-400/60">•</span>
              <span>{currentRev ? `build ${currentRev}` : (repo?.current_version ? `v${repo.current_version}` : "latest build")}</span>
            </span>
          </div>
        )}

        {/* Changes list / Commit history */}
        <div className="mt-4">
          <div className="text-xs font-medium uppercase tracking-wider text-zinc-400 mb-2">
            {isAppUpdate ? "Summary of Changes" : "Recent Build Changes"}
          </div>
          <div className="max-h-64 overflow-y-auto space-y-2 pr-0.5">
            {loadingRemote && commits.length === 0 ? (
              <div className="rounded-xl border border-white/[0.08] bg-white/[0.02] p-3">
                <div className="flex items-center gap-2 text-xs text-zinc-400 py-3 justify-center">
                  <Loader2 className="size-3.5 animate-spin text-zinc-400" />
                  <span>Fetching recent changelog...</span>
                </div>
              </div>
            ) : featured ? (
              <>
                {/* Featured latest update card */}
                <div
                  className="rounded-xl border p-3.5"
                  style={{
                    borderColor: "var(--accent-glow, rgba(197, 43, 104, 0.4))",
                    backgroundColor: "var(--accent-subtle, rgba(197, 43, 104, 0.12))",
                  }}
                >
                  <div className="flex flex-wrap items-center gap-2">
                    <span
                      className="inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wider text-white"
                      style={{ backgroundColor: "var(--accent-color, #c52b68)" }}
                    >
                      {isAppUpdate ? (
                        <Sparkles className="size-2.5" />
                      ) : (
                        <Check className="size-2.5" />
                      )}
                      <span>{isAppUpdate ? "Latest update" : "Installed build"}</span>
                    </span>
                    {featured.scope ? (
                      <span className="rounded-md border border-white/[0.12] bg-white/[0.06] px-1.5 py-0.5 text-[10px] font-medium uppercase tracking-wide text-zinc-200">
                        {featured.scope}
                      </span>
                    ) : null}
                    {featured.hash ? (
                      <span className="ml-auto font-mono text-[11px] font-semibold text-zinc-200 bg-white/[0.08] px-1.5 py-0.5 rounded">
                        {featured.hash}
                      </span>
                    ) : null}
                  </div>
                  <div className="mt-2.5 flex items-start gap-2 text-sm font-medium text-white leading-snug">
                    <GitCommit
                      className="size-4 shrink-0 mt-0.5"
                      style={{ color: "var(--accent-color, #c52b68)" }}
                    />
                    <span>{featured.summary}</span>
                  </div>
                  {isAppUpdate ? (
                    <p className="mt-2 pl-6 text-xs text-zinc-400 leading-relaxed">
                      {restNew.length > 0
                        ? `Includes ${restNew.length} additional ${restNew.length === 1 ? "change" : "changes"} since ${currentRev || "your installed build"}.`
                        : "This is the only change included in this update."}
                    </p>
                  ) : null}
                </div>

                {/* Additional new commits in this update */}
                {restNew.length > 0 && (
                  <div className="rounded-xl border border-white/[0.08] bg-white/[0.02] p-3">
                    <div className="mb-2 text-[11px] font-medium uppercase tracking-wider text-zinc-500">
                      {isAppUpdate ? "Also included in this update" : "Previous builds"}
                    </div>
                    <div className="space-y-1.5">
                      {restNew.map((commit, idx) => (
                        <div
                          key={idx}
                          className="flex items-start gap-2.5 text-xs leading-relaxed text-zinc-300"
                        >
                          <GitCommit className="size-3.5 shrink-0 mt-0.5 text-zinc-500" />
                          <div className="min-w-0 flex-1">
                            {commit.hash && (
                              <span className="mr-2 font-mono text-[11px] font-semibold text-zinc-400 bg-white/[0.06] px-1.5 py-0.5 rounded">
                                {commit.hash}
                              </span>
                            )}
                            {commit.scope && (
                              <span className="mr-1.5 text-[10px] font-medium uppercase tracking-wide text-zinc-500">
                                {commit.scope}
                              </span>
                            )}
                            <span>{commit.summary}</span>
                          </div>
                        </div>
                      ))}
                    </div>
                  </div>
                )}

                {/* Already-installed commits on this machine */}
                {isAppUpdate && earlierCommits.length > 0 && (
                  <div className="rounded-xl border border-white/[0.06] bg-white/[0.015] p-2">
                    <button
                      type="button"
                      aria-expanded={showInstalledHistory}
                      onClick={() => setShowInstalledHistory((v) => !v)}
                      className="flex w-full items-center justify-between gap-2 rounded-lg px-1.5 py-1 text-[11px] font-medium text-zinc-400 hover:text-zinc-200 transition-colors"
                    >
                      <span>Show earlier installed history ({earlierCommits.length})</span>
                      <ChevronDown
                        className={`size-3.5 transition-transform ${showInstalledHistory ? "rotate-180" : ""}`}
                      />
                    </button>
                    {showInstalledHistory && (
                      <div className="mt-1.5 space-y-1.5 border-t border-white/[0.06] pt-2">
                        {earlierCommits.map((commit, idx) => {
                          const isInstalled = Boolean(
                            commit.hash &&
                              currentRev &&
                              commit.hash.toLowerCase().startsWith(currentRev.toLowerCase())
                          );
                          return (
                            <div
                              key={idx}
                              className="flex items-start gap-2.5 text-xs leading-relaxed text-zinc-400 opacity-60"
                            >
                              <Check className="size-3.5 shrink-0 mt-0.5 text-zinc-500" />
                              <div className="min-w-0 flex-1">
                                {commit.hash && (
                                  <span className="mr-2 font-mono text-[11px] font-semibold text-zinc-500 bg-white/[0.06] px-1.5 py-0.5 rounded">
                                    {commit.hash}
                                  </span>
                                )}
                                <span>{commit.summary}</span>
                                {isInstalled && (
                                  <span className="ml-2 rounded border border-emerald-500/30 bg-emerald-500/10 px-1.5 py-0.5 text-[10px] font-medium text-emerald-300">
                                    Installed
                                  </span>
                                )}
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    )}
                  </div>
                )}
              </>
            ) : (
              <div className="rounded-xl border border-white/[0.08] bg-white/[0.02] p-3">
                {repo?.notes && !/^\s*(?:\*\*)?full changelog/i.test(repo.notes) ? (
                  <div className="whitespace-pre-wrap text-xs text-zinc-300 font-sans leading-relaxed">
                    {repo.notes}
                  </div>
                ) : (
                  <div className="space-y-2 py-1 text-xs text-zinc-400 leading-relaxed">
                    <p>
                      This release contains the latest media conversion fixes, extractor engine updates, and stability improvements.
                    </p>
                    {repo?.release_url ? (
                      <button
                        type="button"
                        onClick={() => {
                          if (repo.release_url) void bridge.openUrl(repo.release_url);
                        }}
                        className="inline-flex items-center gap-1.5 text-xs text-zinc-300 hover:text-white underline underline-offset-2"
                      >
                        <span>View full release notes on GitHub</span>
                        <ExternalLink className="size-3" />
                      </button>
                    ) : null}
                  </div>
                )}
              </div>
            )}
          </div>
        </div>

        {/* Engine update notice if yt-dlp was also updated */}
        {hasEngineUpdate && (
          <div className="mt-3 flex items-center justify-between gap-2 rounded-xl border border-emerald-400/25 bg-emerald-400/10 px-3 py-2 text-xs text-emerald-200">
            <div className="flex items-center gap-2">
              <Zap className="size-3.5 shrink-0 text-emerald-400" />
              <span>
                Extractor engine upgrade ready: <strong>v{engine?.current_version}</strong> → <strong>v{engine?.latest_version}</strong>
              </span>
            </div>
            {isAppUpdate && onUpdateEngine && (
              <button
                type="button"
                disabled={updatingEngine}
                onClick={onUpdateEngine}
                className="inline-flex items-center gap-1 rounded-md border border-emerald-400/40 bg-emerald-500/20 px-2 py-1 text-[11px] font-medium text-emerald-100 hover:bg-emerald-500/30 disabled:opacity-50"
              >
                <RefreshCw className={`size-3 ${updatingEngine ? "animate-spin" : ""}`} />
                <span>{updatingEngine ? "Updating..." : "Update yt-dlp"}</span>
              </button>
            )}
          </div>
        )}

        {/* FFmpeg transcoder update notice if FFmpeg has an update */}
        {hasFfmpegUpdate && (
          <div className="mt-3 flex items-center justify-between gap-2 rounded-xl border border-cyan-400/25 bg-cyan-400/10 px-3 py-2 text-xs text-cyan-200">
            <div className="flex items-center gap-2">
              <Sparkles className="size-3.5 shrink-0 text-cyan-400" />
              <span>
                FFmpeg transcoder update available: <strong>v{ffmpeg?.current_version}</strong> → <strong>v{ffmpeg?.latest_version}</strong>
              </span>
            </div>
            {ffmpeg?.release_url ? (
              <button
                type="button"
                onClick={() => {
                  if (ffmpeg?.release_url) void bridge.openUrl(ffmpeg.release_url);
                }}
                className="inline-flex items-center gap-1 text-[11px] text-cyan-300 hover:text-white underline underline-offset-2"
              >
                <span>Release</span>
                <ExternalLink className="size-3" />
              </button>
            ) : null}
          </div>
        )}

        {/* Modal actions */}
        <div className="mt-6 flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-white/[0.06]">
          <div className="flex items-center gap-2">
            {isAppUpdate && repo?.installer_available && onInstall ? (
              <button
                type="button"
                disabled={installing}
                onClick={onInstall}
                className="primary-button flex items-center gap-2 px-3.5 py-2 text-xs disabled:cursor-wait disabled:opacity-60"
              >
                <RefreshCw className={`size-3.5 ${installing ? "animate-spin" : ""}`} />
                <span>{installing ? "Installing update..." : "Update now"}</span>
              </button>
            ) : null}

            {!isAppUpdate && hasEngineUpdate && onUpdateEngine ? (
              <button
                type="button"
                disabled={updatingEngine}
                onClick={onUpdateEngine}
                className="primary-button flex items-center gap-2 px-3.5 py-2 text-xs disabled:cursor-wait disabled:opacity-60"
              >
                <RefreshCw className={`size-3.5 ${updatingEngine ? "animate-spin" : ""}`} />
                <span>{updatingEngine ? "Updating yt-dlp..." : "Update yt-dlp"}</span>
              </button>
            ) : null}

            {repo?.release_url && (
              <button
                type="button"
                onClick={() => void bridge.openUrl(repo.release_url || "")}
                className="subtle-button flex items-center gap-2 px-3.5 py-2 text-xs"
              >
                <ExternalLink className="size-3.5" />
                <span>Open release notes</span>
              </button>
            )}
          </div>

          <button
            type="button"
            onClick={onClose}
            className="subtle-button px-4 py-2 text-xs"
          >
            Close
          </button>
        </div>
      </section>
    </div>
  );
}
