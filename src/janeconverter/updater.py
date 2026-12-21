"""
Update checks and explicitly requested update operations for JaneConverter.
"""

import os
import re
import sys
import shutil
import subprocess
from typing import Optional, Dict, Any, Callable
from urllib.parse import urlparse
import json

from .binaries import get_ffmpeg_binary
from .paths import BASE_DIR as REPO_DIR
from .version import __version__

GITHUB_OWNER = "jeongchaeul"
GITHUB_REPO = "JaneConverter"
GITHUB_LATEST_RELEASE_URL = f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO}/releases/latest"
GITHUB_RELEASES_ATOM_URL = f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}/releases.atom"
GITHUB_RELEASE_PREFIX = f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}/releases/"
LEGACY_GITHUB_RELEASE_PREFIX = "https://github.com/janecerys/JaneConverter/releases/"
ATOM_NAMESPACE = "{http://www.w3.org/2005/Atom}"


def _get_requests() -> Any:
    import requests
    return requests


def __getattr__(name: str) -> Any:
    if name == "requests":
        requests_module = _get_requests()
        globals()["requests"] = requests_module
        return requests_module
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _run_git_cmd(args: list, timeout: float = 10.0) -> subprocess.CompletedProcess:
    no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    # Windows can mark a repository as "dubious" when setup and the app run
    # under different accounts. Scope the exception to this exact checkout.
    if args and args[0] == "git":
        safe_repo = REPO_DIR.replace("\\", "/")
        args = ["git", "-c", f"safe.directory={safe_repo}", *args[1:]]
    return subprocess.run(
        args,
        cwd=REPO_DIR,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=no_window
    )

def is_git_repo() -> bool:
    """Checks whether the application is running from a valid Git clone."""
    git_dir = os.path.join(REPO_DIR, ".git")
    if not os.path.exists(git_dir):
        return False
    try:
        res = _run_git_cmd(["git", "rev-parse", "--is-inside-work-tree"], timeout=3.0)
        return res.returncode == 0 and res.stdout.strip() == "true"
    except (OSError, subprocess.SubprocessError):
        return False

def get_current_repo_commit() -> str:
    """Returns the short commit hash of the local repository."""
    try:
        res = _run_git_cmd(["git", "rev-parse", "--short", "HEAD"], timeout=3.0)
        if res.returncode == 0:
            return res.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return "unknown"

def get_upstream_branch() -> str:
    """Returns the configured upstream ref (e.g. 'origin/main'), falling back to 'origin/main'."""
    try:
        res = _run_git_cmd(["git", "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}"], timeout=3.0)
        if res.returncode == 0:
            upstream = res.stdout.strip()
            if upstream and "/" in upstream:
                return upstream
    except (OSError, subprocess.SubprocessError):
        pass
    return "origin/main"


def _is_newer_version(latest: str, current: str) -> bool:
    """Compare release versions without making the frozen runtime depend on Git."""
    try:
        from packaging.version import Version

        return Version(str(latest)) > Version(str(current))
    except Exception:
        def numeric_parts(value: str) -> tuple:
            match = re.match(r"^v?(\d+(?:\.\d+){0,3})", str(value).strip())
            if not match:
                return tuple()
            return tuple(int(part) for part in match.group(1).split("."))

        return numeric_parts(latest) > numeric_parts(current)


def _trusted_release_url(value: Any) -> str:
    """Return only URLs belonging to the canonical JaneConverter GitHub release path."""
    candidate = str(value or "").strip()
    parsed = urlparse(candidate)
    if parsed.scheme == "https" and parsed.netloc.lower() == "github.com":
        if candidate.startswith(GITHUB_RELEASE_PREFIX) or candidate.startswith(LEGACY_GITHUB_RELEASE_PREFIX):
            return candidate
    return ""


