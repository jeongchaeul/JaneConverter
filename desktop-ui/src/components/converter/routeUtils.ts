import type { IntentPreset } from "../../options";

export type SocialPhotoPlatform = "instagram" | "twitter" | "tiktok" | "reddit" | "tumblr" | "pinterest";

export const SOCIAL_PHOTO_PLATFORM_LABELS: Record<SocialPhotoPlatform, string> = {
  instagram: "Instagram",
  twitter: "X/Twitter",
  tiktok: "TikTok",
  reddit: "Reddit",
  tumblr: "Tumblr",
  pinterest: "Pinterest",
};

export function socialPhotoPlatformLabel(platform: SocialPhotoPlatform): string {
  return SOCIAL_PHOTO_PLATFORM_LABELS[platform];
}

/** 3D source formats the RenderWare pipeline can ingest through Blender. */
export const RENDERWARE_MODEL_EXTENSIONS = [
  "pmx",
  "pmd",
  "fbx",
  "obj",
  "glb",
  "gltf",
  "dae",
  "stl",
  "ply",
  "blend",
] as const;

/** RenderWare containers the inspector reads. */
export const RENDERWARE_FILE_EXTENSIONS = ["dff", "txd"] as const;

function pathExtension(value: string): string {
  const match = /\.([a-z0-9]+)$/i.exec(value.trim());
  return match ? match[1].toLowerCase() : "";
}

export function is3dModelPath(value: string): boolean {
  return (RENDERWARE_MODEL_EXTENSIONS as readonly string[]).includes(pathExtension(value));
}

export function isRenderWarePath(value: string): boolean {
  return (RENDERWARE_FILE_EXTENSIONS as readonly string[]).includes(pathExtension(value));
}

export function isRenderWareDropPath(value: string): boolean {
  return is3dModelPath(value) || isRenderWarePath(value);
}

export type UniversalFamily = "documents" | "data" | "archives" | "fonts";

/** Every source extension the Documents & Files picker and dropzone accept. */
export const UNIVERSAL_FILE_EXTENSIONS = [
  "md",
  "html",
  "txt",
  "rst",
  "rtf",
  "docx",
  "odt",
  "epub",
  "pdf",
  "doc",
  "pptx",
  "ppt",
  "csv",
  "tsv",
  "json",
  "jsonl",
  "yaml",
  "yml",
  "toml",
  "xml",
  "xlsx",
  "sqlite",
  "db",
  "zip",
  "tar",
  "gz",
  "bz2",
  "xz",
  "tgz",
  "tbz2",
  "txz",
  "zst",
  "7z",
  "ttf",
  "otf",
  "woff",
  "woff2",
] as const;

/**
 * Extensions that auto-route from the main media dropzone into Documents &
 * Files. `.zip` is intentionally excluded here: a zip pack dropped in a 3D /
 * RenderWare context is a model source, not an archive conversion, so the
 * ambiguous container stays opt-in through the Documents & Files tab itself.
 */
const UNIVERSAL_DROP_EXTENSIONS = [
  "pdf",
  "docx",
  "doc",
  "odt",
  "epub",
  "rtf",
  "rst",
  "md",
  "pptx",
  "ppt",
  "csv",
  "tsv",
  "xlsx",
  "json",
  "jsonl",
  "yaml",
  "yml",
  "toml",
  "xml",
  "sqlite",
  "7z",
  "tar",
  "tgz",
  "tbz2",
  "txz",
  "ttf",
  "otf",
  "woff",
  "woff2",
] as const;

const UNIVERSAL_FAMILY_BY_EXTENSION: Record<string, UniversalFamily> = {
  md: "documents",
  html: "documents",
  txt: "documents",
  rst: "documents",
  rtf: "documents",
  docx: "documents",
  odt: "documents",
  epub: "documents",
  pdf: "documents",
  doc: "documents",
  pptx: "documents",
  ppt: "documents",
  csv: "data",
  tsv: "data",
  json: "data",
  jsonl: "data",
  yaml: "data",
  yml: "data",
  toml: "data",
  xml: "data",
  xlsx: "data",
  sqlite: "data",
  db: "data",
  zip: "archives",
  tar: "archives",
  gz: "archives",
  bz2: "archives",
  xz: "archives",
  tgz: "archives",
  tbz2: "archives",
  txz: "archives",
  zst: "archives",
  "7z": "archives",
  ttf: "fonts",
  otf: "fonts",
  woff: "fonts",
  woff2: "fonts",
};

