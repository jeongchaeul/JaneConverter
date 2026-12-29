# Changelog

All notable changes to JaneConverter are documented in this file.
The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [2.3.7] - 2026-12-29 - RenderWare 3D Studio, Ableton Live Migration & Desktop Hardening

### Added
- **3D / RenderWare Studio (`renderware/`, `RenderWareConverterView.tsx`)**: Added a complete 3D to RenderWare `.dff` + `.txd` pipeline across the engine, CLI, Rust bridge, and desktop UI. Converts MMD (`.pmx`/`.pmd`), Blender (`.blend`), and interchange meshes (`.fbx`, `.obj`, `.glb`, `.gltf`, `.dae`, `.stl`, `.ply`, `.x3d`), plus `.zip` packs and model folders, into size-budgeted RenderWare pairs.
- **RenderWare Target Presets & Size Budgets (`renderware/constants.py`, `converter.py`)**: Added `gtasa` (RenderWare 3.6.0.3 D3D9, 3.2 MB default), `gtavc` (3.4.0.3 D3D8, 3.2 MB), `gta3` (3.3.0.2 D3D8, 3.2 MB), `rw36` (3.6.0.3 D3D9, 8.0 MB), and `samp_skin` (3.6.0.3 D3D9 rigged SA-MP ped, 8.0 MB). Combined `.dff` + `.txd` budget enforcement walks DXT1/DXT5 texture ladders, preserves UV seams during decimation, synthesizes 64x64 swatches for untextured materials, and surfaces missing texture folder warnings.
- **Rigged GTA SA / SA-MP Ped Writer (`renderware/ped_rig.py`, `dff_writer.py`)**: Added the 33-frame SA ped skeleton writer with HAnimPLG, SkinPLG, and RightToRender atomic plugins, mapping MMD, Mixamo, VRM, Unreal, and ValveBiped bone names onto retail SA bone slots.
- **RenderWare Inspector & Verification (`renderware/inspector.py`, `verifier.py`)**: Added structural inspection for existing `.dff`/`.txd` files (version stamp, platform id, clump/frame/geometry/atomic counts, vertex/triangle counts, materials, texture dimensions, mipmaps, D3D formats, alpha flags, warnings/errors) and post-write verification with optional deep stream validation and external previewer support.
- **Batch 3D Conversion (`convert_3d_batch_to_renderware`, `--rw-batch`)**: Added multi-source batch conversion across engine, CLI, Rust bridge, and UI queue, deduplicating inputs, isolating failures per item, and staging colliding output stems into separate subfolders.
- **Headless Blender Detection & Add-on Setup (`binaries.py`, `blender_setup.py`, `commands/renderware.rs`)**: Added native Blender detection covering custom paths, `JANECONVERTER_BLENDER_PATH`, bundled/portable folders, `PATH`, standard OS installs, Windows Uninstall registry entries, and versioned globs, plus one-click `mmd_tools` and `DragonFF` installation/enabling with archive repacking and dependency resolution.
- **In-Process Cached Blender Detection & Scanning UI (`commands/renderware.rs`, `RenderWareConverterView.tsx`)**: Added a process-wide Blender detection cache in the native bridge (invalidated when the recorded binary disappears) and a live scanning indicator (`Scanning for Blender...`, `Searching`, `Re-detect`, and custom path input).
- **Ableton Live (.als) Engine & Desktop UI (`als/`, `commands/daw.rs`, `FlpConverterView.tsx`)**: Added the `.als` gzip XML parser, inspector, and version migrator for Live 12 -> 11/10/9 retargeting, bounded gzip decompression, and XML DTD/entity rejection. Wired `als_inspect` and `als_migrate` through the Rust bridge and desktop UI DAW Tools selector alongside FL Studio `.flp`, with CLI flags `--als-inspect`, `--als-migrate`, `--als-target`, `--als-output`, and `--als-overwrite`.
- **RenderWare CLI Commands (`cli.py`)**: Added `--rw-convert`, `--rw-batch`, `--rw-inspect`, `--rw-output-dir`, `--rw-max-size-mb`, `--rw-preset`, `--rw-verify-preview`, `--rw-blender-detect`, `--rw-blender-path`, and `--rw-setup-addons`, with explicit rejection when 3D models, RenderWare files, or RenderWare-only flags are passed to `--source`.
- **Standalone Engine Updates & Headless Passthrough (`cli.py`, `lib.rs`)**: Added SHA-256-verified `--self-update` for the standalone `JaneConverterEngine` binary and a `--headless` desktop passthrough that forwards CLI arguments to the engine before GUI startup. Standalone CLI engine archives are published in the continuous release.
- **In-App Bug Reporter (`BugReportModal.tsx`, `commands/bug_report.rs`, `services/bug-report-worker/`)**: Added a zero-login bug reporter with diagnostic collection and a Cloudflare Worker GitHub Issues relay.
- **Pro Video Codecs, 10-Bit Color & HDR (Phase 1, `constants.py`, `converter.py`, `hardware.py`)**: Decoupled `--video-codec` selection from containers, adding `hevc` (`hvc1` tag plus NVENC/AMF/QSV/VideoToolbox/VAAPI encoders), `av1`, `vp9`, `prores` with profiles, `dnxhr` with profiles, and `ffv1`. Added 10-bit color (`yuv420p10le`, `yuv422p10le`, `yuv444p10le`, `p010le`), HDR metadata preservation, `tonemap-sdr`, Guard Rule 2 high-bit-depth protection, and the `HEVC 10-bit`, `ProRes 422 HQ`, and `FFV1 Lossless` one-click presets.
- **Streams, Subtitles, Surround & Transform Filters (Phase 2, `media_probe.py`, `transforms.py`, `converter.py`)**: Added `--probe-streams`, multi-track `--audio-tracks`, `--audio-channels` surround preservation, `original` and 192 kHz sample rates, subtitle copy/convert/burn/extract/strip plus standalone `srt`/`vtt`/`ass`/`ssa` conversion, `--fps`, `--crop`, `--rotate`, `--deinterlace`, `--watermark`, `--watermark-pos`, `--concat`, and allowlisted `--custom-vf` / `--custom-af` chains, with extended `is_stream_copy_safe` guards.
- **Next-Gen Images, Vector & RAW (Phase 3, `image_format.py`)**: Added capability-probed AVIF, HEIC/HEIF, and JXL encode and decode, single and multi-image PDF, SVG rasterization, camera RAW inputs (`.dng`, `.cr2`, `.cr3`, `.nef`, `.arw`, `.raf`, `.orf`), `best`/`high`/`balanced`/`small` plus numeric 1-100 quality controls, lossless WebP/AVIF/JXL, resize (`WxH[:fit|:fill|:exact]`), EXIF/GPS stripping that keeps ICC profiles, and configurable `--max-image-mp` / `--max-frames` ceilings.
- **General 3D Interchange (Phase 4, `mesh3d/`)**: Added the `General 3D Interchange` panel in 3D Studio and `--mesh-convert` with a pure-Python OBJ/STL/PLY/GLB fast path plus a headless Blender backend for FBX, DAE, USDZ, ABC, BLEND, PMX, and PMD with optional decimation (`--mesh-decimate`) and texture packing (`--mesh-pack-textures`).
- **Universal Documents & Files (Phase 5, `universal/`)**: Added the `Documents & Files` tab with drag-and-drop auto-routing and `--universal-convert` covering Documents (`MD`, `HTML`, `TXT`, `DOCX`, `PDF` built in, with auto-detected Pandoc and LibreOffice for `RST`, `RTF`, `ODT`, `EPUB`), Data (`CSV`, `TSV`, `JSON`, `JSONL`, `XML`, `TOML`, `YAML`, `XLSX`, `SQLite`), hardened Archives (`ZIP`, `TAR.*`, `7Z` with zip-slip and decompression-bomb guards), and Fonts (`TTF`, `OTF`, `WOFF`, `WOFF2`).
- **Packaging, Notices & Smoke Tests (Phase 6, `packaging/`)**: Updated `build_consumer.ps1`, `build_linux.sh`, and `build_macos.sh` to collect the `janeconverter.mesh3d` and `janeconverter.universal` submodules, documented optional external runtimes and user-installed plugins in `packaging/THIRD-PARTY-NOTICES.md` Section 7, and extended `packaging/smoke_test_engine.py` to verify image capabilities, native OBJ to GLB conversion, and universal CSV to JSON conversion.