def _release_update_result(
    current_version: str,
    latest_version: str,
    release_url: str,
    installer_url: str,
    installer_checksum_url: str,
    body: str = "",
) -> Dict[str, Any]:
    installer_url = _trusted_release_url(installer_url)
    installer_checksum_url = _trusted_release_url(installer_checksum_url)
    cleaned_body = str(body or "").strip()
    commits = [
        line.strip("- *• \t")
        for line in cleaned_body.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    return {
        "has_update": _is_newer_version(latest_version, current_version),
        "online": True,
        "current_version": current_version,
        "latest_version": latest_version,
        "release_url": _trusted_release_url(release_url),
        "installer_available": bool(installer_url and installer_checksum_url),
        "installer_url": installer_url,
        "installer_checksum_url": installer_checksum_url,
        "commits": commits[:10],
        "notes": cleaned_body,
        "error": None,
    }


def _check_release_updates_via_atom(
    current_version: str,
    timeout_seconds: float,
    api_error: str,
) -> Dict[str, Any]:
    """Use GitHub's public Atom feed when the unauthenticated REST API is unavailable."""
    import xml.etree.ElementTree as ET

    requests = _get_requests()
    unavailable = {
        "has_update": False,
        "online": False,
        "current_version": current_version,
        "latest_version": current_version,
        "release_url": "",
        "installer_available": False,
        "installer_url": "",
        "installer_checksum_url": "",
        "error": None,
    }
    try:
        response = requests.get(
            GITHUB_RELEASES_ATOM_URL,
            headers={
                "Accept": "application/atom+xml",
                "User-Agent": f"JaneConverter/{current_version}",
            },
            timeout=max(1.0, float(timeout_seconds)),
        )
    except Exception as error:
        unavailable["error"] = f"GitHub release API {api_error}; releases feed unavailable: {error}"
        return unavailable

    if response.status_code != 200:
        unavailable["error"] = (
            f"GitHub release API {api_error}; releases feed returned HTTP {response.status_code}."
        )
        return unavailable

    try:
        feed_content = response.content or response.text
        if isinstance(feed_content, str):
            feed_content = feed_content.encode("utf-8")
        lower_feed = feed_content.lower()
        if b"<!doctype" in lower_feed or b"<!entity" in lower_feed:
            raise ValueError("Forbidden XML entity declaration in release feed")
        feed = ET.fromstring(feed_content)
        entry = feed.find(f"{ATOM_NAMESPACE}entry")
    except (ET.ParseError, TypeError, ValueError) as error:
        unavailable["error"] = f"GitHub release API {api_error}; releases feed was invalid: {error}"
        return unavailable

    if entry is None:
        unavailable["error"] = f"GitHub release API {api_error}; releases feed contained no releases."
        return unavailable

    release_url = ""
    for link in entry.findall(f"{ATOM_NAMESPACE}link"):
        if link.get("rel", "alternate") == "alternate":
            release_url = _trusted_release_url(link.get("href"))
            if release_url:
                break

    release_path = urlparse(release_url).path
    if not release_url or "/releases/tag/" not in release_path:
        unavailable["error"] = f"GitHub release API {api_error}; releases feed had no trusted release link."
        return unavailable

    tag = release_path.rsplit("/", 1)[-1]
    latest_version = tag[1:] if tag.lower().startswith("v") else tag
    if not re.fullmatch(r"\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?", latest_version):
        unavailable["error"] = f"GitHub release API {api_error}; releases feed had an invalid version tag."
        return unavailable

    download_base = release_url.rsplit("/tag/", 1)[0] + f"/download/{tag}"
    import platform
    arch = "arm64" if platform.machine().lower() in {"arm64", "aarch64"} else "x86_64"
    if sys.platform == "darwin":
        installer_name = f"JaneConverter-{latest_version}-macos-{arch}.dmg"
    elif sys.platform.startswith("linux"):
        installer_name = f"JaneConverter-{latest_version}-linux-x86_64.AppImage"
    else:
        installer_name = f"JaneConverter-{latest_version}-windows-x64-setup.exe"
    installer_url = f"{download_base}/{installer_name}"
    return _release_update_result(
        current_version,
        latest_version,
        release_url,
        installer_url,
        f"{installer_url}.sha256",
    )


def check_for_release_updates(timeout_seconds: float = 6.0) -> Dict[str, Any]:
    """Check the published GitHub release used by packaged consumer installs.

    A packaged snapshot has no ``.git`` directory, so Git fetches cannot tell it
    whether a newer consumer build exists. This endpoint is read-only and only
    reports a newer published release; it never downloads or installs anything.
    """
    requests = _get_requests()
    current_version = __version__
    try:
        response = requests.get(
            GITHUB_LATEST_RELEASE_URL,
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": f"JaneConverter/{current_version}",
            },
            timeout=max(1.0, float(timeout_seconds)),
        )
    except Exception as error:
        return _check_release_updates_via_atom(
            current_version,
            timeout_seconds,
            f"unavailable ({error})",
        )

    if response.status_code != 200:
        return _check_release_updates_via_atom(
            current_version,
            timeout_seconds,
            f"returned HTTP {response.status_code}",
        )

    try:
        release = response.json()
    except ValueError:
        return _check_release_updates_via_atom(
            current_version,
            timeout_seconds,
            "returned invalid JSON",
        )
    if not isinstance(release, dict):
        return _check_release_updates_via_atom(
            current_version,
            timeout_seconds,
            "returned an unexpected response",
        )

    tag = str(release.get("tag_name", "")).strip()
    latest_version = tag[1:] if tag.lower().startswith("v") else tag
    if not re.fullmatch(r"\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?", latest_version):
        return _check_release_updates_via_atom(
            current_version,
            timeout_seconds,
            "returned an invalid version tag",
        )

    assets = release.get("assets") if isinstance(release, dict) else []
    if not isinstance(assets, list):
        assets = []
    installer_url = ""
    installer_checksum_url = ""
    import platform
    arch = "arm64" if platform.machine().lower() in {"arm64", "aarch64"} else "x86_64"
    if sys.platform == "darwin":
        candidate_names = {
            f"janeconverter-{latest_version}-macos-{arch}.dmg",
            "janeconverter-macos.dmg",
        }
    elif sys.platform.startswith("linux"):
        candidate_names = {
            f"janeconverter-{latest_version}-linux-x86_64.appimage",
            "janeconverter-linux-x86_64.appimage",
        }
    else:
        candidate_names = {
            f"janeconverter-{latest_version}-windows-x64-setup.exe",
            "janeconverter-setup.exe",
        }
    checksum_by_name: dict[str, str] = {}
    matched_installer_name = ""
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        asset_name = str(asset.get("name", "")).strip().lower()
        asset_url = _trusted_release_url(asset.get("browser_download_url"))
        if asset_name in candidate_names:
            installer_url = asset_url
            matched_installer_name = asset_name
        elif any(asset_name == f"{name}.sha256" for name in candidate_names):
            checksum_by_name[asset_name] = asset_url
    if matched_installer_name and f"{matched_installer_name}.sha256" in checksum_by_name:
        installer_checksum_url = checksum_by_name[f"{matched_installer_name}.sha256"]
    elif checksum_by_name:
        installer_checksum_url = next(iter(checksum_by_name.values()))

    release_url = _trusted_release_url(release.get("html_url"))
    release_body = str(release.get("body", "") or "").strip()
    result = _release_update_result(
        current_version,
        latest_version,
        release_url,
        installer_url,
        installer_checksum_url,
        body=release_body,
    )
    if not result.get("commits"):
        try:
            commits_resp = requests.get(
                f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO}/commits?per_page=10",
                headers={
                    "Accept": "application/vnd.github+json",
                    "User-Agent": f"JaneConverter/{current_version}",
                },
                timeout=max(1.0, min(float(timeout_seconds), 3.0)),
            )
            if commits_resp.status_code == 200:
                raw_commits = commits_resp.json()
                if isinstance(raw_commits, list):
                    commits = []
                    for item in raw_commits:
                        if isinstance(item, dict):
                            sha = str(item.get("sha", ""))[:7]
                            msg_lines = str(item.get("commit", {}).get("message", "")).splitlines()
                            msg = msg_lines[0].strip() if msg_lines else ""
                            if sha and msg:
                                commits.append(f"{sha} {msg}")
                    if commits:
                        result["commits"] = commits[:10]
                        result["notes"] = "\n".join(commits[:10])
        except Exception:
            pass
    return result