/**
 * Resolves the universal family a path belongs to. Compound archives such as
 * `pack.tar.gz` resolve through their final extension (`gz`), which already
 * maps to the archives family.
 */
export function detectUniversalFamilyFromPath(value: string): UniversalFamily | null {
  const extension = pathExtension(value);
  if (!extension) return null;
  return UNIVERSAL_FAMILY_BY_EXTENSION[extension] ?? null;
}

/** True when a dropped path should auto-route to the Documents & Files tab. */
export function isUniversalDropPath(value: string): boolean {
  return (UNIVERSAL_DROP_EXTENSIONS as readonly string[]).includes(pathExtension(value));
}

export function isEphemeralStoryUrl(value: string): boolean {
  try {
    const url = new URL(value.trim());
    const host = url.hostname.toLowerCase();
    const path = url.pathname.toLowerCase();
    const isIg = host === "instagram.com" || host.endsWith(".instagram.com");
    if (isIg && (path.includes("/stories/") || path.includes("/stories/highlights/"))) {
      return true;
    }
    const isFb = host === "facebook.com" || host.endsWith(".facebook.com");
    if (isFb && /^\/stories\/\d+/.test(path)) {
      return true;
    }
    return false;
  } catch {
    return false;
  }
}

export function extractInstagramProfileUser(value: string): string | null {
  try {
    const url = new URL(value.trim());
    const host = url.hostname.toLowerCase();
    if (host !== "instagram.com" && !host.endsWith(".instagram.com")) {
      return null;
    }
    const parts = url.pathname.replace(/^\/+|\/+$/g, "").split("/").filter(Boolean);
    if (parts.length === 1) {
      const username = parts[0].toLowerCase();
      const reserved = new Set([
        "p",
        "reel",
        "reels",
        "stories",
        "explore",
        "direct",
        "accounts",
        "about",
        "legal",
        "developer",
        "api",
        "graphql",
      ]);
      if (!reserved.has(username) && /^[a-zA-Z0-9_.]+$/.test(username)) {
        return parts[0];
      }
    }
    return null;
  } catch {
    return null;
  }
}

export function groupIndexesByPreset(
  indexesStr: string,
  fallbackPreset: IntentPreset | undefined,
  itemOverrides?: Record<number, IntentPreset>
): Array<{ indexes: string; preset: IntentPreset | undefined }> {
  const idxList = indexesStr
    .split(",")
    .map((s) => parseInt(s.trim(), 10))
    .filter((n) => !isNaN(n));
  if (idxList.length === 0) return [];

  if (!itemOverrides || Object.keys(itemOverrides).length === 0) {
    return [{ indexes: idxList.join(","), preset: fallbackPreset }];
  }

  const groups = new Map<string, { preset: IntentPreset | undefined; indexes: number[] }>();

  for (const idx of idxList) {
    const preset = itemOverrides[idx] ?? fallbackPreset;
    const key = preset ? preset.id : "current";
    if (!groups.has(key)) {
      groups.set(key, { preset, indexes: [] });
    }
    groups.get(key)!.indexes.push(idx);
  }

  return Array.from(groups.values()).map((g) => ({
    indexes: g.indexes.sort((a, b) => a - b).join(","),
    preset: g.preset,
  }));
}

export function isFacebookPostLink(value: string): boolean {
  try {
    const url = new URL(value.trim());
    const host = url.hostname.toLowerCase();
    const path = url.pathname.toLowerCase();
    const query = url.search.toLowerCase();
    const isSharePost = path.startsWith("/share/") && !/^\/share\/[vr](?:\/|$)/.test(path);
    return (
      (host === "facebook.com" || host.endsWith(".facebook.com")) &&
      (isSharePost ||
        path.includes("/permalink/") ||
        path.includes("/posts/") ||
        path.endsWith("/story.php") ||
        path.includes("/photo") ||
        path.includes("/photos") ||
        path.includes("/media/set") ||
        path.includes("/people/") ||
        query.includes("sk=photos"))
    );
  } catch {
    return false;
  }
}

