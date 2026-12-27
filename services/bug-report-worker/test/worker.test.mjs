import test from "node:test";
import assert from "node:assert/strict";
import {
  arrayBufferToBase64,
  buildIssueMarkdown,
  checkRateLimit,
  sanitizeFilename,
  validateAttachments,
  validateReportFields,
} from "../src/index.js";

test("sanitizeFilename strips paths and unsafe characters", () => {
  assert.equal(sanitizeFilename("C:\\Users\\jane\\my screenshot (1).png"), "my_screenshot_1_.png");
  assert.equal(sanitizeFilename("../../etc/passwd"), "passwd");
  assert.equal(sanitizeFilename(""), "attachment.bin");
});

test("validateReportFields accepts valid payload and defaults reporter to Anonymous", () => {
  const res = validateReportFields({
    title: "Crash on WAV export",
    category: "converter",
    description: "App shows an error when exporting 24-bit WAV.",
    reporter: "   ",
    appVersion: "2.3.7",
    buildCommit: "abcdef1234567",
    platform: "windows-x86_64",
    diagnostics: "ok",
  });
  assert.equal(res.ok, true);
  assert.equal(res.data.reporter, "Anonymous");
  assert.equal(res.data.categoryLabel, "Converter / Extractor");
});

test("validateReportFields rejects invalid category and short title", () => {
  const res = validateReportFields({
    title: "hi",
    category: "invalid",
    description: "bad",
  });
  assert.equal(res.ok, false);
  assert.ok(res.errors.length >= 3);
});

test("validateAttachments enforces count, extension, and size limits", () => {
  assert.equal(validateAttachments([]).ok, true);
  assert.equal(validateAttachments([{ name: "shot.png", size: 1024 }]).ok, true);
  assert.equal(validateAttachments([{ name: "malware.exe", size: 100 }]).ok, false);
  assert.equal(validateAttachments([{ name: "huge.png", size: 4 * 1024 * 1024 }]).ok, false);
  const six = Array.from({ length: 6 }, (_, i) => ({ name: `a${i}.png`, size: 10 }));
  assert.equal(validateAttachments(six).ok, false);
});

test("checkRateLimit blocks after 5 requests in window", () => {
  const store = new Map();
  const base = 1_000_000;
  for (let i = 0; i < 5; i += 1) {
    assert.equal(checkRateLimit("1.2.3.4", base + i, store).allowed, true);
  }
  const blocked = checkRateLimit("1.2.3.4", base + 10, store);
  assert.equal(blocked.allowed, false);
  assert.ok(blocked.retryAfterSec > 0);
  assert.equal(checkRateLimit("1.2.3.4", base + 10 * 60 * 1000 + 20, store).allowed, true);
});

test("buildIssueMarkdown embeds images, links logs, and escapes backticks", () => {
  const md = buildIssueMarkdown({
    reportId: "JC-20261227-ABCD",
    reporter: "Kotomi",
    categoryLabel: "Converter / Extractor",
    appVersion: "2.3.7",
    buildCommit: "1234567890abcdef",
    platform: "windows-x86_64",
    description: "Something broke.",
    attachments: [
      { name: "shot.png", url: "https://example.com/shot.png" },
      { name: "app.log", url: "https://example.com/app.log" },
    ],
    diagnostics: "line 1\n```evil```",
  });
  assert.match(md, /JC-20261227-ABCD/);
  assert.match(md, /Kotomi/);
  assert.match(md, /!\[shot\.png\]\(https:\/\/example\.com\/shot\.png\)/);
  assert.match(md, /- \[app\.log\]\(https:\/\/example\.com\/app\.log\)/);
  assert.match(md, /<details>/);
  assert.doesNotMatch(md, /```evil```/);
});

test("arrayBufferToBase64 handles multi-chunk buffers safely", () => {
  const buf = new Uint8Array(20_000);
  buf.fill(65);
  const b64 = arrayBufferToBase64(buf.buffer);
  assert.equal(b64.length, Math.ceil(20_000 / 3) * 4);
  assert.ok(b64.startsWith("QUFB"));
});
