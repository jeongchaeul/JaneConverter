import { describe, expect, it } from "vitest";
import {
  DEFAULT_MATUGEN_SEED,
  MATUGEN_SCHEMES,
  extractSeedColorsFromPixels,
  generateMatugenPalette,
  type MatugenScheme,
} from "./matugen";

const HEX_PATTERN = /^#[0-9a-f]{6}$/;

function relativeLuminance(hex: string): number {
  const clean = hex.replace("#", "");
  const channels = [0, 2, 4].map((offset) => parseInt(clean.slice(offset, offset + 2), 16) / 255);
  const [r, g, b] = channels.map((value) =>
    value <= 0.03928 ? value / 12.92 : Math.pow((value + 0.055) / 1.055, 2.4),
  );
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

describe("matugen palette generation", () => {
  const schemes: MatugenScheme[] = [
    "tonal-spot",
    "vibrant",
    "expressive",
    "neutral",
    "monochrome",
  ];

  it("exposes all five Material You scheme options", () => {
    expect(MATUGEN_SCHEMES.map((item) => item.id)).toEqual(schemes);
    expect(MATUGEN_SCHEMES.map((item) => item.label)).toEqual([
      "Tonal Spot",
      "Vibrant",
      "Expressive",
      "Neutral",
      "Mono",
    ]);
  });

  it("generates valid palettes for every scheme in dark and light tones", () => {
    for (const scheme of schemes) {
      const dark = generateMatugenPalette("#06b6d4", scheme, "dark");
      const light = generateMatugenPalette("#06b6d4", scheme, "light");

      for (const palette of [dark, light]) {
        expect(palette.scheme).toBe(scheme);
        expect(palette.sourceColor).toBe("#06b6d4");
        for (const value of [
          palette.accentColor,
          palette.bgColor,
          palette.maskColor,
          palette.sidebarColor,
          palette.secondaryColor,
          palette.tertiaryColor,
        ]) {
          expect(value).toMatch(HEX_PATTERN);
        }
      }

      expect(dark.tone).toBe("dark");
      expect(light.tone).toBe("light");
      expect(relativeLuminance(dark.bgColor)).toBeLessThan(relativeLuminance(light.bgColor));
    }
  });

  it("falls back to the default seed for invalid hex input", () => {
    const palette = generateMatugenPalette("not-a-color", "tonal-spot", "dark");
    expect(palette.sourceColor).toBe(DEFAULT_MATUGEN_SEED);
    expect(palette.accentColor).toMatch(HEX_PATTERN);
  });
});

describe("matugen seed extraction", () => {
  it("extracts visible colors and ignores fully transparent pixels", () => {
    const pixels = new Uint8ClampedArray(64 * 4);
    for (let i = 0; i < 48; i += 1) {
      const offset = i * 4;
      pixels[offset] = 6;
      pixels[offset + 1] = 182;
      pixels[offset + 2] = 212;
      pixels[offset + 3] = 255;
    }
    for (let i = 48; i < 64; i += 1) {
      const offset = i * 4;
      pixels[offset] = 255;
      pixels[offset + 1] = 0;
      pixels[offset + 2] = 0;
      pixels[offset + 3] = 10;
    }

    const seeds = extractSeedColorsFromPixels(pixels, 4);
    expect(seeds.length).toBeGreaterThan(0);
    expect(seeds.length).toBeLessThanOrEqual(4);
    expect(new Set(seeds).size).toBe(seeds.length);
    for (const seed of seeds) {
      expect(seed).toMatch(HEX_PATTERN);
      expect(seed).not.toBe("#ff0000");
    }
    expect(seeds[0]).toBe("#06b6d4");
  });

  it("returns the fallback seed when every pixel is transparent", () => {
    const pixels = new Uint8ClampedArray(16 * 4);
    for (let i = 0; i < 16; i += 1) {
      pixels[i * 4] = 200;
      pixels[i * 4 + 1] = 40;
      pixels[i * 4 + 2] = 90;
      pixels[i * 4 + 3] = 0;
    }
    expect(extractSeedColorsFromPixels(pixels, 4)).toEqual([DEFAULT_MATUGEN_SEED]);
    expect(extractSeedColorsFromPixels(new Uint8ClampedArray(), 4)).toEqual([
      DEFAULT_MATUGEN_SEED,
    ]);
  });
});
