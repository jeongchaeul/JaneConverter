import {
  Hct,
  QuantizerCelebi,
  SchemeExpressive,
  SchemeMonochrome,
  SchemeNeutral,
  SchemeTonalSpot,
  SchemeVibrant,
  Score,
  argbFromHex,
  hexFromArgb,
} from "@material/material-color-utilities";
import type { DynamicScheme } from "@material/material-color-utilities";

export type MatugenScheme = "tonal-spot" | "vibrant" | "expressive" | "neutral" | "monochrome";
export type MatugenTone = "dark" | "light";

export interface MatugenPalette {
  sourceColor: string;
  accentColor: string;
  bgColor: string;
  maskColor: string;
  sidebarColor: string;
  secondaryColor: string;
  tertiaryColor: string;
  tone: MatugenTone;
  scheme: MatugenScheme;
}

export const DEFAULT_MATUGEN_SEED = "#c52b68";

export const MATUGEN_SCHEMES: Array<{
  id: MatugenScheme;
  label: string;
  description: string;
}> = [
  {
    id: "tonal-spot",
    label: "Tonal Spot",
    description: "Balanced Material You default with soft tonal accents.",
  },
  {
    id: "vibrant",
    label: "Vibrant",
    description: "Saturated, energetic accents pulled toward the seed hue.",
  },
  {
    id: "expressive",
    label: "Expressive",
    description: "Playful hue shifts across secondary and tertiary roles.",
  },
  {
    id: "neutral",
    label: "Neutral",
    description: "Muted, low-chroma surfaces with a gentle accent.",
  },
  {
    id: "monochrome",
    label: "Mono",
    description: "Grayscale surfaces with a high-contrast tonal accent.",
  },
];

const MAX_ANALYSIS_DIMENSION = 128;
const VALID_SCHEMES = new Set<MatugenScheme>(MATUGEN_SCHEMES.map((item) => item.id));

function normalizeHex(hex: string): string | null {
  if (typeof hex !== "string") return null;
  const match = /^#?([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$/.exec(hex.trim());
  if (!match) return null;
  let value = match[1].toLowerCase();
  if (value.length === 3) {
    value = value
      .split("")
      .map((char) => char + char)
      .join("");
  }
  return `#${value}`;
}

function resolveScheme(scheme: MatugenScheme): MatugenScheme {
  return VALID_SCHEMES.has(scheme) ? scheme : "tonal-spot";
}

function createDynamicScheme(
  scheme: MatugenScheme,
  sourceColorHct: Hct,
  isDark: boolean,
): DynamicScheme {
  const contrastLevel = 0.0;
  switch (scheme) {
    case "vibrant":
      return new SchemeVibrant(sourceColorHct, isDark, contrastLevel);
    case "expressive":
      return new SchemeExpressive(sourceColorHct, isDark, contrastLevel);
    case "neutral":
      return new SchemeNeutral(sourceColorHct, isDark, contrastLevel);
    case "monochrome":
      return new SchemeMonochrome(sourceColorHct, isDark, contrastLevel);
    case "tonal-spot":
    default:
      return new SchemeTonalSpot(sourceColorHct, isDark, contrastLevel);
  }
}

/**
 * Extracts suitable seed colors from visible RGBA pixels using the Material You
 * quantizer and scoring pipeline. Pixels with alpha below 128 are ignored.
 */
export function extractSeedColorsFromPixels(
  pixels: Uint8ClampedArray,
  maxColors = 4,
): string[] {
  if (!pixels || pixels.length < 4) {
    return [DEFAULT_MATUGEN_SEED];
  }

  const argbPixels: number[] = [];
  for (let i = 0; i + 3 < pixels.length; i += 4) {
    const alpha = pixels[i + 3];
    if (alpha < 128) continue;
    const red = pixels[i] & 0xff;
    const green = pixels[i + 1] & 0xff;
    const blue = pixels[i + 2] & 0xff;
    argbPixels.push(((0xff << 24) | (red << 16) | (green << 8) | blue) >>> 0);
  }

  if (argbPixels.length === 0) {
    return [DEFAULT_MATUGEN_SEED];
  }

  const desired = Math.max(1, Math.floor(maxColors));
  const quantized = QuantizerCelebi.quantize(argbPixels, 128);
  const scored = Score.score(quantized, { desired });

  const seen = new Set<string>();
  const seeds: string[] = [];
  for (const argb of scored) {
    const hex = hexFromArgb(argb).toLowerCase();
    if (!seen.has(hex)) {
      seen.add(hex);
      seeds.push(hex);
    }
    if (seeds.length >= desired) break;
  }

  return seeds.length > 0 ? seeds : [DEFAULT_MATUGEN_SEED];
}

