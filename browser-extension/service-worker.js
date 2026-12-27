importScripts("media-utils.js");

const MAX_CHUNK_BYTES = 1024 * 1024;
const MAX_SESSION_FETCH_BYTES = 1024 * 1024 * 1024;
const SESSION_FETCH_TIMEOUT_MS = 120 * 1000;

async function bridgeRequest(url, options, deadline = Date.now() + 120000) {
  const remaining = deadline - Date.now();
  if (remaining <= 0) throw new Error("Browser capture deadline reached.");
  return globalThis.JaneMediaUtils.fetchBounded(url, options, Math.min(remaining, url.endsWith("/finish") ? 45000 : 8000), 2 * 1024 * 1024);
}

function accessEndpoint(tab, suffix) {
  const url = new URL(tab.url);
  const match = url.pathname.match(/^\/access\/[^/]+/);
  if (!match) throw new Error("The JaneConverter access page is no longer open.");
  return url.origin + match[0] + suffix;
}

async function readJson(response) {
  const body = await response.text();
  try {
    return JSON.parse(body);
  } catch (_) {
    throw new Error("JaneConverter returned an unexpected bridge response.");
  }
}

const ACCESS_URL_KEY = "janeLastAccessUrl";
const ACCESS_CACHE_TTL_MS = 15 * 1000;
let lastSavedAccessUrl = "";
let cachedAccess = null;

async function saveConfirmedAccessUrl(url) {
  if (!url || typeof chrome === "undefined" || !chrome.storage || !chrome.storage.local) return;
  try {
    const clean = url.replace(/\/ready\/?$/, "");
    if (clean === lastSavedAccessUrl) return;
    lastSavedAccessUrl = clean;
    await chrome.storage.local.set({ [ACCESS_URL_KEY]: clean });
  } catch (_) {}
}

async function getStoredAccessTab() {
  if (typeof chrome === "undefined" || !chrome.storage || !chrome.storage.local) return null;
  try {
    const stored = await chrome.storage.local.get({ [ACCESS_URL_KEY]: null });
    const url = stored[ACCESS_URL_KEY];
    if (url && typeof url === "string" && (url.startsWith("http://127.0.0.1:") || url.startsWith("http://localhost:"))) {
      return { url: url, active: false, id: -1 };
    }
  } catch (_) {}
  return null;
}

async function clearStoredAccessUrl() {
  lastSavedAccessUrl = "";
  cachedAccess = null;
  if (typeof chrome === "undefined" || !chrome.storage || !chrome.storage.local) return;
  try {
    await chrome.storage.local.remove(ACCESS_URL_KEY);
  } catch (_) {}
}

async function findConfirmedAccess() {
  if (cachedAccess && Date.now() - cachedAccess.verifiedAt < ACCESS_CACHE_TTL_MS) {
    return { tab: cachedAccess.tab, challenge: cachedAccess.challenge };
  }
  const tabs = await chrome.tabs.query({});
  let candidates = tabs.filter(function (tab) {
    if (!tab.url) return false;
    try {
      const url = new URL(tab.url);
      return (url.hostname === "127.0.0.1" || url.hostname === "localhost")
        && /^\/access\/[^/]+(?:\/ready)?\/?$/.test(url.pathname);
    } catch (_) {
      return false;
    }
  }).sort(function (left, right) {
    return Number(Boolean(right.active)) - Number(Boolean(left.active));
  });

  if (candidates.length === 0) {
    const stored = await getStoredAccessTab();
    if (stored) {
      candidates = [stored];
    }
  }

  let lastError;
  for (const tab of candidates) {
    try {
      const response = await bridgeRequest(accessEndpoint(tab, "/bridge/challenge"), { cache: "no-store" });
      const value = await readJson(response);
      if (response.ok && value.bridgeToken) {
        globalThis.JaneMediaUtils.requireCompatibleBridge(value);
        void saveConfirmedAccessUrl(tab.url);
        cachedAccess = { tab: tab, challenge: value, verifiedAt: Date.now() };
        return { tab: tab, challenge: value };
      }
      cachedAccess = null;
      lastError = new Error(value.error || "JaneConverter has not confirmed browser access.");
    } catch (error) {
      cachedAccess = null;
      if (tab.id === -1) {
        void clearStoredAccessUrl();
      }
      lastError = error;
    }
  }
  cachedAccess = null;
  throw lastError || new Error("Open and confirm the JaneConverter access link first.");
}