### Changed
- **CI Continuous Updater Builds (`.github/workflows/continuous-updates.yml`, `packaging/build_consumer.ps1`)**: Speeded up continuous release builds with cached frozen-engine reuse on the updater-only path, runner Python for the stdlib smoke test, `zlib` NSIS compression, `Fastest` archive packaging, a single Python 3.12 validate version, `dtolnay/rust-toolchain`, macOS x86_64 removal from the continuous matrix with a 20-minute timeout guard, and removal of the duplicate push workflow.
- **DAW Tools Wiring (`FlpConverterView.tsx`)**: DAW Tools now exposes an FL Studio (.flp) / Ableton Live (.als) selector, and dropped `.flp` or `.als` files route to the matching view.
- **Documentation Sync (`README.md`, `USER_MANUAL.md`, `docs/UNIVERSAL_CONVERTER_ROADMAP.md`)**: Updated format tables, CLI references, and the roadmap for Phases 1 through 6, documenting HEVC/ProRes/DNxHR/FFV1 and 10-bit HDR output, AVIF/HEIC/JXL/PDF/RAW image support, multi-track streams and subtitles, general 3D interchange, universal documents/files, and RenderWare and Ableton Live tools.

### Fixed
- **Settings Save Lock Concurrency (`commands/system.rs`, `App.tsx`)**: Replaced the exclusive `storage_operation` try-lock in `settings_save` with a shared read gate plus dedicated writer mutex so concurrent settings saves serialize instead of failing with a false "A library move is already running." error; library moves still take the exclusive write gate. Frontend settings saves now coalesce through an in-flight queue.
- **RenderWare Robustness (`renderware/`, `cli.py`)**: Hardened DFF geometry layout and D3D8/D3D9 TXD compression, chunk version stamping, MaterialList slot indices, Shift-JIS OBJ/MTL texture decoding, on-disk texture case resolution, non-finite vertex/UV sanitization, decimation budget fitting, ped bone mapping, and container/archive handling; fixed PMX 2.0 bone tails and material toon flags; added explicit missing texture folder warnings.
- **Packaging & Runtime (`packaging/`, `lib.rs`, `commands/system.rs`)**: Bundled the Blender extractor script for frozen builds (`blender_script.src`), resolved the bundled runtime inside Linux AppImage builds, disabled the WebKit DMA-BUF renderer by default on Linux, and fixed cookie unlocker snapshot handling for a single locked file.
- **Media Pipeline Hardening (`converter.py`, `hardware.py`, `extractor.py`)**: Validated trim bounds, rejected unprobeable GPU encoders instead of claiming unsupported hardware acceleration, accepted zero-padded yt-dlp CalVer versions, and fixed audio-transcode recursion during recovery.

## [2.3.6] - 2026-10-31 - Fast Win32 Process Snapshot, Session Caching & Paginated History Navigation

