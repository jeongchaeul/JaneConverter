# JaneConverter Universal Converter Roadmap

**Baseline version:** `v2.3.7`

This roadmap describes the phased evolution of JaneConverter from a media download and conversion toolbox into a universal local converter for video, audio, images, camera RAW, 3D assets, documents, ebooks, data, archives, and fonts.

Every phase is scoped to be independently shippable. Each phase lands behind its own tests, keeps the existing `v2.3.7` behavior as the default path, and must pass the full local verification matrix (Python suite, browser extension tests, desktop UI Vitest and build, Rust Tauri bridge format check and cargo tests) plus live CI on Windows x64, Ubuntu 22.04, macOS arm64, and macOS x64 before it is considered complete.

Guiding constraints for every phase:

- New capabilities are additive and opt-in. Existing formats, flags, and output naming keep working unchanged.
- Any new dependency must have prebuilt wheels for Python 3.12 on Windows, Ubuntu 22.04, and macOS (arm64 and x64), or ship as an optional external runtime.
- The default UI stays clean. Advanced knobs live inside `Advanced` / `Pro` disclosures and never clutter the primary conversion flow.
- The frozen `JaneConverterEngine.exe` stays inside its installer size budget. Heavy runtimes are auto-detected or downloaded on demand, never bundled by default.

---

## Phase 0: Quick Wins and Parity Cleanup

**Status: Implemented**

Implemented in: `src/janeconverter/als/` (inspect and migrate engine), `desktop-ui/src-tauri/src/commands/daw.rs` (`als_inspect`, `als_migrate`), `desktop-ui/src/bridge.ts`, and `desktop-ui/src/components/FlpConverterView.tsx` (Ableton Live mode alongside FL Studio). Tests: `tests/test_als.py`, `desktop-ui/src/components/FlpConverterView.test.tsx`, and Rust cargo tests for the DAW command surface. Docs synced for `v2.3.7` across `README.md`, `USER_MANUAL.md`, `CHANGELOG.md`, and `docs/`.

Goal: close the gaps left between the Python engine and the desktop UI, and bring documentation in line with the shipped `v2.3.7` behavior.

Scope:

- Wire the Ableton Live `.als` inspector and migrator into the desktop UI so it reaches parity with the FL Studio `.flp` tool. The engine already exposes `--als-inspect`, `--als-migrate`, `--als-target`, `--als-output`, and `--als-overwrite`; the desktop bridge, Rust command surface, and a dedicated view still need to be connected and covered by Vitest and cargo tests.
- Sync `v2.3.7` documentation across `README.md`, `USER_MANUAL.md`, `CHANGELOG.md`, `FAQ.md`, and `docs/` so every documented flag and UI control matches the shipped code.
- Confirm that the `v2.3.7` CLI surface, updater manifests, and third-party notices describe the current dependency set accurately.

Exit criteria:

- Ableton `.als` inspect and migrate work end to end from the desktop app with round-trip tests.
- Docs match `src/janeconverter/version.py` (`2.3.7`) and pass a manual flag audit.

---

## Phase 1: Pro Video Codecs, 10-Bit Color and HDR Pipeline

**Status: Implemented**

Implemented in: `src/janeconverter/constants.py` (`SUPPORTED_VIDEO_CODECS`, `PRORES_PROFILES`, `DNXHR_PROFILES`, `SUPPORTED_COLOR_DEPTHS`, `SUPPORTED_HDR_MODES`, `VIDEO_CODEC_CONTAINERS`), `src/janeconverter/converter.py` (codec/container decoupling, 10-bit and HDR metadata preservation, `tonemap-sdr`, Guard Rule 2 high-bit-depth handling), `src/janeconverter/hardware.py` (hardware encoder variants), and the CLI/Rust/UI codec and HDR options with presets. Tests: `tests/test_pro_video_hdr.py` and `tests/test_trim_and_av1.py`.

Goal: decouple the video codec from the container and make JaneConverter safe for professional color workflows.

Scope:

- Decouple video codec selection from container selection. Containers (`mp4`, `mkv`, `mov`, `webm`, `ts`, `m2ts`, and the rest) should accept any compatible codec instead of the fixed `VIDEO_ENCODER_PROFILES` pairing.
- Add first-class codec targets:
  - `hevc` (libx265 and hardware variants)
  - `av1` (libsvtav1 and hardware variants)
  - `vp9` (libvpx-vp9)
  - `prores` (prores_ks, with profile selection such as proxy, lt, standard, hq)
  - `dnxhr` (DNxHR profiles for Avid and editorial interchange)
  - `ffv1` (lossless archival, usually in `mkv`)
- Preserve 10-bit and HDR color through the pipeline: keep source bit depth, pixel format (`yuv420p10le`, `yuv422p10le`, `yuv444p10le`, `p010le`), color primaries, transfer function, matrix coefficients, and mastering metadata instead of collapsing to 8-bit `yuv420p`.
- Add a `tonemap-sdr` option that applies a proper HDR-to-SDR tonemap chain (zscale plus tonemap, or an equivalent filter path when `zscale` is missing) for users who need SDR output from HDR sources.
- Extend `adapt_ffmpeg_command` in `src/janeconverter/converter.py` with Guard Rule 2 awareness: the existing pixel format fallback (rule 2, which rewrites an unsupported `-pix_fmt` to `yuv420p`) must not silently destroy 10-bit or HDR output. When the user requested 10-bit or HDR, the adapter should retry with the closest supported high-bit-depth format or surface a clear error, not downgrade to 8-bit.
- Expose codec, profile, bit depth, pixel format, color metadata, and tonemap options through the Rust bridge and desktop UI, presented as one-click presets (for example "ProRes HQ 10-bit", "DNxHR HQX", "AV1 10-bit", "Lossless FFV1", "HDR to SDR") with the raw controls inside an `Advanced` disclosure.

Exit criteria:

- Every listed codec produces playable output in its expected container across Windows, Linux, and macOS.
- 10-bit HDR sources round-trip with metadata intact when re-encoded to 10-bit codecs, and tonemap-sdr output reads correctly on SDR displays.
- Unit tests cover the Guard Rule 2 behavior and the codec/container compatibility matrix.

---

## Phase 2: Multi-Track Streams, Subtitles, Surround Audio and Transform Filters

**Status: Implemented**

Implemented in: `src/janeconverter/media_probe.py` (`probe_media_streams` for `--probe-streams`), `src/janeconverter/transforms.py` (transform filter builders, subtitle escaping, strict custom-filter allowlist, and concatenation helpers), `src/janeconverter/converter.py` (multi-track, subtitle, surround, sample-rate `original`/192 kHz support, and extended `is_stream_copy_safe` guards), and `src/janeconverter/constants.py` (transform and subtitle constants). Tests: `tests/test_validation_and_stream_copy.py` and `tests/test_converter.py`.

Goal: handle real-world complex media files instead of flattening them to a single stereo track.

Scope:

- Add `--probe-streams` to the CLI and expose it through the bridge so the engine can report every audio, video, subtitle, and attachment stream with codec, language, channels, and disposition before conversion.
- Preserve multiple audio tracks in output containers that support them, with per-track language and disposition metadata kept where possible.
- Preserve surround audio layouts (5.1, 7.1) through encoding and remuxing instead of forcing stereo, while keeping stereo downmix as an explicit choice.
- Support `original` sample rate passthrough and add 192 kHz to the sample rate choices.
- Subtitle handling:
  - copy subtitles untouched where the container supports them
  - convert between text subtitle formats
  - burn subtitles into video with style controls
  - extract subtitle streams to standalone files
  - strip subtitles from output
- Standalone subtitle format conversion: `srt`, `ass`, `ssa`, `vtt`, `sub`/`idx` where supported.
- Expose transform filters: `fps` control, crop, rotate, deinterlace, watermark overlay, and concatenation of multiple inputs.
- Add a safe custom filter allowlist so a user-supplied `-vf` / `-af` chain can only use vetted filters and cannot inject arbitrary protocols or file reads. Reject anything outside the allowlist with a clear message.
- Extend `is_stream_copy_safe` in `src/janeconverter/converter.py` with guards for multi-track, subtitle, and attachment streams so stream copy is only chosen when every kept stream is compatible with the target container.