/**
 * Generates a Material You dynamic palette for JaneConverter from a seed hex color.
 */
export function generateMatugenPalette(
  seedHex: string,
  scheme: MatugenScheme = "tonal-spot",
  tone: MatugenTone = "dark",
): MatugenPalette {
  const safeSeed = normalizeHex(seedHex) ?? DEFAULT_MATUGEN_SEED;
  const safeScheme = resolveScheme(scheme);
  const isDark = tone !== "light";
  const sourceColorHct = Hct.fromInt(argbFromHex(safeSeed));
  const dynamicScheme = createDynamicScheme(safeScheme, sourceColorHct, isDark);

  const accentColor = hexFromArgb(dynamicScheme.primary);
  const secondaryColor = hexFromArgb(dynamicScheme.secondary);
  const tertiaryColor = hexFromArgb(dynamicScheme.tertiary);
  const bgColor = hexFromArgb(dynamicScheme.surface);
  const maskColor = hexFromArgb(
    isDark ? dynamicScheme.surfaceContainerLowest : dynamicScheme.surface,
  );
  const sidebarColor = hexFromArgb(
    isDark ? dynamicScheme.surfaceContainerLow : dynamicScheme.surfaceContainer,
  );

  return {
    sourceColor: safeSeed,
    accentColor,
    bgColor,
    maskColor,
    sidebarColor,
    secondaryColor,
    tertiaryColor,
    tone: isDark ? "dark" : "light",
    scheme: safeScheme,
  };
}

function loadImage(imageUrl: string): Promise<HTMLImageElement> {
  return new Promise((resolve, reject) => {
    if (!imageUrl) {
      reject(new Error("No wallpaper image is selected."));
      return;
    }
    const image = new Image();
    if (!imageUrl.startsWith("data:")) {
      image.crossOrigin = "anonymous";
    }
    image.onload = () => resolve(image);
    image.onerror = () => reject(new Error("Could not load the wallpaper image."));
    image.src = imageUrl;
  });
}

/**
 * Loads a wallpaper image, samples up to 128x128 pixels, extracts candidate
 * seeds, and builds a Matugen palette from the top candidate.
 */
export async function extractMatugenPaletteFromImage(
  imageUrl: string,
  scheme: MatugenScheme = "tonal-spot",
  tone: MatugenTone = "dark",
): Promise<{ palette: MatugenPalette; candidates: string[] }> {
  if (typeof document === "undefined") {
    throw new Error("Image analysis is only available in a browser environment.");
  }

  const image = await loadImage(imageUrl);
  const naturalWidth = image.naturalWidth || image.width;
  const naturalHeight = image.naturalHeight || image.height;
  if (!naturalWidth || !naturalHeight) {
    throw new Error("Wallpaper image has no readable dimensions.");
  }

  const scale = Math.min(1, MAX_ANALYSIS_DIMENSION / Math.max(naturalWidth, naturalHeight));
  const width = Math.max(1, Math.round(naturalWidth * scale));
  const height = Math.max(1, Math.round(naturalHeight * scale));

  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  const context = canvas.getContext("2d", { willReadFrequently: true });
  if (!context) {
    throw new Error("Could not create a canvas context to analyze the wallpaper.");
  }

  context.drawImage(image, 0, 0, width, height);
  let imageData: ImageData;
  try {
    imageData = context.getImageData(0, 0, width, height);
  } catch {
    throw new Error("Wallpaper pixels are blocked by cross-origin restrictions.");
  }

  const candidates = extractSeedColorsFromPixels(imageData.data, 4);
  const palette = generateMatugenPalette(
    candidates[0] ?? DEFAULT_MATUGEN_SEED,
    scheme,
    tone,
  );
  return { palette, candidates };
}
