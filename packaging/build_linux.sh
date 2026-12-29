#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "$SCRIPT_DIR/.." && pwd)"
FFMPEG_PATH=""
FFPROBE_PATH=""
NODE_PATH=""
OUTPUT_DIR="$REPO_ROOT/dist"
KEEP_STAGING=0
ENABLE_UPDATER=0
UPDATER_ONLY=0
UPDATER_VERSION=""
BUILD_COMMIT="${JANECONVERTER_BUILD_COMMIT:-}"
CARGO_PROFILE="${CARGO_PROFILE:-release}"
signing_private_key="${TAURI_SIGNING_PRIVATE_KEY:-}"
signing_private_key_password="${TAURI_SIGNING_PRIVATE_KEY_PASSWORD:-}"
BUILD_ROOT=""

cleanup() {
  if ((KEEP_STAGING == 0)) && [[ -n "$BUILD_ROOT" && -d "$BUILD_ROOT" && "$BUILD_ROOT" == "$OUTPUT_DIR"/consumer-build-* ]]; then
    rm -rf -- "$BUILD_ROOT"
  fi
}
trap cleanup EXIT

usage() {
  cat <<'EOF'
Usage: packaging/build_linux.sh [options]
  --ffmpeg PATH       static-compatible FFmpeg executable
  --ffprobe PATH      static-compatible FFprobe executable
  --node PATH         Node.js executable
  --output-dir PATH   artifact directory (default: dist)
  --enable-updater    build a signed updater-capable AppImage
  --updater-only      build a signed continuous updater AppImage
  --updater-version VERSION   semver build version used by the continuous feed
  --build-commit SHA  full source commit embedded in the application
  --cargo-profile NAME  cargo profile for the build: release|continuous (default: release)
  --keep-staging      retain the intermediate payload
EOF
}

while (($#)); do
  case "$1" in
    --ffmpeg) FFMPEG_PATH="${2:?missing value for --ffmpeg}"; shift 2 ;;
    --ffprobe) FFPROBE_PATH="${2:?missing value for --ffprobe}"; shift 2 ;;
    --node) NODE_PATH="${2:?missing value for --node}"; shift 2 ;;
    --output-dir) OUTPUT_DIR="${2:?missing value for --output-dir}"; shift 2 ;;
    --enable-updater) ENABLE_UPDATER=1; shift ;;
    --updater-only) UPDATER_ONLY=1; ENABLE_UPDATER=1; shift ;;
    --updater-version) UPDATER_VERSION="${2:?missing value for --updater-version}"; shift 2 ;;
    --build-commit) BUILD_COMMIT="${2:?missing value for --build-commit}"; shift 2 ;;
    --cargo-profile) CARGO_PROFILE="${2:?missing value for --cargo-profile}"; shift 2 ;;
    --keep-staging) KEEP_STAGING=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

# The Tauri CLI (2.11.x) has no --profile flag and always passes `--release`
# to cargo, which cargo refuses to combine with `--profile <name>`. The
# continuous profile is therefore applied as Cargo's documented
# CARGO_PROFILE_<NAME>_<KEY> config overrides, so the artifacts stay in
# target/release/bundle where Tauri looks for them. `release` (the default)
# leaves the environment untouched.
case "$CARGO_PROFILE" in
  release) ;;
  continuous)
    # Mirrors [profile.continuous] in desktop-ui/src-tauri/Cargo.toml.
    export CARGO_PROFILE_RELEASE_LTO=false
    export CARGO_PROFILE_RELEASE_CODEGEN_UNITS=16
    ;;
  *)
    echo "Unsupported cargo profile: $CARGO_PROFILE (expected release or continuous)." >&2
    exit 1
    ;;
esac

ARCH="$(uname -m)"
if [[ "$ARCH" != "x86_64" && "$ARCH" != "amd64" ]]; then
  echo "Unsupported architecture: $ARCH. Linux releases are x86_64 only." >&2
  exit 1
fi

require_command() {
  command -v "$1" >/dev/null 2>&1 || {
    echo "Required build tool not found: $1" >&2
    exit 1
  }
}

