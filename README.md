# JaneConverter

<p align="center">
  <img src="assets/icon.png" width="128" height="128" alt="JaneConverter application icon" />
</p>

<p align="center">
  <strong>Universal Media Downloader & Creator Studio Suite (Media, 3D, Documents & DAW Project Utilities)</strong>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Platform-Windows%2010%2F11%20%7C%20Linux%20%7C%20macOS-blue?style=flat-square" alt="Platform" />
  <img src="https://img.shields.io/badge/Python-3.10%2B-blueviolet?style=flat-square" alt="Python" />
  <img src="https://img.shields.io/badge/Acceleration-NVENC%20%7C%20AMF%20%7C%20QSV%20%7C%20VAAPI-success?style=flat-square" alt="Hardware Acceleration" />
  <br />
  <img src="https://img.shields.io/badge/Audio-MP3%20%7C%20WAV%20%7C%20FLAC%20%7C%20AAC%20%7C%20Opus%20%7C%20more-orange?style=flat-square" alt="Audio Formats" />
  <img src="https://img.shields.io/badge/Video-MP4%20%7C%20MKV%20%7C%20WebM%20%7C%20AVI%20%7C%20MOV%20%7C%20more-red?style=flat-square" alt="Video Formats" />
  <img src="https://img.shields.io/badge/Image-JFIF%20%7C%20PNG%20%7C%20WebP%20%7C%20TIFF%20%7C%20more-green?style=flat-square" alt="Image Formats" />
</p>

> *"JaneConverter is tailored specifically for my personal needs and convenience. But I wanted to share it because it can be useful. I don't have a particular goal, it's just my personal toolbox. If you find it useful, then that's great."*  
> — **Jane Cerys** (`project//aspyr`)
> 
> *For architecture, development commands, and contributor guidelines, see [AGENTS.md](AGENTS.md).*

JaneConverter is an all-in-one personal creator toolbox spanning high-precision media conversion, pro video/HDR, next-gen images and camera RAW, studio audio DSP, general 3D interchange, RenderWare asset authoring (`.dff` / `.txd`), universal documents, data, archives and fonts, DAW project utilities (FL Studio `.flp` & Ableton Live `.als`), and universal media ingestion. It runs 100% locally with zero telemetry via a native desktop app (Tauri 2 + React) or the Python CLI engine.

