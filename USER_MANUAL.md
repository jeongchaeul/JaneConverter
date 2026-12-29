# JaneConverter User Manual

A comprehensive guide to getting the most out of JaneConverter — the sovereign personal creator toolbox of Jane Cerys (`project//aspyr`).

---

## Table of Contents

1. [What is JaneConverter?](#1-what-is-janeconverter)
2. [Quick Start: Convert in 3 Steps](#2-quick-start-convert-in-3-steps)
3. [Music & Audio Ingestion](#3-music--audio-ingestion)
   - [Streaming Catalog Resolution (Spotify & Apple Music)](#streaming-catalog-resolution-spotify--apple-music)
   - [Playlists & Album Sets](#playlists--album-sets)
   - [Audio Formats, DSP & Loudness Normalization](#audio-formats-dsp--loudness-normalization)
4. [Video Ingestion & Hardware Transcoding](#4-video-ingestion--hardware-transcoding)
   - [Supported Video Platforms](#supported-video-platforms)
   - [Zero-Loss Stream Copy Mode](#zero-loss-stream-copy-mode)
   - [Time Trimming & Offsets](#time-trimming--offsets)
   - [Hardware Acceleration (GPU & CPU Fallback)](#hardware-acceleration-gpu--cpu-fallback)
   - [Pro Video Codecs, 10-Bit Color & HDR](#pro-video-codecs-10-bit-color--hdr)
   - [Streams, Subtitles, Surround & Transform Filters](#streams-subtitles-surround--transform-filters)
   - [Archival Vault Recovery (Deleted & Hidden Videos)](#archival-vault-recovery-deleted--hidden-videos)
5. [Photo, Asset & Gallery Ingestion](#5-photo-asset--gallery-ingestion)
   - [Pinterest Pins, Boards & Notification Hubs](#pinterest-pins-boards--notification-hubs)
   - [Instagram Multi-Photo Carousels](#instagram-multi-photo-carousels)
   - [Facebook Photo Albums & Multi-Image Posts](#facebook-photo-albums--multi-image-posts)
   - [Image Formats, Next-Gen Codecs, Vector, RAW & Controls](#image-formats-next-gen-codecs-vector-raw--controls)
6. [The Story Capturer: Ephemeral Live Stories](#6-the-story-capturer-ephemeral-live-stories)
   - [Overview & Architecture](#overview--architecture)
   - [Capturing Live Story Trays & Highlights](#capturing-live-story-trays--highlights)
   - [Guest Sessions vs Authenticated Cookies](#guest-sessions-vs-authenticated-cookies)
   - [Activation Gate & Terms of Usage](#activation-gate--terms-of-usage)
7. [Browser Cookies & Session Architecture](#7-browser-cookies--session-architecture)
   - [When Cookies Are Required](#when-cookies-are-required)
   - [Direct Edge & Chrome Cookie Access (Chromium 127+)](#direct-edge--chrome-cookie-access-chromium-127)
   - [Non-Chromium Browsers](#non-chromium-browsers)
   - [Volatile Memory Safety & Privacy Guarantees](#ephemeral-session-privacy-guarantees)
8. [DAW Tools: FL Studio (.flp) & Ableton Live (.als)](#8-daw-tools-fl-studio-flp--ableton-live-als)
   - [The Collaboration Lockout Problem](#the-collaboration-lockout-problem)
   - [Downgrading Workflow](#downgrading-workflow)
   - [Ableton Live (.als) Inspection & Migration](#ableton-live-als-inspection--migration)
   - [Technical Details & Plugin Compatibility](#technical-details--plugin-compatibility)
9. [3D / RenderWare Studio (DFF & TXD)](#9-3d--renderware-studio-dff--txd)
   - [Supported Inputs & Outputs](#supported-inputs--outputs)
   - [Target Presets & Size Budgets](#target-presets--size-budgets)
   - [Converting Models](#converting-models)
   - [Inspecting Existing DFF & TXD Files](#inspecting-existing-dff--txd-files)
   - [Headless Blender Setup & Add-ons](#headless-blender-setup--add-ons)
   - [General 3D Interchange](#general-3d-interchange)
   - [CLI Reference](#cli-reference)
10. [Documents & Files (Universal Converter)](#10-documents--files-universal-converter)
   - [Drag-and-Drop Auto-Routing](#drag-and-drop-auto-routing)
   - [Documents & Ebooks](#documents--ebooks)
   - [Structured Data & Spreadsheets](#structured-data--spreadsheets)
   - [Hardened Archives](#hardened-archives)
   - [Fonts](#fonts)
   - [CLI Reference](#cli-reference-1)
11. [Export Library & Storage Management](#11-export-library--storage-management)
12. [Presets & Format Reference Cheat Sheet](#12-presets--format-reference-cheat-sheet)
13. [Troubleshooting & Pro Tips](#13-troubleshooting--pro-tips)

---

## 1. What is JaneConverter?

JaneConverter is the sovereign, all-in-one personal creator toolbox engineered by and for **Jane Cerys** (`project//aspyr`). 

It is an engineering-first personal workstation built to eliminate friction across creative workflows:
- **Universal Media Ingestion:** Download high-definition video, lossy/lossless audio, photo carousels, and ephemeral stories from major platforms and open web sources without watermarks or rate-limit lockouts.
- **Studio-Grade Audio Engineering:** EBU R128 (-14 LUFS) loudness normalization, dynamic true-peak limiting (`-1.0 dBTP`), harmonic exciter, and bit-perfect FLAC/WAV masters.
- **Cross-Platform Catalog Matching:** Resolve Spotify and Apple Music URLs to locate public audio masters, stamping files with authoritative ID3 tags and high-resolution cover art.
- **DAW Project Utilities:** Downgrade newer FL Studio (`.flp`) projects for older FL Studio installations, and inspect or retarget Ableton Live (`.als`) projects across Live 12, 11, 10, and 9 to prevent collaboration lockouts.
- **3D / RenderWare Studio:** Convert MMD, Blender, and interchange 3D meshes, `.zip` packs, and model folders into size-budgeted `.dff` models and `.txd` texture dictionaries for GTA: San Andreas, GTA: Vice City, GTA III, Generic RenderWare 3.6, and rigged GTA SA / SA-MP ped skins, plus inspect existing `.dff`/`.txd` files. The **General 3D Interchange** mode also converts between OBJ, STL, PLY, GLB, FBX, DAE, USDZ, ABC, and other 3D formats.
- **Universal Documents & Files:** Convert documents, structured data, archives, and fonts from a dedicated `Documents & Files` tab with drag-and-drop auto-routing, or through the `--universal-convert` CLI.
- **Adaptive Resilience Engine (Mahoraga):** Multi-tiered fallback architecture that handles layout changes, signature updates, bot challenges, CDN expirations, and GPU memory exhaustion.
- **Archival Vault Recovery:** Scientific discovery pipeline querying Filmot, Wayback Machine (CDX), Ghostarchive, and Internet Archive collections (`archiveteam_youtube`) to index and recover deleted or unlisted media.

JaneConverter is local-first, telemetry-free, and respects user sovereignty.

---

## 2. Quick Start: Convert in 3 Steps

JaneConverter works immediately out of the box with zero setup:

**Step 1: Input Media** &rarr; **Step 2: Choose Format / Preset** &rarr; **Step 3: Convert & Monitor**

### Step 1: Input Your Media
- **Online Links:** Paste any supported media URL into the top search bar (YouTube, Spotify, Instagram, Facebook, TikTok, Pinterest, or open web URLs).
- **Local Files or Folders:** Click **Choose File / Folder** or drag-and-drop media files/folders directly into the window for batch processing.

### Step 2: Choose Your Preset or Format
- **One-Click Presets:**
  - `Fast MP3`: Instant 320 kbps CBR audio rip.
  - `Universal Music`: 320 kbps MP3 normalized to -14 LUFS with cover art and tags.
  - `Lossless Audio`: Bit-perfect FLAC or WAV for studio mastering and sampling.
  - `Universal Video`: 1080p Full HD MP4 (H.264/AAC) compatible across all devices.
  - `4K Ultra HD`: Preserves up to 3840×2160 resolution at original source bitrate.
  - `AV1 Next-Gen Archive`: High-efficiency AV1 in `.mkv` at original source quality.
  - `HEVC 10-bit`: Compact 10-bit H.265 with the `hvc1` tag and HDR preservation.
  - `ProRes 422 HQ`: 10-bit Apple ProRes 422 HQ edit master in `.mov`.
  - `FFV1 Lossless`: Bit-exact archival lossless FFV1 in `.mkv`.
  - `Lossless Image`: Pixel-perfect PNG preserving uncompressed dimensions.
- **Custom Configuration:** Click any format pill (`MP3`, `FLAC`, `WAV`, `MP4`, `MKV`, `WebM`, `PNG`, `JPG`, `WebP`, `AVIF`, `HEIC`, `JXL`, `PDF`) to configure bitrate, resolution, framerate, loudness leveling, or trim offsets.

### Step 3: Convert & Monitor
- Click **Convert**. Real-time progress displays stream download, demuxing, and transcode stages.
- When finished, click **Open Folder** to view your file in Windows Explorer or play it directly in the built-in mini-player.

---

## 3. Music & Audio Ingestion

### Streaming Catalog Resolution (Spotify & Apple Music)
Spotify and Apple Music streams are DRM-protected. JaneConverter resolves them through a 5-step metadata and audio matching pipeline:

1. **Metadata Ingestion:** Extracts official title, artists, album name, release year, ISRC code, and uncompressed cover art via oEmbed, OpenGraph, and the iTunes API.
2. **Query Permutation:** Normalizes titles by stripping release tags (e.g. `(feat. ...)`, `[Club Mix]`, `(Remastered 2021)`) to generate prioritized candidate queries.
3. **Cross-Platform Probing:** Searches YouTube Music (`ytsearch5:`) and SoundCloud (`scsearch5:`) in parallel for matching studio recordings.
4. **Verification (`choose_catalog_match`):**
   - Calculates Levenshtein string distance against track titles.
   - Verifies primary artist token presence.
   - Enforces a **strict ±15-second duration variance filter** to discard live recordings, acoustic covers, sped-up edits, and radio edits.
5. **Authoritative Tagging:** Encodes audio into your target format, embedding official metadata and square cover artwork directly into container tags, and saves a separate high-resolution cover `.jpg`.

### Playlists & Album Sets
- **Supported Collections:** Spotify Playlists & Albums, YouTube Playlists & Channels, SoundCloud Sets, Apple Music Albums.
- **Interactive Manifest Modal:** Pasting a playlist URL opens a modal with track count, estimated duration, individual titles, and thumbnails.
- **Selective Ingestion:** Click **Select All** or toggle individual tracks. Items are processed sequentially with atomic staging into a dedicated album folder.

### Audio Formats, DSP & Loudness Normalization

| Format | Extension | Bitrate / Specs | Ideal Use Case |
| :--- | :--- | :--- | :--- |
| **MP3** | `.mp3` | 128k–320k CBR | Universal compatibility across car stereos, mobile devices, and DJ setups. |
| **FLAC** | `.flac` | Lossless 16-bit / 24-bit | Studio mastering, sampling, and archival listening. Zero compression loss. |
| **WAV** | `.wav` | Uncompressed PCM | Direct import into DAWs (FL Studio, Ableton Live, Pro Tools). |
| **AAC / M4A** | `.m4a` | High-efficiency AAC | Apple ecosystem, iTunes, and mobile playback. |
| **OGG Vorbis** | `.ogg` | High-fidelity open container | Game development (Godot, Unity) and Linux systems. |
| **OPUS** | `.opus` | Low-latency modern codec | Superior fidelity at lower bitrates. |

#### Studio DSP Suite:
- **EBU R128 Loudness Normalization (-14 LUFS):** Automatically balances volume across tracks to the international broadcast standard, eliminating volume jumps.
- **Dynamic True-Peak Limiting:** Uses two-pass `loudnorm` limiting pegged to `-1.0 dBTP` to prevent inter-sample DAC clipping distortion.
- **Harmonic Exciter & Air:** Subtle high-frequency phase and harmonic synthesis (7.5–20 kHz) to restore sparkle and presence to compressed streaming rips.

---

## 4. Video Ingestion & Hardware Transcoding

### Supported Video Platforms

#### Tier 1: Officially Verified & Actively Maintained
Rigorously hardened and stress-tested against live CDN updates under the Rule of 7 across releases:
- **YouTube:** Videos, Shorts (`/shorts/`), live VODs, 4K HDR streams, channel feeds (`/@handle`).
- **TikTok:** Watermark-free 1080p video downloads and direct audio extraction.
- **Instagram:** Reels (`/reels/`), feed videos, and IGTV.
- **Facebook:** Public Watch videos, group videos, and Reels.
- **Twitter / X:** Single videos, clips, and multi-media posts.
- **Reddit:** Embedded video streams with automatic audio muxing.
- **Vimeo, Dailymotion, Twitch clips, Bilibili, SoundCloud.**

#### Universal Open Web & Adult / 18+ Sites (Unrestricted Ingestion)
JaneConverter is **not limited to the platforms above**. Its ingestion engine is inherently universal:
- **Thousands of Unlisted & Niche Websites:** Powered by `yt-dlp`'s 1,800+ extractors, a generic media stream sniffer, and HLS (`.m3u8`) / DASH segment assemblers. Niche video portals, forums, news archives, and educational sites work out of the box.
- **Adult & 18+ Platforms:** Natively supports and downloads from adult platforms (Pornhub, XVideos, SpankBang, RedTube, Chaturbate recordings, etc.) via underlying stream extractors.
- **Operational Reality:** Outside Tier 1 certified sites, open web and adult sites are expected to work via generic extraction without individual per-site certification.
- **Browser Bridge Sniffing:** For sites with aggressive bot guards or custom web players, clicking **Capture current media** (or **Enable Network Compatibility Mode**) in the Browser Bridge extension pipes authenticated streams directly from your active browser tab.

### Zero-Loss Stream Copy Mode
When input codecs match the requested output container (e.g. H.264 + AAC into an MP4 container) with no resizing or audio filters requested:
- The engine executes **Stream Copy Mode** (`-c copy`).
- Streams are remuxed at the container level without re-encoding.
- Conversion finishes in **under 2 seconds** with **100% bit-perfect original quality** and zero CPU/GPU overhead.

### Time Trimming & Offsets
Specify **Start Offset** and **End Offset** (e.g. `00:01:30` to `00:03:45`, or exact seconds like `90` to `225`) in format settings to extract and transcode only the desired segment.

### Hardware Acceleration (GPU & CPU Fallback)
Automatic GPU encoder initialization:
- **NVIDIA:** NVENC (`h264_nvenc`, `hevc_nvenc`, `av1_nvenc`)
- **AMD:** AMF (`h264_amf`, `hevc_amf`, `av1_amf`) and VAAPI on Linux (`h264_vaapi`, `hevc_vaapi`)
- **Intel:** QuickSync Video / QSV (`h264_qsv`, `hevc_qsv`, `av1_qsv`)
- **Apple Silicon:** VideoToolbox (`h264_videotoolbox`, `hevc_videotoolbox`)

**Self-Healing CPU Fallback:** If GPU memory is exhausted (e.g. gaming or 3D rendering in the background) or a driver fails, the Adaptive Engine catches the failure, flushes the staging buffer, and falls back to multi-threaded CPU software encoding (`libx264` for H.264, `libx265` for HEVC, `libsvtav1` for AV1) without failing the conversion.

### Pro Video Codecs, 10-Bit Color & HDR
Video codec selection is decoupled from the container. Choose any compatible codec for the target container through `--video-codec` or the **Pro Video & HDR** disclosure in format settings:
- **`h264`**: Widely compatible H.264 (`libx264` or GPU).
- **`hevc`**: H.265 (`libx265` or GPU encoders). MP4/MOV output is tagged `hvc1` for Apple and browser playback.
- **`av1`**: SVT-AV1 (`libsvtav1` or GPU encoders), typically in `.mkv` or `.webm`.
- **`vp9`**: `libvpx-vp9` for WebM and MKV.
- **`prores`**: Apple ProRes (`prores_ks`) with profiles `proxy`, `lt`, `standard`, `hq`, and `4444` (`--video-profile`).
- **`dnxhr`**: Avid DNxHR with profiles `lb`, `sq`, `hq`, and `hqx` for editorial interchange.
- **`ffv1`**: Lossless archival FFV1, usually in `.mkv` or `.avi`.
- **10-bit color**: `--color-depth 10bit` selects high-bit-depth pixel formats (`yuv420p10le`, `yuv422p10le`, `yuv444p10le`, `p010le`, and related 10-bit variants) instead of collapsing to 8-bit `yuv420p`.
- **HDR handling**: `--hdr-mode preserve` keeps source bit depth, color primaries, transfer function, matrix coefficients, and mastering metadata. `--hdr-mode auto` preserves HDR automatically when the source is HDR. `--hdr-mode tonemap-sdr` applies an HDR-to-SDR tonemap chain (zscale/tonemap when available, with a fallback filter path) for SDR displays.
- **Guard Rule 2**: The adaptive pixel-format fallback never silently downgrades an explicit 10-bit or HDR request to 8-bit; it retries with the closest supported high-bit-depth format or returns a clear error.

### Streams, Subtitles, Surround & Transform Filters
- **Probe streams first:** `--probe-streams <file>` reports every video, audio, subtitle, attachment, and chapter stream with codec, language, channels, and disposition before conversion.
- **Multi-track audio:** `--audio-tracks default|all|0,2` keeps multiple audio tracks in containers that support them (such as `mkv`), preserving language and disposition metadata where possible.
- **Surround audio:** `--audio-channels preserve` keeps 5.1 and 7.1 layouts through encoding and remuxing. Choose `stereo` or `mono` for an explicit downmix.
- **Sample rates:** `--sample-rate original` passes the source rate through untouched; `192000` (192 kHz) is available alongside 44.1, 48, and 96 kHz.
- **Subtitles:** `--subtitle-mode auto|copy|convert|burn|extract|strip` handles embedded subtitle streams. `--subtitle-file` supplies an external subtitle for copy, convert, or burn. Standalone subtitle conversion supports `srt`, `vtt`, `ass`, and `ssa`.
- **Transform filters:** `--fps`, `--crop` (`W:H:X:Y` or `auto` cropdetect), `--rotate` (`none`, `90`, `180`, `270`, `hflip`, `vflip`), `--deinterlace` (`off`, `yadif`, `bwdif`), `--watermark` with `--watermark-pos` (`top-left`, `top-right`, `bottom-left`, `bottom-right`, `center`), and `--concat` to join multiple inputs.
- **Custom filters:** `--custom-vf` and `--custom-af` accept a vetted allowlist of FFmpeg filters. Any filter outside the allowlist is rejected with a clear message so a chain cannot inject protocols or file reads.
- **Stream-copy safety:** Multi-track, subtitle, and attachment streams are checked per container before stream copy is chosen, so incompatible streams are transcoded instead of silently dropped.

### Archival Vault Recovery (Deleted & Hidden Videos)
When videos are deleted or removed from YouTube, normal tools fail with `Video unavailable`. JaneConverter can resurrect lost media through a 4-stage discovery ladder:

| Stage | Source | Purpose |
| :--- | :--- | :--- |
| **Stage 1** | Filmot & Wayback Metadata Index | Recovers original title, channel name, upload date, description, and runtime. |
| **Stage 2** | Archive.org Collections | Searches `archiveteam_youtube` and `youtube-archive` buckets for preserved HTTPS streams. |
| **Stage 3** | Ghostarchive Mirrors | Probes `ghostarchive.org` mirrors for direct video copies. |
| **Stage 4** | Wayback Machine CDX Streams | Searches historical direct `googlevideo.com/videoplayback` chunk captures. |

Recovered streams are verified with `ffprobe`, transcoded to your target format, stamped with original metadata, and saved to your library.

#### Enabling Archival Recovery:
- **Desktop UI:** Expand **Advanced settings** on the Convert screen and toggle **Search archival vaults for unavailable media** to **ON**.
- **CLI:** Pass `--archival-fallback`:
  ```bash
  uv run janeconverter --source "https://www.youtube.com/watch?v=VIDEO_ID" --archival-fallback
  ```
- **Playlists:** With archival fallback ON, deleted playlist items are recovered in sequence rather than skipped.

---

## 5. Photo, Asset & Gallery Ingestion

### Pinterest Pins, Boards & Notification Hubs
- **Single Pins (`/pin/...`):** Strips preview scaling parameters (`236x`, `564x`, `736x`) to download uncompressed `originals/` master photos.
- **Board Routes (`/username/boardname/`):** Recursively crawls public boards into an organized gallery folder.
- **Notification Hubs (`/news_hub/`):** Resolves notification links that redirect guests, extracting all collection images via internal API endpoints.
- **Shortlinks (`pin.it/...`):** Automatically expands 301/302 redirects to extract underlying pins.

### Instagram Multi-Photo Carousels
- Paste any carousel link (`/p/ABC.../`).
- Extracts all slide photos at maximum resolution (1440×1440 or 1080×1350) and downloads interspersed video slides into an organized album folder.

### Facebook Photo Albums & Multi-Image Posts
- Facebook hides full albums behind dynamic single-page React pagination and login backdrops.
- **Autonomous Headless Traversal:** Sandboxed webview dismisses login modals, executes a 5-stage pointer event sequence (`pointerdown` &rarr; `mousedown` &rarr; `pointerup` &rarr; `mouseup` &rarr; `click` + `ArrowRight`), switches to grid scraping if redirected, and refreshes CDN tokens on HTTP 403.

### Image Formats, Next-Gen Codecs, Vector, RAW & Controls
- **Selectable outputs:** **PNG**, **JPG/JPEG/JFIF**, **WebP**, **BMP**, **GIF**, **TIFF**, **ICO**, **TGA**, **PPM/PGM/PBM**, plus capability-probed **AVIF**, **HEIC/HEIF**, **JXL**, and single or multi-image **PDF**.
- **Accepted inputs:** AVIF, HEIC/HEIF, JXL, PDF (pages exported as images), SVG (rasterized at the chosen size), PSD, QOI, animated WebP/APNG, camera RAW (`.dng`, `.cr2`, `.cr3`, `.nef`, `.arw`, `.raf`, `.orf`), and every selectable output above.
- **Capability probing:** `--image-capabilities` reports which next-gen encoders and decoders are available on the current machine. AVIF, HEIC/HEIF, and JXL encoding requires the matching optional plugin or FFmpeg encoder, and the CLI fails with a clear, actionable message when it is missing.
- **Real quality controls:** Image quality accepts `best`, `high`, `balanced`, `small`, or a numeric value from 1 to 100. Formats that support lossless encoding (WebP, AVIF, JXL) accept `--image-lossless`.
- **Resize:** `--image-resize WxH` or `WxH:fit`, `WxH:fill`, `WxH:exact`.
- **Metadata privacy:** `--strip-metadata` removes EXIF, XMP, and GPS metadata while preserving the ICC color profile.
- **Ceilings:** `--max-image-mp` (default 100) and `--max-frames` (default 500) bound megapixels and animated frames.
- **EXIF Auto-Rotation:** Transposes images via `ImageOps.exif_transpose` so phone photos never appear sideways.
- **FFmpeg Frame Extraction:** Uses FFmpeg to extract pristine RGBA master frames from rare formats (HEIF, AVIF, PSD, QOI) before Pillow processing.
- **Color Profile Normalization:** Converts CMYK and palette images to standard sRGB.

---

## 6. The Story Capturer: Ephemeral Live Stories

> [!WARNING]
> **Borderline Feature / Grey-Line Capability**  
> Ephemeral 24-hour stories on Instagram and Facebook are designed to be temporary. JaneConverter includes a specialized extraction engine for archiving story feeds. This capability is **disabled by default** and requires explicit user activation.

### Overview & Architecture
Connects directly to platform story relay preloader endpoints (`xdt_api__v1__feed__reels_media`, `story_card_info`), bypassing web UI tracking to archive live story feeds in original master quality.

### Capturing Live Story Trays & Highlights
- **Full Tray Capture:** Paste an active story link or profile URL (`instagram.com/stories/username/` or `facebook.com/stories/...`). JaneConverter queries the active tray and downloads **every story card currently live** (whether 1 or 40+ slides) with pristine photos and full HD video.
- **Story Highlights:** Paste any highlight link (`instagram.com/stories/highlights/...`) to download the complete highlight collection.
- Stories are saved chronologically in your library, labeled with author handles and timestamps.

### Guest Sessions vs Authenticated Cookies
- **Public Accounts:** Downloaded via anonymous guest requests without sending user credentials (no viewer list entry).
- **Private / Friends-Only Stories:** Uses your active desktop browser session (see [Section 7](#7-browser-cookies--session-architecture)). If your browser can view it, JaneConverter can capture it.

### Activation Gate & Terms of Usage
To prevent inadvertent privacy violations, story extraction is gated behind an affirmative opt-in:
1. Open **Settings &rarr; Browser & Sessions**.
2. Toggle **Ephemeral Stories Extraction** to **ON**.
3. In the **Terms of Usage** modal, confirm authorization and compliance with privacy laws.
4. Click **I Understand & Agree** to unlock. *(CLI: pass `--allow-ephemeral-stories`).*

---

## 7. Browser Cookies & Session Architecture

### When Cookies Are Required
Over 90% of conversions operate 100% anonymously in guest mode. Cookies are needed only for:
- Age-gated YouTube videos (Error 152 / "Sign in to confirm you're not a bot").
- Private or unlisted videos accessible to your account.
- Friends-only Facebook posts and private Instagram accounts.
- Ephemeral stories from non-public profiles.

### Direct Edge & Chrome Cookie Access (Chromium 127+)
Chromium 127+ introduced Windows App-Bound Encryption, blocking standard external cookie decryption:
1. Open **Settings &rarr; Browser & Sessions**.
2. Enable **Read Browser Cookies** and **Direct Edge & Chrome Cookie Access**.
3. **Mechanism:** Configures user policy `ApplicationBoundEncryptionEnabled` to `0` in `HKCU\Software\Policies\Microsoft\Edge` and `Google\Chrome`, enabling standard Windows DPAPI decryption.
4. **Benefit:** Enables cookie reading without third-party extensions or manual `.txt` cookie exports. Can be toggled off at any time.

### Non-Chromium Browsers
Firefox, Vivaldi, and Brave use standard encryption vaults. Select your browser in the **Preferred Browser** dropdown in Settings without requiring registry policies.

### Ephemeral Session Privacy Guarantees
- **Non-Locking Shadow Snapshot:** Creates an isolated temporary copy of the browser SQLite database to prevent browser file-locking collisions.
- **In-Memory Request Scope:** Decrypted cookies exist only in an ephemeral in-memory `RequestsCookieJar` during the active job and are discarded upon completion.
- **No Persistent Secrets:** Passwords, session cookies, and tokens are **never written to persistent configuration files or logs**. The temporary snapshot is deleted immediately upon job completion.
- **Zero Telemetry:** No cookies or browsing history are ever transmitted to remote servers.

---

## 8. DAW Tools: FL Studio (.flp) & Ableton Live (.als)

> [!NOTE]
> **DAW Tools Status:** The FL Studio (`.flp`) downgrader and Ableton Live (`.als`) migrator are **experimental creator studio utilities** engineered for Jane Cerys's personal workstation. All heuristics, version matrices, and patching algorithms are **Subject to Maintainer Decisions**. External critique or issue policing regarding these utilities is categorically out of scope.

### The Collaboration Lockout Problem
When an artist saves a project in a newer FL Studio release (e.g. FL 24 or 21.2) and shares it with a collaborator on an older release (e.g. FL 20.8), FL Studio halts loading with a blocking error: *"This project was saved in a newer version of FL Studio and cannot be opened."*

### Downgrading Workflow
1. Click **FL Studio Tools** in the left sidebar.
2. Drag-and-drop your `.flp` file or click **Browse FLP**.
3. **Inspect Metadata:** Displays project tempo (BPM), PPQ timebase, channel count, and original build version.
4. **Select Target Version:** Choose `20.8.4` (FL 20), `21.0.3` (FL 21 early), or `21.2.3` (FL 21 late).
5. **Click Downgrade Project:** Writes a safe copy (`<Original>_downgraded.flp`). **Your original project file is untouched.**

### Technical Details & Plugin Compatibility
- Modifies binary header events and version registration bytes while preserving pattern notes, automation clips, mixer routings, and sample links.
- **Plugin Note:** Stock plugins exclusive to newer versions (e.g. *Kepler*, *LuxeVerb*) will be flagged as missing by older FL Studio engines, but all patterns and third-party VSTs (Serum, Vital, FabFilter, Kontakt) load seamlessly.

### Ableton Live (.als) Inspection & Migration

> [!NOTE]
> Ableton Live (`.als`) migration is **experimental**. Newer devices, frozen tracks, and Live 12-only state may still trigger warnings in older Live versions. Keep backups of your original project before testing.

- **Open the tool:** Click **DAW Tools** in the Converter workspace (marked *Archived / Experimental*) and choose **Ableton Live (.als)**, or drag and drop an `.als` file onto the window.
- **Inspect the project:** Displays the project title, file size, Live creator/version, schema change count, revision, tempo (BPM), track list, and detected plugins/devices.
- **Select a target profile:** Live 11 (`11.3.10`, schema 3), Live 10 (`10.1.43`, schema 2), or Live 9 (`9.7.7`, schema 1). The migrator retargets the gzipped XML root headers (`Creator`, `MinorVersion`, and `SchemaChangeCount`) while preserving tracks, clips, and device data.
- **Save behavior:** By default the migrator writes a sibling copy named `<Project>_Live<target>.als` and leaves the original untouched. Enable **Overwrite original file** (`--als-overwrite`) to replace the source in place; a `.backup` copy is created next to it first.
- **Bounds and safety:** The engine caps compressed and decompressed sizes and rejects XML DTD and entity declarations before parsing.
- **CLI:** `--als-inspect`, `--als-migrate`, `--als-target` (`11`, `10`, or `9`), `--als-output`, and `--als-overwrite`.

```bash
uv run janeconverter --als-inspect "MySet.als"
uv run janeconverter --als-migrate "MySet.als" --als-target 11
uv run janeconverter --als-migrate "MySet.als" --als-target 10 --als-output "MySet_Live10.als"
```

---

## 9. 3D / RenderWare Studio (DFF & TXD)

JaneConverter includes a studio pipeline for turning 3D assets into RenderWare model pairs for the GTA-era PC engines, and for inspecting existing RenderWare containers. It lives in the **3D / RenderWare** tab of the Converter workspace and is also available through the Python CLI.

### Supported Inputs & Outputs
- **MMD models:** `.pmx` and `.pmd`. Native parsers cover these without Blender; `mmd_tools` improves material and morph fidelity when installed.
- **Blender projects:** `.blend`, converted through headless Blender.
- **Interchange meshes:** `.fbx`, `.obj`, `.glb`, `.gltf`, `.dae`, `.stl`, `.ply`, and `.x3d` (`.x3d` is accepted by the CLI and engine).
- **Containers:** `.zip` archives and model folders. The converter resolves the primary model inside, keeps `tex/` texture images together, and writes the pair using that model's stem (truncated to the 19-character GTA `CDirectory` limit).
- **Outputs:** a `.dff` model and a `.txd` texture dictionary.
- **Backends:** native pure-Python parsers handle `.pmx`, `.pmd`, `.obj`, and `.stl`; headless Blender handles `.fbx`, `.glb`, `.gltf`, `.dae`, `.ply`, `.blend`, and `.x3d` and is preferred for `.obj`/`.stl`. A failed Blender import falls back to the native parser when one exists.
- **Texture handling:** textures are compressed to DXT1/DXT5 with a mipmap resolution ladder (1024 down to 64). Materials with no image on disk receive a synthesized 64x64 colour swatch so every material resolves to a texture. A missing texture folder warning is surfaced in the result.

### Target Presets & Size Budgets
| Preset | Target | RenderWare version / platform | Default combined `.dff` + `.txd` budget |
| :--- | :--- | :--- | :--- |
| `gtasa` | GTA: San Andreas | 3.6.0.3 / D3D9 | 3.2 MB |
| `gtavc` | GTA: Vice City | 3.4.0.3 / D3D8 | 3.2 MB |
| `gta3` | GTA III | 3.3.0.2 / D3D8 | 3.2 MB |
| `rw36` | Generic RenderWare 3.6 | 3.6.0.3 / D3D9 | 8.0 MB |
| `samp_skin` | GTA SA / SA-MP Ped Skin | 3.6.0.3 / D3D9, rigged | 8.0 MB |

The combined budget caps the `.dff` and `.txd` together. The converter walks texture resolutions and mesh decimation to fit the budget, preserving UV seams where possible. `samp_skin` writes the 33-frame GTA SA ped skeleton with HAnimPLG, SkinPLG, and the skin RightToRender atomic plugin, mapping MMD, Mixamo, VRM, Unreal, and ValveBiped bone names onto the stock SA bone slots.

### Converting Models
1. Open the **3D / RenderWare** tab in the Converter workspace.
2. Drop a model, `.zip` pack, or model folder onto the dropzone, or use **Browse 3D model / .zip** or **Choose folder**.
3. Pick a **Target preset** and adjust **Target size budget (MB)** if needed.
4. Optionally keep **Preview verification** enabled to validate the written stream (deep chunk and texture layout validation, plus an external previewer when one is installed).
5. Click **Convert**. The result card reports the `.dff` and `.txd` paths, sizes, budget status, and any warnings.
6. Drop or add two or more models to use the **batch queue**. Each model converts in sequence; one failure does not stop the rest, and colliding output stems are placed in separate subfolders.

### Inspecting Existing DFF & TXD Files
Switch to **Inspect existing DFF / TXD** and drop a `.dff` or `.txd` file (or use the browse button). The inspector reports the RenderWare version stamp and compatibility, platform id, clump/frame/geometry/atomic counts, vertex and triangle counts, material and texture names, per-texture dimensions, mipmap counts, D3D format, alpha flag, and any warnings or errors.

### Headless Blender Setup & Add-ons
Blender is optional for `.pmx`, `.pmd`, `.obj`, and `.stl`, and required for `.fbx`, `.glb`, `.gltf`, `.dae`, `.ply`, `.blend`, and `.x3d`.
- **Auto-detection order:** custom path (`--rw-blender-path` or **Custom Blender path**), `JANECONVERTER_BLENDER_PATH`, bundled portable folders, `PATH`, standard OS install locations, then the Windows Uninstall registry (including `WOW6432Node` and per-user entries) and versioned install globs.
- **Cached detection:** the desktop bridge caches detection results in-process (invalidated when the recorded binary disappears), so reopening the tab is fast. Use **Re-detect** or **Use this Blender** to force a fresh probe. While scanning, the status badge shows **Scanning for Blender...** and a **Searching** indicator.
- **Add-ons:** once Blender is detected, click **Auto-setup add-ons** (or **Reload add-ons** when both are present) to install and enable `mmd_tools` and `DragonFF` inside that Blender install. The setup downloads the add-on archives, repacks the package folder, installs missing Python dependencies into Blender's site-packages when needed, and reports per-add-on results.

### General 3D Interchange
The **General 3D Interchange** mode in the 3D / RenderWare tab converts between 3D mesh formats directly through `--mesh-convert`, separate from the RenderWare `.dff`/`.txd` pipeline:
- **Pure-Python fast path:** `OBJ`, `STL`, `PLY`, and `GLB` convert between each other without Blender in milliseconds. Use this path for simple format swaps.
- **Headless Blender backend:** `FBX`, `DAE`, `USDZ`, `ABC`, `BLEND`, `PMX`, and `PMD` inputs and outputs route through headless Blender, reusing the same Blender detection and `--mesh-blender-path` resolution as RenderWare Studio. Blender also handles optional decimation (`--mesh-decimate`, ratio 0.05 to 1.0) and texture packing (`--mesh-pack-textures`).
- **Supported inputs:** `.obj`, `.fbx`, `.glb`, `.gltf`, `.dae`, `.stl`, `.ply`, `.abc`, `.usd`, `.usda`, `.usdc`, `.usdz`, `.x3d`, `.wrl`, `.blend`, `.pmx`, `.pmd`.
- **Supported outputs:** `.glb`, `.gltf`, `.fbx`, `.obj`, `.stl`, `.ply`, `.dae`, `.usdz`, `.abc`.
- **UI workflow:** Switch to **General 3D Interchange**, drop a mesh, choose the target format, optionally enable **Decimate mesh** or **Pack textures**, and click Convert. The result reports the backend used, vertex and triangle counts, and output size.

### CLI Reference
```bash
# Detect Blender and inspect installed add-ons
uv run janeconverter --rw-blender-detect

# Install and enable mmd_tools and DragonFF
uv run janeconverter --rw-setup-addons

# Convert one model, archive, or folder
uv run janeconverter --rw-convert "model.pmx" --rw-output-dir rw_out --rw-preset gtasa

# Batch convert several sources
uv run janeconverter --rw-batch "pack.zip" "models/" --rw-output-dir rw_out

# Inspect an existing RenderWare file
uv run janeconverter --rw-inspect "model.dff"
```

Other RenderWare flags: `--rw-max-size-mb`, `--rw-verify-preview`, `--rw-blender-path`, and `--rw-preset` (`gtasa`, `gtavc`, `gta3`, `rw36`, `samp_skin`). Passing a 3D model, `.dff`, `.txd`, or RenderWare-only flag to `--source` is rejected with a hint to use the RenderWare command instead.

```bash
# General 3D interchange (no Blender needed for OBJ, STL, PLY, GLB)
uv run janeconverter --mesh-convert "model.obj" --mesh-format glb
uv run janeconverter --mesh-convert "model.fbx" --mesh-format glb --mesh-decimate 0.5 --mesh-pack-textures
```

---

## 10. Documents & Files (Universal Converter)

The **Documents & Files** tab converts non-media files and also accepts drag-and-drop, auto-routing each dropped file to the matching family by extension and content sniffing. The engine lives in `src/janeconverter/universal/` and is exposed through `--universal-convert`.

### Drag-and-Drop Auto-Routing
Drop any supported document, data, archive, or font file onto the **Documents & Files** tab. JaneConverter detects the family, selects a sensible default target format, and shows the available targets. Files outside the four families are reported as unsupported with a clear message.

### Documents & Ebooks
- **Built-in paths:** `md`, `html`, `txt`, `docx`, and `pdf`. Markdown, HTML, and plain text convert between each other and can export DOCX or PDF; DOCX converts back to text, Markdown, or HTML.
- **Optional external runtimes:** When Pandoc or LibreOffice is installed and detected, additional conversions such as `rst`, `rtf`, `odt`, and `epub` become available. Neither tool is bundled; the tab shows whether each is detected.
- **Safety limits:** Oversized documents and DOCX `document.xml` payloads are rejected before parsing.

### Structured Data & Spreadsheets
- **Formats:** `csv`, `tsv`, `json`, `jsonl`, `xml`, `toml`, `yaml`, `xlsx`, and `sqlite`.
- **Backend:** Built-in Python converters cover tabular and structured data without extra dependencies. YAML support uses the optional `yaml` module when present, and XLSX support uses `openpyxl` when present; capability probing reports what is available.

### Hardened Archives
- **Formats:** `zip`, `tar`, `tar.gz`, `tar.bz2`, `tar.xz`, `tar.zst`, and `7z`. `tar.zst` needs the optional `zstandard` module and `7z` needs `py7zr`.
- **Guards:** Every extraction checks member paths for zip-slip traversal, rejects unsafe member types, and enforces decompression ratio and size ceilings to stop archive bombs. The archive is rebuilt into the target format rather than exposing raw extracted files.

### Fonts
- **Formats:** `ttf`, `otf`, `woff`, and `woff2`.
- **Backend:** Uses optional `fontTools` and `brotli`. WOFF2 compression and decompression require `brotli` alongside `fontTools`. The tab reports whether font support is available before conversion.

### CLI Reference
```bash
# Inspect available universal families and optional tools
uv run janeconverter --universal-detect

# Documents
uv run janeconverter --universal-convert "notes.md" --to pdf --universal-output-dir out
uv run janeconverter --universal-convert "report.docx" --to md

# Data
uv run janeconverter --universal-convert "data.csv" --to json

# Archives and fonts
uv run janeconverter --universal-convert "pack.zip" --to tar.gz
uv run janeconverter --universal-convert "font.ttf" --to woff2
```

---

## 11. Export Library & Storage Management

Converted files are organized automatically in your **Export Library**:
- `Music/` &rarr; Audio masters, albums, and tagged tracks (`Artist - Title.mp3`).
- `Video/` &rarr; MP4, MKV, WebM videos, Shorts, and Reels (`Channel - Title.mp4`).
- `Images/` &rarr; Pins, Instagram albums, and carousels (`Album_Title/slide_01.png`).

### Storage & Library Controls:
- **Change Directory:** Open **Settings &rarr; System & Updates &rarr; Data Root Folder** to retarget your library to any local drive.
- **Review History:** Click the **Converted** tab to view past jobs, play files in the mini-player, or click the folder icon to reveal files in Windows Explorer.
- **Disk Space Guard:** Conversions require at least **256 MB** of free drive space before starting, protecting drives from running out of storage.

---

## 12. Presets & Format Reference Cheat Sheet

| Preset | Format | Bitrate / Resolution | Mode | Recommended Application |
| :--- | :--- | :--- | :--- | :--- |
| **Fast MP3** | `.mp3` | 320 kbps CBR | Fast Transcode | Fast audio ripping; bypasses loudness leveling for maximum speed. |
| **Universal Music** | `.mp3` | 320 kbps CBR | DSP Normalization | Standard music library; applies -14 LUFS leveling and embeds square cover art. |
| **Lossless Audio** | `.flac` | 24-bit / 48kHz | Bit-Perfect | Archival listening, sampling, and studio production. Zero compression loss. |
| **Universal Video** | `.mp4` | 1080p Full HD (H.264/AAC) | Hardware Accelerated | General video playback across mobile, desktop, TV, and Discord sharing. |
| **4K Ultra HD** | `.mp4` / `.mkv` | Up to 3840×2160 | Hardware / Stream Copy | High-resolution displays and preserving original cinematography. |
| **AV1 Next-Gen Archive** | `.mkv` | AV1 (SVT-AV1 / hardware) | Hardware / Software | High-efficiency archival video at original source quality. |
| **HEVC 10-bit** | `.mp4` / `.mov` | 10-bit H.265 (`hvc1`) | Hardware / Software | Compact 10-bit video with HDR preservation and Apple/browser compatibility. |
| **ProRes 422 HQ** | `.mov` | 10-bit Apple ProRes 422 HQ | Software (`prores_ks`) | Edit master for Premiere, DaVinci Resolve, and Final Cut. |
| **FFV1 Lossless** | `.mkv` | Lossless FFV1 | Software | Bit-exact archival video preservation. |
| **Stream Copy** | Same as Source | Original Bitrate | Container Remux (`-c copy`) | Instant conversion when codecs match. Zero quality loss, zero CPU/GPU overhead. |
| **Lossless Image** | `.png` | Original Dimensions | Uncompressed | Social carousels, wallpapers, artwork, and Pinterest pins. |
| **Compact Image** | `.jpg` / `.webp` | High-Quality Web | Web Optimized | Quick photo sharing and saving storage space. |

---

## 13. Troubleshooting & Pro Tips

- **YouTube Bot Verification (Error 152):** Enable **Read Browser Cookies** in Settings. For Chrome or Edge, turn on **Direct Edge & Chrome Cookie Access** and ensure you are logged into YouTube in that browser.
- **Deleted / Unavailable YouTube Videos:** Expand **Advanced settings** on the Convert screen, toggle **Search archival vaults for unavailable media** to **ON**, and re-run. JaneConverter searches Filmot, Archive.org collections, Ghostarchive, and Wayback CDX streams.
- **"Ephemeral story extraction is disabled":** Open **Settings &rarr; Browser & Sessions**, enable **Ephemeral Stories Extraction**, and accept the terms modal.
- **3D model rejected by the media converter:** `.pmx`, `.pmd`, `.fbx`, `.obj`, `.glb`, `.gltf`, `.dae`, `.stl`, `.ply`, `.blend`, `.x3d`, `.dff`, and `.txd` belong to the **3D / RenderWare** tab. The CLI rejects them on `--source` with a hint to use `--rw-convert` or `--rw-inspect`.
- **Blender not detected:** open **Custom Blender path** and point at `blender.exe`, set `JANECONVERTER_BLENDER_PATH`, or click **Re-detect**. Then run **Auto-setup add-ons** for `mmd_tools` and `DragonFF`.
- **Textures look like flat colours or a missing texture folder warning appears:** keep the model's `tex/` folder next to the source or convert the `.zip` / model folder directly so texture images resolve.
- **Ableton Live project still warns in an older Live version:** `.als` migration retargets version and schema headers only; newer devices, frozen state, or Live 12-only features may still need resaving or replacing. Keep the generated `.backup` or original copy.
- **HEVC or AVIF output:** both are selectable outputs now. HEVC uses `--video-codec hevc` (or the `HEVC 10-bit` preset) with GPU encoders where available. AVIF, HEIC/HEIF, and JXL encoding is capability-probed and needs the matching optional plugin or FFmpeg encoder; run `--image-capabilities` to see what this machine supports.
- **ProRes, DNxHR, or FFV1 output is rejected:** check container compatibility. ProRes and DNxHR write to `.mov`, `.mkv`, or `.mxf`; FFV1 writes to `.mkv` or `.avi`. The engine validates codec/container pairs and reports the supported containers.
- **HDR source looks washed out on an SDR display:** set `--hdr-mode tonemap-sdr` (or choose HDR to SDR in the Pro Video & HDR panel) instead of preserving HDR metadata.
- **A custom filter chain is rejected:** `--custom-vf` and `--custom-af` only accept vetted filters from the allowlist. Remove protocols, file reads, or unlisted filters and retry.
- **Universal file type not recognized:** the `Documents & Files` tab covers Documents, Data, Archives, and Fonts. Run `--universal-detect` to see the supported families and whether optional tools (Pandoc, LibreOffice, fontTools, brotli, py7zr, zstandard) are available.
- **Partial Carousel / Album Downloads:** Verify link points directly to the album post. For private accounts, ensure browser session cookies are enabled.
- **Why Stream Copy Re-encoded:** Stream Copy (`-c copy`) automatically switches to transcoding if audio normalization, video resizing, or cover art embedding is requested.
- **Batch Processing:** Drag and drop multiple files or entire folders into the window. Each file is staged in an isolated job directory (`temp/job_<id>/`) and processed in sequence.
- **Viewing Logs:** Click the **Console** icon in the sidebar for live debug logs, or click **Export Logs** to save a diagnostic file.

---

*JaneConverter is sovereign software engineered with pride by Jane Cerys (`project//aspyr`).*