resolve_executable() {
  local explicit="$1" command_name="$2" description="$3" resolved
  if [[ -n "$explicit" ]]; then
    resolved="$(realpath -- "$explicit")"
  else
    resolved="$(command -v "$command_name" || true)"
  fi
  if [[ -z "$resolved" || ! -f "$resolved" || ! -x "$resolved" ]]; then
    echo "$description was not found or is not executable. Pass its explicit path." >&2
    exit 1
  fi
  printf '%s\n' "$resolved"
}

for command_name in uv npm cargo sha256sum install realpath; do
  require_command "$command_name"
done

FFMPEG_PATH="$(resolve_executable "$FFMPEG_PATH" ffmpeg FFmpeg)"
FFPROBE_PATH="$(resolve_executable "$FFPROBE_PATH" ffprobe FFprobe)"
NODE_PATH="$(resolve_executable "$NODE_PATH" node Node.js)"
"$FFMPEG_PATH" -version >/dev/null
"$FFPROBE_PATH" -version >/dev/null
"$NODE_PATH" --version >/dev/null
cargo --version >/dev/null

cd -- "$REPO_ROOT"
ENGINE_CACHE_DIR="${JANECONVERTER_ENGINE_CACHE_DIR:-}"
USING_CACHED_ENGINE=0
if [[ -n "$ENGINE_CACHE_DIR" && -x "$ENGINE_CACHE_DIR/JaneConverterEngine" ]]; then
  USING_CACHED_ENGINE=1
fi
FAST_CACHED_UPDATER=0
if ((UPDATER_ONLY)) && ((USING_CACHED_ENGINE)); then
  FAST_CACHED_UPDATER=1
fi
if ((FAST_CACHED_UPDATER)); then
  # The frozen engine is already cached and every helper below is stdlib-only,
  # so the cached updater path skips uv sync and PyInstaller entirely.
  PYTHON_CMD=(python3)
  VERSION="$(PYTHONPATH="$REPO_ROOT/src" python3 -c 'from janeconverter.version import __version__; print(__version__)')"
else
  PYTHON_CMD=(uv run --locked python)
  uv sync --locked --python 3.12
  uv run --locked pyinstaller --version >/dev/null
  VERSION="$(uv run --locked python -c 'from janeconverter.version import __version__; print(__version__)' 2>/dev/null)"
fi
if [[ -z "$VERSION" ]]; then
  echo "Could not determine the version from src/janeconverter/version.py." >&2
  exit 1
fi
TAURI_VERSION="$VERSION"
if ((ENABLE_UPDATER)); then
  [[ "$BUILD_COMMIT" =~ ^[0-9a-fA-F]{40}$ ]] || {
    echo "Updater builds require a full 40-character source commit." >&2
    exit 1
  }
  [[ -n "${JANECONVERTER_UPDATER_PUBKEY:-}" ]] || {
    echo "Set the JANECONVERTER_UPDATER_PUBKEY GitHub Actions variable before building updater packages." >&2
    exit 1
  }
  [[ -n "$signing_private_key" ]] || {
    echo "Set the TAURI_SIGNING_PRIVATE_KEY GitHub Actions secret before building updater packages." >&2
    exit 1
  }
  if ((UPDATER_ONLY)); then
    escaped_version="${VERSION//./\.}"
    [[ "$UPDATER_VERSION" =~ ^${escaped_version}\+build\.[0-9]+\.g${BUILD_COMMIT}$ ]] || {
      echo "Updater build version must be $VERSION+build.<sequence>.g$BUILD_COMMIT." >&2
      exit 1
    }
    TAURI_VERSION="$UPDATER_VERSION"
  fi
  BUILD_COMMIT="${BUILD_COMMIT,,}"
fi
unset TAURI_SIGNING_PRIVATE_KEY TAURI_SIGNING_PRIVATE_KEY_PASSWORD

OUTPUT_DIR="$(mkdir -p -- "$OUTPUT_DIR" && cd -- "$OUTPUT_DIR" && pwd)"
if ((UPDATER_ONLY)); then
  BUILD_ROOT="$OUTPUT_DIR/consumer-build-updater-linux-x86_64"
else
  BUILD_ROOT="$OUTPUT_DIR/consumer-build-$VERSION-linux-x86_64"
