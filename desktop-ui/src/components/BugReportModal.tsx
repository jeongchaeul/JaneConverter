import { useEffect, useMemo, useRef, useState } from "react";
import {
  AlertCircle,
  Bug,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  ExternalLink,
  Loader2,
  Paperclip,
  Send,
  X,
} from "lucide-react";
import {
  bridge,
  type BugReportAttachmentInfo,
  type BugReportCategory,
  type BugReportDiagnostics,
  type BugReportReceipt,
} from "../bridge";
import { formatBytes } from "../options";

export interface BugReportDraft {
  category?: BugReportCategory;
  title?: string;
  description?: string;
  errorContext?: string;
}

interface BugReportModalProps {
  open: boolean;
  onClose: () => void;
  draft?: BugReportDraft | null;
  recentLogs: string[];
  theme?: string;
  onStatus?: (message: string) => void;
}

const CATEGORIES: Array<{ id: BugReportCategory; label: string }> = [
  { id: "converter", label: "Converter / Extractor" },
  { id: "capturer", label: "Media Capturer" },
  { id: "daw", label: "DAW Tools" },
  { id: "renderware", label: "RenderWare 3D" },
  { id: "ui", label: "UI / Crash" },
  { id: "other", label: "Other" },
];

const MAX_ATTACHMENTS = 5;
const MAX_TOTAL_BYTES = 8 * 1024 * 1024;

function buildDiagnosticsText(
  diag: BugReportDiagnostics | null,
  errorContext: string | undefined,
  recentLogs: string[],
): string {
  const sections: string[] = [];
  if (diag) {
    sections.push(
      `[Runtime]\nversion=${diag.appVersion}\ncommit=${diag.buildCommit}\nplatform=${diag.platform}\npackaged=${diag.packaged}`,
    );
    if (diag.selfCheckReport.trim()) {
      sections.push(`[Self-check]\n${diag.selfCheckReport.trim()}`);
    }
  }
  if (errorContext?.trim()) {
    sections.push(`[Error context]\n${errorContext.trim()}`);
  }
  if (recentLogs.length > 0) {
    sections.push(`[Recent console logs]\n${recentLogs.slice(-60).join("\n")}`);
  }
  if (diag?.nativeLogTail?.trim()) {
    sections.push(`[Native log tail]\n${diag.nativeLogTail.trim()}`);
  }
  return sections.join("\n\n");
}