### Added
- **Win32 Native Process Enumeration (`auth.py`)**: Implemented kernel32 `CreateToolhelp32Snapshot` for zero-overhead process enumeration on Windows, accelerating desktop browser detection by 110x (dropping detection time from 1.9s to 17ms).
- **Persistent Disk Session Caching (`facebook_capture.py`, `social_photo_capture.py`)**: Added disk-backed 24-hour session caching (`<APP_DATA_DIR>/cache/*_session.json`) for Facebook, Pinterest, and Instagram, enabling instant **0.00s** authenticated session reuse across distinct engine subprocess runs.
- **Conversion Sessions Modal Pagination (`SessionHistoryModal.tsx`)**: Added clean 20-item per-page pagination with Previous/Next controls, total item counts (`Showing X–Y of N`), and page status indicators (`Page X of Y`) for past conversions loaded from the library.
- **Session History Test Suite (`SessionHistoryModal.test.tsx`)**: Added hermetic unit tests verifying modal rendering, pagination bounds, page switching, and session restore.

### Changed
- **Candidate Browser Priority Ordering (`auth.py`)**: Refactored `get_ordered_browser_candidates()` to prioritize running browsers with confirmed installed profiles first, followed by system defaults, installed profiles, and safe fallbacks for headless/CI runners.
- **Uncapped Session History Feed (`InProgressView.tsx`)**: Removed the hardcoded 25-item slice limit so the entire library history is accessible through paginated browsing.

### Fixed
- **HTML Entity Decoding in Sanitizer & UI**: Added HTML entity unescaping to `sanitize_filename()` in `extractor.py` and across session titles in `SessionHistoryModal.tsx` to prevent escaped HTML entities (`&#064;`, `&amp;`) from leaking into output folder paths and UI cards.
- **SQLite Database Lock Resilience**: Added 3-attempt rapid retry backoff for Chromium cookie database extraction to seamlessly tolerate transient file locks when browsers are actively running.
- **Headless Runner Fallbacks**: Guaranteed standard desktop browser fallbacks are preserved in headless CI environments without installed user profiles, ensuring 100% test reliability on remote build runners.

## [2.3.5] - 2026-10-30 - In-Progress Monitoring Rack, Wallpaper Glassmorphism Engine & Foundation Hardening

### Added
- **Visual In-Progress Monitoring Rack (`InProgressView`)**: Added an interactive visual card and list view for live downloads and conversions, with real-time album cover art, progress tracking, per-track elapsed conversion timings, and session carousel navigation.
- **Glassmorphism Wallpaper Engine (`SettingsThemeTab`)**: Added custom wallpaper background support with local image upload, drag & drop ingestion, and 5 built-in vector themes (*Cyber Studio*, *Deep Nebula*, *Sunset Horizon*, *Emerald Aurora*, *Obsidian Minimal*).
- **Backdrop Blur Slider (0% to 100%)**: Added real-time adjustable depth-of-field diffusion for desktop wallpapers with automatic edge bleed scaling.
- **Color Mask Overlay & Opacity Slider (0% to 100%)**: Added customizable color tinting with full hex picker, preset swatches (*Pure Black*, *Deep Obsidian*, *Deep Plum*, *Midnight Navy*, *Rose Noir*, *Forest Shadow*, *Frost White*), and live opacity blending.
- **Direct App Drag & Drop**: Enabled dragging finished audio and video files directly from in-progress cards into DAWs (FL Studio, Ableton, Reaper) and chat apps via the native Windows shell bridge.
- **Concurrent Facebook Album Downloader (`facebook_capture.py`)**: Added multi-threaded, concurrent batch photo downloading using a thread pool executor (up to 8 concurrent workers) with HTTP connection pooling, deterministic zero-padded index naming (`_0001.jpg`), thread-safe progress updates, and synchronized worker cancellation.
- **Relay Grid Album Pagination (`facebook_capture.py`)**: Added GraphQL Relay pagination support (`ProfileCometLegacyAlbumGridViewPaginationQuery`) for large Facebook albums (supporting 1,000+ photo collections), with fallback between authenticated browser cookies and anonymous guest routing.
- **Unified Legal Handbook & Acceptable Use Policy (`DISCLAIMER.md`)**: Reorganized and compressed all legal disclaimers, acceptable use guidelines, and privacy doctrines into a unified legal handbook. Added comprehensive bulk archival restrictions (Section 4), codified the Guest-First Architecture & Host Footprint Delegation Doctrine (Section 3), preserved Section 6 compliance for ephemeral stories, and established an absolute contributor immunity shield and operator indemnification clause (Section 9).
- **First Stable Updater Release Milestone**: Certified v2.3.5 as the first release with end-to-end verified continuous update packaging, signed update manifests, and automated in-place app updating. This represents the definitive transition release—the final build consumers need to install fresh from standalone installers, after which all subsequent releases update automatically in-place.
- **Probe Caching (`media_probe.py`)**: Added an LRU-cached media probe with filesystem `(mtime_ns, size)` invalidation and fast container duration parsing to eliminate redundant `ffprobe` subprocess executions.
- **Cross-Platform Binary Resolution (`binaries.py`)**: Centralized deterministic, cached binary lookup paths with platform-specific executable extensions (`.exe` on Windows).