[Latest Release](https://github.com/jeongchaeul/JaneConverter/releases/latest) · [User Manual](USER_MANUAL.md) · [FAQ](FAQ.md) · [Changelog](CHANGELOG.md) · [Rebuild Guide](packaging/REBUILD.md) · [Adaptive Resilience Engine](docs/MAHORAGA_ENGINE.md)

<p align="center">
  <img src="docs/photos/Screenshot_260.png" alt="JaneConverter Desktop UI" width="94%" />
</p>

---

## Features

- **Universal Media Transcoding**: 15+ audio outputs (WAV, FLAC, MP3, AAC, Opus, AIFF...), 15+ video outputs (MP4, MKV, WebM, MOV, AVI, MXF...) with decoupled video codecs (`h264`, `hevc`, `av1`, `vp9`, `prores`, `dnxhr`, `ffv1`), and image outputs including PNG, WebP, JPG, TIFF, GIF, BMP, ICO, TGA, AVIF, HEIC/HEIF, JXL, and single or multi-image PDF.
- **Pro Video, 10-Bit Color & HDR**: Decoupled `--video-codec` selection with HEVC (`hvc1` tag plus GPU encoders), AV1, VP9, ProRes, DNxHR, and FFV1, 10-bit color (`yuv420p10le`, `p010le`, and other 10-bit pixel formats), HDR metadata preservation, `tonemap-sdr` conversion, and one-click `HEVC 10-bit`, `ProRes 422 HQ`, and `FFV1 Lossless` presets.
- **Streams, Subtitles, Surround & Transforms**: `--probe-streams` inspection, multi-track `--audio-tracks`, surround `--audio-channels` preservation, `original` and 192 kHz sample rates, subtitle copy/convert/burn/extract/strip plus standalone `srt`/`vtt`/`ass`/`ssa` conversion, `fps`, `crop`, `rotate`, `deinterlace`, `watermark`, `concat`, and allowlisted custom `-vf`/`-af` chains.
- **Next-Gen Images, Vector & RAW**: Capability-probed AVIF, HEIC/HEIF, and JXL encode and decode, single and multi-image PDF, SVG rasterization, camera RAW inputs (`.dng`, `.cr2`, `.cr3`, `.nef`, `.arw`, `.raf`, `.orf`), real quality controls (`best`/`high`/`balanced`/`small` plus numeric 1-100), lossless WebP/AVIF/JXL, resize (`WxH[:fit|:fill|:exact]`), EXIF/GPS stripping that keeps ICC profiles, and configurable megapixel and frame ceilings.
- **General 3D Interchange**: `General 3D Interchange` mode in 3D Studio plus `--mesh-convert` with a pure-Python OBJ/STL/PLY/GLB fast path (no Blender required) and headless Blender for FBX, DAE, USDZ, ABC, BLEND, PMX, and PMD with optional decimation and texture packing.
- **Universal Documents & Files**: `Documents & Files` tab with drag-and-drop auto-routing plus `--universal-convert` covering documents (`MD`, `HTML`, `TXT`, `DOCX`, `PDF` built in, with auto-detected Pandoc and LibreOffice for `RST`, `RTF`, `ODT`, `EPUB`), data (`CSV`, `TSV`, `JSON`, `JSONL`, `XML`, `TOML`, `YAML`, `XLSX`, `SQLite`), hardened archives (`ZIP`, `TAR.*`, `7Z` with zip-slip and decompression-bomb guards), and fonts (`TTF`, `OTF`, `WOFF`, `WOFF2`).
- **Studio Audio Engineering**: EBU R128 loudness normalization (`-14 LUFS`), dynamic true-peak limiting (`-1.0 dBTP`), SoX resampling, and instant stream copying (`-c copy`) when re-encoding is unnecessary.
- **Harmonic Exciter (High-End Sparkle)**: Analog-modeled exciter (`aexciter`, 7.5–20 kHz) to synthesize perceptual air, openness, and cymbal shimmer on lossy rips.
- **Hardware Acceleration**: Automatic GPU encoding via NVIDIA NVENC, AMD AMF, Intel QSV, Apple VideoToolbox, or Linux VAAPI (H.264 and HEVC, plus AV1 on NVENC/AMF/QSV), backed by self-healing CPU software fallback (`libx264`, `libx265`, `libsvtav1`).
- **Social & Media Ingestion**: Resilient extractors for YouTube, SoundCloud, Instagram, Pinterest (`news_hub`, boards, pins), Facebook albums, TikTok, X/Twitter, Reddit, and ephemeral live stories.
- **Streaming Catalog Resolution**: Matches Spotify and Apple Music URLs against public studio masters on YouTube Music and SoundCloud, tagging files with official ISRC metadata and 1400×1400+ artwork.
- **3D / RenderWare Studio (GTA Modding Suite)**:
  - **DFF / TXD Converter**: Converts MMD (`.pmx`, `.pmd`), Blender (`.blend`), and interchange 3D meshes (`.fbx`, `.obj`, `.glb`, `.gltf`, `.dae`, `.stl`, `.ply`, `.x3d`), `.zip` packs, and model folders into size-budgeted `.dff` models plus `.txd` texture dictionaries for GTA: San Andreas (RenderWare 3.6.0.3), GTA: Vice City, GTA III, Generic RenderWare 3.6, and rigged GTA SA / SA-MP Ped Skins.
  - **RenderWare Inspector**: Reads existing `.dff` and `.txd` files and reports structure, version stamps, geometry counts, materials, and texture entries.
  - **Headless Blender Integration**: Auto-detects Blender natively (standard installs, `PATH`, `JANECONVERTER_BLENDER_PATH`, custom path override, and the Windows Uninstall registry), caches detection in-process, and offers one-click `mmd_tools` / `DragonFF` add-on setup.
- **Studio DAW Tools (Producer Suite)**:
  - **FL Studio (.flp) Downgrader**: Bit-level binary chunk parser and header patcher enabling cross-version collaboration across FL Studio 24, 21, 20, and 12.
  - **Ableton Live (.als) Migrator (Experimental)**: Gzip XML stream inspector and version retargeter that reads Live 12 / 11 / 10 / 9 projects and retargets them to Live 11, 10, or 9, with optional in-place backup. Fully wired in both CLI and desktop UI.
- **Queue & Export Library**: Drag-and-drop batch processing, real-time conversion progress, and structured local storage with 1-click explorer actions.
- **Browser Bridge Companion**: Optional extension to route authenticated media streams and live stories from browser tabs over a local loopback port (`127.0.0.1`).

---

## Adaptive Resilience Architecture

JaneConverter features an adaptive recovery architecture (internally codenamed the Mahoraga Engine). In real-world media ingestion, failures are common: JavaScript signature challenges (`nsig`), login walls, rate limits, audio container quirks, or GPU driver crashes.

Instead of failing, JaneConverter rotates through multi-tiered recovery cascades:

1. **Stream Extraction & Network**: Runtime JS signature deciphering via `yt-dlp-ejs`, universal format cascades (`bv*+ba/b/best`), and bounded jittered backoff.
2. **Authenticated Sessions**: Guest-first by default; ephemeral in-memory session borrowing for age-gated/private media, with fallback to the Browser Bridge.
3. **Catalog Matching**: Token normalization, Levenshtein distance verification, and strict ±15-second duration variance filters for Spotify and Apple Music.
4. **Autonomous DOM Scraping**: Headless sandboxed browser view with synthetic 5-stage pointer sequences (`pointerdown` &rarr; `click`) and modal dismissal for dynamic React carousels.
5. **Transcoder & Hardware**: Seamless GPU-to-CPU failover, artwork normalization for FFmpeg muxing, and lossless container remuxing before re-encoding.
6. **Host OS Resiliency**: Windows file lock collision retry loops (`WinError 32/33`), atomic temporary staging, and `ffprobe` stream integrity verification.

*For full details, see the [Adaptive Resilience Engine Reference](docs/MAHORAGA_ENGINE.md).*

---

## Interface Preview

| Converted Media Library | Video Presets & Trimming |
| :---: | :---: |
| <img src="docs/photos/Screenshot_270.png" width="100%" alt="Converted Media Library" /> | <img src="docs/photos/Screenshot_268.png" width="100%" alt="Video Presets and Trimming" /> |

| Hardware Acceleration & Sessions | Theme Customization |
| :---: | :---: |
| <img src="docs/photos/Screenshot_272.png" width="100%" alt="GPU and Session Settings" /> | <img src="docs/photos/Screenshot_274.png" width="100%" alt="Custom Theme Colors" /> |

---

## Platform Support

### Tier 1: Officially Verified & Maintained Major Platforms
Stress-tested under the Rule of 7 and actively verified across releases:

| Platform | Supported Media | Extraction Route | Status |
| :--- | :--- | :--- | :--- |
| **YouTube, SoundCloud** | Audio, Video, Playlists | yt-dlp + bundled Node.js runtime | Verified on v2.3.6 (Nov 2026) |
| **Spotify, Apple Music** | Tracks, Albums, Playlists | Catalog Metadata + Public Stream Matching | Verified on v2.3.6 (Nov 2026) |
| **Instagram** | Photos, Reels, Audio | Guest Scraper & Internal API + Video Handoff | Verified on v2.3.6 (Nov 2026) |
| **Facebook** | Photos, Albums, Reels | Sandboxed Guest View + Grid Scraper | Verified on v2.3.6 (Nov 2026) |
| **Stories (IG / FB)** | Ephemeral Stories, Video Segments | Signed-in session (Session Recovery, opt-in) | Verified on v2.3.6 (Nov 2026) |
| **TikTok** | Photos, Slideshows, Videos, Audio | Direct Stream Extractor + yt-dlp fallback | Verified on v2.3.6 (Nov 2026) |
| **Pinterest** | Pins, Collections (`news_hub`), Boards | Direct API / Candidate Probe + CDN Fallback | Verified on v2.3.6 (Nov 2026) |
| **X/Twitter** | Photos, Galleries, Videos | Direct Extractor / Guest Scraper | Verified on v2.3.6 (Nov 2026) |
| **Reddit** | Videos, Audio, Galleries, Posts | Direct Stream Extractor + Guest Scraper | Verified on v2.3.6 (Nov 2026) |

### Universal Open Web & Adult / 18+ Ingestion (Unrestricted)
JaneConverter is **not restricted to the platforms above**. Its ingestion engine is inherently universal:
- **Thousands of Unlisted & Niche Websites:** Powered by `yt-dlp`'s 1,800+ extractors, a generic media stream sniffer, and HLS (`.m3u8`) / DASH manifest assemblers.
- **Adult & 18+ Platforms:** Natively supports and downloads from adult platforms (Pornhub, XVideos, SpankBang, RedTube, Chaturbate recordings, etc.) via underlying stream engines.
- **Operational Reality:** Outside Tier 1 certified sites, open web and adult sites are expected to work out of the box via generic extraction without individual per-site certification.
- **Browser Bridge Sniffing:** For sites with aggressive bot guards or custom web players, clicking **Capture current media** (or **Enable Network Compatibility Mode**) in the Browser Bridge pipes authenticated streams directly from your active browser tab.

---

## Supported Formats

### Selectable Outputs
| Media Type | Formats |
| :--- | :--- |
| **Audio** | MP3, FLAC, WAV, AAC, OGG, M4A, Opus, AIFF, AIF, ALAC (`.m4a`), AC3, MP2, WMA, CAF, AU |
| **Video** | MP4, MKV, WebM, MOV, GIF, AVI, FLV, M4V, TS, M2TS, MPEG, MPG, VOB, 3GP, WMV, ASF, MXF, AV1 (`.mkv`) |
| **Video Codecs** | `h264`, `hevc` (with `hvc1` tag and GPU encoders), `av1`, `vp9`, `prores`, `dnxhr`, `ffv1` (container compatibility is validated per codec) |
| **Images** | JPG, JPEG, JFIF, PNG, WebP, BMP, TIF, TIFF, GIF, ICO, TGA, PPM, PGM, PBM, AVIF, HEIC, HEIF, JXL, PDF (single or multi-image) |

> **Capability note:** AVIF, HEIC/HEIF, and JXL encoding is capability-probed at runtime and requires the matching optional plugin or FFmpeg encoder. When a format is unavailable the engine reports a clear, actionable message instead of a generic FFmpeg error. PSD, QOI, SVG, and camera RAW (`.dng`, `.cr2`, `.cr3`, `.nef`, `.arw`, `.raf`, `.orf`) are accepted as inputs and routed through the best available decoder.

### Recognized Local Inputs
- **Audio**: `.mp3`, `.flac`, `.wav`, `.aac`, `.ogg`, `.m4a`, `.opus`, `.aiff`, `.alac`, `.ac3`, `.wma`, `.caf`, `.m4b`, `.ape`, `.amr`, `.dts`, `.mka`, `.wv`, `.3ga`
- **Video**: `.mp4`, `.mkv`, `.webm`, `.mov`, `.gif`, `.avi`, `.flv`, `.m4v`, `.ts`, `.m2ts`, `.mpeg`, `.vob`, `.3gp`, `.wmv`, `.asf`, `.mxf`, `.avchd`, `.divx`, `.ogv`, `.rmvb`
- **Images**: `.jpg`, `.jpeg`, `.jfif`, `.png`, `.webp`, `.bmp`, `.tiff`, `.gif`, `.ico`, `.tga`, `.ppm`, `.apng`, `.avif`, `.heic`, `.heif`, `.jxl`, `.psd`, `.svg`, `.qoi`, `.pdf`, `.dng`, `.cr2`, `.cr3`, `.nef`, `.arw`, `.raf`, `.orf`
- **Subtitles**: `.srt`, `.vtt`, `.ass`, `.ssa` (copy, convert, burn, extract, or strip during video conversion, plus standalone conversion)
- **3D Models (RenderWare Studio)**: `.pmx`, `.pmd`, `.obj`, `.fbx`, `.gltf`, `.glb`, `.dae`, `.stl`, `.ply`, `.blend`, `.x3d`, `.zip` packs, and model folders as inputs; `.dff` and `.txd` for inspection
- **3D Interchange (`--mesh-convert`)**: `.obj`, `.fbx`, `.glb`, `.gltf`, `.dae`, `.stl`, `.ply`, `.abc`, `.usd`, `.usda`, `.usdc`, `.usdz`, `.x3d`, `.wrl`, `.blend`, `.pmx`, `.pmd` to `.glb`, `.gltf`, `.fbx`, `.obj`, `.stl`, `.ply`, `.dae`, `.usdz`, or `.abc`
- **Documents & Files**: Documents (`md`, `html`, `txt`, `rst`, `rtf`, `docx`, `odt`, `epub`, `pdf`), Data (`csv`, `tsv`, `json`, `jsonl`, `xml`, `toml`, `yaml`, `xlsx`, `sqlite`), Archives (`zip`, `tar`, `tar.gz`, `tar.bz2`, `tar.xz`, `tar.zst`, `7z`), Fonts (`ttf`, `otf`, `woff`, `woff2`)

### Universal Documents & Files
| Family | Formats | Backend |
| :--- | :--- | :--- |
| **Documents** | `md`, `html`, `txt`, `docx`, `pdf` (built in); `rst`, `rtf`, `odt`, `epub` (auto-detected Pandoc / LibreOffice) | Built-in converters plus optional Pandoc and LibreOffice |
| **Data** | `csv`, `tsv`, `json`, `jsonl`, `xml`, `toml`, `yaml`, `xlsx`, `sqlite` | Built-in Python converters (`yaml` and `openpyxl` optional for YAML and XLSX) |
| **Archives** | `zip`, `tar`, `tar.gz`, `tar.bz2`, `tar.xz`, `tar.zst`, `7z` | Built-in with zip-slip path traversal and decompression ratio guards; `7z` and `tar.zst` need optional `py7zr` / `zstandard` |
| **Fonts** | `ttf`, `otf`, `woff`, `woff2` | Optional `fontTools` and `brotli` |

### RenderWare Targets
| Preset | Target | RenderWare version / platform | Default combined `.dff` + `.txd` budget |
| :--- | :--- | :--- | :--- |
| `gtasa` | GTA: San Andreas | 3.6.0.3 / D3D9 | 3.2 MB |
| `gtavc` | GTA: Vice City | 3.4.0.3 / D3D8 | 3.2 MB |
| `gta3` | GTA III | 3.3.0.2 / D3D8 | 3.2 MB |
| `rw36` | Generic RenderWare 3.6 | 3.6.0.3 / D3D9 | 8.0 MB |
| `samp_skin` | GTA SA / SA-MP Ped Skin | 3.6.0.3 / D3D9, rigged | 8.0 MB |

---

## Session & Cookie Handling

- **Default (Guest Mode):** JaneConverter operates 100% anonymously by default without accessing browser profiles or reading cookies.
- **Optional Session Recovery (Settings &rarr; Browser & Sessions):** Used for age-restricted videos, private posts, and stories.
- **Ephemeral Session Privacy:** Creates an isolated temporary copy of the browser SQLite database to prevent file-locking collisions. Decrypted cookies are loaded into memory exclusively for the active extraction request and discarded immediately upon completion. Passwords and credentials are never requested, read, or saved.
- **Direct Edge & Chrome Cookie Access:** Configures `ApplicationBoundEncryptionEnabled` to `0` under `HKCU\Software\Policies` to allow standard DPAPI decryption for Chromium 127+. Completely optional, per-user, and can be toggled off at any time.
- **Browser Bridge:** Connects over a local loopback port (`127.0.0.1`) without reading or transmitting cookies; streams are forwarded directly from the user's active tab.

---

## Installation & Setup

Download pre-built packages from the [Releases page](https://github.com/jeongchaeul/JaneConverter/releases):
- **Windows x64**: `JaneConverter-<version>-windows-x64-setup.exe` (or standalone `.zip`)
- **Linux x86_64**: `JaneConverter-<version>-linux-x86_64.AppImage`
- **macOS**: `JaneConverter-<version>-macos-arm64.dmg` / `macos-x86_64.dmg`

Python, FFmpeg, FFprobe, and Node.js runtimes are bundled into standalone release builds.

### Linux & Wayland notes

JaneConverter ships its own runtime so it works on a fresh machine with no Python, FFmpeg or Node installed. If you would rather use your distro's packages, install them and the bundled copies are ignored in favour of whatever resolves on `PATH`.

**The window does not open, or you see `Could not create default EGL display`.** WebKitGTK 2.42 and later draw through a DMA-BUF renderer that assumes the GPU driver can map GBM buffers. On NVIDIA that often requires `nvidia_drm.modeset=1`, and without it the process dies before the window appears. The app disables that renderer by default to avoid this. If you want the faster compositing path back and your driver handles DMA-BUF correctly:

```bash
JANECONVERTER_ENABLE_DMABUF=1 ./JaneConverter-<version>-linux-x86_64.AppImage
```

**Wayland.** Some Wayland setups need the system Wayland client preloaded before the GUI will start:

```bash
LD_PRELOAD=/usr/lib/libwayland-client.so ./JaneConverter-<version>-linux-x86_64.AppImage
```

If the window still renders black or badly, force WebKit onto its simpler compositing path:

```bash
WEBKIT_DISABLE_COMPOSITING_MODE=1 ./JaneConverter-<version>-linux-x86_64.AppImage
```

**Diagnosing any launch problem.** Every launch writes its resolved paths to `<data root>/logs/native.log` (`~/.local/share/JaneConverter/logs/native.log` on a standard Linux setup). The same report prints to stdout and exits non-zero if the runtime did not resolve:

```bash
./JaneConverter-<version>-linux-x86_64.AppImage --self-check
```

Paste that output into a bug report. It names the project root, data root, Python engine and FFmpeg paths the app actually resolved, which is the fastest way to tell a packaging problem from an environment one.

---

## Development & CLI

```bash
# Setup
uv sync --locked
cd desktop-ui && npm ci

# Run Desktop UI in development
cd desktop-ui && npm run tauri:dev

# Run Python CLI conversion
uv run janeconverter --source "https://example.com/media" --format mp3

# FL Studio project downgrade CLI
uv run janeconverter --flp-inspect "project.flp"
uv run janeconverter --flp-downgrade "project.flp" --flp-target 21.2.3 --flp-build 4004

# Ableton Live project inspection / migration CLI
uv run janeconverter --als-inspect "project.als"
uv run janeconverter --als-migrate "project.als" --als-target 11

# RenderWare 3D conversion / inspection CLI
uv run janeconverter --rw-blender-detect
uv run janeconverter --rw-convert "model.pmx" --rw-output-dir rw_out --rw-preset gtasa
uv run janeconverter --rw-inspect "model.dff"

# Pro video, HDR, streams, subtitles and transforms
uv run janeconverter --source "input.mov" --format mp4 --video-codec hevc --color-depth 10bit --hdr-mode preserve
uv run janeconverter --source "input.mkv" --format mp4 --video-codec h264 --hdr-mode tonemap-sdr
uv run janeconverter --probe-streams "input.mkv"
uv run janeconverter --source "input.mkv" --format mkv --audio-tracks all --audio-channels preserve --subtitle-mode copy

# Next-gen images, resize and metadata stripping
uv run janeconverter --source "photo.png" --format avif --bitrate best --image-resize 1920x1080:fit --strip-metadata

# General 3D interchange and universal documents/files
uv run janeconverter --mesh-convert "model.obj" --mesh-format glb --mesh-decimate 0.5
uv run janeconverter --universal-convert "notes.md" --to pdf
uv run janeconverter --universal-convert "data.csv" --to json
uv run janeconverter --universal-detect

# Run test suites
uv run --locked pytest tests/ -v
cd desktop-ui && npm test -- --run
cargo test --manifest-path desktop-ui/src-tauri/Cargo.toml
```

RenderWare CLI also supports `--rw-batch`, `--rw-max-size-mb`, `--rw-verify-preview`, `--rw-blender-path`, and `--rw-setup-addons`. Phase 2 transform flags include `--fps`, `--crop`, `--rotate`, `--deinterlace`, `--watermark`, `--watermark-pos`, `--custom-vf`, `--custom-af`, and `--concat`. Image controls include `--image-capabilities`, `--image-lossless`, `--image-resize`, `--strip-metadata`, `--max-image-mp`, and `--max-frames`.

See [packaging/REBUILD.md](packaging/REBUILD.md) for instructions on compiling standalone binaries and packaging release artifacts.

---

## License

JaneConverter is an independent personal project developed by Jane Cerys (`project//aspyr`) and released under the [MIT License](LICENSE).
