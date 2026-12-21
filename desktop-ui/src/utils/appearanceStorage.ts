export interface AppearanceSettings {
  theme: "dark" | "light";
  accentColor: string;
  bgColor: string;
  bgMode: "color" | "wallpaper" | "transparent";
  wallpaper: string;
  wallpaperBlur: number;
  wallpaperMaskColor: string;
  wallpaperMaskOpacity: number;
  sidebarColor?: string;
  sidebarOpacity?: number;
  transparentColor?: string;
  transparentOpacity?: number;
}

export function isColorLight(hex: string): boolean {
  const clean = (hex || "").replace("#", "");
  const full = clean.length === 3 ? clean.split("").map((c) => c + c).join("") : clean;
  const num = parseInt(full, 16);
  if (isNaN(num)) return false;
  const r = (num >> 16) & 255;
  const g = (num >> 8) & 255;
  const b = num & 255;
  return (r * 299 + g * 587 + b * 114) / 1000 > 135;
}

export function hexToRgba(hex: string, alpha: number): string {
  if (!hex) return `rgba(5, 4, 13, ${alpha})`;
  let clean = hex.replace("#", "").trim();
  if (clean.length === 3) {
    clean = clean.split("").map((c) => c + c).join("");
  }
  if (clean.length !== 6) {
    return `rgba(5, 4, 13, ${alpha})`;
  }
  const r = parseInt(clean.slice(0, 2), 16);
  const g = parseInt(clean.slice(2, 4), 16);
  const b = parseInt(clean.slice(4, 6), 16);
  if (isNaN(r) || isNaN(g) || isNaN(b)) {
    return `rgba(5, 4, 13, ${alpha})`;
  }
  return `rgba(${r}, ${g}, ${b}, ${alpha})`;
}

const DB_NAME = "janeconverter_appearance_db";
const DB_VERSION = 1;
const STORE_NAME = "appearance_store";
const SETTINGS_KEY = "current_appearance";

function getDB(): Promise<IDBDatabase | null> {
  if (typeof window === "undefined" || !window.indexedDB) {
    return Promise.resolve(null);
  }
  return new Promise((resolve) => {
    try {
      const request = window.indexedDB.open(DB_NAME, DB_VERSION);
      request.onupgradeneeded = () => {
        const db = request.result;
        if (!db.objectStoreNames.contains(STORE_NAME)) {
          db.createObjectStore(STORE_NAME);
        }
      };
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => resolve(null);
    } catch {
      resolve(null);
    }
  });
}

/**
 * Persists appearance settings both to IndexedDB (for large wallpaper data without quota limits)
 * and to localStorage (for fast synchronous retrieval on startup).
 * Returns true if both storage tiers succeeded, or false if storage quota/error occurred.
 */
export async function saveAppearanceToStorage(settings: AppearanceSettings): Promise<boolean> {
  let localStorageSuccess = true;
  if (typeof window !== "undefined") {
    // Save small configuration values safely with individual try/catches
    try { window.localStorage.setItem("janeconverter.theme", settings.theme); } catch { localStorageSuccess = false; }
    try { window.localStorage.setItem("janeconverter.accentColor", settings.accentColor); } catch { localStorageSuccess = false; }
    try { window.localStorage.setItem("janeconverter.bgColor", settings.bgColor); } catch { localStorageSuccess = false; }
    try { window.localStorage.setItem("janeconverter.bgMode", settings.bgMode); } catch { localStorageSuccess = false; }
    try { window.localStorage.setItem("janeconverter.wallpaperBlur", String(settings.wallpaperBlur)); } catch { localStorageSuccess = false; }
    try { window.localStorage.setItem("janeconverter.wallpaperMaskColor", settings.wallpaperMaskColor); } catch { localStorageSuccess = false; }
    try { window.localStorage.setItem("janeconverter.wallpaperMaskOpacity", String(settings.wallpaperMaskOpacity)); } catch { localStorageSuccess = false; }
    try { window.localStorage.setItem("janeconverter.sidebarColor", settings.sidebarColor ?? "#05040d"); } catch { localStorageSuccess = false; }
    try { window.localStorage.setItem("janeconverter.sidebarOpacity", String(settings.sidebarOpacity ?? 45)); } catch { localStorageSuccess = false; }
    try { window.localStorage.setItem("janeconverter.transparentColor", settings.transparentColor ?? "#02000a"); } catch { localStorageSuccess = false; }
    try { window.localStorage.setItem("janeconverter.transparentOpacity", String(settings.transparentOpacity ?? 60)); } catch { localStorageSuccess = false; }

    // Clean up legacy typo keys if present
    try {
      window.localStorage.removeItem("janecoverter.wallpaper");
      window.localStorage.removeItem("janecoverter.bgMode");
    } catch {}

    // Only save wallpaper to localStorage if it fits; if it exceeds quota, IndexedDB will maintain it
    try {
      window.localStorage.setItem("janeconverter.wallpaper", settings.wallpaper);
    } catch {
      // Quota exceeded for large image in localStorage - IndexedDB is primary backing store
    }
  }

  const db = await getDB();
  if (!db) return localStorageSuccess;

  try {
    return await new Promise<boolean>((resolve) => {
      try {
        const tx = db.transaction(STORE_NAME, "readwrite");
        const store = tx.objectStore(STORE_NAME);
        const req = store.put(settings, SETTINGS_KEY);
        req.onerror = () => resolve(false);
        tx.oncomplete = () => resolve(true);
        tx.onerror = () => resolve(false);
        tx.onabort = () => resolve(false);
      } catch {
        resolve(false);
      }
    });
  } finally {
    try { db.close(); } catch {}
  }
}