### Fixed
- **In-Progress View Modularization**: Refactored monolithic component into clean, single-responsibility submodules (`ItemCard`, `ItemActionButtons`, `ItemStatusBadge`, `ItemContextMenu`, `SessionHistoryModal`, `InProgressHeader`, `parser`).
- **Phantom Card Elimination**: Resolved phantom downloading card state when clearing completed jobs.
- **Session Close Gating**: Gated session page close button when an operation is actively ongoing or when only a single page remains.
- **Subprocess Deadlock Elimination (`audio_dsp.py`)**: Resolved pipe buffer deadlocks in EBU R128 loudness measurement when aborting early by draining output through `communicate(timeout=0.1)` instead of unbuffered polling.
- **Bridge Session Slot Leak (`access.rs`)**: Resolved 24-slot session exhaustion where discarded media tokens failed to match existing relative paths, ensuring complete handle deallocation and disk cleanup.
- **Cookie Unlocker Scan Optimization (`cookie_unlocker.py`)**: Optimized system handle scan complexity from $O(P \times H)$ to single-pass $O(H)$ using set-based PID lookups, drastically speeding up browser cookie unlocking.
- **Archival Stream Redirection (`archival.py`)**: Fixed `TypeError` on unsafe HTTP redirects in Ghostarchive lookup and added post-redirect SSRF IP validation.
- **Batch Queue State Consistency (`ConverterView.tsx`)**: Propagated per-item settings snapshots directly into queue task invocations, eliminating stale closure overrides during batch conversions.
- **Library File Size Waterfall (`LibraryView.tsx`)**: Removed circular state dependencies in size calculations, eliminating redundant $O(N^2)$ native IPC calls.
- **Browser Extension Fixes (`popup.js`, `collect.js`)**: Fixed temporal dead zone `ReferenceError` on extension popup initialization, switched memory buffers to zero-copy `Uint8Array.subarray()`, and maintained dynamic story frame capture responsiveness.
- **Trimming Progress Calculation (`converter.py`)**: Corrected progress percent calculation during time offsets (`-ss` / `-to`) to align progress bars with the trimmed clip duration rather than the source duration.

## [2.3.4] - 2026-10-25 - Playlist Preset Selection, Live Story Trays, Categorized User Manual & Process Lifecycle Hardening

### Added
- Added **Per-Item Preset Selection** within the `PlaylistDialog`, allowing individual output preset customization per queue/playlist item rather than enforcing a global format override.
- Added **Live Story Trays Auto-Detection** and story tray URL reconstruction for contextual extraction of full ephemeral story queues.
- Added contextual story items reader and embedded preset selector directly inside the story items ingestion workflow.
- Overhauled the **User Manual** (`USER_MANUAL.md`) with comprehensive, spoon-fed documentation covering Spotify catalog matching (15s duration variance filter), playlist unrolling, EBU R128 (-14 LUFS) loudness DSP, true-peak limiter, stream copy, GPU acceleration, original Pinterest CDN masters, carousels, and live story feeds.
- Reworked the in-app **User Manual** tab in Settings into 6 categorized, digestible sub-pages with responsive category navigation cards and sequential reading controls.
- Formalized the **Sovereign Creator Toolbox** directives, the **Artist Principle**, and **Non-Obligatory Receptivity** within project documentation and agent guidelines (`AGENTS.md`).
- Documented the foundational diagnostic purpose and upstream platform volatility resilience rationale behind the **Rule of 7** live verification protocol.

### Fixed
- Fixed typo in Story Capturer live feed archival copy ("preset" -> "present").
- Hardened process lifecycle tracking, stream boundary management, and cancellation cleanup across the native Tauri/Rust bridge (`process.rs`, `lib.rs`).
- Hardened bounds checking and fault-tolerant binary parsing in the FL Studio project (`.flp`) parser and downgrader (`parser.py`, `downgrade.py`).
- Strengthened error handling and resilience in social photo capture (`facebook_capture.py`, `social_photo_capture.py`) and image formatting pipelines.
- Enhanced updater resilience and version comparison safety.

## [2.3.3] - 2026-10-23 - Spotify Stream Preservation, Story Compliance & Release Hardening

### Added
- Added lossless stream remuxing (`-c:a copy`) for Spotify and YouTube audio streams in Opus/WebM containers, cleanly producing native `.opus` and `.m4a` files in milliseconds without re-encoding or quality degradation.
- Added an automatic `audio-transcode` fallback strategy to high-fidelity FLAC if raw source audio streams fail container validation.
- Added **Ephemeral Stories Extraction** support for Instagram Stories (`/stories/[username]/[id]`) and Facebook Stories (`/stories/[id]/`) with direct browser session authentication and format synthesis.
- Added a statutory legal protection framework and **Terms of Usage agreement** (Section 6 of `DISCLAIMER.md`) guarding ephemeral stories under Philippine Data Privacy Act of 2012 (RA 10173), Anti-Photo and Video Voyeurism Act (RA 9995), GDPR, and 18 U.S.C. § 2701. Story extraction is disabled by default and requires explicit user opt-in and acknowledgement.
- Added an interactive **StoryTermsModal** agreement dialog and Settings toggle under Browser & Sessions, alongside warning banners and pre-conversion interceptors in `ConverterView`.
- Added the `--allow-ephemeral-stories` CLI flag to the Python engine.

### Fixed
- Fixed a validation error (`ValidationFailed: output file does not contain a video stream`) when converting audio with the **Preserve Quality** preset on sources delivering Opus audio in WebM containers.
- Fixed title stem truncation bug where tracks with dots (such as *"Mr. Brightside"*) had their names stripped to *"Mr.opus"*.
- Fixed the desktop UI failure modal incorrectly suggesting "Image -> Lossless Image" on audio conversion errors.
- Fixed the in-app **View changelog** window to display formatted commit history and release notes instead of raw URLs.
- Fixed Media Capturer browser access link pre-opening on default browser.
- Hardened CI and release packaging pipelines with non-interactive package installations, timeout guards, and a pre-installed FFmpeg bypass for Linux runners.

## [2.3.2] - 2026-10-22 - Universal In-App Updater, Real-Time Push Changes & Dynamic Glow UX