Exit criteria:

- A multi-audio, multi-subtitle source preserves its streams into `mkv` and `mp4` according to container capability.
- Surround audio survives conversion to lossless and high-bitrate codecs without silent stereo collapse.
- Subtitle copy, convert, burn, extract, and strip each have hermetic tests.
- The filter allowlist rejects unsafe chains and accepts every documented filter.

---

## Phase 3: Next-Gen Image, Vector and Camera RAW Pipeline

**Status: Implemented**

Implemented in: `src/janeconverter/image_format.py` (AVIF, HEIC/HEIF, JXL capability-probed encode and decode, multi-image PDF input/output, SVG rasterization, camera RAW decoding, per-format quality/effort/bitrate controls, resize, metadata stripping, and configurable megapixel and frame ceilings) plus `src/janeconverter/binaries.py` capability probing and `src/janeconverter/converter.py` wiring. Tests: `tests/test_nextgen_images.py`.

Goal: modern image formats and professional photography inputs as first-class citizens.

Scope:

- Next-generation image formats: `avif`, `heic`/`heif`, and `jxl` for encode and decode where the runtime supports them.
- Multi-image `pdf` output and input, so a folder or list of images can become a PDF and a PDF can export its pages as images.
- `svg` rasterization to raster formats at a chosen size.
- Camera RAW input: `.dng`, `.cr2`, `.cr3`, `.nef`, `.arw`, `.raf`, `.orf`, decoded through a capability-probed path (for example `rawpy`/LibRaw when available, or an auto-detected external decoder).
- Capability probing so the UI only offers formats the current machine and runtime can actually produce, and the CLI fails with a clear, actionable message instead of a generic FFmpeg error.
- Un-hardcode image quality and bitrate controls so AVIF, HEIC, JXL, WebP, and JPEG each expose their real quality, effort, and bitrate settings.
- Add resize controls and metadata stripping (EXIF and GPS removal) for privacy-sensitive exports.
- Make megapixel and frame ceilings configurable instead of fixed constants, with safe defaults and a documented override.

Exit criteria:

- Each new format has encode and decode tests gated on capability probing.
- Camera RAW files convert to JPEG, PNG, TIFF, and AVIF with metadata strip verified.
- Quality, bitrate, resize, and ceiling controls are reachable from CLI, bridge, and UI.

---

## Phase 4: General 3D-to-3D Asset Interchange

**Status: Implemented**

Implemented in: `src/janeconverter/mesh3d/` (`native.py` pure-Python OBJ/STL/PLY/GLB fast path, `converter.py` `convert_mesh` and `batch_convert_meshes`, `blender_interchange.py` headless Blender backend), the Rust bridge `mesh3d` commands, and `desktop-ui/src/components/RenderWareConverterView.tsx` (`General 3D Interchange` panel alongside the untouched RenderWare mode). Tests: `tests/test_mesh3d.py`, `tests/test_renderware.py`, and `desktop-ui/src/components/RenderWareConverterView.test.tsx`.

Goal: extend the existing RenderWare pipeline into general 3D asset conversion without breaking the GTA/San Andreas workflow.

Scope:

- Add `src/janeconverter/mesh3d/` as a new engine subpackage for general 3D asset interchange.
- Support OBJ, STL, PLY, and GLB through pure-Python fast paths for common operations (format conversion, basic cleanup, texture packing) so simple jobs do not require Blender.
- Use Blender export operators as the high-fidelity path for formats and operations the pure-Python paths cannot cover, reusing the existing Blender discovery and `--rw-blender-path` style resolution.
- New CLI surface:
  - `--mesh-convert` for format to format conversion
  - `--mesh-decimate` for triangle reduction
  - `--mesh-pack-textures` for gathering and packing textures alongside the mesh