def download_application_update(info: Dict[str, Any], timeout_seconds: float = 60.0) -> Dict[str, Any]:
    """Reject the retired unsigned installer download path."""
    del info, timeout_seconds
    return {
        "success": False,
        "error": "Unsigned installer downloads are disabled. Use the signed desktop updater or install the release manually.",
    }

def check_for_repo_updates(timeout_seconds: float = 6.0) -> Dict[str, Any]:
    """
    Queries the Git remote to check if newer application commits exist.
    """
    if not is_git_repo():
        release = check_for_release_updates(timeout_seconds=timeout_seconds)
        return {
            "has_update": release["has_update"],
            "is_git": False,
            "current_commit": "unknown",
            "latest_commit": release["latest_version"],
            "commits_behind": 0,
            "current_version": release["current_version"],
            "latest_version": release["latest_version"],
            "online": release["online"],
            "release_url": release["release_url"],
            "installer_available": release["installer_available"],
            "installer_url": release.get("installer_url", ""),
            "installer_checksum_url": release.get("installer_checksum_url", ""),
            "commits": release.get("commits", []),
            "notes": release.get("notes", ""),
            "error": release["error"],
        }

    upstream = get_upstream_branch()
    current_commit = get_current_repo_commit()
    try:
        fetch_res = _run_git_cmd(["git", "fetch", upstream.split("/")[0], upstream.split("/", 1)[1]], timeout=timeout_seconds)
        if fetch_res.returncode != 0:
            return {
                "has_update": False,
                "is_git": True,
                "current_commit": current_commit,
                "latest_commit": current_commit,
                "commits_behind": 0,
                "commits": [],
                "notes": "",
                "error": fetch_res.stderr.strip() or f"Failed to fetch from remote {upstream}"
            }

        head_res = _run_git_cmd(["git", "rev-parse", "HEAD"], timeout=3.0)
        origin_res = _run_git_cmd(["git", "rev-parse", "FETCH_HEAD"], timeout=3.0)
        if origin_res.returncode != 0:
            origin_res = _run_git_cmd(["git", "rev-parse", upstream], timeout=3.0)
            compare_ref = upstream
        else:
            compare_ref = "FETCH_HEAD"

        if head_res.returncode == 0 and origin_res.returncode == 0:
            head_hash = head_res.stdout.strip()
            origin_hash = origin_res.stdout.strip()
            if head_hash != origin_hash:
                count_res = _run_git_cmd(["git", "rev-list", "--count", f"HEAD..{compare_ref}"], timeout=3.0)
                behind = int(count_res.stdout.strip()) if count_res.returncode == 0 and count_res.stdout.strip().isdigit() else 1
                short_origin = origin_hash[:7]
                log_res = _run_git_cmd(["git", "log", "--pretty=format:%h %s", "-n", "10", f"HEAD..{compare_ref}"], timeout=3.0)
                commits = [line.strip() for line in log_res.stdout.splitlines() if line.strip()] if log_res.returncode == 0 else []
                return {
                    "has_update": True,
                    "is_git": True,
                    "current_commit": current_commit,
                    "latest_commit": short_origin,
                    "commits_behind": behind,
                    "commits": commits,
                    "notes": "\n".join(commits),
                    "error": None
                }
            log_res = _run_git_cmd(["git", "log", "--pretty=format:%h %s", "-n", "10", "HEAD"], timeout=3.0)
            commits = [line.strip() for line in log_res.stdout.splitlines() if line.strip()] if log_res.returncode == 0 else []
            return {
                "has_update": False,
                "is_git": True,
                "current_commit": current_commit,
                "latest_commit": current_commit,
                "commits_behind": 0,
                "commits": commits,
                "notes": "\n".join(commits),
                "error": None
            }
    except Exception as e:
        return {
            "has_update": False,
            "is_git": True,
            "current_commit": current_commit,
            "latest_commit": current_commit,
            "commits_behind": 0,
            "commits": [],
            "notes": "",
            "error": str(e)
        }

    return {
        "has_update": False,
        "is_git": True,
        "current_commit": current_commit,
        "latest_commit": current_commit,
        "commits_behind": 0,
        "commits": [],
        "notes": "",
        "error": "Unable to determine repository status"
    }