### Added
- Added universal application-level update status tracking in `App.tsx`, executing a single non-blocking check on launch and persisting results across all page navigation without re-running checks.
- Added a sticky, illuminated **Top Header Update Prompt** (`UpdatePromptHeader`) visible across all workspace views when an update is available, displaying build/version tags, commit counts, a direct "Update now" button, a "View brief changes" button, and a dismiss action.
- Added a dedicated **Brief Changes Window** modal (`UpdateChangesModal`) displaying incoming push commit logs, commit hashes, release notes, and real-time extractor engine version upgrade information.
- Added incoming push commit history extraction (`git log HEAD..upstream`) and release note parsing in `updater.py` and the Tauri bridge.
- Added customizable, dynamic CSS custom property glow trails and border illumination to converted media cards in `LibraryView` reflecting the user's customized appearance colors (`--accent-color`, `--accent-glow`, `--accent-subtle`).

### Fixed
- Fixed an infinite browse file picker loop on the main converter page by adding in-flight guards (`isBrowsingRef`) and handling empty path selections on dialog cancellation.
- Removed the redundant "Last selected" text pill from converted library and history items while preserving illuminated glow shadows and neon indicator edges.
- Fixed code formatting in the native Tauri bridge to pass strict `cargo fmt --check` gates in continuous integration.

## [2.3.1] - 2026-10-18 - User Manual, Resilient YouTube Extraction & Direct Chromium Cookies

### Added
- Added comprehensive `USER_MANUAL.md` guide in the repository root and a built-in interactive **User Manual** tab inside the desktop app **Settings** providing a clean, accessible breakdown of quick start steps, supported platforms, browser cookie sessions, FL Studio downgrades, presets, and troubleshooting.
- Added opt-in **Direct Edge & Chrome Cookie Access** setting in `SettingsView`, allowing JaneConverter to read active sessions directly from Microsoft Edge and Google Chrome via standard DPAPI with zero browser extensions or manual exports.
- Added structured Settings category tabs (`Browser & Sessions`, `Hardware & Engine`, `Appearance`, `System & Updates`, `User Manual`) to declutter the settings interface and streamline configuration.

### Fixed
- Fixed unauthenticated public YouTube downloads encountering `Sign in to confirm you're not a bot` bot-detection challenges by proactively configuring resilient player clients (`web_embedded`, `android`, `ios`) and reclassifying anti-bot challenges in `extraction_recovery.py` to trigger immediate Mahoraga client identity rotation before falling back to browser sessions.
- Fixed Instagram photo extraction crashing on posts with null or empty captions (`AttributeError: 'NoneType' object has no attribute 'get'`).
- Fixed unnecessary 60-second headless WebView guest session delay when `Read Browser Cookies` is enabled, immediately starting native browser session extraction.
- Fixed Edge and Chrome cookie database reading and decryption using temporary atomic snapshot copies to prevent locked database conflicts.

## [2.3.0] - 2026-10-12 - Performance, Updater Resilience & Loudness Consistency

### Added
- Added Console log file export (`export_log_file`) allowing 1-click export of complete conversion session logs to text files.
- Added live Windows taskbar green progress indication (`set_taskbar_progress`) tracking active conversion progress directly from the OS taskbar.
- Added platform-aware release package asset detection for macOS `.dmg` (Apple Silicon and Intel) and Linux `.AppImage` in the update checker.

### Fixed
- Fixed high CPU transcode delay (+20s) on MP3 conversions by removing exhaustive LAME psychoacoustic search (`-compression_level 0`), restoring full multi-threaded ~80x encoding speeds.
- Fixed permanent "Checking for updates..." UI freeze on macOS by replacing unbounded subprocess calls with bounded timeouts (`bounded_output`) in the native Tauri bridge.
- Fixed macOS and Linux updater packaging by enabling the `--features updater` plugin during production builds and making SemVer release version checking resilient without requiring continuous commit metadata.
- Fixed EBU R128 loudness normalization consistency by expanding target LRA dynamically to prevent dynamic AGC pumping, applying True Peak headroom protection, and ordering SoX resampling prior to loudnorm measurement passes.

## [2.2.9] - 2026-10-08 - Experimental FL Studio Downgrade & Theme Harmony

### Added
- Added experimental FL Studio project (`.flp`) downgrade engine supporting inspection of project BPM, PPQ timebase, channel count, and build numbers.
- Added Windows auto-detection for local FL Studio installations (`--flp-detect-installed`) providing 1-click preset targeting in the desktop UI.
- Added surgical binary patching for Event 0xC7 (ASCII version), Event 0x9F (DWORD build number), and UTF-16LE version strings, with playlist clip records (Event 0xD4) adjustment and optional in-place `.bak` safety backup.
- Added explicit `Experimental` badge in the Converter sub-navigation and an informative in-app disclaimer for the FLP converter.

### Changed
- Refactored the Converter sub-navigation and FLP Converter view to strictly inherit the application's global CSS theme tokens (`.panel`, `.field`, `.subtle-button`, `.primary-button`), eliminating visual and styling discrepancies across dark and light modes.

## [2.2.8] - 2026-10-04 - GPU Acceleration, Recovery Pipeline & Signed Continuous Updates

