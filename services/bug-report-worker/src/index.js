const CATEGORY_LABELS = {
  converter: "Converter / Extractor",
  capturer: "Media Capturer",
  daw: "DAW Tools",
  renderware: "RenderWare 3D",
  ui: "UI / Crash",
  other: "Other",
};

const ALLOWED_EXTENSIONS = new Set([
  ".png",
  ".jpg",
  ".jpeg",
  ".webp",
  ".gif",
  ".txt",
  ".log",
  ".json",
  ".md",
]);

const IMAGE_EXTENSIONS = new Set([".png", ".jpg", ".jpeg", ".webp", ".gif"]);

const MAX_ATTACHMENTS = 5;
const MAX_FILE_BYTES = 3 * 1024 * 1024;
const MAX_TOTAL_BYTES = 8 * 1024 * 1024;
const MAX_DIAGNOSTICS_CHARS = 100_000;
const RATE_LIMIT_MAX = 5;
const RATE_LIMIT_WINDOW_MS = 10 * 60 * 1000;

const rateLimitStore = new Map();

function jsonResponse(status, body) {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      "Cache-Control": "no-store",
    },
  });
}

export function sanitizeFilename(rawName) {
  const base = String(rawName || "attachment.bin")
    .split(/[\\/]/)
    .pop() || "attachment.bin";
  const cleaned = base
    .replace(/[^a-zA-Z0-9._-]+/g, "_")
    .replace(/^_+|_+$/g, "")
    .slice(0, 80);
  return cleaned || "attachment.bin";
}

export function getExtension(filename) {
  const lower = String(filename || "").toLowerCase();
  const dot = lower.lastIndexOf(".");
  return dot >= 0 ? lower.slice(dot) : "";
}

export function checkRateLimit(key, now = Date.now(), store = rateLimitStore) {
  const bucketKey = String(key || "unknown");
  const cutoff = now - RATE_LIMIT_WINDOW_MS;
  const existing = store.get(bucketKey) || [];
  const recent = existing.filter((ts) => ts > cutoff);
  if (recent.length >= RATE_LIMIT_MAX) {
    store.set(bucketKey, recent);
    const oldest = recent[0];
    const retryAfterSec = Math.max(1, Math.ceil((oldest + RATE_LIMIT_WINDOW_MS - now) / 1000));
    return { allowed: false, retryAfterSec, remaining: 0 };
  }
  recent.push(now);
  store.set(bucketKey, recent);
  if (store.size > 1000) {
    for (const [k, timestamps] of store.entries()) {
      const alive = timestamps.filter((ts) => ts > cutoff);
      if (alive.length === 0) store.delete(k);
      else store.set(k, alive);
    }
  }
  return { allowed: true, retryAfterSec: 0, remaining: Math.max(0, RATE_LIMIT_MAX - recent.length) };
}

export function validateReportFields(fields) {
  const errors = [];
  const title = String(fields.title || "").trim();
  const category = String(fields.category || "").trim().toLowerCase();
  const description = String(fields.description || "").trim();
  const rawReporter = String(fields.reporter || "").trim();
  const reporter = (rawReporter || "Anonymous").slice(0, 60);
  const appVersion = String(fields.appVersion || "").trim().slice(0, 64);
  const buildCommit = String(fields.buildCommit || "").trim().slice(0, 64);
  const platform = String(fields.platform || "").trim().slice(0, 64);
  const diagnostics = String(fields.diagnostics || "").trim();

  if (title.length < 3 || title.length > 140) {
    errors.push("Title must be between 3 and 140 characters.");
  }
  if (!Object.prototype.hasOwnProperty.call(CATEGORY_LABELS, category)) {
    errors.push("Invalid category.");
  }
  if (description.length < 5 || description.length > 8000) {
    errors.push("Description must be between 5 and 8000 characters.");
  }
  if (diagnostics.length > MAX_DIAGNOSTICS_CHARS) {
    errors.push("Diagnostics payload exceeds the 100 KB limit.");
  }

  return {
    ok: errors.length === 0,
    errors,
    data: {
      title,
      category,
      categoryLabel: CATEGORY_LABELS[category] || "Other",
      description,
      reporter,
      appVersion: appVersion || "unknown",
      buildCommit: buildCommit || "unknown",
      platform: platform || "unknown",
      diagnostics,
    },
  };
}