export function BugReportModal({
  open,
  onClose,
  draft,
  recentLogs,
  theme = "dark",
  onStatus,
}: BugReportModalProps) {
  const closeButtonRef = useRef<HTMLButtonElement>(null);
  const [category, setCategory] = useState<BugReportCategory>("converter");
  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [reporter, setReporter] = useState("");
  const [attachments, setAttachments] = useState<BugReportAttachmentInfo[]>([]);
  const [includeDiagnostics, setIncludeDiagnostics] = useState(true);
  const [showPreview, setShowPreview] = useState(false);
  const [diagnostics, setDiagnostics] = useState<BugReportDiagnostics | null>(null);
  const [loadingDiagnostics, setLoadingDiagnostics] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [receipt, setReceipt] = useState<BugReportReceipt | null>(null);

  useEffect(() => {
    if (!open) return;
    setCategory(draft?.category ?? "converter");
    setTitle(draft?.title ?? "");
    setDescription(draft?.description ?? "");
    setReporter("");
    setAttachments([]);
    setIncludeDiagnostics(true);
    setShowPreview(false);
    setError(null);
    setReceipt(null);
    closeButtonRef.current?.focus();

    let active = true;
    setLoadingDiagnostics(true);
    void bridge
      .collectBugReportDiagnostics()
      .then((next) => {
        if (active) setDiagnostics(next);
      })
      .catch(() => {
        // Diagnostics remain optional if the runtime cannot collect them.
      })
      .finally(() => {
        if (active) setLoadingDiagnostics(false);
      });

    return () => {
      active = false;
    };
  }, [open, draft]);

  useEffect(() => {
    if (!open) return;
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !submitting) {
        onClose();
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [open, submitting, onClose]);

  const diagnosticsPreview = useMemo(
    () => buildDiagnosticsText(diagnostics, draft?.errorContext, recentLogs),
    [diagnostics, draft?.errorContext, recentLogs],
  );

  const totalAttachmentBytes = useMemo(
    () => attachments.reduce((sum, item) => sum + item.sizeBytes, 0),
    [attachments],
  );

  if (!open) return null;

  async function handleAddAttachments() {
    setError(null);
    try {
      const picked = await bridge.chooseBugReportAttachments();
      if (!picked.length) return;
      setAttachments((current) => {
        const seen = new Set(current.map((item) => item.path));
        const merged = [...current];
        for (const item of picked) {
          if (merged.length >= MAX_ATTACHMENTS) break;
          if (!seen.has(item.path)) {
            seen.add(item.path);
            merged.push(item);
          }
        }
        return merged;
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  function removeAttachment(path: string) {
    setAttachments((current) => current.filter((item) => item.path !== path));
  }

  async function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    if (submitting) return;
    const trimmedTitle = title.trim();
    const trimmedDescription = description.trim();
    if (trimmedTitle.length < 3) {
      setError("Please add a short summary (at least 3 characters).");
      return;
    }
    if (trimmedDescription.length < 5) {
      setError("Please describe what happened (at least 5 characters).");
      return;
    }
    if (totalAttachmentBytes > MAX_TOTAL_BYTES) {
      setError("Total attachment size exceeds the 8 MB limit. Remove a file and try again.");
      return;
    }

    setError(null);
    setSubmitting(true);
    try {
      const result = await bridge.submitBugReport({
        title: trimmedTitle,
        category,
        description: trimmedDescription,
        reporter: reporter.trim() || undefined,
        diagnostics: includeDiagnostics && diagnosticsPreview ? diagnosticsPreview : undefined,
        attachmentPaths: attachments.map((item) => item.path),
      });
      setReceipt(result);
      onStatus?.(`Bug report submitted (${result.reportId}).`);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div
      className="fixed inset-0 z-50 grid place-items-center bg-black/75 p-5 backdrop-blur-md"
      role="presentation"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget && !submitting) onClose();
      }}
    >
      <section
        className="panel relative flex max-h-[90vh] w-full max-w-xl flex-col overflow-hidden border p-6 shadow-2xl shadow-black/70"
        style={{
          backgroundColor: theme === "light" ? "#ffffff" : "#0c0a15",
          borderColor: "var(--accent-glow, rgba(197, 43, 104, 0.3))",
          boxShadow: "0 0 35px var(--accent-subtle, rgba(197, 43, 104, 0.15))",
        }}
        role="dialog"
        aria-modal="true"
        aria-labelledby="bug-report-title"
      >
        <button
          ref={closeButtonRef}
          type="button"
          disabled={submitting}
          onClick={onClose}
          className="absolute right-4 top-4 grid size-8 place-items-center rounded-lg text-zinc-500 hover:bg-white/[0.06] hover:text-zinc-200 disabled:opacity-40"
          aria-label="Close bug report"
        >
          <X className="size-4" />
        </button>

        <div className="flex items-center gap-2 text-zinc-300">
          <Bug className="size-4" style={{ color: "var(--accent-color, #d75b88)" }} />
          <span className="mono-label">Bug report</span>
        </div>

        {receipt ? (
          <div className="mt-4 space-y-4">
            <div className="flex items-start gap-3 rounded-xl border border-emerald-500/25 bg-emerald-500/[0.06] p-4">
              <CheckCircle2 className="mt-0.5 size-5 shrink-0 text-emerald-400" />
              <div className="min-w-0">
                <h2 id="bug-report-title" className="text-lg font-semibold text-white">
                  Report sent
                </h2>
                <p className="mt-1 text-xs leading-relaxed text-zinc-300">
                  Thanks! Your report was filed directly with JaneConverter.
                </p>
                <div className="mt-3 flex flex-wrap items-center gap-2 font-mono text-xs">
                  <span className="rounded-md border border-white/[0.10] bg-white/[0.05] px-2 py-1 text-zinc-200">
                    {receipt.reportId}
                  </span>
                  {receipt.issueNumber > 0 && (
                    <span className="rounded-md border border-emerald-500/25 bg-emerald-500/10 px-2 py-1 text-emerald-300">
                      Issue #{receipt.issueNumber}
                    </span>
                  )}
                </div>
              </div>
            </div>
            <div className="flex items-center justify-end gap-2">
              {receipt.issueUrl && (
                <button
                  type="button"
                  onClick={() => void bridge.openUrl(receipt.issueUrl)}
                  className="subtle-button flex items-center gap-1.5 px-3 py-2 text-xs"
                >
                  <ExternalLink className="size-3.5" /> Open issue
                </button>
              )}
              <button type="button" onClick={onClose} className="primary-button px-4 py-2 text-xs">
                Done
              </button>
            </div>
          </div>
        ) : (
          <form onSubmit={(e) => void handleSubmit(e)} className="mt-2 flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto pr-1">
            <div>
              <h2 id="bug-report-title" className="text-xl font-semibold text-white">
                Report a bug
              </h2>
              <p className="mt-1 text-xs text-zinc-400">
                No account or login needed. Submit directly and it lands straight in the issue tracker.
              </p>
            </div>

            {/* Category pills */}
            <div>
              <label className="mono-label block">Area</label>
              <div className="mt-2 flex flex-wrap gap-1.5" role="group" aria-label="Bug category">
                {CATEGORIES.map((item) => {
                  const selected = category === item.id;
                  return (
                    <button
                      key={item.id}
                      type="button"
                      aria-pressed={selected}
                      onClick={() => setCategory(item.id)}
                      className={`rounded-lg px-2.5 py-1.5 text-xs font-medium transition-all ${
                        selected
                          ? "bg-[var(--accent-color,#c52b68)] text-white ring-1 ring-white/20"
                          : "subtle-button text-zinc-300 hover:text-white"
                      }`}
                    >
                      {item.label}
                    </button>
                  );
                })}
              </div>
            </div>

            {/* Summary */}
            <div>
              <label htmlFor="bug-report-summary" className="mono-label block">
                Summary
              </label>
              <input
                id="bug-report-summary"
                type="text"
                maxLength={140}
                value={title}
                onChange={(e) => setTitle(e.target.value)}
                placeholder="Short headline of what went wrong"
                className="field mt-1.5 w-full px-3 py-2 text-sm text-white placeholder:text-zinc-600"
              />
            </div>

            {/* Description */}
            <div>
              <label htmlFor="bug-report-description" className="mono-label block">
                What happened
              </label>
              <textarea
                id="bug-report-description"
                rows={4}
                maxLength={8000}
                value={description}
                onChange={(e) => setDescription(e.target.value)}
                placeholder="What were you doing, what did you expect, and what happened instead?"
                className="field mt-1.5 w-full resize-y px-3 py-2 text-sm leading-relaxed text-white placeholder:text-zinc-600"
              />
            </div>

            {/* Optional reporter name */}
            <div>
              <label htmlFor="bug-report-name" className="mono-label block">
                Display name <span className="font-normal text-zinc-500">(optional)</span>
              </label>
              <input
                id="bug-report-name"
                type="text"
                maxLength={60}
                value={reporter}
                onChange={(e) => setReporter(e.target.value)}
                placeholder="Anonymous"
                className="field mt-1.5 w-full px-3 py-2 text-sm text-white placeholder:text-zinc-600"
              />
            </div>

            {/* Attachments */}
            <div>
              <div className="flex items-center justify-between gap-2">
                <span className="mono-label">Attachments</span>
                <button
                  type="button"
                  disabled={attachments.length >= MAX_ATTACHMENTS || submitting}
                  onClick={() => void handleAddAttachments()}
                  className="subtle-button flex items-center gap-1.5 px-2.5 py-1 text-xs disabled:opacity-40"
                >
                  <Paperclip className="size-3.5" /> Add files
                </button>
              </div>
              {attachments.length > 0 && (
                <div className="mt-2 flex flex-wrap gap-1.5">
                  {attachments.map((item) => (
                    <span
                      key={item.path}
                      className="inline-flex items-center gap-1.5 rounded-lg border border-white/[0.09] bg-white/[0.04] px-2 py-1 text-[11px] text-zinc-200"
                    >
                      <span className="max-w-[180px] truncate">{item.name}</span>
                      <span className="font-mono text-[10px] text-zinc-500">
                        {formatBytes(item.sizeBytes)}
                      </span>
                      <button
                        type="button"
                        onClick={() => removeAttachment(item.path)}
                        aria-label={`Remove ${item.name}`}
                        className="text-zinc-500 hover:text-zinc-200"
                      >
                        <X className="size-3" />
                      </button>
                    </span>
                  ))}
                </div>
              )}
              <p className="mt-1.5 text-[11px] text-zinc-500">
                Up to 5 files, 8 MB total (PNG, JPG, WebP, GIF, TXT, LOG, JSON, MD).
                {attachments.length > 0 && ` Currently ${formatBytes(totalAttachmentBytes)}.`}
              </p>
            </div>

            {/* Diagnostics */}
            <div className="rounded-xl border border-white/[0.07] bg-white/[0.025] p-3">
              <div className="flex items-center justify-between gap-2">
                <label className="flex cursor-pointer items-center gap-2 text-xs text-zinc-200">
                  <input
                    type="checkbox"
                    checked={includeDiagnostics}
                    onChange={(e) => setIncludeDiagnostics(e.target.checked)}
                    className="size-3.5 rounded accent-[var(--accent-color,#c52b68)]"
                  />
                  <span>Include system &amp; redacted log diagnostics</span>
                </label>
                <button
                  type="button"
                  onClick={() => setShowPreview((v) => !v)}
                  className="flex items-center gap-1 text-[11px] text-zinc-400 hover:text-zinc-200"
                >
                  {showPreview ? <ChevronUp className="size-3.5" /> : <ChevronDown className="size-3.5" />}
                  {showPreview ? "Hide preview" : "Preview"}
                </button>
              </div>
              <p className="mt-1 pl-5 text-[11px] text-zinc-500">
                OS usernames and sensitive URL tokens are masked before sending.
                {loadingDiagnostics && " Gathering runtime info..."}
              </p>
              {showPreview && (
                <pre className="mt-2 max-h-40 overflow-auto rounded-lg border border-white/[0.06] bg-[#06050c] p-2.5 font-mono text-[10px] leading-relaxed text-zinc-300">
                  {diagnosticsPreview || "No diagnostic details collected."}
                </pre>
              )}
            </div>

            {error && (
              <div
                role="alert"
                className="flex items-start gap-2 rounded-xl border border-rose-500/30 bg-rose-500/10 p-3 text-xs text-rose-200"
              >
                <AlertCircle className="mt-0.5 size-4 shrink-0 text-rose-400" />
                <span>{error}</span>
              </div>
            )}

            <div className="flex items-center justify-end gap-2 pt-1">
              <button
                type="button"
                disabled={submitting}
                onClick={onClose}
                className="subtle-button px-3 py-2 text-xs disabled:opacity-40"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={submitting}
                className="primary-button flex items-center gap-1.5 px-4 py-2 text-xs disabled:cursor-wait disabled:opacity-60"
              >
                {submitting ? (
                  <>
                    <Loader2 className="size-3.5 animate-spin" /> Sending...
                  </>
                ) : (
                  <>
                    <Send className="size-3.5" /> Submit report
                  </>
                )}
              </button>
            </div>
          </form>
        )}
      </section>
    </div>
  );
}