fi
PAYLOAD_ROOT="$BUILD_ROOT/payload/JaneConverter"
RUNTIME_ROOT="$PAYLOAD_ROOT/resources/runtime"
RUNTIME_ENGINE="$RUNTIME_ROOT/engine"
RUNTIME_BIN="$RUNTIME_ROOT/bin"
PYINSTALLER_ROOT="$BUILD_ROOT/pyinstaller"
TAURI_TARGET="${CARGO_TARGET_DIR:-$BUILD_ROOT/tauri-target}"
if ((UPDATER_ONLY)); then
  UPDATER_ARTIFACT="$OUTPUT_DIR/JaneConverter-continuous-linux-x86_64.AppImage"
else
  UPDATER_ARTIFACT="$OUTPUT_DIR/JaneConverter-$VERSION-linux-x86_64.AppImage"
fi
UPDATER_SIGNATURE="$UPDATER_ARTIFACT.sig"

rm -rf -- "$BUILD_ROOT"
rm -f -- "$UPDATER_ARTIFACT" "$UPDATER_ARTIFACT.sha256" "$UPDATER_SIGNATURE"
mkdir -p -- "$RUNTIME_ENGINE" "$RUNTIME_BIN" "$PYINSTALLER_ROOT/spec"

if [[ -n "$ENGINE_CACHE_DIR" && -x "$ENGINE_CACHE_DIR/JaneConverterEngine" ]]; then
  echo "Reusing cached frozen engine from $ENGINE_CACHE_DIR..."
  cp -a -- "$ENGINE_CACHE_DIR/." "$RUNTIME_ENGINE/"
else
  echo "Building the frozen engine (onedir)..."
  uv run --locked pyinstaller --noconfirm --clean --onedir --strip --contents-directory _internal \
    --collect-all yt_dlp_ejs \
    --collect-all pillow_heif \
    --collect-all pillow_jxl \
    --collect-all rawpy \
    --collect-all resvg_py \
    --collect-submodules janeconverter.flp \
    --collect-submodules janeconverter.als \
    --collect-submodules janeconverter.renderware \
    --collect-submodules janeconverter.mesh3d \
    --hidden-import urllib.request \
    --exclude-module=tkinter \
    --exclude-module=_tkinter \
    --exclude-module=PIL.ImageTk \
    --exclude-module=PIL.ImageQt \
    --exclude-module=PIL.ImageShow \
    --exclude-module=idlelib \
    --exclude-module=turtle \
    --exclude-module=turtledemo \
    --exclude-module=lib2to3 \
    --exclude-module=pydoc \
    --exclude-module=doctest \
    --exclude-module=test \
    --exclude-module=pytest \
    --exclude-module=pyflakes \
    --exclude-module=ensurepip \
    --exclude-module=venv \
    --exclude-module=pip \
    --exclude-module=setuptools \
    --exclude-module=pkg_resources \
    --name JaneConverterEngine \
    --paths "$REPO_ROOT/src" \
    --distpath "$PYINSTALLER_ROOT/dist" \
    --workpath "$PYINSTALLER_ROOT/work" \
    --specpath "$PYINSTALLER_ROOT/spec" \
    "$REPO_ROOT/packaging/engine_entry.py"

  BUILT_ENGINE="$PYINSTALLER_ROOT/dist/JaneConverterEngine"
  [[ -x "$BUILT_ENGINE/JaneConverterEngine" ]] || {
    echo "PyInstaller did not produce the expected onedir engine." >&2
    exit 1
  }
  cp -a -- "$BUILT_ENGINE/." "$RUNTIME_ENGINE/"
  if [[ -n "$ENGINE_CACHE_DIR" ]]; then
    rm -rf -- "$ENGINE_CACHE_DIR"
    mkdir -p -- "$ENGINE_CACHE_DIR"
    cp -a -- "$BUILT_ENGINE/." "$ENGINE_CACHE_DIR/"
  fi
fi
# --collect-all stages the package sources as loose data files alongside the
# compiled modules. The *.py gate below forbids Python source in the private
# runtime, so drop those loose copies; the compiled modules in the PYZ archive
# keep every codec working.
for collected_package in yt_dlp_ejs pillow_heif pillow_jxl rawpy resvg_py; do
  for engine_root in "$RUNTIME_ENGINE" "$ENGINE_CACHE_DIR"; do
    if [[ -n "$engine_root" && -d "$engine_root/_internal/$collected_package" ]]; then
      find "$engine_root/_internal/$collected_package" -type f -name '*.py' -delete
    fi
  done