if (typeof chrome !== "undefined" && chrome.tabs && chrome.tabs.onUpdated) {
  chrome.tabs.onUpdated.addListener(function (_tabId, changeInfo, tab) {
    if (!changeInfo.url && changeInfo.status !== "complete") return;
    if (tab && tab.url) {
      try {
        const url = new URL(tab.url);
        if ((url.hostname === "127.0.0.1" || url.hostname === "localhost") && /^\/access\/[^/]+\/ready\/?$/.test(url.pathname)) {
          void saveConfirmedAccessUrl(tab.url);
        }
      } catch (_) {}
    }
  });
}

function decodeBase64(value) {
  const binary = atob(value);
  const bytes = new Uint8Array(binary.length);
  for (let index = 0; index < binary.length; index += 1) bytes[index] = binary.charCodeAt(index);
  return bytes;
}

async function uploadCollectedMedia(payload, senderTab) {
  const deadline = Date.now() + 120000;
  if (!payload || typeof payload.base64 !== "string" || !payload.base64) {
    throw new Error("The browser did not provide media bytes.");
  }
  const bridge = await findConfirmedAccess();
  if (payload.base64.length > Math.ceil(64 * 1024 * 1024 * 4 / 3) + 4) {
    throw new Error("The rendered capture is larger than 64 MB.");
  }
  const bytes = decodeBase64(payload.base64);
  if (!bytes.byteLength || bytes.byteLength > 64 * 1024 * 1024) {
    throw new Error("The rendered capture is empty or larger than 64 MB.");
  }
  const mediaKind = ["audio", "image", "stream", "model"].includes(payload.mediaKind) ? payload.mediaKind : "video";
  const fallbackMime = mediaKind + "/" + (mediaKind === "image" ? "png" : mediaKind === "audio" ? "webm" : "webm");
  const mimeType = String(payload.contentType || fallbackMime).split(";")[0].toLowerCase();
  const senderPageUrl = (senderTab && typeof senderTab.url === "string" && senderTab.url) || "";
  const start = await bridgeRequest(accessEndpoint(bridge.tab, "/bridge/capture/start"), {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-JaneConverter-Bridge": bridge.challenge.bridgeToken },
    body: JSON.stringify({
      fileName: payload.fileName || ("browser-collect-" + Date.now() + "." + (mediaKind === "image" ? "png" : "webm")),
      mediaKind: mediaKind,
      mimeType: mimeType,
      captureMode: "collect",
      captureMethod: payload.captureMethod || "rendered",
      pageUrl: senderPageUrl || payload.pageUrl || bridge.challenge.sourceUrl || "",
      expectedBytes: bytes.byteLength,
      title: payload.title || "Collected browser media"
    })
  }, deadline);
  const started = await readJson(start);
  if (!start.ok || !started.captureId) throw new Error(started.error || "JaneConverter rejected the collected media.");
  let offset = 0;
  try {
    while (offset < bytes.byteLength) {
      const next = Math.min(offset + MAX_CHUNK_BYTES, bytes.byteLength);
      const chunk = await bridgeRequest(accessEndpoint(bridge.tab, "/bridge/capture/chunk"), {
        method: "POST",
        headers: {
          "Content-Type": "application/octet-stream",
          "X-JaneConverter-Bridge": bridge.challenge.bridgeToken,
          "X-JaneConverter-Capture-Id": started.captureId,
          "X-JaneConverter-Capture-Offset": String(offset)
        },
        body: bytes.subarray(offset, next)
      }, deadline);
      const result = await readJson(chunk);
      if (!chunk.ok) throw new Error(result.error || "JaneConverter rejected a collected-media chunk.");
      offset = next;
    }
    const finish = await bridgeRequest(accessEndpoint(bridge.tab, "/bridge/capture/finish"), {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-JaneConverter-Bridge": bridge.challenge.bridgeToken },
      body: JSON.stringify({ captureId: started.captureId })
    }, deadline);
    const result = await readJson(finish);
    if (!finish.ok) throw new Error(result.error || "JaneConverter could not finish the collected media.");
    return result;
  } catch (error) {
    await abortUpload(bridge, started.captureId);
    throw error;
  }
}