### Added
- Added a conversion completion **Success Modal** showing output format and quality summary, elapsed conversion time, automatic fallback notes, and instant **Play / Open file** and **Open folder** actions, paired with host taskbar attention/glow notifications (`FlashWindowEx` / `request_user_attention`) whenever an operation finishes or fails.
- Added live **Pause / Resume** and **Abort** controls in the Converter and Console views for active conversions and social photo captures, and persisted Converter state across tab switches.
- Added a **Conversion History** tab in the Converted Library alongside **Explorer** and **Recent**, recording conversion duration, preset, output format/quality, status, and fallback notes with per-item and bulk clear controls.
- Added an **Adaptive GPU Acceleration** toggle and status panel in **Settings** that explains automatic GPU video encoding (`MP4`, `MKV`, `MOV`), automatic GPU bypass for *Preserve Quality (Source)*, audio, and images, and multi-core CPU fallback.
- Added bounded, policy-aware media conversion recovery (`src/janeconverter/recovery.py`) across `source-preserve`, `image-pillow` to `image-ffmpeg-frame`, optional lossless `PNG` fallback for non-standard source images, `stream-copy` to `gpu-transcode` to `cpu-transcode`, and `cover-normalized` artwork recovery.
- Added signed per-commit desktop updates via the rolling `continuous` GitHub release (Windows signed NSIS setup `.exe`, Linux `.AppImage`, and macOS app bundles) while disabling unsigned legacy installer downloads.
- Added expanded multi-format conversion support across Audio (`opus`, `aiff`, `aif`, `alac`, `ac3`, `mp2`, `wma`, `caf`, `au`), Video (`avi`, `flv`, `m4v`, `ts`, `m2ts`, `mpeg`, `mpg`, `vob`, `3gp`, `wmv`, `asf`), and Images (`jfif`, `bmp`, `tif`, `tiff`, `gif`, `ico`, `tga`, `ppm`, `pgm`, `pbm`, including animated GIF, APNG, and WebP preservation).
- Added adaptive Browser Bridge story sequence learning (`browser-extension/adaptation.js`) with a 14-day structural preference store and popup reset control.
- Added `packaging/smoke_test_engine.py` packaged engine conversion smoke tests, `FFMPEG-SOURCE-INFO.txt` provenance, bundled `yt-dlp-ejs` runtime support, and pinned FFmpeg release asset SHA-256 digests across consumer release builds.