def apply_repo_update(status_callback: Optional[Callable[[str], None]] = None,
                      allow_live_update: bool = False) -> Dict[str, Any]:
    """
    Pulls latest commits from the configured upstream and syncs locked dependencies.
    """
    def log(msg: str):
        if status_callback:
            status_callback(msg)
        print(f"[RepoUpdate] {msg}")

    if not allow_live_update:
        log("Application updates are installed through published release packages.")
        return {"success": False, "error": "Live application updates are disabled"}

    if not is_git_repo():
        log("Cannot auto-patch: not a Git clone.")
        return {"success": False, "error": "Not a Git clone"}

    upstream = get_upstream_branch()
    log(f"Pulling latest application updates from {upstream}...")
    try:
        pull_res = _run_git_cmd(["git", "pull", "--ff-only"] + upstream.split("/", 1), timeout=20.0)
        if pull_res.returncode != 0:
            err_msg = pull_res.stderr.strip() or "git pull failed"
            log(f"Git pull failed: {err_msg}")
            return {"success": False, "error": err_msg}
    except Exception as e:
        log(f"Git pull failed: {e}")
        return {"success": False, "error": str(e)}

    log("Application code updated successfully.")

    project_file = os.path.join(REPO_DIR, "pyproject.toml")
    lock_file = os.path.join(REPO_DIR, "uv.lock")
    if os.path.exists(project_file) and os.path.exists(lock_file):
        log("Verifying and updating locked Python dependencies...")
        try:
            no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            res = subprocess.run(
                ["uv", "sync", "--locked"],
                cwd=REPO_DIR,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=120.0,
                creationflags=no_window
            )
            if res.returncode == 0:
                log("Locked Python dependencies verified.")
            else:
                log(f"Notice: Dependency sync failed ({res.stderr.strip() or 'uv returned non-zero code'}).")
        except Exception as e:
            log(f"Notice: Dependency update skipped ({e}).")

    return {"success": True, "error": None}