/**
 * Loads appearance settings from IndexedDB, falling back to localStorage if IndexedDB is empty.
 */
export async function loadAppearanceFromStorage(): Promise<Partial<AppearanceSettings> | null> {
  const db = await getDB();
  if (db) {
    let fromIdb: AppearanceSettings | null = null;
    try {
      fromIdb = await new Promise<AppearanceSettings | null>((resolve) => {
        try {
          const tx = db.transaction(STORE_NAME, "readonly");
          const store = tx.objectStore(STORE_NAME);
          const req = store.get(SETTINGS_KEY);
          let result: AppearanceSettings | null = null;
          req.onsuccess = () => {
            result = (req.result as AppearanceSettings) ?? null;
          };
          req.onerror = () => resolve(null);
          tx.oncomplete = () => resolve(result);
          tx.onerror = () => resolve(null);
          tx.onabort = () => resolve(null);
        } catch {
          resolve(null);
        }
      });
    } finally {
      try { db.close(); } catch {}
    }

    if (fromIdb) {
      return fromIdb;
    }
  }

  // Fallback to localStorage (supports both modern janeconverter.* and legacy janecoverter.* keys)
  if (typeof window !== "undefined") {
    try {
      const getPref = (key: string) => window.localStorage.getItem(`janeconverter.${key}`) ?? window.localStorage.getItem(`janecoverter.${key}`);
      const wallpaper = getPref("wallpaper") || "";
      const rawBgMode = getPref("bgMode");
      const bgMode = rawBgMode === "color" || rawBgMode === "wallpaper" || rawBgMode === "transparent" ? rawBgMode : "color";
      const accentColor = getPref("accentColor") || undefined;
      const bgColor = getPref("bgColor") || undefined;
      const theme = (getPref("theme") as "dark" | "light") || undefined;
      const rawBlur = getPref("wallpaperBlur");
      const wallpaperBlur = rawBlur !== null && rawBlur !== undefined ? parseInt(rawBlur, 10) : undefined;
      const wallpaperMaskColor = getPref("wallpaperMaskColor") || undefined;
      const rawOpacity = getPref("wallpaperMaskOpacity");
      const wallpaperMaskOpacity = rawOpacity !== null && rawOpacity !== undefined ? parseInt(rawOpacity, 10) : undefined;
      const sidebarColor = getPref("sidebarColor") || undefined;
      const rawSidebarOpacity = getPref("sidebarOpacity");
      const sidebarOpacity = rawSidebarOpacity !== null && rawSidebarOpacity !== undefined ? parseInt(rawSidebarOpacity, 10) : undefined;
      const transparentColor = getPref("transparentColor") || undefined;
      const rawTransparentOpacity = getPref("transparentOpacity");
      const transparentOpacity = rawTransparentOpacity !== null && rawTransparentOpacity !== undefined ? parseInt(rawTransparentOpacity, 10) : undefined;

      return {
        theme,
        accentColor,
        bgColor,
        bgMode,
        wallpaper,
        wallpaperBlur: wallpaperBlur !== undefined && !isNaN(wallpaperBlur) ? wallpaperBlur : undefined,
        wallpaperMaskColor,
        wallpaperMaskOpacity: wallpaperMaskOpacity !== undefined && !isNaN(wallpaperMaskOpacity) ? wallpaperMaskOpacity : undefined,
        sidebarColor,
        sidebarOpacity: sidebarOpacity !== undefined && !isNaN(sidebarOpacity) ? sidebarOpacity : undefined,
        transparentColor,
        transparentOpacity: transparentOpacity !== undefined && !isNaN(transparentOpacity) ? transparentOpacity : undefined,
      };
    } catch {
      return null;
    }
  }

  return null;
}

/**
 * Clears persisted appearance settings from both storage tiers.
 */
export async function clearAppearanceStorage(): Promise<void> {
  if (typeof window !== "undefined") {
    try {
      for (const prefix of ["janeconverter", "janecoverter"]) {
        window.localStorage.removeItem(`${prefix}.wallpaper`);
        window.localStorage.setItem(`${prefix}.bgMode`, "color");
        window.localStorage.setItem(`${prefix}.wallpaperBlur`, "20");
        window.localStorage.setItem(`${prefix}.wallpaperMaskColor`, "#000000");
        window.localStorage.setItem(`${prefix}.wallpaperMaskOpacity`, "50");
        window.localStorage.setItem(`${prefix}.sidebarColor`, "#05040d");
        window.localStorage.setItem(`${prefix}.sidebarOpacity`, "45");
        window.localStorage.setItem(`${prefix}.transparentColor`, "#02000a");
        window.localStorage.setItem(`${prefix}.transparentOpacity`, "60");
      }
    } catch {}
  }

  const db = await getDB();
  if (!db) return;

  try {
    await new Promise<void>((resolve) => {
      try {
        const tx = db.transaction(STORE_NAME, "readwrite");
        const store = tx.objectStore(STORE_NAME);
        const req = store.delete(SETTINGS_KEY);
        req.onerror = () => resolve();
        tx.oncomplete = () => resolve();
        tx.onerror = () => resolve();
        tx.onabort = () => resolve();
      } catch {
        resolve();
      }
    });
  } finally {
    try { db.close(); } catch {}
  }
}