export function validateAttachments(files) {
  if (!files || files.length === 0) {
    return { ok: true, errors: [], files: [] };
  }
  const errors = [];
  if (files.length > MAX_ATTACHMENTS) {
    errors.push(`Too many attachments (maximum ${MAX_ATTACHMENTS}).`);
    return { ok: false, errors, files: [] };
  }
  let total = 0;
  for (const file of files) {
    const safeName = sanitizeFilename(file.name);
    const ext = getExtension(safeName);
    if (!ALLOWED_EXTENSIONS.has(ext)) {
      errors.push(`Unsupported attachment type: ${safeName}`);
      continue;
    }
    const size = typeof file.size === "number" ? file.size : 0;
    if (size > MAX_FILE_BYTES) {
      errors.push(`Attachment exceeds 3 MB limit: ${safeName}`);
      continue;
    }
    total += size;
  }
  if (total > MAX_TOTAL_BYTES) {
    errors.push("Total attachment size exceeds 8 MB.");
  }
  return { ok: errors.length === 0, errors, files };
}

export function arrayBufferToBase64(buffer) {
  const bytes = new Uint8Array(buffer);
  const chunkSize = 8192;
  let binary = "";
  for (let i = 0; i < bytes.length; i += chunkSize) {
    const slice = bytes.subarray(i, i + chunkSize);
    binary += String.fromCharCode(...slice);
  }
  return btoa(binary);
}

export function generateReportId(now = new Date()) {
  const y = String(now.getUTCFullYear());
  const m = String(now.getUTCMonth() + 1).padStart(2, "0");
  const d = String(now.getUTCDate()).padStart(2, "0");
  const bytes = new Uint8Array(2);
  crypto.getRandomValues(bytes);
  const suffix = Array.from(bytes, (b) => b.toString(16).padStart(2, "0"))
    .join("")
    .toUpperCase();
  return `JC-${y}${m}${d}-${suffix}`;
}