def get_current_engine_version() -> str:
    """Returns the currently installed version of yt-dlp."""
    import yt_dlp
    return getattr(yt_dlp.version, "__version__", "unknown")

def check_for_engine_updates(timeout_seconds: float = 3.0) -> Dict[str, Any]:
    """
    Queries PyPI API to check if a newer yt-dlp release is available.
    Fails gracefully if offline or request times out.
    """
    requests = _get_requests()
    current_ver = get_current_engine_version()
    try:
        resp = requests.get("https://pypi.org/pypi/yt-dlp/json", timeout=timeout_seconds)
        if resp.status_code == 200:
            data = resp.json()
            latest_ver = data.get("info", {}).get("version", current_ver)
            has_update = False
            try:
                from packaging import version
                has_update = version.parse(latest_ver) > version.parse(current_ver)
            except (ImportError, ValueError):
                has_update = latest_ver != current_ver

            return {
                "has_update": has_update,
                "current_version": current_ver,
                "latest_version": latest_ver,
                "online": True
            }
    except (requests.RequestException, json.JSONDecodeError, ValueError, OSError):
        pass

    return {
        "has_update": False,
        "current_version": current_ver,
        "latest_version": current_ver,
        "online": False
    }

def get_current_ffmpeg_version() -> str:
    """Returns the parsed version or build identifier of the active FFmpeg binary."""
    ffmpeg_bin = get_ffmpeg_binary()
    if not ffmpeg_bin or (not shutil.which(ffmpeg_bin) and not os.path.isfile(ffmpeg_bin)):
        return "not found"
    try:
        no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        res = subprocess.run(
            [ffmpeg_bin, "-version"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=3.0,
            creationflags=no_window,
        )
        if res.returncode == 0 and res.stdout:
            first_line = res.stdout.splitlines()[0]
            match = re.search(r"ffmpeg version\s+([^\s]+)", first_line, re.IGNORECASE)
            if match:
                raw = match.group(1).strip()
                sem = re.search(r"(\d+(?:\.\d+)+)", raw)
                return sem.group(1) if sem else raw
    except Exception:
        pass
    return "unknown"

def _compare_ffmpeg_versions(latest: str, current: str) -> bool:
    """Deterministically compares two FFmpeg versions."""
    if not latest or not current or latest == current:
        return False
    try:
        from packaging import version
        v_latest = version.parse(latest)
        v_current = version.parse(current)
        if hasattr(v_latest, "major") and hasattr(v_current, "major"):
            if (v_latest.major >= 1900 and v_current.major < 100) or (v_current.major >= 1900 and v_latest.major < 100):
                return False
        return v_latest > v_current
    except Exception:
        def parts(v: str) -> tuple:
            nums = [int(x) for x in re.findall(r"\d+", v)]
            return tuple(nums[:4])
        p_latest, p_current = parts(latest), parts(current)
        if p_latest and p_current:
            if (p_latest[0] >= 1900 and p_current[0] < 100) or (p_current[0] >= 1900 and p_latest[0] < 100):
                return False
            return p_latest > p_current
        return False

def check_for_ffmpeg_updates(timeout_seconds: float = 3.0) -> Dict[str, Any]:
    """
    Checks if a newer FFmpeg build or release is available.
    Fails gracefully if offline, rate-limited, or request times out.
    """
    requests = _get_requests()
    current_ver = get_current_ffmpeg_version()
    installed = current_ver not in ("not found", "unknown")
    release_url = "https://www.gyan.dev/ffmpeg/builds/" if os.name == "nt" else "https://ffmpeg.org/download.html"

    if not installed:
        return {
            "has_update": False,
            "installed": False,
            "online": True,
            "current_version": current_ver,
            "latest_version": None,
            "release_url": release_url,
            "error": "FFmpeg binary not detected on system or application path."
        }

    latest_ver = current_ver
    online = False

    if os.name == "nt":
        try:
            resp = requests.get(
                "https://www.gyan.dev/ffmpeg/builds/release-version",
                headers={"User-Agent": f"JaneConverter/{__version__}"},
                timeout=max(1.0, float(timeout_seconds)),
            )
            if resp.status_code == 200:
                val = resp.text.strip()
                if re.match(r"^\d+(\.\d+)+$", val):
                    latest_ver = val
                    online = True
        except (requests.RequestException, OSError):
            pass

    if not online:
        try:
            resp = requests.get(
                "https://api.github.com/repos/FFmpeg/FFmpeg/tags?per_page=10",
                headers={
                    "Accept": "application/vnd.github+json",
                    "User-Agent": f"JaneConverter/{__version__}",
                },
                timeout=max(1.0, float(timeout_seconds)),
            )
            if resp.status_code == 200:
                tags = resp.json()
                if isinstance(tags, list):
                    for tag_obj in tags:
                        name = str(tag_obj.get("name", "")).lstrip("n").lstrip("v")
                        if re.match(r"^\d+(\.\d+)+$", name):
                            latest_ver = name
                            online = True
                            break
        except (requests.RequestException, ValueError, OSError):
            pass

    has_update = False
    if online and latest_ver != current_ver:
        has_update = _compare_ffmpeg_versions(latest_ver, current_ver)

    return {
        "has_update": has_update,
        "installed": True,
        "online": online,
        "current_version": current_ver,
        "latest_version": latest_ver,
        "release_url": release_url,
        "error": None,
    }

def update_engine(status_callback: Optional[Callable[[str], None]] = None,
                  info: Optional[Dict[str, Any]] = None,
                  allow_install: bool = False) -> bool:
    """
    Upgrades yt-dlp to the latest release through uv in the background, pinned to the
    exact version reported by PyPI. Pass a pre-fetched result from
    check_for_engine_updates() via `info` to avoid a duplicate network check.
    Returns True if successfully updated.
    """
    def log(msg: str):
        if status_callback:
            status_callback(msg)
        print(f"[AutoUpdate] {msg}")

    if not allow_install:
        log("Extractor engine installation is disabled for read-only update checks.")
        return False

    if info is None:
        log("Checking for real-time extractor engine updates...")
        info = check_for_engine_updates()

    if not info["online"]:
        log(f"Offline or network unreachable. Using installed engine (v{info['current_version']}).")
        return False

    if not info["has_update"]:
        log(f"Extractor engine is already up to date (v{info['current_version']}).")
        return False

    target_version = str(info["latest_version"]).strip()
    match = re.match(r"^(\d{4})(?:\.\d+)+$", target_version)
    if not match:
        log(f"Extractor engine upgrade skipped: unsupported version '{target_version}'.")
        return False
    target_year = int(match.group(1))
    if target_year < 2024 or target_year > 2029:
        log(f"Extractor engine upgrade skipped: v{target_version} is outside the tested dependency range.")
        return False
    log(f"New engine release detected: v{target_version}. Upgrading now...")

    if getattr(sys, "frozen", False):
        from .engine_override import install_yt_dlp_override

        override_res = install_yt_dlp_override(target_version=target_version, status_callback=log)
        if not override_res.get("success") and override_res.get("error"):
            log(str(override_res["error"]))
        return bool(override_res.get("success"))

    no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    cmd = [
        "uv",
        "pip",
        "install",
        "--python",
        sys.executable,
        f"yt-dlp=={target_version}",
        "--quiet",
    ]

    try:
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, encoding="utf-8", errors="replace", timeout=120.0, creationflags=no_window)
        if res.returncode == 0:
            log(f"Engine successfully updated to v{target_version}.")
            return True
        log(f"Engine upgrade failed ({res.stderr.strip() or 'uv returned non-zero code'}).")
        return False
    except Exception as e:
        log(f"Notice: Automatic engine upgrade skipped ({e}).")
        return False