### Changed
- Coordinated desktop storage paths (`%APPDATA%\JaneConverter` on Windows with automatic migration from legacy `%LOCALAPPDATA%` installs, cleaned Windows extended-length `\\?\` paths, and explicit UTF-8 subprocess environment variables) and hardened Browser Bridge loopback session lifecycle and diagnostics.
- Converted the playlist track selector (`PlaylistDialog`) into a native modal `<dialog>` with focus restoration and Escape-key dismissal.
- Accelerated media transcoding with fast-seek input handling, multi-threaded decoding/encoding, and atomic no-clobber staged file publication (`_publish_staged_file`).

### Fixed
- Detected downloaded social photos from verified image bytes (including Multi-Picture Object / Ultra HDR JPEGs, GIF, BMP, TIFF, and AVIF) rather than relying solely on CDN `Content-Type` headers, and kept two-frame `MPO` gain-map JPEGs as single-frame PNGs.
- Supported username-prefixed Instagram post and Reel links (`/{username}/p/{shortcode}/` and `/{username}/reel/{shortcode}/`), filtered out comment stickers/GIFs and footer post grids, and preserved multi-photo carousel `<ul>` slide tracks.
- Automatically handed off video-only social posts and Reels from the photo capture flow to the video conversion pipeline, and respected user-selected Video presets on social URLs.
- Hardened Facebook album and public Group post photo viewer traversal (`pcb.<post_id>` set synthesis, `all_subattachments` and `currMedia` JSON extraction across nested `container_story`/`creation_story` payloads, `nextMediaAfterNodeId` pagination, and accurate wrap-around detection), photo-set completeness checks, and login-wall/sign-in overlay dismissal across public social photo capture paths.
- Fixed MP3 and audio stream validation so embedded cover art (`attached_pic` video stream) does not falsely fail audio-only validation or trigger unnecessary recovery retries.
- Added backdrop blur (`backdrop-blur-md`) and an opaque surface to the conversion error dialog so console output behind the modal does not bleed through.

## [2.2.6] - 2026-09-29 - FFmpeg Conversion Fallback Fix

### Added
- Added one-link public photo capture code paths for Facebook, Instagram, X/Twitter, TikTok photo posts, Reddit galleries, Tumblr photo posts, and Pinterest Pins, boards, and sections. Live JaneConverter capture has not yet been verified on these platforms; Jane confirmed that the supplied Facebook post is publicly viewable, but app capture of it remains unverified.

### Fixed
- Removed the invalid `-thread_queue_size` arguments from local FFmpeg input commands so Universal Video CPU fallback can proceed with current FFmpeg builds.
- Added a public GitHub releases-feed fallback so the in-app updater can find published updates when the unauthenticated GitHub API is rate-limited or unavailable.
- Automatically remove recognizable login-prompt overlays and restore page scrolling across supported social photo capture paths. Facebook capture also scrolls the photo grid's own lazy-loading container instead of the outer page.

## [2.2.5] - 2026-09-27 - Social Photo Capture and Hardware Pipeline

### Added
- Added local capture of every photo exposed to logged-out visitors in public Facebook multi-photo posts and Instagram/X posts, with grouped exports and safeguards against incomplete or sign-in-gated captures.
- Added the Hardware & Pipeline screen with live CPU, memory, and supported NVIDIA GPU telemetry plus conversion-stage progress.
- Added All, Audios, Videos, Images, and Metadata filters to the converted library.
- Added a JaneConverter market and competitive audit with a product roadmap.

### Changed
- Social photo downloads now honor the selected image output format and quality instead of always keeping the downloaded WebP format.
- Preserved international characters in downloaded album and post names, and made console output safe for unusual Unicode characters.
- Updated the README with the public Facebook, Instagram, and X/Twitter photo capture workflow and its logged-out access limits.

### Fixed
- Prevented files dropped back into the library from being treated as a new library root; the root can only be changed with the library controls.
- Kept files draggable out to other apps while requiring a double-click to open a file from the library.

## [2.2.3] - 2026-09-25 - Preset Selection and UI Improvements

### Added
- Added a Studio Cinematic video preset for source-resolution, highest-quality MKV output.
- Added native file dragging from the converted library into other Windows applications.

### Changed
- Grouped presets under Audio, Video, and Image tabs with distinct icons and accent-color selection states.
- Replaced the advanced-parameters dropdown with an Advanced settings switch; incompatible controls remain visible but disabled.
- Clarified video compression and image-quality labels, and aligned the export-folder controls.

### Fixed
- Selecting an active preset again now clears it and restores the previous manual conversion settings, without a separate No preset button.

## [2.2.2] - 2026-09-22 - First Milestone Stable Release

### Added
- Added `[No preset]` button that reveals advanced conversion parameters for custom settings.
- Added raw stream zero-transcode fast-path for `[Preserve Quality]`, keeping original video and audio intact without re-encoding.

### Changed
- Configured bundled FFmpeg binary path for yt-dlp to merge separate DASH 4K video (`bv*`) and audio (`ba`) streams instead of falling back to legacy single-stream 720p.
- Streamlined category tabs to `Audio`, `Video`, and `Image`, removing the redundant Miscellaneous tab.
- Formatted console download progress as a calm single updating line that updates in-place, eliminating terminal bloat.
- Overhauled presets: Studio Master (32-bit WAV), Universal Music (320k MP3), Lossless FLAC (24-bit), Universal Video (1080p MP4), Lossless Image (PNG).
- Reworded video controls into intuitive consumer language (*Picture quality* and *Picture size*).

### Fixed
- Fixed CLI unpacking crash (`TypeError: cannot unpack non-iterable NoneType object`) on `source`/`original` format.
- Fixed hardware encoder bitrate starvation and rate control (`-rc:v vbr`) on 4K video conversions.

## [2.2.1] - 2026-09-22

### Added
- Added a controlled in-app update flow that lets users install an available update or dismiss it and decide later.
- Added the Preserve Quality conversion preset for outputs that should retain the source quality as closely as the target format allows.

### Changed
- Updated the Browser Capture access page with clearer, consumer-friendly instructions and confirmation wording.
- Refined the conversion controls and settings presentation for a simpler mass-consumer workflow.
- Published stable releases as the updater's discoverable GitHub latest release.

### Fixed
- Corrected conversion preset dropdown alignment and removed the unnecessary alternate theme switch.

## [2.0.0] - 2026-09-21

### Added
- Self-contained Windows x64 installer, Windows portable ZIP, and Linux x86_64 tarball.
- Bundled frozen conversion engine, FFmpeg, FFprobe, and Node.js runtime.
- Tagged release publishing with SHA-256 checksums through GitHub Actions.

### Changed
- Bumped the Python package, desktop app, and Browser Bridge to 2.0.0 for the consolidated product redesign.
- Made the Tauri application the only supported desktop interface.
- Moved packaged settings, temporary files, and converted media to OS user-data directories.
- Updated release checks for versioned installer filenames.
- Migrated the Python backend to the installable `src/janeconverter/` package, managed and locked by uv.
- Replaced source-script execution with the `janeconverter` console command across Tauri, CI, and release packaging.

### Removed
- Legacy Python and Rust desktop interfaces and the C# launcher.
- Source installer, launcher, uninstall, compatibility-build, and staged-update scripts.
- Root Python launch and requirements files superseded by project metadata and `uv.lock`.

## [1.2.0] - 2026-09-20

### Added
- Added the Main UI release surface built with Tauri 2, React, TypeScript, Tailwind CSS, Framer Motion, and Rust-native process/file-dialog bridging.
- Added a shared converted-library browser with root-safe navigation, Open folder, Move library, media thumbnails, cover-art previews, refresh, and safe delete actions.
- Added immediate Relaunch controls to the Main UI, Legacy Rust, and Legacy Python interfaces so the saved launcher preference can be applied without manual restarts.
- Added Apple Music catalog resolution for public song and album links, album track listing, matching-source search, and source troubleshooting guidance.
- Added stale-download protection and Unix frontend preference handling so older native binaries are not silently reused after installation.
- Added the optional local Browser Bridge extension, allowing all three launchers to use a confirmed source-scoped browser session without closing Vivaldi or another Chromium browser.

### Changed
- Made the universal launcher the single entry point for all three interfaces while preserving the legacy launchers as recovery paths.
- Kept converted-library data project-local and consistent across launchers, with the Main UI using the same configured output directory as the legacy interfaces.

### Fixed
- Windows setup now ignores the Microsoft Store Python execution alias and validates a working Python runtime before creating the private environment.
- Preserved per-track playlist credits files even when a provider has no description.
- Added bounded retries for transient playlist downloads and FFmpeg conversions, with fresh temporary directories for each download attempt.
- Added a Python 3.10+ guard to the macOS/Linux installer and clearer Apple Music no-match errors.
- Windows setup now builds the Rust frontend when Cargo is available and moves stale native binaries aside when it is not.
- Windows setup now uses non-interactive winget installs and visible pip progress, so setup should not require Enter to continue.
- Removed the setup wrapper's hidden PAUSE prompt; failed setup runs now preserve the error code and close automatically after a short message.
- Account access now tries a source-scoped, read-only in-memory Chromium session before yt-dlp's normal cookie-database path, so supported Chromium browsers can remain open during conversion.
- Account access now keeps the confirmed localhost handoff alive until the current session is cleared, so the Browser Bridge can connect after confirmation and pass the session to Python over stdin without creating a cookie file.
- Removed the rejected exported-cookie fallback; browser-session authentication never creates or stores a cookie file.

## [1.1.0] - 2026-09-11

### Fixed
- Bounded native output delivery and frame-by-frame event draining to prevent noisy yt-dlp/FFmpeg output from freezing the interface.
- Moved native converted-library scans off the UI thread.
- Abort and window-close now terminate the complete Python/FFmpeg process tree on Windows.
- Added in-app playlist track selection to the Rust frontend.
- Persisted native converter settings beside the application.
- Prevented the writable-directory probe from touching a user-created `.write-test` file.
- Added a restart handoff helper for staged updates and expanded uninstall cleanup for portable installs.

### Changed
- Updated the native launcher and CLI version to 1.1.0.
- Updated release packaging and documentation for the inline live console, playlist selection, supported formats, and restart-safe updates.

### Added
- Experimental macOS/Linux launch scripts, file-manager integration, and CI coverage.
- Native Rust/egui desktop frontend with a smoothly collapsible workspace sidebar, bounded console rendering, non-blocking conversion controls, library actions, and the temporary account-access handoff.
- Optional browser-session authentication for authorized account-only media. JaneConverter can use an existing Chrome, Edge, Firefox, Brave, or Vivaldi session through yt-dlp without requesting passwords or writing cookie files.
- Clear authentication failure guidance and CLI support via `--browser-session`.
- Temporary localhost account-access handoff in the GUI. Users can create a one-time link, sign in through the host's default browser, and enable the existing browser session for the current app session without storing credentials or cookies.
- Native Rust account-access URL validation and browser-session test coverage.
- Rust frontend unit tests for browser detection, HTML escaping, and account-access URL safety.
- Release-package validation that excludes Python bytecode, logs, caches, and runtime data.
- CI coverage for the Rust frontend and Windows release archive contents.
- Reversible interface preference with direct Rust and legacy Python launcher shortcuts.

### Changed
- Extractor update checks are read-only by default; installation now requires explicit permission and remains within the tested dependency range.
- Staged update archives reject traversal, drive-qualified paths, alternate data streams, encrypted entries, excessive file counts, and oversized uncompressed payloads.

## [1.0.0] - 2026-09-07

### Fixed
- **Launch crash**: `gui.py` failed to import (`Callable` used without being imported) on Python 3.13 and earlier.
- **Broken error dialogs**: exception variables captured in deferred lambdas were deleted before display (`NameError` on every conversion or playlist-fetch failure path).
- **Playlist selector**: checkboxes were keyed by a shared fallback index, so selecting one track could silently control another.
- **Single-track credits files**: Source URL and Platform lines were never written (metadata keys did not match the writer).
- **Orphaned partial files**: failed ffmpeg transcodes left truncated output files behind and retries saved under a different name; partials are now cleaned up before every retry and on final failure.
- **Linux VAAPI**: encoder arguments were missing the required render device and `format=nv12,hwupload` filter chain, so VAAPI never worked; webm was also excluded from the GPU-to-CPU fallback.
- **Silent Spotify failures**: unresolvable Spotify links now produce a clear, actionable error instead of feeding a Spotify URL to yt-dlp.
- **Filename sanitization**: Windows reserved device names (CON, NUL, COM1-9, LPT1-9) and control characters are now handled.
- **Video mode in the GUI** no longer parses the resolution menu as an audio bitrate.
- Playlist button styling is restored correctly after a failed catalog fetch.
- `-thread_queue_size` is now applied per input, and output thread scaling applies to the encoder.

### Changed
- **Update pipeline hardened**: yt-dlp upgrades are pinned to the exact PyPI version; the repository self-patch now requires explicit user consent on the "Check for Updates" button, uses `--ff-only` pulls against the configured upstream branch, and honestly reports pip/compiler failures instead of logging unconditional success.
- Engine update checks run once per application start / CLI invocation instead of before every conversion (`--no-update` now actually exists in the CLI).
- Worker threads no longer swap the global `sys.stdout`/`sys.stderr` — a single process-wide console redirector feeds the UI log.
- All worker-to-UI communication goes through a thread-safe UI queue instead of calling Tkinter from worker threads.
- Hardware telemetry runs in a single persistent loop (no thread respawn every 1.5 s; CPU readings no longer flicker 0%).
- Real transcode progress via `ffmpeg -progress pipe:1` (was a hardcoded 0.8→1.0 jump).
- Playlist track lists render progressively, so very large playlists no longer freeze the selection window.
- Conversion success is reported in the status bar with elapsed time instead of a blocking dialog.
- Closing the window during an active conversion asks before aborting; stale temp jobs (older than 24 h) are cleaned up instead of wiping a concurrently running instance's work.
- Disk-space checks before processing; playlist batches abort early after 5 consecutive failures (network-dead detection).
- CLI validates `--format/--bitrate/--sample-rate/--resolution` with clear errors, refuses `--playlist` on local files, and exits non-zero when tracks fail.
- Dependencies carry upper bounds (`<next-major`) to keep fresh installs working; `requirements-dev.txt` added.

### Added
- `--version` CLI flag and `engine/version.py` version singleton (v1.0.0).
- GitHub Actions CI (Windows + Ubuntu, Python 3.10/3.12, pyflakes lint, hermetic tests, opt-in online tests).
- Hermetic test suite (58 tests, no network required) with an opt-in `@pytest.mark.online` marker for the 8 live-network tests.
- Legal & platform notice in the README.

### Removed
- Compiled `JaneConverter.exe` from version control (rebuilt locally by `install.ps1`).
- Undocumented `--no-nvenc` CLI alias (superseded by `--no-gpu`).
- Dead code: unused `_play_latest_file` handler and unused imports.