function requireSessionFetchPayload(payload) {
  if (!payload || typeof payload !== "object") throw new Error("The browser session request was missing.");
  const pageUrl = String(payload.pageUrl || "");
  const mediaUrl = String(payload.mediaUrl || "");
  const mediaKind = String(payload.mediaKind || "").toLowerCase();
  const captureMode = payload.captureMode === "sequence" ? "sequence" : "current";
  if (!globalThis.JaneMediaUtils || !globalThis.JaneMediaUtils.sessionPlatformForPage(pageUrl)) {
    throw new Error("Authenticated browser fetch is available only on an approved media site.");
  }
  if (!globalThis.JaneMediaUtils.isAllowedSessionMediaUrl(pageUrl, mediaUrl)) {
    throw new Error("The selected media host is not approved for this browser session.");
  }
  if (!["video", "audio", "image", "stream", "model"].includes(mediaKind)) {
    throw new Error("The selected item is not supported media.");
  }
  return {
    pageUrl: pageUrl,
    mediaUrl: mediaUrl,
    mediaKind: mediaKind,
    captureMode: captureMode,
    title: String(payload.title || "Browser media").slice(0, 240),
    fingerprint: payload.fingerprint && typeof payload.fingerprint === "object" ? payload.fingerprint : {},
    previousFingerprints: Array.isArray(payload.previousFingerprints) ? payload.previousFingerprints.slice(-24) : [],
    timeoutMs: Math.max(1, Math.min(SESSION_FETCH_TIMEOUT_MS, Number(payload.timeoutMs) || SESSION_FETCH_TIMEOUT_MS)),
    fileName: String(payload.fileName || globalThis.JaneMediaUtils.filenameFromUrl(mediaUrl, mediaKind, 0)).slice(0, 180)
  };
}

async function sendDiagnostic(bridge, event, fields) {
  try {
    await bridgeRequest(accessEndpoint(bridge.tab, "/bridge/diagnostic"), {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-JaneConverter-Bridge": bridge.challenge.bridgeToken },
      body: JSON.stringify(Object.assign({ event: event }, fields || {}))
    });
  } catch (_) {
    // Diagnostics must never prevent a user-approved capture.
  }
}

async function abortUpload(bridge, captureId) {
  try {
    await bridgeRequest(accessEndpoint(bridge.tab, "/bridge/capture/abort"), {
      method: "POST", headers: { "Content-Type": "application/json", "X-JaneConverter-Bridge": bridge.challenge.bridgeToken },
      body: JSON.stringify({ captureId })
    });
  } catch (_) {}
}

async function startCaptureUpload(bridge, payload, mimeType, expectedBytes, deadline) {
  const response = await bridgeRequest(accessEndpoint(bridge.tab, "/bridge/capture/start"), {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-JaneConverter-Bridge": bridge.challenge.bridgeToken },
    body: JSON.stringify({
      fileName: payload.fileName,
      mediaKind: payload.mediaKind,
      mimeType: mimeType,
      captureMode: payload.captureMode,
      captureMethod: payload.captureMode === "network" ? "network" : "session-fetch",
      pageUrl: payload.pageUrl,
      expectedBytes: expectedBytes || undefined,
      title: payload.title
    })
  }, deadline);
  const result = await readJson(response);
  if (!response.ok || !result.captureId) throw new Error(result.error || "JaneConverter rejected the media capture.");
  return result.captureId;
}