export function isInstagramVideoRoute(value: string): boolean {
  try {
    const url = new URL(value.trim());
    const host = url.hostname.toLowerCase();
    const path = url.pathname.toLowerCase();
    if (!(host === "instagram.com" || host.endsWith(".instagram.com"))) return false;
    return /^\/(?:[^/]+\/)?reels?\/[^/]+\/?$/.test(path);
  } catch {
    return false;
  }
}

export function isPinterestNotificationRoute(value: string): boolean {
  try {
    const url = new URL(value.trim());
    const host = url.hostname.toLowerCase();
    const path = url.pathname.toLowerCase();
    if (!(host === "pinterest.com" || host.endsWith(".pinterest.com") || host === "pin.it")) return false;
    const segs = path.replace(/^\/+|\/+$/g, "").split("/").filter(Boolean);
    return (
      host === "pin.it" ||
      (segs.length >= 1 &&
        (segs[0] === "news_hub" ||
          segs[0] === "notifications" ||
          segs[0] === "multi-pin-share" ||
          segs[0] === "pin" ||
          (segs.length >= 2 && segs[1] === "pin")))
    );
  } catch {
    return false;
  }
}

export function socialPhotoPlatform(value: string): SocialPhotoPlatform | null {
  try {
    const url = new URL(value.trim());
    const host = url.hostname.toLowerCase();
    const path = url.pathname.toLowerCase();
    if (
      (host === "instagram.com" || host.endsWith(".instagram.com")) &&
      /^\/(?:(?!(?:accounts|explore|stories|direct|about|developer)\/)[^/]+\/)?(?:p|reels?)\/[^/]+\/?$/.test(path)
    )
      return "instagram";
    if (
      (host === "x.com" || host === "www.x.com" || host === "twitter.com" || host === "www.twitter.com") &&
      /\/status\/\d+/.test(path)
    )
      return "twitter";
    if (
      (host === "tiktok.com" || host.endsWith(".tiktok.com")) &&
      (/\/photo\/\d+/.test(path) || path.startsWith("/t/") || path.startsWith("/share/photo/"))
    )
      return "tiktok";
    if (
      (host === "reddit.com" || host.endsWith(".reddit.com")) &&
      (/\/comments\//.test(path) || path.startsWith("/gallery/"))
    )
      return "reddit";
    if (
      (host === "tumblr.com" || host.endsWith(".tumblr.com")) &&
      (/\/post\/\d+/.test(path) || /^\/[^/]+\/\d+/.test(path))
    )
      return "tumblr";
    if (host === "pinterest.com" || host.endsWith(".pinterest.com") || host === "pin.it") {
      if (host === "pin.it" || path.startsWith("/pin/") || path.startsWith("/multi-pin-share/")) return "pinterest";
      const segs = path.replace(/^\/+|\/+$/g, "").split("/").filter(Boolean);
      if (
        segs.length >= 2 &&
        segs.length <= 3 &&
        !/^(?:search|ideas|explore|business|news_hub|notifications|settings|messages|edit|following|feed|today|login|signup|logout|about|resource|multi-pin-share)$/i.test(
          segs[0]
        )
      ) {
        return "pinterest";
      }
    }
    return null;
  } catch {
    return null;
  }
}

export function normalizeDroppedPath(value: string): string {
  const clean = value.trim();
  if (!/^file:\/\//i.test(clean)) return clean;
  try {
    const url = new URL(clean);
    const pathname = decodeURIComponent(url.pathname);
    if (url.hostname) return `\\\\${url.hostname}${pathname.replace(/\//g, "\\")}`;
    return pathname.replace(/^\/([a-z]:)/i, "$1").replace(/\//g, "\\");
  } catch {
    return clean.replace(/^file:\/\/\/?/i, "").replace(/\//g, "\\");
  }
}
