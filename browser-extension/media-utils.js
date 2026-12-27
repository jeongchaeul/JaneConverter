(function (root, factory) {
  const api = factory();
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  } else {
    root.JaneMediaUtils = api;
  }
}(typeof globalThis === "object" ? globalThis : this, function () {
  const DIRECT_EXTENSIONS = /\.(mp3|m4a|aac|ogg|oga|opus|wav|flac|weba|mp4|m4v|webm|mov|mkv|avi|flv|3gp|jpe?g|png|gif|webp|avif|heic)(?:[?#]|$)/i;
  const STREAM_EXTENSIONS = /\.(m3u8|mpd)(?:[?#]|$)/i;
  const MODEL_EXTENSIONS = /\.(glb|gltf|obj|splat|ply|fbx)(?:[?#]|$)/i;
  const EXTENSION_REGEX = /\.([a-z0-9]{2,5})(?:[?#]|$)/i;
  const IMAGE_EXT_NAME_REGEX = /^(jpe?g|png|gif|webp|avif|heic)$/i;
  const AUDIO_EXT_NAME_REGEX = /^(mp3|m4a|aac|ogg|oga|opus|wav|flac|weba)$/i;
  const SHA256_HEX_REGEX = /^[0-9a-f]{64}$/;
  const SEGMENT_EXT_REGEX = /\.(ts|m4s)(?:[?#]|$)/i;
  const VIDEOPLAYBACK_REGEX = /\/videoplayback\b|googlevideo\.com\//i;
  const SEGMENT_NAME_REGEX = /[/_-](seg|segment|chunk|frag)[-_/.]?\d/i;
  const SEGMENT_TYPE_REGEX = /segment/i;
  const SOCIAL_IMAGE_EXT_REGEX = /\.(jpe?g|png|gif|webp|svg|ico|bmp|avif|heic)(?:[?#]|$)/i;
  const FBCDN_HOST_REGEX = /fbcdn\.net\//i;
  const FBCDN_SIZE_PATH_REGEX = /\/[ps]\d{2,4}x\d{2,4}\//i;
  const FILENAME_BAD_CHARS_REGEX = /[^a-z0-9._-]+/gi;
  const FILENAME_EDGE_DASHES_REGEX = /^-+|-+$/g;
  const FILENAME_EXT_REGEX = /\.[a-z0-9]{2,5}$/i;
  const RANGE_PARAMS = ["bytestart", "byteend", "range", "rn", "rbuf"];
  // Explicit site and CDN registry for privileged browser-session fetches.
  // Page-provided URLs are never treated as unrestricted fetch targets.
  const SESSION_PLATFORMS = Object.freeze([
    { id: "facebook", pages: ["facebook.com", "fb.watch"], media: ["facebook.com", "fbcdn.net", "fbsbx.com"] },
    { id: "instagram", pages: ["instagram.com"], media: ["instagram.com", "cdninstagram.com", "fbcdn.net"] },
    { id: "x", pages: ["x.com", "twitter.com"], media: ["x.com", "twitter.com", "twimg.com"] },
    { id: "tiktok", pages: ["tiktok.com"], media: ["tiktok.com", "tiktokcdn.com", "ibytedtos.com", "byteoversea.com"] },
    { id: "youtube", pages: ["youtube.com", "youtu.be"], media: ["youtube.com", "youtu.be", "googlevideo.com", "ytimg.com"] },
    { id: "reddit", pages: ["reddit.com", "redd.it"], media: ["reddit.com", "redd.it", "redditmedia.com"] },
    { id: "vimeo", pages: ["vimeo.com"], media: ["vimeo.com", "vimeocdn.com"] },
    { id: "twitch", pages: ["twitch.tv"], media: ["twitch.tv", "ttvnw.net"] },
    { id: "dailymotion", pages: ["dailymotion.com"], media: ["dailymotion.com", "dmcdn.net"] },
    { id: "soundcloud", pages: ["soundcloud.com"], media: ["soundcloud.com", "sndcdn.com"] },
    { id: "rumble", pages: ["rumble.com"], media: ["rumble.com", "rmbl.ws"] }
  ]);

  function hostMatches(host, root) {
    const value = String(host || "").toLowerCase().replace(/\.$/, "");
    const allowed = String(root || "").toLowerCase().replace(/\.$/, "");
    return Boolean(value && allowed) && (value === allowed || value.endsWith("." + allowed));
  }

  function extractHost(value) {
    if (!value || typeof value !== "string") return "";
    const trimmed = value.trim();
    if (!trimmed) return "";
    try {
      if (trimmed.includes("://")) {
        return new URL(trimmed).hostname.toLowerCase();
      }
      return new URL("http://" + trimmed).hostname.toLowerCase();
    } catch (_) {
      return trimmed.split("/")[0].split(":")[0].toLowerCase();
    }
  }

  function baseDomain(host) {
    if (!host) return "";
    const parts = host.split(".").filter(Boolean);
    if (parts.length <= 2) return host;
    if (parts.length >= 3 && ["co", "com", "org", "gov", "edu", "net"].includes(parts[parts.length - 2])) {
      return parts.slice(-3).join(".");
    }
    return parts.slice(-2).join(".");
  }

  function sameSite(left, right) {
    const hostA = extractHost(left);
    const hostB = extractHost(right);
    if (!hostA || !hostB) return false;
    if (hostMatches(hostA, hostB) || hostMatches(hostB, hostA)) return true;
    const baseA = baseDomain(hostA);
    const baseB = baseDomain(hostB);
    return Boolean(baseA && baseB && baseA === baseB);
  }

  function parsedHttpsUrl(value) {
    try {
      const parsed = new URL(value);
      if (parsed.protocol !== "https:" || parsed.username || parsed.password || (parsed.port && parsed.port !== "443")) return null;
      return parsed;
    } catch (_) {
      return null;
    }
  }

  function sessionPlatformForPage(pageUrl) {
    const parsed = parsedHttpsUrl(pageUrl);
    if (!parsed) return null;
    return SESSION_PLATFORMS.find(function (platform) {
      return platform.pages.some(function (host) { return hostMatches(parsed.hostname, host); });
    }) || null;
  }

  function isAllowedSessionMediaUrl(pageUrl, mediaUrl) {
    const platform = sessionPlatformForPage(pageUrl);
    const parsed = parsedHttpsUrl(mediaUrl);
    return Boolean(platform && parsed && platform.media.some(function (host) {
      return hostMatches(parsed.hostname, host);
    }));
  }

  function isAllowedNetworkMediaUrl(pageUrl, mediaUrl) {
    const parsed = parsedHttpsUrl(mediaUrl);
    if (!parsed) return false;
    const platform = sessionPlatformForPage(pageUrl);
    if (platform) {
      return platform.media.some(function (host) {
        return hostMatches(parsed.hostname, host);
      });
    }
    return true;
  }

  function isExpectedMediaResponse(mediaKind, contentType) {
    const type = String(contentType || "").split(";", 1)[0].trim().toLowerCase();
    return (mediaKind === "video" && type.startsWith("video/"))
      || (mediaKind === "audio" && type.startsWith("audio/"))
      || (mediaKind === "image" && type.startsWith("image/"))
      || (mediaKind === "stream" && (type.includes("mpegurl") || type.includes("dash+xml") || type === "application/octet-stream"))
      || (mediaKind === "model" && (type.startsWith("model/") || type.includes("gltf") || type.includes("splat") || type === "application/octet-stream"));
  }

  function networkMediaCandidate(url, contentType, resourceType) {
    const value = String(url || "");
    const type = String(contentType || "").split(";", 1)[0].trim().toLowerCase();
    let mediaKind = classify(value, type);
    if (mediaKind === "stream") {
      return { accepted: true, mediaKind: "stream", contentType: type || "application/vnd.apple.mpegurl" };
    }
    if (mediaKind === "model") {
      return { accepted: true, mediaKind: "model", contentType: type || "model/gltf-binary" };
    }
    if (!mediaKind && String(resourceType || "").toLowerCase() === "media" && isStreamSegment(value, type)) {
      mediaKind = "video";
    }
    if (!mediaKind || !["video", "audio", "image", "stream", "model"].includes(mediaKind)) {
      return { accepted: false, reason: "not a media response" };
    }
    return { accepted: true, mediaKind: mediaKind, contentType: type || "application/octet-stream" };
  }

  function networkMinimumBytes(mediaKind) {
    if (mediaKind === "stream") return 32;
    if (mediaKind === "model") return 256;
    if (mediaKind === "image") return 8 * 1024;
    return 32 * 1024;
  }

  function networkCaptureDisposition(mediaKind, byteLength) {
    const size = Number(byteLength || 0);
    if (!Number.isFinite(size) || size < networkMinimumBytes(mediaKind)) {
      return { accepted: false, reason: "below media size floor" };
    }
    return { accepted: true };
  }

  function classify(url, contentType) {
    const value = String(url || "");
    const type = String(contentType || "").toLowerCase();
    if (STREAM_EXTENSIONS.test(value) || type.includes("mpegurl") || type.includes("dash+xml")) {
      return "stream";
    }
    if (MODEL_EXTENSIONS.test(value) || type.startsWith("model/") || type.includes("gltf") || type.includes("splat")) {
      return "model";
    }
    if (type.startsWith("video/")) return "video";
    if (type.startsWith("audio/")) return "audio";
    if (type.startsWith("image/")) return "image";
    const extension = EXTENSION_REGEX.exec(value);
    if (!extension || !DIRECT_EXTENSIONS.test(value)) return null;
    if (IMAGE_EXT_NAME_REGEX.test(extension[1])) return "image";
    if (AUDIO_EXT_NAME_REGEX.test(extension[1])) return "audio";
    return "video";
  }

  function normalizeMediaUrl(url) {
    try {
      const parsed = new URL(url);
      let wasRanged = false;
      for (const parameter of RANGE_PARAMS) {
        if (parsed.searchParams.has(parameter)) {
          parsed.searchParams.delete(parameter);
          wasRanged = true;
        }
      }
      return { url: parsed.toString(), wasRanged };
    } catch (_) {
      return { url: String(url || ""), wasRanged: false };
    }
  }

  function requireCompatibleBridge(challenge) {
    if (!challenge || challenge.protocolVersion !== 2) {
      throw new Error("JaneConverter and Browser Bridge need matching compatibility versions. Update the app and reload the bundled extension, then confirm access again.");
    }
  }

  function visualHashFromPixels(pixels) {
    if (!pixels || pixels.length !== 9 * 8 * 4) return null;
    let hash = "";
    const colors = [0, 0, 0];
    for (let row = 0; row < 8; row += 1) {
      let bits = 0;
      for (let column = 0; column < 8; column += 1) {
        const offset = (row * 9 + column) * 4;
        const next = offset + 4;
        for (let channel = 0; channel < 3; channel += 1) colors[channel] += pixels[offset + channel];
        const light = pixels[offset] * 299 + pixels[offset + 1] * 587 + pixels[offset + 2] * 114;
        const nextLight = pixels[next] * 299 + pixels[next + 1] * 587 + pixels[next + 2] * 114;
        bits = (bits << 1) | Number(light > nextLight);
      }
      const last = (row * 9 + 8) * 4;
      for (let channel = 0; channel < 3; channel += 1) colors[channel] += pixels[last + channel];
      hash += bits.toString(16).padStart(2, "0");
    }
    return hash + colors.map(function (value) { return Math.round(value / 72).toString(16).padStart(2, "0"); }).join("");
  }

  function sameStoryFingerprint(left, right) {
    if (!left || !right || left.site !== right.site || left.kind !== right.kind
      || left.width !== right.width || left.height !== right.height
      || left.surface !== right.surface || left.duration !== right.duration) return false;
    if (left.sequenceIndex != null && right.sequenceIndex != null
      && left.sequenceIndex !== right.sequenceIndex) return false;
    // Similar pixels and mutable CDN URLs are hints, never deletion evidence.
    return Boolean(left.contentHash && SHA256_HEX_REGEX.test(left.contentHash)
      && left.contentHash === right.contentHash);
  }

  async function contentHash(bytes) {
    const digest = await globalThis.crypto.subtle.digest("SHA-256", bytes);
    return Array.from(new Uint8Array(digest), function (byte) { return byte.toString(16).padStart(2, "0"); }).join("");
  }

  async function withDeadline(operation, timeoutMs) {
    let timer;
    try {
      return await Promise.race([operation, new Promise(function (_, reject) {
        timer = setTimeout(function () { reject(new Error("Capture deadline reached. Retry the remaining item.")); }, Math.max(1, timeoutMs));
      })]);
    } finally { clearTimeout(timer); }
  }

  async function fetchBounded(url, options, timeoutMs, maxBytes) {
    const controller = new AbortController();
    let reader;
    let timer;
    let completed = false;
    const operation = (async function () {
      const response = await fetch(url, Object.assign({}, options, { signal: controller.signal }));
      if (Number(response.headers.get("content-length")) > maxBytes) throw new Error("Capture exceeds its byte limit.");
      if (!response.body) {
        completed = true;
        return response;
      }
      reader = response.body.getReader();
      const chunks = [];
      let size = 0;
      while (true) {
        const part = await reader.read();
        if (part.done) break;
        size += part.value.byteLength;
        if (size > maxBytes) throw new Error("Capture exceeds its byte limit.");
        chunks.push(part.value);
      }
      completed = true;
      return new Response(new Blob(chunks), { status: response.status, statusText: response.statusText, headers: response.headers });
    }());
    try {
      return await Promise.race([operation, new Promise(function (_, reject) {
        timer = setTimeout(function () {
          controller.abort();
          reject(new Error("Capture timed out while reading media; retry with the item open."));
        }, Math.max(1, timeoutMs));
      })]);
    } finally {
      clearTimeout(timer);
      if (!completed) {
        controller.abort();
        if (reader) void reader.cancel().catch(function () {});
      }
    }
  }

  function isStreamSegment(url, contentType) {
    const value = String(url || "");
    const type = String(contentType || "").toLowerCase();
    return SEGMENT_EXT_REGEX.test(value)
      || VIDEOPLAYBACK_REGEX.test(value)
      || SEGMENT_NAME_REGEX.test(value)
      || SEGMENT_TYPE_REGEX.test(type);
  }

  function isSocialMediaImage(url) {
    const value = String(url || "");
    return SOCIAL_IMAGE_EXT_REGEX.test(value)
      || (FBCDN_HOST_REGEX.test(value) && FBCDN_SIZE_PATH_REGEX.test(value));
  }

  function filenameFromUrl(url, kind, index) {
    try {
      const path = new URL(url).pathname.split("/").pop() || "";
      const clean = decodeURIComponent(path)
        .replace(FILENAME_BAD_CHARS_REGEX, "-")
        .replace(FILENAME_EDGE_DASHES_REGEX, "");
      if (clean && FILENAME_EXT_REGEX.test(clean)) return clean.slice(-180);
    } catch (_) {}
    const extension = kind === "image" ? "jpg" : kind === "audio" ? "mp3" : "webm";
    return "browser-capture-" + (Number(index) + 1) + "." + extension;
  }

  function selectCaptureItems(items, mode, maxItems) {
    const unique = new Map();
    for (const item of Array.isArray(items) ? items : []) {
      if (!item || !item.mediaKind) continue;
      const normalized = item.mediaUrl && normalizeMediaUrl(item.mediaUrl).url;
      const key = normalized || (item.mediaKind + ":" + item.frameId + ":" + item.elementIndex);
      if (!unique.has(key)) unique.set(key, item);
    }
    const usable = Array.from(unique.values()).filter(function (item) {
      if (item.storyCandidate === false) return false;
      if (item.source === "page-network" && item.mediaKind === "image" && item.storyCandidate !== true) return false;
      return item.mediaKind !== "video" || item.captureable !== false || !item.mediaUrl;
    });
    const ranked = usable.sort(function (left, right) {
      return Number(Boolean(right.storyCandidate)) - Number(Boolean(left.storyCandidate))
        || Number(Boolean(right.playing)) - Number(Boolean(left.playing))
        || Number(Boolean(right.visible)) - Number(Boolean(left.visible))
        || Number(left.source === "page-network") - Number(right.source === "page-network")
        || Number(right.surfaceScore || 0) - Number(left.surfaceScore || 0)
        || Number(right.size || 0) - Number(left.size || 0);
    });
    return ranked.slice(0, mode === "sequence" ? maxItems : 1);
  }

  return {
    requireCompatibleBridge,
    contentHash,
    fetchBounded,
    withDeadline,
    classify,
    filenameFromUrl,
    isSocialMediaImage,
    isStreamSegment,
    isAllowedSessionMediaUrl,
    isAllowedNetworkMediaUrl,
    isExpectedMediaResponse,
    networkCaptureDisposition,
    networkMediaCandidate,
    normalizeMediaUrl,
    sameSite,
    sameStoryFingerprint,
    sessionPlatformForPage,
    selectCaptureItems,
    visualHashFromPixels
  };
}));
