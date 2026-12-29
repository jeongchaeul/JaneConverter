# JaneConverter Progress and Session Handoff

> **Handoff Protocol:** Keep this file updated on every milestone push so any new session can read this single document and immediately know the exact current state, shipped commits, architecture decisions, and known caveats.

**Roadmap reference:** [UNIVERSAL_CONVERTER_ROADMAP.md](UNIVERSAL_CONVERTER_ROADMAP.md)

---

## Current State Snapshot (Updated 2026-12-30)

| Field | Value |
| --- | --- |
| App Version | `2.3.7` |
| Branch | `main` |
| Latest Code Commit | `48a344b` (`Highlight latest update summary and collapse installed history in UpdateChangesModal`) |
| Continuous Update Feed | Live and green: Windows x64 NSIS, Linux x86_64 AppImage, macOS arm64 `.app.tar.gz` |
| CI Pipeline | Warm-cache runs complete in about 6m03s, 9/9 jobs green on Run `52550345849` |
| Phase Status | Phases 0 to 4 and Phase 6 shipped, Phase 5 intentionally dropped |

---

## Shipped Feature Matrix (Verified on Disk and CI)

### Core Media and Social Extraction

- 1,800+ supported sites through the yt-dlp based extraction pipeline.
- Air-Gap / guest social photo capture for authenticated album and carousel downloads.
- Spotify and Apple Music fallback matching when primary lookup paths miss.
- Deleted-YouTube resurrection through cached metadata and alternate source matching.

### Pro Video, 10-Bit Color and HDR (Phase 1)

- Decoupled `--video-codec` selection: `h264`, `hevc` (with `hvc1` tag and GPU encoders), `av1`, `vp9`, `prores`, `dnxhr`, `ffv1`, and `mxf`.
- 10-bit pixel formats (`yuv420p10le`, `p010le`) preserved through encoding and remuxing.
- HDR metadata preservation plus `tonemap-sdr` for HDR to SDR conversion.
- Guard Rule 2 protects requested high-bit-depth and HDR output from silent downgrade to 8-bit `yuv420p`.
- Advanced UI controls for codec, profile, bit depth, pixel format, color metadata, and tonemap options.
- One-click presets: `HEVC 10-bit`, `ProRes 422 HQ`, `FFV1 Lossless`.

### Multi-Track Streams, Subtitles, Surround and Transforms (Phase 2)

- `--probe-streams` via `src/janeconverter/media_probe.py` reports every video, audio, subtitle, and attachment stream.
- Multi-track audio via `--audio-tracks` with language and disposition preservation where the container supports it.
- Surround preservation via `--audio-channels` (5.1 and 7.1), with explicit stereo downmix as a choice.
- `Original` sample rate passthrough and 192 kHz sample rate option.
- Full subtitle engine in `src/janeconverter/transforms.py`: `copy`, `convert`, `burn`, `extract`, and `strip`, plus standalone `srt`, `vtt`, `ass`, and `ssa` conversion, guarded by Rule 11.
- Transform filters: `fps`, `crop` and `cropdetect`, `rotate`, `deinterlace` (`yadif` / `bwdif`), `watermark`, `concat`, and allowlist-validated custom `-vf` / `-af` chains.

### Next-Gen Images, Vector and Camera RAW (Phase 3, Caveat #1 Closed)

- All six capabilities natively bundled and reported as `true` capabilities in frozen builds:
  - `avif` (bundled `pillow-avif-plugin`)
  - `heic` / `heif` via `pillow-heif 1.8.1`
  - `jxl` via `pillow-jxl-plugin 1.3.8`
  - single-image and multi-image `pdf`
  - `svg` via `resvg-py 0.6.0`
  - Camera RAW (`.dng`, `.cr2`, `.cr3`, `.nef`, `.arw`, `.raf`, `.orf`, and more) via `rawpy 0.25.1`
- Real quality controls (`best` / `high` / `balanced` / `small` plus 1 to 100 numeric values) and lossless mode.
- Fit / fill / exact resize, EXIF strip with ICC profile preserved, and configurable megapixel and frame ceilings.
- Real frozen smoke checks: `PNG -> HEIC`, `PNG -> JXL`, and `SVG -> PNG`.

### 3D Studio (RenderWare + Phase 4 General 3D Interchange)

- RenderWare GTA / SA-MP `.dff` and `.txd` compiler and inspector.
- `src/janeconverter/mesh3d/` native pure-Python `OBJ <-> STL <-> PLY <-> GLB` fast path.
- Headless Blender interchange for `FBX`, `DAE`, `USDZ`, `ABC`, `BLEND`, `PMX`, and `PMD` with decimation and texture packing.
- Fast in-process Rust Blender detection through `winreg` with `-noaudio`, a session cache, and a scanning indicator in the UI.

### DAW Tools (Phase 0)

- FL Studio (`.flp`) and Ableton Live (`.als`) live inspection and cross-version migration in both desktop UI and CLI.

### Reliability, Packaging and UX Hardening