export function escapeTripleBackticks(text) {
  return String(text || "").replace(/```/g, "`\u200b``");
}

export function buildIssueMarkdown({
  reportId,
  reporter,
  categoryLabel,
  appVersion,
  buildCommit,
  platform,
  description,
  attachments = [],
  diagnostics = "",
}) {
  const shortCommit = buildCommit && buildCommit !== "unknown" ? buildCommit.slice(0, 7) : "unknown";
  const lines = [
    "| Field | Value |",
    "| --- | --- |",
    `| **Report ID** | \`${reportId}\` |`,
    `| **Reported by** | ${reporter} |`,
    `| **Category** | ${categoryLabel} |`,
    `| **Version** | \`${appVersion}\` (\`${shortCommit}\`) |`,
    `| **Platform** | \`${platform}\` |`,
    "",
    "### Description",
    description,
  ];

  if (attachments.length > 0) {
    lines.push("", "### Attachments");
    for (const att of attachments) {
      const ext = getExtension(att.name);
      if (IMAGE_EXTENSIONS.has(ext)) {
        lines.push(`![${att.name}](${att.url})`);
      } else {
        lines.push(`- [${att.name}](${att.url})`);
      }
    }
  }

  if (diagnostics) {
    lines.push(
      "",
      "<details>",
      "<summary>System & Log Diagnostics</summary>",
      "",
      "```text",
      escapeTripleBackticks(diagnostics),
      "```",
      "</details>",
    );
  }

  return lines.join("\n");
}

async function uploadAttachmentToGitHub({
  repo,
  branch,
  token,
  reportId,
  index,
  file,
}) {
  const safeName = sanitizeFilename(file.name);
  const storedName = `${index + 1}-${safeName}`;
  const path = `attachments/${reportId}/${storedName}`;
  const content = arrayBufferToBase64(await file.arrayBuffer());
  const url = `https://api.github.com/repos/${repo}/contents/${path}`;

  const res = await fetch(url, {
    method: "PUT",
    headers: {
      Authorization: `Bearer ${token}`,
      Accept: "application/vnd.github+json",
      "Content-Type": "application/json",
      "User-Agent": "JaneConverter-BugReport-Worker/1.0",
      "X-GitHub-Api-Version": "2022-11-28",
    },
    body: JSON.stringify({
      message: `Add bug report attachment ${reportId}/${storedName}`,
      content,
      branch,
    }),
  });

  if (!res.ok) {
    const errText = await res.text();
    throw new Error(`Failed to upload attachment ${safeName} (${res.status}): ${errText.slice(0, 200)}`);
  }

  return {
    name: safeName,
    url: `https://raw.githubusercontent.com/${repo}/${branch}/${path}`,
  };
}

async function createGitHubIssue({ repo, token, title, categoryLabel, body }) {
  const res = await fetch(`https://api.github.com/repos/${repo}/issues`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${token}`,
      Accept: "application/vnd.github+json",
      "Content-Type": "application/json",
      "User-Agent": "JaneConverter-BugReport-Worker/1.0",
      "X-GitHub-Api-Version": "2022-11-28",
    },
    body: JSON.stringify({
      title: `[Bug][${categoryLabel}] ${title}`,
      labels: ["bug", "in-app-report"],
      body,
    }),
  });

  if (!res.ok) {
    const errText = await res.text();
    throw new Error(`Failed to create GitHub issue (${res.status}): ${errText.slice(0, 300)}`);
  }

  return res.json();
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);

    if (request.method === "GET" && url.pathname === "/health") {
      return jsonResponse(200, { ok: true, service: "janeconverter-bug-reports" });
    }

    if (request.method !== "POST" || url.pathname !== "/api/report") {
      return jsonResponse(404, { ok: false, error: "Not found." });
    }

    const token = env.GITHUB_TOKEN;
    const repo = env.GITHUB_REPO || "jeongchaeul/JaneConverter";
    const branch = env.ATTACHMENTS_BRANCH || "bug-report-attachments";
    if (!token) {
      return jsonResponse(500, { ok: false, error: "Bug report relay is not configured." });
    }

    const ip = request.headers.get("CF-Connecting-IP") || "unknown";
    const limit = checkRateLimit(ip);
    if (!limit.allowed) {
      return new Response(
        JSON.stringify({
          ok: false,
          error: `Too many reports submitted recently. Please wait ${limit.retryAfterSec} seconds and try again.`,
        }),
        {
          status: 429,
          headers: {
            "Content-Type": "application/json; charset=utf-8",
            "Retry-After": String(limit.retryAfterSec),
            "Cache-Control": "no-store",
          },
        },
      );
    }

    let formData;
    try {
      formData = await request.formData();
    } catch {
      return jsonResponse(400, { ok: false, error: "Expected multipart/form-data payload." });
    }

    const fieldsResult = validateReportFields({
      title: formData.get("title"),
      category: formData.get("category"),
      description: formData.get("description"),
      reporter: formData.get("reporter"),
      appVersion: formData.get("appVersion"),
      buildCommit: formData.get("buildCommit"),
      platform: formData.get("platform"),
      diagnostics: formData.get("diagnostics"),
    });
    if (!fieldsResult.ok) {
      return jsonResponse(400, { ok: false, error: fieldsResult.errors.join(" ") });
    }

    const rawAttachments = formData.getAll("attachments").filter((item) => item && typeof item.arrayBuffer === "function");
    const attResult = validateAttachments(rawAttachments);
    if (!attResult.ok) {
      return jsonResponse(400, { ok: false, error: attResult.errors.join(" ") });
    }

    const reportId = generateReportId();
    const uploadedAttachments = [];
    try {
      for (let i = 0; i < attResult.files.length; i += 1) {
        const uploaded = await uploadAttachmentToGitHub({
          repo,
          branch,
          token,
          reportId,
          index: i,
          file: attResult.files[i],
        });
        uploadedAttachments.push(uploaded);
      }

      const body = buildIssueMarkdown({
        reportId,
        ...fieldsResult.data,
        attachments: uploadedAttachments,
      });

      const issue = await createGitHubIssue({
        repo,
        token,
        title: fieldsResult.data.title,
        categoryLabel: fieldsResult.data.categoryLabel,
        body,
      });

      return jsonResponse(201, {
        ok: true,
        reportId,
        issueNumber: issue.number,
        issueUrl: issue.html_url,
      });
    } catch (error) {
      return jsonResponse(502, {
        ok: false,
        error: error instanceof Error ? error.message : "Failed to submit bug report.",
      });
    }
  },
};