async function uploadSessionResponse(bridge, payload, response, mimeType, expectedBytes, deadline) {
  let fingerprint = null;
  if (payload.mediaKind === "image" && payload.captureMode === "sequence") {
    const reader = response.body && response.body.getReader();
    if (!reader) throw new Error("The browser response contained no image bytes.");
    const parts = [];
    let size = 0;
    try {
      while (true) {
        const part = await globalThis.JaneMediaUtils.withDeadline(reader.read(), deadline - Date.now());
        if (part.done) break;
        size += part.value.byteLength;
        if (size > 64 * 1024 * 1024) throw new Error("The story image exceeded the 64 MB byte limit.");
        parts.push(part.value);
      }
    } finally { void reader.cancel().catch(function () {}); }
    if (!size) throw new Error("The browser response contained no image bytes.");
    const bytes = new Uint8Array(await new Blob(parts).arrayBuffer());
    fingerprint = Object.assign({}, payload.fingerprint, {
      site: new URL(payload.pageUrl).hostname, kind: "image",
      contentHash: await globalThis.JaneMediaUtils.contentHash(bytes)
    });
    if (payload.previousFingerprints.some((previous) => globalThis.JaneMediaUtils.sameStoryFingerprint(previous, fingerprint))) {
      return { duplicate: true, fingerprint };
    }
    response = new Response(bytes);
    expectedBytes = bytes.byteLength;
  }
  const captureId = await startCaptureUpload(bridge, payload, mimeType, expectedBytes, deadline);
  try {
    const reader = response.body && response.body.getReader();
    if (!reader) throw new Error("The signed-in browser response contained no media bytes.");
    let offset = 0;
    let nextDiagnosticAt = 8 * 1024 * 1024;
    try {
      while (true) {
        if (Date.now() >= deadline) { await reader.cancel(); throw new Error("Browser capture deadline reached."); }
        const read = await reader.read();
        if (read.done) break;
        for (let index = 0; index < read.value.byteLength; index += MAX_CHUNK_BYTES) {
          const chunkData = read.value.subarray(index, Math.min(index + MAX_CHUNK_BYTES, read.value.byteLength));
          if (!chunkData.byteLength || offset + chunkData.byteLength > MAX_SESSION_FETCH_BYTES) {
            throw new Error("The authenticated media response exceeded JaneConverter's 1 GB capture limit.");
          }
          const chunk = await bridgeRequest(accessEndpoint(bridge.tab, "/bridge/capture/chunk"), {
            method: "POST",
            headers: {
              "Content-Type": "application/octet-stream",
              "X-JaneConverter-Bridge": bridge.challenge.bridgeToken,
              "X-JaneConverter-Capture-Id": captureId,
              "X-JaneConverter-Capture-Offset": String(offset)
            },
            body: chunkData
          }, deadline);
          const chunkResult = await readJson(chunk);
          if (!chunk.ok) throw new Error(chunkResult.error || "JaneConverter rejected part of the media capture.");
          offset += chunkData.byteLength;
          if (offset >= nextDiagnosticAt) {
            await sendDiagnostic(bridge, "upload_progress", { bytes: offset });
            nextDiagnosticAt += 8 * 1024 * 1024;
          }
        }
      }
    } finally {
      void reader.cancel().catch(function () {});
    }
    if (!offset) throw new Error("The signed-in browser response contained no media bytes.");
    const finish = await bridgeRequest(accessEndpoint(bridge.tab, "/bridge/capture/finish"), {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-JaneConverter-Bridge": bridge.challenge.bridgeToken },
      body: JSON.stringify({ captureId: captureId })
    }, deadline);
    const result = await readJson(finish);
    if (!finish.ok) throw new Error(result.error || "JaneConverter could not finish the media capture.");
    await sendDiagnostic(bridge, "upload_complete", { bytes: offset });
    return Object.assign({}, result, { fingerprint });
  } catch (error) {
    await abortUpload(bridge, captureId);
    throw error;
  }

}

async function fetchAuthenticatedMedia(payload) {
  const request = requireSessionFetchPayload(payload);
  const bridge = await findConfirmedAccess();
  if (
    bridge.challenge &&
    bridge.challenge.sourceUrl &&
    !globalThis.JaneMediaUtils.sameSite(bridge.challenge.sourceUrl, request.pageUrl)
  ) {
    throw new Error("The open browser tab does not match the platform requested by JaneConverter.");
  }
  const pagePlatform = globalThis.JaneMediaUtils.sessionPlatformForPage(request.pageUrl);
  const host = new URL(request.mediaUrl).hostname.toLowerCase();
  await sendDiagnostic(bridge, "session_fetch_started", { platform: pagePlatform.id, host: host, mediaKind: request.mediaKind });
  const controller = new AbortController();
  const deadline = Date.now() + request.timeoutMs;
  const timeout = setTimeout(function () { controller.abort(); }, request.timeoutMs);
  try {
    const response = await fetch(request.mediaUrl, {
      credentials: "include",
      cache: "no-store",
      redirect: "error",
      signal: controller.signal
    });
    const contentType = String(response.headers.get("content-type") || "").split(";", 1)[0].toLowerCase();
    const contentLength = Number(response.headers.get("content-length") || 0);
    if (!response.ok) {
      await sendDiagnostic(bridge, "media_response", { host: host, status: response.status });
      throw new Error("The signed-in browser request returned HTTP " + response.status + ".");
    }
    if (!globalThis.JaneMediaUtils.isExpectedMediaResponse(request.mediaKind, contentType)) {
      await sendDiagnostic(bridge, "candidate_rejected", { host: host, mediaKind: request.mediaKind });
      throw new Error("The signed-in browser response was not the requested " + request.mediaKind + " media.");
    }
    if (contentLength > MAX_SESSION_FETCH_BYTES) {
      throw new Error("The signed-in browser response is larger than JaneConverter's 1 GB capture limit.");
    }
    await sendDiagnostic(bridge, "media_response", { host: host, status: response.status, mediaKind: request.mediaKind, bytes: contentLength || undefined });
    const result = await uploadSessionResponse(bridge, request, response, contentType, contentLength || undefined, deadline);
    return Object.assign({}, result, { ok: true, captureCount: Number(result.captureCount || 0) });
  } catch (error) {
    await sendDiagnostic(bridge, "session_fetch_failed", { host: host, mediaKind: request.mediaKind });
    throw error;
  } finally {
    clearTimeout(timeout);
    controller.abort();
  }
}