- Extend 3D Studio with a `General 3D` mode alongside the existing `RenderWare (GTA/SA-MP)` mode. The RenderWare path stays untouched and remains the default for its workflow.

Exit criteria:

- OBJ, STL, PLY, and GLB convert between each other without Blender installed, and Blender-backed formats route through the operator path when Blender is present.
- RenderWare regression tests continue to pass unchanged.
- 3D Studio exposes both modes with clear separation.

---

## Phase 5: Universal Documents, Ebooks, Data, Archives and Fonts

**Status: Implemented**

Implemented in: `src/janeconverter/universal/` (`documents.py`, `data.py`, `archives.py` with zip-slip and decompression ratio guards, `fonts.py` via optional `fontTools` and `brotli`, and `__init__.py` `convert_universal`, `batch_convert_universal`, `detect_universal_family`, `detect_universal_capabilities`), `desktop-ui/src-tauri/src/commands/universal.rs`, and `desktop-ui/src/components/UniversalFilesView.tsx` (Documents & Files tab with drag-and-drop auto-routing). Tests: `tests/test_universal.py` and `desktop-ui/src/components/UniversalFilesView.test.tsx`.

Goal: turn JaneConverter into a true universal converter with a dedicated non-media workflow.

Scope:

- Add `src/janeconverter/universal/` with submodules:
  - documents and ebooks (for example PDF, DOCX, ODT, Markdown, HTML, EPUB, and related formats)
  - structured data and spreadsheets (CSV, JSON, YAML, XLSX, ODS, and related formats)
  - archives (extract, repack, and convert between `zip`, `tar`, `tar.gz`, `7z` where available) with strict zip-slip path traversal guards and decompression ratio guards against archive bombs
  - fonts (TTF, OTF, WOFF, WOFF2 conversion and inspection via `fonttools` and `brotli`)
- CLI commands for each universal conversion path.
- Rust bridge command module `desktop-ui/src-tauri/src/commands/universal.rs` exposing the engine surface.
- A new `Documents & Files` desktop tab with drag-and-drop auto-routing: dropped files are classified by extension and sniffed content and routed to the matching universal converter.

Exit criteria:

- Every submodule has hermetic tests including malicious archive fixtures for zip-slip and ratio bombs.
- Drag-and-drop auto-routing selects the correct converter for each supported file type.
- Font conversion covers WOFF2 compression and decompression through `fonttools` and `brotli`.

---

## Phase 6: Packaging, Licensing, CI and Verification Hardening

**Status: Implemented / Verified**

Implemented in: `packaging/build_consumer.ps1`, `packaging/build_linux.sh`, and `packaging/build_macos.sh` now collect the `janeconverter.mesh3d` and `janeconverter.universal` submodules in PyInstaller so frozen engines bundle the Phase 4 and Phase 5 code paths. `packaging/THIRD-PARTY-NOTICES.md` gained Section 7 documenting optional external runtimes (Blender, Pandoc, LibreOffice, none bundled) and optional user-installed Python plugins (`pillow-heif`, `pillow-jxl-plugin`, `rawpy`, `fontTools`, `brotli`, `py7zr`, `zstandard`). `packaging/smoke_test_engine.py` now also verifies `--image-capabilities` reports PDF support, converts a minimal `.obj` to `.glb` through the native mesh3d fast path and checks the GLB header, and checks `--universal-detect` plus a CSV to JSON conversion through `--universal-convert`. `tests/test_consumer_packaging.py` asserts every build script collects the 3D and universal submodules.

Goal: make the expanded toolbox shippable, auditable, and reproducible.

Scope:

- Update `packaging/consumer-manifest.json`, the build scripts (`build_consumer.ps1`, `build_linux.sh`, `build_macos.sh`), `packaging/create_updater_manifest.py`, and `packaging/THIRD-PARTY-NOTICES.md` for every new dependency and format.
- Update PyInstaller collection so new Python modules, data files, and hidden imports are bundled correctly, and extend `packaging/smoke_test_engine.py` to verify the frozen engine exposes every new format path.
- Keep `packaging/REBUILD.md` current with any new runtime detection or on-demand download behavior.
- Full verification matrix for each phase merge:
  - `uv run --locked pytest tests/ -v`
  - `uv run --locked pyflakes src/janeconverter packaging/engine_entry.py packaging/create_updater_manifest.py packaging/smoke_test_engine.py packaging/build_browser_bridge.py packaging/set_version.py`
  - `node --test browser-extension/test/*.js`
  - inside `desktop-ui`: `npm test -- --run`, `npm run build`, `cargo fmt --manifest-path src-tauri/Cargo.toml --check`, `cargo test --manifest-path src-tauri/Cargo.toml`
  - `uv run python packaging/monitor_ci.py` until every workflow reports success

Exit criteria:

- Third-party notices list every bundled library and its license.
- Frozen engine smoke tests pass on all CI platforms.
- Installer size stays inside budget, or the phase documents and justifies a change.

Local verification results (2026-12-29):
- `uv run --locked pytest tests/ -q`: 987 passed, 10 deselected. The first run on the default PATH reported 978 passed and 9 failed because the Raea_Engine FFmpeg build on PATH lacks `libopus`; rerunning with a GPL FFmpeg build on PATH passed all 987 tests.
- `uv run --locked pyflakes src/janeconverter packaging/engine_entry.py packaging/create_updater_manifest.py packaging/smoke_test_engine.py packaging/build_browser_bridge.py packaging/set_version.py`: passed with no findings.
- `node --test browser-extension/test/*.js`: 40 passed, 0 failed.
- `cargo fmt --manifest-path desktop-ui/src-tauri/Cargo.toml --check`: clean (exit 0).
- `cargo test --manifest-path desktop-ui/src-tauri/Cargo.toml`: 164 passed, 0 failed (exit 0).
- `cd desktop-ui && npm test -- --run`: 24 test files passed, 245 tests passed. The first run flaked one SettingsView Matugen test under parallel load; the file passed standalone (15/15) and the full suite passed on rerun (245/245).
- `cd desktop-ui && npm run build`: succeeded (Vite production build, 1668 modules transformed, exit 0).

---

## Key Architectural Decisions and Pitfalls

### License boundary

- Prefer permissive (MIT, BSD, Apache 2.0) bundled Python libraries inside the frozen engine, for example `typst`, `pypdf`, `python-docx`, `openpyxl`, `fonttools`, `zstandard`, and `pillow-avif-plugin`. These can be vendored and bundled without copyleft obligations.
- Keep heavy or GPL external tools (Blender, Pandoc, LibreOffice) as auto-detected or on-demand optional runtimes. Never bundle them in the installer. Detect them on PATH and common install locations, surface their availability through capability probing, and prompt for an optional download only when a user requests a feature that needs them.

### Installer size budget and clean default UI

- Every new bundled wheel grows `JaneConverterEngine.exe` and the installer. Track size per phase and reject dependencies that add large binary payloads without a strong feature justification.
- Keep the default UI clean and simple. Pro and format-specific knobs belong inside `Advanced` or `Pro` disclosures, behind one-click presets, or in a dedicated settings panel. The primary conversion flow should stay unchanged for existing users.

### Re-plan triggers

Re-evaluate the phase plan if any of the following happens:

- A required Python library has no prebuilt Python 3.12 wheels for Windows, Ubuntu 22.04, or macOS (arm64 or x64), forcing a source build in CI or on user machines.
- The pinned FFmpeg builds on any supported platform lack a codec or filter the phase depends on (for example `libx265`, `libsvtav1`, `libvpx-vp9`, `prores_ks`, `dnxhd`, `ffv1`, `zscale`, `tonemap`, or subtitle filters).
- Bundling the phase's dependencies pushes the installer or engine binary past the size budget.

When a trigger fires, the phase is re-planned: split out the affected format behind capability probing, move it to an optional on-demand runtime, or defer it to a later phase rather than shipping a fragile path.