def apply_engine_update(timeout_seconds: float = 30.0) -> Dict[str, Any]:
    """Check PyPI and install a verified yt-dlp runtime override if an update exists."""
    info = check_for_engine_updates(timeout_seconds=min(float(timeout_seconds), 6.0))
    current_ver = str(info.get("current_version", "unknown"))
    latest_ver = str(info.get("latest_version", current_ver))

    if not info.get("online"):
        return {
            "success": False,
            "updated": False,
            "current_version": current_ver,
            "latest_version": latest_ver,
            "error": "Unable to reach PyPI to check for yt-dlp updates.",
        }

    if not info.get("has_update"):
        return {
            "success": True,
            "updated": False,
            "current_version": current_ver,
            "latest_version": latest_ver,
            "message": f"yt-dlp Extractor is already up to date (v{current_ver}).",
        }

    from .engine_override import install_yt_dlp_override

    result = install_yt_dlp_override(
        target_version=latest_ver,
        timeout_seconds=timeout_seconds,
    )
    result["current_version"] = current_ver
    return result

def check_and_apply_all_updates(status_callback: Optional[Callable[[str], None]] = None,
                                auto_apply: bool = False) -> Dict[str, Any]:
    """
    Coordinates checking and applying updates for both the JaneConverter application repository
    and the real-time yt-dlp extractor engine. With auto_apply=False, only reports availability
    without modifying the installation.
    """
    def log(msg: str):
        if status_callback:
            status_callback(msg)
        print(f"[UpdatePipeline] {msg}")

    log("Starting update verification...")
    repo_updated = False
    engine_updated = False
    engine_info: Optional[Dict[str, Any]] = None
    ffmpeg_info: Optional[Dict[str, Any]] = None
    errors = []

    # 1. Extractor Engine check & update (single network check, reused below)
    log("Checking extractor engine (yt-dlp)...")
    try:
        engine_info = check_for_engine_updates()
        if engine_info.get("has_update") and auto_apply:
            log(f"Updating extractor engine from v{engine_info['current_version']} to v{engine_info['latest_version']}...")
            if update_engine(status_callback=status_callback, info=engine_info, allow_install=True):
                engine_updated = True
        elif engine_info.get("has_update"):
            log(f"Extractor engine update available: v{engine_info['current_version']} -> v{engine_info['latest_version']}.")
        else:
            log(f"Extractor engine is already up to date (v{engine_info.get('current_version')}).")
    except Exception as e:
        errors.append(f"Engine update check failed: {e}")

    # 2. FFmpeg Transcoder check
    log("Checking FFmpeg transcoder...")
    try:
        ffmpeg_info = check_for_ffmpeg_updates()
        if ffmpeg_info.get("has_update"):
            log(f"FFmpeg transcoder update available: v{ffmpeg_info['current_version']} -> v{ffmpeg_info['latest_version']}.")
        elif ffmpeg_info.get("installed"):
            log(f"FFmpeg transcoder is up to date (v{ffmpeg_info.get('current_version')}).")
        else:
            log("FFmpeg transcoder binary not detected.")
    except Exception as e:
        errors.append(f"FFmpeg update check failed: {e}")

    # 3. Repo check & update
    log("Checking JaneConverter repository...")
    repo_info = check_for_repo_updates()
    if repo_info.get("has_update") and auto_apply:
        log(f"New repository commits found (current: {repo_info.get('current_commit')} -> latest: {repo_info.get('latest_commit')}).")
        res = apply_repo_update(status_callback=status_callback, allow_live_update=auto_apply)
        if res.get("success"):
            repo_updated = True
        else:
            errors.append(res.get("error", "Repository update failed"))
    elif repo_info.get("has_update"):
        log(f"Repository update available ({repo_info.get('commits_behind')} commits behind, current: {repo_info.get('current_commit')}).")
    else:
        if repo_info.get("error") and repo_info.get("is_git"):
            errors.append(repo_info["error"])
        else:
            log(f"JaneConverter code is already up to date ({repo_info.get('current_commit')}).")

    already_up_to_date = (
        not repo_updated and not engine_updated and len(errors) == 0
        and not repo_info.get("has_update")
        and not (engine_info and engine_info.get("has_update"))
        and not (ffmpeg_info and ffmpeg_info.get("has_update"))
    )

    return {
        "repo_updated": repo_updated,
        "engine_updated": engine_updated,
        "already_up_to_date": already_up_to_date,
        "repo_update_available": repo_info.get("has_update", False),
        "engine_update_available": bool(engine_info and engine_info.get("has_update")),
        "ffmpeg_update_available": bool(ffmpeg_info and ffmpeg_info.get("has_update")),
        "commits_behind": repo_info.get("commits_behind", 0),
        "current_commit": repo_info.get("current_commit", get_current_repo_commit()),
        "current_engine_version": get_current_engine_version(),
        "current_ffmpeg_version": get_current_ffmpeg_version(),
        "error": "; ".join(errors) if errors else None,
    }