async function setBadge(tabId, text, color) {
  try {
    await chrome.action.setBadgeText({ tabId: tabId, text: text });
    await chrome.action.setBadgeBackgroundColor({ tabId: tabId, color: color });
  } catch (_) {}
}

chrome.runtime.onMessage.addListener(function (message, sender, sendResponse) {
  if (sender.id !== chrome.runtime.id) return false;
  if (!message || message.type !== "jane-collect-media") return false;
  uploadCollectedMedia(message.payload, sender.tab)
    .then(async function (result) {
      const count = Number(result && result.captureCount || 0);
      await setBadge(sender.tab && sender.tab.id, count ? String(Math.min(count, 99)) : "OK", "#0f766e");
      sendResponse({ ok: true, captureCount: count });
    })
    .catch(async function (error) {
      await setBadge(sender.tab && sender.tab.id, "!", "#be123c");
      sendResponse({ ok: false, error: error instanceof Error ? error.message : String(error) });
    });
  return true;
});

chrome.runtime.onMessage.addListener(function (message, sender, sendResponse) {
  if (sender.id !== chrome.runtime.id || sender.tab || !message || message.type !== "jane-authenticated-fetch") return false;
  fetchAuthenticatedMedia(message.payload)
    .then(function (result) { sendResponse(result); })
    .catch(function (error) { sendResponse({ ok: false, error: error instanceof Error ? error.message : String(error) }); });
  return true;
});

chrome.runtime.onMessage.addListener(function (message, sender, sendResponse) {
  if (sender.id !== chrome.runtime.id) return false;
  if (!message || message.type !== "jane-collect-status") return false;
  setBadge(sender.tab && sender.tab.id, message.enabled ? "ON" : "", message.enabled ? "#0f766e" : "#52525b")
    .then(function () { sendResponse({ ok: true }); });
  return true;
});

chrome.tabs.onUpdated.addListener(function (tabId, changeInfo) {
  if (changeInfo.status !== "complete") return;
  chrome.storage.local.get({ janeCollectTabs: {} }).then(async function (stored) {
    const state = stored.janeCollectTabs && stored.janeCollectTabs[String(tabId)];
    if (!state || !state.enabled) return;
    try {
      await chrome.scripting.executeScript({ target: { tabId: tabId }, files: ["media-utils.js", "collect.js"] });
      await chrome.tabs.sendMessage(tabId, { type: "jane-collect-control", enabled: true });
      await setBadge(tabId, "ON", "#0f766e");
    } catch (_) {}
  });
});

let removeCollectQueue = Promise.resolve();
chrome.tabs.onRemoved.addListener(function (tabId) {
  if (cachedAccess && cachedAccess.tab && cachedAccess.tab.id === tabId) {
    cachedAccess = null;
  }
  removeCollectQueue = removeCollectQueue.then(function () {
    return chrome.storage.local.get({ janeCollectTabs: {} }).then(function (stored) {
      const existing = stored.janeCollectTabs || {};
      const key = String(tabId);
      if (!(key in existing)) return;
      const next = Object.assign({}, existing);
      delete next[key];
      return chrome.storage.local.set({ janeCollectTabs: next });
    });
  }).catch(function () {});
});