done
# PyInstaller preserves manylinux wheel layouts such as rawpy.libs, whose
# shared libraries declare no RPATH and resolve siblings only through
# PyInstaller's top-level symlinks plus LD_LIBRARY_PATH. Tauri dereferences
# those symlinks when copying resources into the AppDir, leaving duplicate ELF
# files that linuxdeploy runs ldd on individually; ldd cannot find the sibling
# hashed libraries and fails with "Could not find dependency". Remove the
# redundant top-level library symlinks and give bundled wheel libraries an
# $ORIGIN search path so linuxdeploy resolves their siblings in place.
normalize_runtime_shared_libraries() {
  local runtime_engine="$1"
  local link target library rpath
  while IFS= read -r -d '' link; do
    target="$(readlink -- "$link")"
    if [[ "$target" == */* ]]; then
      rm -f -- "$link"
    fi
  done < <(find "$runtime_engine/_internal" -maxdepth 1 -type l -print0)

  require_command patchelf
  while IFS= read -r -d '' library; do
    rpath="$(patchelf --print-rpath "$library" 2>/dev/null || true)"
    if [[ -z "$rpath" ]]; then
      patchelf --set-rpath '$ORIGIN' "$library"
    fi
  done < <(find "$runtime_engine/_internal" -type f -path '*/*.libs/*' \( -name '*.so' -o -name '*.so.*' \) -print0)
}
normalize_runtime_shared_libraries "$RUNTIME_ENGINE"
# The Blender extractor is executed by Blender and never imported, so it cannot
# ship as Python source: the *.py gate below deletes every Python file. Stage it
# as a data file; the frozen engine materialises a .py copy inside the
# conversion's disposable work directory before it calls Blender.
install -d -m 0755 -- "$RUNTIME_ENGINE/_internal/janeconverter/renderware"
install -m 0644 -- "$REPO_ROOT/src/janeconverter/renderware/blender_script.py" \
  "$RUNTIME_ENGINE/_internal/janeconverter/renderware/blender_script.src"
if [[ -n "$ENGINE_CACHE_DIR" ]]; then
  # The published standalone CLI engine archive is cut from this cache.
  install -d -m 0755 -- "$ENGINE_CACHE_DIR/_internal/janeconverter/renderware"
  install -m 0644 -- "$REPO_ROOT/src/janeconverter/renderware/blender_script.py" \
    "$ENGINE_CACHE_DIR/_internal/janeconverter/renderware/blender_script.src"
fi
install -m 0755 -- "$FFMPEG_PATH" "$RUNTIME_BIN/ffmpeg"
install -m 0755 -- "$FFPROBE_PATH" "$RUNTIME_BIN/ffprobe"
install -m 0755 -- "$NODE_PATH" "$RUNTIME_BIN/node"
install -m 0644 -- "$REPO_ROOT/LICENSE" "$PAYLOAD_ROOT/LICENSE"
install -m 0644 -- "$REPO_ROOT/packaging/THIRD-PARTY-NOTICES.md" "$PAYLOAD_ROOT/THIRD-PARTY-NOTICES.md"
cat > "$PAYLOAD_ROOT/FFMPEG-SOURCE-INFO.txt" <<'EOF'
FFmpeg source revision: ge0c94b2d1c
FFmpeg source: https://github.com/FFmpeg/FFmpeg/tree/ge0c94b2d1c
BtbN build source: https://github.com/BtbN/FFmpeg-Builds/tree/autobuild-2026-09-30-13-08
BtbN release: https://github.com/BtbN/FFmpeg-Builds/releases/tag/autobuild-2026-09-30-13-08
EOF
"$FFMPEG_PATH" -version > "$PAYLOAD_ROOT/FFMPEG-BUILD-INFO.txt"
if ((FAST_CACHED_UPDATER)); then
  python3 "$REPO_ROOT/packaging/smoke_test_engine.py" \
    --engine "$RUNTIME_ENGINE/JaneConverterEngine" \
    --runtime-bin "$RUNTIME_BIN" \
    --work-directory "$PYINSTALLER_ROOT/smoke"
else
  uv run --locked python "$REPO_ROOT/packaging/smoke_test_engine.py" \
    --engine "$RUNTIME_ENGINE/JaneConverterEngine" \
    --runtime-bin "$RUNTIME_BIN" \
    --work-directory "$PYINSTALLER_ROOT/smoke"
fi

if find "$RUNTIME_ROOT" -type f \( \
  -name 'JaneConverterPython*' -o -name 'JaneConverterNative*' -o \
  -name 'Program.cs' -o -name '*.py' -o -name 'pip' -o -name 'npm' -o \
  -name 'cargo' -o -name 'rustc' \) -print -quit | grep -q .; then
  echo "Private runtime contains a forbidden source or build-tool file." >&2
  exit 1
fi

TAURI_CONFIG="$BUILD_ROOT/tauri.release.json"
export JANECONVERTER_RUNTIME_ROOT="$RUNTIME_ROOT"
export JANECONVERTER_STAGED_LICENSE="$PAYLOAD_ROOT/LICENSE"
export JANECONVERTER_STAGED_NOTICES="$PAYLOAD_ROOT/THIRD-PARTY-NOTICES.md"
export JANECONVERTER_STAGED_FFMPEG_INFO="$PAYLOAD_ROOT/FFMPEG-BUILD-INFO.txt"
export JANECONVERTER_STAGED_FFMPEG_SOURCE_INFO="$PAYLOAD_ROOT/FFMPEG-SOURCE-INFO.txt"
write_tauri_config() {
  export JANECONVERTER_REPO_ROOT="$REPO_ROOT"
  export JANECONVERTER_RELEASE_VERSION="$TAURI_VERSION"
  export JANECONVERTER_TAURI_CONFIG="$TAURI_CONFIG"
  export JANECONVERTER_ENABLE_UPDATER="$ENABLE_UPDATER"
  "${PYTHON_CMD[@]}" - <<'PY'
import json
import os
from pathlib import Path

source = Path(os.environ["JANECONVERTER_REPO_ROOT"]) / "desktop-ui/src-tauri/tauri.conf.json"
config = json.loads(source.read_text(encoding="utf-8"))
config["productName"] = "JaneConverter"
config["version"] = os.environ["JANECONVERTER_RELEASE_VERSION"]
config["build"]["beforeBuildCommand"] = ""
config["bundle"]["active"] = True
config["bundle"]["targets"] = ["appimage"]
config["bundle"]["resources"] = {
    os.environ["JANECONVERTER_RUNTIME_ROOT"]: "runtime",
    os.environ["JANECONVERTER_STAGED_LICENSE"]: "LICENSE",
    os.environ["JANECONVERTER_STAGED_NOTICES"]: "THIRD-PARTY-NOTICES.md",
    os.environ["JANECONVERTER_STAGED_FFMPEG_INFO"]: "FFMPEG-BUILD-INFO.txt",
    os.environ["JANECONVERTER_STAGED_FFMPEG_SOURCE_INFO"]: "FFMPEG-SOURCE-INFO.txt",
}
if os.environ["JANECONVERTER_ENABLE_UPDATER"] == "1":
    config["bundle"]["createUpdaterArtifacts"] = True
    config.setdefault("plugins", {})["updater"] = {
        "pubkey": os.environ["JANECONVERTER_UPDATER_PUBKEY"],
        "endpoints": ["https://github.com/jeongchaeul/JaneConverter/releases/download/continuous/latest.json"],
    }
else:
    config.pop("plugins", None)
Path(os.environ["JANECONVERTER_TAURI_CONFIG"]).write_text(
    json.dumps(config, indent=2) + "\n", encoding="utf-8"
)
PY
}

# Verifies the shipped AppImage actually carries the runtime where the app looks
# for it. The earlier smoke test only checked the staged payload before Tauri
# wrapped it, so a broken resource mapping shipped green.
verify_appimage_payload() {
  local image="$1"
  local extract_root="$BUILD_ROOT/appimage-verify"
  rm -rf -- "$extract_root"
  mkdir -p -- "$extract_root"
  (
    cd -- "$extract_root"
    "$image" --appimage-extract >/dev/null 2>&1 || {
      echo "Could not extract $image for payload verification." >&2
      exit 1
    }
  )
  local engine="$extract_root/squashfs-root/usr/lib/JaneConverter/runtime/engine/JaneConverterEngine"
  local ffmpeg="$extract_root/squashfs-root/usr/lib/JaneConverter/runtime/bin/ffmpeg"
  [[ -f "$engine" ]] || {
    echo "AppImage payload is missing $engine." >&2
    exit 1
  }
  [[ -x "$engine" ]] || {
    echo "AppImage engine is not executable: $engine." >&2
    exit 1
  }
  [[ -f "$ffmpeg" ]] || {
    echo "AppImage payload is missing $ffmpeg." >&2
    exit 1
  }
  echo "Verified AppImage payload at usr/lib/JaneConverter/runtime."

  # Runs the shipped binary's own resolution logic against the real AppImage
  # layout. Executed from `usr/bin` with `APPDIR` set, which is exactly how the
  # AppImage runtime launches it, and without needing FUSE or a display.
  local binary
  binary="$(find "$extract_root/squashfs-root/usr/bin" -maxdepth 1 -type f -perm -111 -print -quit)"
  [[ -n "$binary" ]] || {
    echo "AppImage is missing an executable app binary." >&2
    exit 1
  }
  echo "Running the packaged self-check from $binary:"
  if ! APPDIR="$extract_root/squashfs-root" "$binary" --self-check; then
    echo "The packaged runtime does not resolve correctly inside the AppImage." >&2
    exit 1
  fi

  rm -rf -- "$extract_root"
}

rm -rf -- "$TAURI_TARGET/release/bundle"
export CARGO_TARGET_DIR="$TAURI_TARGET"
export npm_config_cache="${npm_config_cache:-$BUILD_ROOT/npm-cache}"
(
  cd -- "$REPO_ROOT/desktop-ui"
  npm ci --no-audit --no-fund --ignore-scripts
  npm run build
)
write_tauri_config
# Newer manylinux wheels (pillow-heif, pillow-jxl, rawpy, resvg-py) carry modern
# ELF sections that Ubuntu 22.04's older strip inside linuxdeploy rejects (Tauri #8929).
# Cargo release and PyInstaller already strip their outputs safely.
export NO_STRIP=true
if ((ENABLE_UPDATER)); then
  export JANECONVERTER_BUILD_COMMIT="$BUILD_COMMIT"
  echo "Building the signed Linux AppImage updater..."
  (
    cd -- "$REPO_ROOT/desktop-ui"
    export TAURI_SIGNING_PRIVATE_KEY="$signing_private_key"
    if [[ -n "$signing_private_key_password" ]]; then
      export TAURI_SIGNING_PRIVATE_KEY_PASSWORD="$signing_private_key_password"
    fi
    ./node_modules/.bin/tauri build --verbose --features updater --config "$TAURI_CONFIG"
  )
else
  unset JANECONVERTER_BUILD_COMMIT
  echo "Building the Linux AppImage..."
  (
    cd -- "$REPO_ROOT/desktop-ui"
    ./node_modules/.bin/tauri build --verbose --config "$TAURI_CONFIG"
  )
fi
APPIMAGE_DIRECTORY="$TAURI_TARGET/release/bundle/appimage"
BUILT_APPIMAGE="$(find "$APPIMAGE_DIRECTORY" -type f -iname '*.AppImage' -print -quit)"
[[ -n "$BUILT_APPIMAGE" ]] || {
  echo "Tauri did not produce the expected Linux AppImage." >&2
  exit 1
}
cp -p -- "$BUILT_APPIMAGE" "$UPDATER_ARTIFACT"
if ((ENABLE_UPDATER)); then
  [[ -f "$BUILT_APPIMAGE.sig" ]] || {
    echo "Tauri did not produce the signed Linux AppImage updater." >&2
    exit 1
  }
  cp -p -- "$BUILT_APPIMAGE.sig" "$UPDATER_SIGNATURE"
fi
verify_appimage_payload "$UPDATER_ARTIFACT"
(
  cd -- "$OUTPUT_DIR"
  sha256sum "$(basename -- "$UPDATER_ARTIFACT")" >"$(basename -- "$UPDATER_ARTIFACT").sha256"
)
echo "Created $UPDATER_ARTIFACT"

if ((KEEP_STAGING == 0)); then
  rm -rf -- "$BUILD_ROOT"
fi

# Build the current companion extension after the verified application payload.
uv run --project "$REPO_ROOT" --locked python "$REPO_ROOT/packaging/build_browser_bridge.py" --output "$OUTPUT_DIR"