- Split Rust `settings_gate` / `settings_write` locks plus serialized frontend `enqueueSettingsSave` to remove settings race errors.
- Icon-only Bug Report button in the desktop UI.
- Honest Windows RAM reporting: removed cosmetic `SetProcessWorkingSetSize` trimming; real heap drops plus WebView2 `LOW` and `TrySuspend`.
- Highlighted `UpdateChangesModal` latest-update card with collapsed installed history.
- Sibling bundled FFmpeg priority (packaged installs prefer the bundled BtbN GPL FFmpeg) with cached encoder and filter guards.
- Linux AppImage build sets `NO_STRIP=true` and normalizes `$ORIGIN` RPATH on bundled wheels so linuxdeploy resolves `rawpy` dependencies.
- Warm-cache CI pipeline runs in about 6 minutes.

---

## Intentional Scope Exclusions

- Phase 5 (`Documents & Files`, `src/janeconverter/universal/`, Pandoc, LibreOffice, archives, fonts) was intentionally dropped in `af83a76` to keep JaneConverter focused on media, 3D, and DAW tools with a tighter error surface.
- Specialist niches intentionally out of scope for now:
  - NLE visual timeline and crop preview
  - `.cube` LUT grading
  - Dolby Vision RPU dynamic metadata
  - Blu-ray / DVD ISO ripping
  - Audiophile DSD and cue splitting

---

## Milestone Commit Log (2026-12-29)

| Commit | Summary | Outcome |
| --- | --- | --- |
| `1ec7507` | Fix false library-move lock error, speed up Blender detection and scanning UI, optimize CI updater builds | Faster, cleaner library moves; in-process Rust Blender detection with `winreg`, `-noaudio`, and session cache; warm-cache updater CI |
| `42dfbce` | Remove duplicate push CI workflow and run Python 3.10 checks on Linux only | Single authoritative CI workflow, lower runner cost |
| `ef1c7aa` | Add repo `src` to `sys.path` in `smoke_test_engine.py` for cached updater builds | Frozen smoke tests run reliably in cached CI builds |
| `f3e1098` | Ship Phases 0 to 6: ALS UI, pro video and HDR, streams, subtitles and filters, next-gen images, 3D interchange, universal files | Full roadmap implementation landed with tests |
| `af83a76` | Remove Documents and Files (Phase 5 universal) converter to keep scope focused on media, 3D, and DAW workflows | Narrower dependency and error surface; Phase 5 retired |
| `ec7331d` | Remove cosmetic `SetProcessWorkingSetSize` trimming on Windows so RAM reporting stays honest | Trustworthy memory telemetry, real heap drops and WebView2 suspension |
| `aaffdc8` | Bundle HEIC, JXL, RAW, and SVG wheels with smoke tests and harden FFmpeg sibling priority and capability guards | All next-gen image capabilities ship as `true` in frozen builds; bundled FFmpeg preferred reliably |
| `4cd1cc3` | Set `NO_STRIP=true` in `build_linux.sh` so linuxdeploy accepts modern manylinux wheel binaries | Linux AppImage build unblocked on modern manylinux wheels |
| `89de7aa` | Surface linuxdeploy output by running tauri build with `--verbose` on Linux | Actionable Linux packaging logs in CI |
| `818edab` | Normalize bundled wheel library rpaths so linuxdeploy resolves `rawpy` dependencies | Linux AppImage resolves `rawpy` and related bundled libraries |
| `48a344b` | Highlight latest update summary and collapse installed history in `UpdateChangesModal` | Cleaner, scannable in-app update history |

---

## Known Environment and Next-Session Notes

- **FFmpeg on the dev machine PATH:** `PATH` has a stripped `Raea_Engine\bin\ffmpeg.EXE` first, which lacks `libopus`. Set `JANECONVERTER_FFMPEG_PATH` to a full GPL FFmpeg build when running the 9 real-FFmpeg fixture tests locally. Packaged installs automatically prefer the bundled BtbN GPL FFmpeg.
- **Vitest flake:** The `SettingsView.test.tsx` Matugen test can occasionally flake under full parallel Vitest load. It passes standalone and the full suite passes on rerun.
- **Unrelated local changes:** Pre-existing local unstaged bug-report files (`desktop-ui/src-tauri/src/commands/bug_report.rs`, `desktop-ui/src/components/BugReportModal.*`, `services/bug-report-worker/*`) are intentionally separate from these docs commits. Do not stage or commit them alongside unrelated work unless that feature is being shipped on purpose.

---

## Standard Verification Commands

Run from the repository root unless noted otherwise.

### Python Engine Suite and Lint

```bash
uv run --locked pytest tests/ -v
uv run --locked pyflakes src/janeconverter packaging/engine_entry.py packaging/create_updater_manifest.py packaging/smoke_test_engine.py packaging/build_browser_bridge.py packaging/set_version.py
```

### Companion Browser Extension

```bash
node --test browser-extension/test/*.js
```

### Desktop UI and Rust Tauri Bridge

```bash
cd desktop-ui && npm test -- --run
cd desktop-ui && npm run build
cargo fmt --manifest-path desktop-ui/src-tauri/Cargo.toml --check
cargo test --manifest-path desktop-ui/src-tauri/Cargo.toml
```

### Live CI Monitoring

```bash
uv run python packaging/monitor_ci.py
```

Docs-only commits matching `paths-ignore: ['**.md', 'docs/**']` do not trigger a redundant updater build.
