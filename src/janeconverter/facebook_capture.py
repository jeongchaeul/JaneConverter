"""Validate and save photo renditions discovered in an isolated Facebook guest page."""

from __future__ import annotations

import base64
import concurrent.futures
import json
import os
import re
import shutil
import tempfile
import threading
import time
import urllib.parse
from typing import TYPE_CHECKING, Any, Callable, Optional

if TYPE_CHECKING:
    import requests

from .auth import detect_running_browsers, filter_cookie_jar_for_domains, get_ordered_browser_candidates
from .extractor import clean_windows_path, sanitize_filename
from .image_format import convert_image_format
from .paths import get_temp_dir


def _get_requests() -> Any:
    import requests
    return requests


def __getattr__(name: str) -> Any:
    if name == "requests":
        requests_module = _get_requests()
        globals()["requests"] = requests_module
        return requests_module
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _patch_cookie_reader() -> None:
    from .cookie_unlocker import patch_yt_dlp_cookie_database_reader
    patch_yt_dlp_cookie_database_reader()


MAX_PHOTOS = 10000
MAX_IMAGE_BYTES = 100 * 1024 * 1024
MAX_ALBUM_BYTES = 25 * 1024 * 1024 * 1024
PHOTO_ID_RE = re.compile(r"^[0-9]{5,30}$")
IMAGE_EXTENSIONS = {
    "JPEG": ".jpg",
    "MPO": ".jpg",
    "PNG": ".png",
    "WEBP": ".webp",
    "GIF": ".gif",
    "AVIF": ".avif",
    "BMP": ".bmp",
    "TIFF": ".tif",
}
MAX_RENDITIONS = 4
MAX_RENDITION_REFRESHES = 100
REDIRECT_STATUSES = {301, 302, 303, 307, 308}
MAX_REDIRECTS = 5
MAX_PAGINATION_PAGES = 500


def _public_photo_url(value: Any) -> str:
    if not isinstance(value, str) or len(value) > 16_384:
        raise ValueError("Facebook returned an invalid photo link.")
    parsed = urllib.parse.urlsplit(value)
    host = (parsed.hostname or "").lower().rstrip(".")
    path = parsed.path.lower()
    if (
        parsed.scheme != "https"
        or parsed.username
        or parsed.password
        or not (host.endswith(".fbcdn.net") or host == "fbcdn.net" or host.endswith(".fbsbx.com") or host == "fbsbx.com")
        or "1997-6" in path
        or "/t45." in path
        or "/stickers/" in path
        or "/reactions/" in path
        or "emoji.php" in path
        or "rsrc.php" in path
    ):
        raise ValueError("Facebook returned a photo link outside its public media CDN.")
    return value


def _photo_width(value: Any) -> int:
    if value is None:
        return 0
    if isinstance(value, bool):
        raise ValueError("Facebook returned an invalid photo width.")
    if isinstance(value, int):
        width = value
    elif isinstance(value, str) and value.isdecimal():
        try:
            width = int(value)
        except ValueError as error:
            raise ValueError("Facebook returned an invalid photo width.") from error
    else:
        raise ValueError("Facebook returned an invalid photo width.")
    return max(0, min(width, 20_000))


def _get_public_photo(session: requests.Session, url: str) -> requests.Response:
    """Follow only redirects that stay on Facebook's public media CDN."""
    current_url = url
    for redirect_count in range(MAX_REDIRECTS + 1):
        response = session.get(
            current_url,
            headers={"Referer": "https://www.facebook.com/"},
            stream=True,
            timeout=(10, 35),
            allow_redirects=False,
        )
        if response.status_code not in REDIRECT_STATUSES:
            return response
        location = response.headers.get("Location")
        response.close()
        if not location or redirect_count == MAX_REDIRECTS:
            raise RuntimeError("Facebook returned too many or invalid photo redirects.")
        try:
            current_url = _public_photo_url(urllib.parse.urljoin(current_url, location))
        except ValueError as error:
            raise RuntimeError("Facebook redirected a photo outside its public media CDN.") from error
    raise RuntimeError("Facebook returned too many photo redirects.")


def download_facebook_photo_manifest(
    manifest: Any,
    output_dir: str,
    progress_callback: Optional[Callable[[float, str], None]] = None,
    abort_event: Optional[Any] = None,
    target_format: Optional[str] = None,
    quality: str = "best",
    refresh_candidates: Optional[Callable[[str], list[str]]] = None,
    max_workers: Optional[int] = None,
) -> dict[str, Any]:
    """Download every unique, guest-visible photo in a validated browser manifest."""
    from PIL import Image

    requests = _get_requests()
    if not isinstance(manifest, dict):
        raise ValueError("The Facebook photo list is missing or invalid.")
    raw_photos = manifest.get("photos")
    if not isinstance(raw_photos, list) or len(raw_photos) < 1:
        raise RuntimeError("This public Facebook post does not contain downloadable photos.")
    if len(raw_photos) > MAX_PHOTOS:
        raise RuntimeError(f"This Facebook post exposes more than {MAX_PHOTOS} photos; nothing was downloaded.")

    photos: dict[str, dict[str, Any]] = {}
    for item in raw_photos:
        if not isinstance(item, dict):
            raise ValueError("Facebook returned an invalid photo entry.")
        photo_id = item.get("id")
        if not isinstance(photo_id, str) or not PHOTO_ID_RE.fullmatch(photo_id):
            raise ValueError("Facebook returned an invalid photo identifier.")
        photo = {
            "url": _public_photo_url(item.get("url")),
            "width": _photo_width(item.get("width", 0)),
            "alternates": [
                _public_photo_url(url) for url in item.get("alternates", [])[:MAX_RENDITIONS - 1]
            ] if isinstance(item.get("alternates", []), list) else [],
        }
        existing = photos.get(photo_id)
        if existing is None:
            photos[photo_id] = photo
        else:
            candidates = [existing["url"], photo["url"], *existing["alternates"], *photo["alternates"]]
            if photo["width"] > existing["width"]:
                existing["url"], existing["width"] = photo["url"], photo["width"]
            existing["alternates"] = [
                url for url in dict.fromkeys(candidates) if url != existing["url"]
            ][:MAX_RENDITIONS - 1]

    if len(photos) < 1:
        raise RuntimeError("Facebook exposed no unique photos.")

    raw_title = manifest.get("title")
    title = sanitize_filename(raw_title if isinstance(raw_title, str) else "", max_length=60)
    if title == "media_file":
        title = "Facebook Post"
    parent = os.path.abspath(clean_windows_path(output_dir))
    os.makedirs(parent, exist_ok=True)
    target_dir = os.path.join(parent, title)
    suffix = 2
    while os.path.lexists(target_dir):
        target_dir = os.path.join(parent, f"{title} ({suffix})")
        suffix += 1

    print(f"Target Directory: {target_dir}", flush=True)
    print(f"[*] Found {len(photos)} photos in '{title}'", flush=True)
    for p_idx, (p_id, p_obj) in enumerate(photos.items(), start=1):
        if isinstance(p_obj, dict) and p_obj.get("url"):
            print(f"[*] Photo #{p_idx} Source: {p_obj['url']}", flush=True)

    supported_formats = set(Image.registered_extensions().values())
    accept = "image/webp,image/png,image/jpeg,image/gif"
    if "AVIF" in supported_formats:
        accept = "image/avif," + accept
    session = requests.Session()
    if hasattr(session, "mount"):
        try:
            adapter = requests.adapters.HTTPAdapter(pool_connections=16, pool_maxsize=16)
            session.mount("https://", adapter)
            session.mount("http://", adapter)
        except Exception:
            pass
    session.headers.update({
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/146.0.0.0 Safari/537.36"
        ),
        "Accept": accept,
    })
    os.makedirs(target_dir, exist_ok=True)
    staging_base = os.path.join(get_temp_dir(), "staging")
    os.makedirs(staging_base, exist_ok=True)
    staging_dir = tempfile.mkdtemp(prefix=".facebook-album-", dir=staging_base)
    total_bytes = 0
    completed_count = 0
    remaining_refreshes = MAX_RENDITION_REFRESHES
    refreshed_photo_ids: set[str] = set()
    lock = threading.Lock()
    stop_event = threading.Event()

    def report(progress: float, message: str) -> None:
        if progress_callback:
            progress_callback(progress, message)

    pad_width = max(3, len(str(len(photos))))

    def download_and_process(item: tuple[int, str, dict[str, Any]]) -> None:
        nonlocal total_bytes, completed_count, remaining_refreshes
        index, photo_id, photo = item
        if stop_event.is_set() or (abort_event and abort_event.is_set()):
            raise KeyboardInterrupt("Facebook photo download aborted by user.")

        candidates = list(dict.fromkeys([photo["url"], *photo["alternates"]]))[:MAX_RENDITIONS]
        attempted: set[str] = set()
        last_error: Optional[BaseException] = None
        while True:
            if stop_event.is_set() or (abort_event and abort_event.is_set()):
                raise KeyboardInterrupt("Facebook photo download aborted by user.")

            candidate = next((url for url in candidates if url not in attempted), None)
            if candidate is None:
                can_refresh = False
                with lock:
                    if (
                        refresh_candidates is not None
                        and remaining_refreshes > 0
                        and photo_id not in refreshed_photo_ids
                    ):
                        remaining_refreshes -= 1
                        refreshed_photo_ids.add(photo_id)
                        can_refresh = True
                if can_refresh:
                    refreshed = refresh_candidates(photo_id)
                    if not isinstance(refreshed, list):
                        raise RuntimeError("Facebook returned an invalid rendition refresh response.")
                    fresh_urls = []
                    for url in refreshed[:MAX_RENDITIONS]:
                        try:
                            fresh_urls.append(_public_photo_url(url))
                        except (TypeError, ValueError):
                            continue
                    candidates.extend(url for url in fresh_urls if url not in candidates)
                    continue
                raise RuntimeError(
                    f"Facebook photo {index} could not be downloaded or decoded from its available renditions. No partial album was saved."
                ) from last_error

            attempted.add(candidate)
            image_path = os.path.join(staging_dir, f"{title}_{index:0{pad_width}d}.download")
            try:
                with _get_public_photo(session, candidate) as response:
                    response.raise_for_status()
                    _public_photo_url(response.url)
                    try:
                        length_val = int(response.headers.get("Content-Length") or 0)
                    except (ValueError, TypeError):
                        length_val = 0
                    if length_val > MAX_IMAGE_BYTES:
                        raise RuntimeError(f"Facebook photo {index} is larger than the 100 MB per-image limit.")
                    image_bytes = 0
                    with open(image_path, "wb") as image_file:
                        for chunk in response.iter_content(chunk_size=256 * 1024):
                            if stop_event.is_set() or (abort_event and abort_event.is_set()):
                                raise KeyboardInterrupt("Facebook photo download aborted by user.")
                            if not chunk:
                                continue
                            image_bytes += len(chunk)
                            with lock:
                                total_bytes += len(chunk)
                                if total_bytes > MAX_ALBUM_BYTES:
                                    raise RuntimeError("The Facebook album exceeds the 25 GB total download limit.")
                            if image_bytes > MAX_IMAGE_BYTES:
                                raise RuntimeError(f"Facebook photo {index} is larger than the 100 MB per-image limit.")
                            image_file.write(chunk)
                with Image.open(image_path) as image:
                    extension = IMAGE_EXTENSIONS.get(image.format or "")
                    if not extension or image.width < 1 or image.height < 1 or image.width * image.height > 100_000_000:
                        raise ValueError("unsupported image format")
                    if str(target_format or "source").lower().strip() in ("", "source", "original"):
                        image.verify()
                verified_path = os.path.splitext(image_path)[0] + extension
                os.replace(image_path, verified_path)
                final_path = convert_image_format(verified_path, target_format, quality)
                final_filename = os.path.basename(final_path)
                final_target_path = os.path.join(target_dir, final_filename)
                shutil.move(final_path, final_target_path)
                print(f"[+] Saved photo: {index}. {final_filename}", flush=True)
                print(f"[*] Photo #{index} Saved: {final_target_path}", flush=True)

                with lock:
                    completed_count += 1
                    report(
                        0.05 + 0.9 * (completed_count / len(photos)),
                        f"Downloading Facebook photo {completed_count} of {len(photos)}...",
                    )
                break
            except (requests.RequestException, OSError, ValueError) as error:
                last_error = error
                if os.path.exists(image_path):
                    try:
                        os.remove(image_path)
                    except OSError:
                        pass

    items = [(index, photo_id, photo) for index, (photo_id, photo) in enumerate(photos.items(), start=1)]
    effective_workers = max_workers if max_workers is not None else min(12, len(photos))

    try:
        if effective_workers <= 1:
            for item in items:
                download_and_process(item)
        else:
            with concurrent.futures.ThreadPoolExecutor(max_workers=effective_workers) as executor:
                futures = [executor.submit(download_and_process, item) for item in items]
                for future in concurrent.futures.as_completed(futures):
                    try:
                        future.result()
                    except Exception:
                        stop_event.set()
                        for f in futures:
                            f.cancel()
                        raise
    except KeyboardInterrupt:
        if completed_count > 0:
            print(f"[*] Partial album saved with {completed_count} photos: {target_dir}", flush=True)
        raise
    except requests.RequestException as error:
        if os.path.isdir(target_dir):
            shutil.rmtree(target_dir, ignore_errors=True)
        raise RuntimeError("Could not download a Facebook photo. The album may have changed or the link may have expired.") from error
    except (OSError, ValueError) as error:
        if os.path.isdir(target_dir):
            shutil.rmtree(target_dir, ignore_errors=True)
        raise RuntimeError("Could not save or validate one of the Facebook photos.") from error
    except Exception:
        if os.path.isdir(target_dir):
            shutil.rmtree(target_dir, ignore_errors=True)
        raise
    finally:
        session.close()
        if os.path.isdir(staging_dir):
            shutil.rmtree(staging_dir, ignore_errors=True)
        if completed_count == 0 and os.path.isdir(target_dir):
            try:
                if not os.listdir(target_dir):
                    os.rmdir(target_dir)
            except OSError:
                pass

    report(1.0, f"Saved {'all ' if len(photos) > 1 else ''}{len(photos)} Facebook photo{'s' if len(photos) != 1 else ''}.")
    return {
        "title": title,
        "folder_path": os.path.abspath(target_dir),
        "photo_count": len(photos),
        "total_bytes": total_bytes,
    }


def is_facebook_post_url(value: str) -> bool:
    """Identify if a URL is a Facebook post, share link, permalink, or album."""
    try:
        url = urllib.parse.urlsplit(str(value or "").strip())
        host = (url.hostname or "").lower()
        path = url.path.lower()
        query = url.query.lower()
        if host in ("fb.watch", "www.fb.watch"):
            return True
        is_share_post = path.startswith("/share/") and not re.match(r"^/share/[vr](?:/|$)", path)
        return (host == "facebook.com" or host.endswith(".facebook.com")) and (
            is_share_post
            or "/permalink" in path
            or "/posts/" in path
            or path.endswith("/story.php")
            or "/photos" in path
            or "/photo" in path
            or "/media/set" in path
            or "/people/" in path
            or "sk=photos" in query
        )
    except Exception:
        return False


def resolve_facebook_canonical_url(url: str, session: Optional[requests.Session] = None) -> str:
    """Resolve Facebook share links (/share/p/...) or profile URLs (/profile.php?id=...) to their canonical target."""
    requests = _get_requests()
    if not url:
        return str(url)
    u_str = str(url).strip()
    if "/share/" not in u_str and "/profile.php" not in u_str:
        return u_str
    from .extractor import _is_safe_public_url
    if not _is_safe_public_url(u_str):
        return u_str
    owns_session = session is None
    sess = session or requests.Session()
    resp = None
    try:
        resp = sess.get(
            u_str,
            headers={"User-Agent": "facebookexternalhit/1.1"},
            allow_redirects=False,
            timeout=(5, 12),
        )
        if resp.status_code in (301, 302, 303, 307, 308):
            loc = resp.headers.get("Location")
            if loc:
                resolved = urllib.parse.urljoin(u_str, loc.strip())
                if _is_safe_public_url(resolved):
                    return resolved
    except Exception:
        pass
    finally:
        if resp is not None:
            close_resp = getattr(resp, "close", None)
            if callable(close_resp):
                close_resp()
        if owns_session:
            close_sess = getattr(sess, "close", None)
            if callable(close_sess):
                close_sess()
    return u_str


resolve_facebook_share_url = resolve_facebook_canonical_url


def _extract_balanced_json(
    text: str,
    start_char: str = "{",
    end_char: str = "}",
    start: int = 0,
) -> Optional[str]:
    """Extract a complete balanced JSON object or array starting at offset `start`."""
    if not text or start < 0 or start >= len(text) or text[start] != start_char:
        return None
    depth = 0
    in_string = False
    escape = False
    for i in range(start, len(text)):
        ch = text[i]
        if escape:
            escape = False
            continue
        if ch == "\\":
            escape = True
            continue
        if ch == '"':
            in_string = not in_string
            continue
        if not in_string:
            if ch == start_char:
                depth += 1
            elif ch == end_char:
                depth -= 1
                if depth == 0:
                    return text[start:i + 1]
    return None


def _clean_fb_photo_url(uri: str) -> str:
    """Strip thumbnail / crop clamps (ctp=s...) from Facebook CDN URL to yield full original dimensions."""
    if not uri:
        return ""
    cleaned = re.sub(
        r'([?&])ctp=[^&]*(&)?',
        lambda m: '&' if m.group(1) == '&' and m.group(2) else ('?' if m.group(1) == '?' and m.group(2) else ''),
        uri,
    )
    return cleaned.rstrip('&').rstrip('?')


_CACHED_FB_PAGINATION: dict[str, tuple[str, str]] = {}


def _resolve_facebook_pagination_query(html: str, session: requests.Session) -> tuple[str, str]:
    """Dynamically resolve the current Comet album pagination query name and doc_id.

    Adapts automatically when Facebook rotates frontend Relay query hashes or changes query names.
    Returns (query_name, doc_id).
    """
    preferred_query = (
        "ProfileCometLegacyAlbumGridViewPaginationQuery"
        if ("grid_media" in html or "ProfileCometLegacyAlbumGrid" in html)
        else "CometAlbumPhotoCollagePaginationQuery"
    )

    cached = _CACHED_FB_PAGINATION.get(preferred_query)
    if cached:
        return cached

    candidate_queries = (
        preferred_query,
        "ProfileCometLegacyAlbumGridViewPaginationQuery",
        "CometAlbumPhotoCollagePaginationQuery",
        "ProfileCometLegacyAlbumFeedViewPaginationQuery",
    )
    for q_name in candidate_queries:
        m = re.search(
            rf'"{re.escape(q_name)}_facebookRelayOperation"\s*,\s*\[\]\s*,\s*\(function\([^)]*\)\s*\{{[^}}]*"(\d{{15,}})"',
            html,
        )
        if m:
            _CACHED_FB_PAGINATION[preferred_query] = (q_name, m.group(1))
            return q_name, m.group(1)

    # Inspect referenced JS bundles for the Relay operation export
    script_urls = re.findall(r'<script\s+[^>]*?src=["\'](https:[^"\']+)["\'][^>]*>', html)
    bundle_matches = re.findall(
        r'"url"\s*:\s*"(https:[^"]+)"\s*,\s*"refs"\s*:\s*\[[^\]]*(?:CometPhotoAlbumQueryRelayPreloader|ProfileCometLegacyAlbumViewRootQueryRelayPreloader)[^\]]*\]',
        html,
    ) + re.findall(
        r'"refs"\s*:\s*\[[^\]]*(?:CometPhotoAlbumQueryRelayPreloader|ProfileCometLegacyAlbumViewRootQueryRelayPreloader)[^\]]*\]\s*,\s*"url"\s*:\s*"(https:[^"]+)"',
        html,
    )
    preloader_urls = [u.replace(r"\/", "/") for u in bundle_matches if ".js" in u]
    fallback_urls = [u for u in script_urls if ".js" in u and u not in preloader_urls][:8]
    all_candidate_urls = list(dict.fromkeys(preloader_urls + fallback_urls))
    for bundle_url in all_candidate_urls:
        try:
            parsed_bundle = urllib.parse.urlparse(bundle_url)
            bundle_host = (parsed_bundle.hostname or "").lower()
            if parsed_bundle.scheme != "https" or not (
                bundle_host == "fbcdn.net"
                or bundle_host.endswith(".fbcdn.net")
                or bundle_host == "facebook.com"
                or bundle_host.endswith(".facebook.com")
            ):
                continue
            resp = session.get(bundle_url, timeout=(4, 8))
            try:
                if resp.status_code == 200:
                    for q_name in candidate_queries:
                        m = re.search(
                            rf'{re.escape(q_name)}_facebookRelayOperation[^{{]*?\{{[^}}]*?"(\d{{15,}})"\}}',
                            resp.text,
                        )
                        if m:
                            _CACHED_FB_PAGINATION[preferred_query] = (q_name, m.group(1))
                            return q_name, m.group(1)
            finally:
                close_resp = getattr(resp, "close", None)
                if callable(close_resp):
                    close_resp()
        except Exception:
            continue

    defaults = {
        "ProfileCometLegacyAlbumGridViewPaginationQuery": "34407011978913359",
        "CometAlbumPhotoCollagePaginationQuery": "28559589567041913",
        "ProfileCometLegacyAlbumFeedViewPaginationQuery": "28958132177175951",
    }
    fallback = (preferred_query, defaults.get(preferred_query, "34407011978913359"))
    _CACHED_FB_PAGINATION[preferred_query] = fallback
    return fallback


_FB_SESSION_LOCK = threading.Lock()
_CACHED_FACEBOOK_SESSION: Optional[dict[str, Any]] = None


def _extract_meta_tag_content(html: str, attr_name: str, attr_value: str) -> str:
    """Return the content attribute of an HTML meta tag regardless of attribute order."""
    pattern_a = (
        rf'<meta[^>]+{re.escape(attr_name)}=["\']{re.escape(attr_value)}["\']'
        rf'[^>]+content=["\']([^"\']+)["\']'
    )
    pattern_b = (
        rf'<meta[^>]+content=["\']([^"\']+)["\']'
        rf'[^>]+{re.escape(attr_name)}=["\']{re.escape(attr_value)}["\']'
    )
    match = re.search(pattern_a, html, re.IGNORECASE) or re.search(pattern_b, html, re.IGNORECASE)
    return match.group(1).strip() if match else ""


def _is_facebook_video_url(value: str) -> bool:
    """Return True if a Facebook URL clearly points to a video, watch, or reel route."""
    if not value:
        return False
    return bool(re.search(r"/(?:reel|videos|watch)(?:/|\?|$)", value.lower()))


def _decode_fb_escaped_uri(raw_val: str) -> str:
    return (
        raw_val.replace("\\u0025", "%")
        .replace("\\u0026", "&")
        .replace("\\/", "/")
    )


def _extract_photo_from_viewer_html(
    viewer_html: str,
    pid: str,
) -> tuple[Optional[tuple[str, int, int]], Optional[str]]:
    """Extract the full-res image tuple and nextMediaAfterNodeId from /photo/ HTML."""
    photo_tuple: Optional[tuple[str, int, int]] = None
    id_re = re.compile(rf'"(?:id|photo_id|fbid)"\s*:\s*"{re.escape(pid)}"')
    for match in id_re.finditer(viewer_html):
        start = max(0, match.start() - 250)
        end = min(len(viewer_html), match.end() + 1500)
        window = viewer_html[start:end]
        uri_m = re.search(
            r'"(?:viewer_image|image|photo_image)"\s*:\s*\{[^}]*?"uri"\s*:\s*"([^"]+)"',
            window,
        )
        if not uri_m:
            continue
        decoded = _decode_fb_escaped_uri(uri_m.group(1))
        lowered = decoded.lower()
        if (
            ("fbcdn.net" in lowered or "fbsbx.com" in lowered)
            and "/t45." not in lowered
            and "1997-6" not in lowered
            and "emoji.php" not in lowered
            and "rsrc.php" not in lowered
            and "/stickers/" not in lowered
            and "/reactions/" not in lowered
        ):
            w_m = re.search(r'"width"\s*:\s*(\d+)', window)
            h_m = re.search(r'"height"\s*:\s*(\d+)', window)
            w = int(w_m.group(1)) if w_m else 1080
            h = int(h_m.group(1)) if h_m else 0
            photo_tuple = (decoded, w, h)
            break

    next_m = re.search(
        r'"nextMediaAfterNodeId"\s*:\s*\{\s*"__typename"\s*:\s*"Photo"\s*,\s*"id"\s*:\s*"([0-9]{5,30})"',
        viewer_html,
    )
    next_id = next_m.group(1) if next_m else None
    return photo_tuple, next_id


def _walk_facebook_photo_viewer_http(
    session: requests.Session,
    seed_ids: list[str],
    album_set: str,
    expected_count: int,
    add_photo_fn: Callable[[str, str, int, int], None],
    photos: dict[str, dict[str, Any]],
    report: Callable[[float, str], None],
    abort_event: Optional[Any] = None,
) -> bool:
    """Fetch initial /photo/ seed pages in parallel and walk any tail via nextMediaAfterNodeId."""
    seeds = [pid for pid in dict.fromkeys(seed_ids) if PHOTO_ID_RE.fullmatch(pid)]
    if not seeds:
        return False

    batch = seeds[:8]

    def fetch_one(pid: str) -> tuple[str, Optional[tuple[str, int, int]], Optional[str], bool]:
        if abort_event and abort_event.is_set():
            return pid, None, None, False
        viewer_url = f"https://www.facebook.com/photo/?fbid={pid}"
        if album_set:
            viewer_url += f"&set={urllib.parse.quote(album_set, safe='.')}"
        try:
            resp = session.get(viewer_url, allow_redirects=True, timeout=(10, 20))
        except Exception:
            return pid, None, None, False
        resp_url = str(getattr(resp, "url", "") or "").lower()
        if getattr(resp, "status_code", 0) != 200 or "/login" in resp_url:
            return pid, None, None, False
        photo_tuple, next_id = _extract_photo_from_viewer_html(resp.text, pid)
        return pid, photo_tuple, next_id, True

    if len(batch) == 1:
        results = [fetch_one(batch[0])]
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(6, len(batch))) as executor:
            results = list(executor.map(fetch_one, batch))

    if abort_event and abort_event.is_set():
        raise KeyboardInterrupt("Facebook photo probe aborted by user.")

    for pid, photo_tuple, _next_id, ok in results:
        if not ok:
            return False
        if photo_tuple:
            add_photo_fn(pid, *photo_tuple)

    if photos:
        if expected_count > 0:
            pct = min(0.24, 0.04 + 0.20 * (min(len(photos), expected_count) / expected_count))
            report(pct, f"Found {len(photos)} of {expected_count} public Facebook photos...")
        else:
            report(min(0.24, 0.04 + 0.02 * len(photos)), f"Found {len(photos)} public Facebook photos...")

    end_reached = False
    if expected_count == 1 and len(photos) >= 1:
        end_reached = True
    elif results and results[-1][2] is None and len(photos) >= len(batch):
        end_reached = True

    if album_set and (expected_count == 0 or len(photos) < expected_count):
        cur_next = next((nxt for (_pid, _pt, nxt, _ok) in reversed(results) if nxt and nxt not in photos), None)
        visited = set(photos.keys()) | set(batch)
        hop_limit = min(expected_count + 5, 100) if expected_count > 0 else 50
        hops = 0
        while cur_next and cur_next not in visited and hops < hop_limit:
            if expected_count > 0 and len(photos) >= expected_count:
                break
            if abort_event and abort_event.is_set():
                raise KeyboardInterrupt("Facebook photo probe aborted by user.")
            visited.add(cur_next)
            hops += 1
            pid, photo_tuple, nxt, ok = fetch_one(cur_next)
            if not ok:
                return False
            if photo_tuple:
                add_photo_fn(pid, *photo_tuple)
                if expected_count > 0:
                    pct = min(0.24, 0.04 + 0.20 * (min(len(photos), expected_count) / expected_count))
                    report(pct, f"Found {len(photos)} of {expected_count} public Facebook photos...")
                else:
                    pct = min(0.24, 0.04 + 0.015 * len(photos))
                    report(pct, f"Found {len(photos)} public Facebook photos...")
            if nxt is None or nxt in visited:
                end_reached = True
                break
            cur_next = nxt

    if expected_count > 0:
        return len(photos) >= expected_count
    return len(photos) >= 1 and end_reached


def _fetch_facebook_manifest_with_session(
    session: requests.Session,
    url: str,
    found_browser: Optional[str] = None,
    report: Optional[Callable[[float, str], None]] = None,
    abort_event: Optional[Any] = None,
    _url_resolved: bool = False,
) -> Optional[dict[str, Any]]:
    """Internal helper to fetch and parse Facebook post/album HTML using a configured session."""
    requests = _get_requests()
    original_report = report

    def report(pct: float, msg: str):
        if original_report:
            original_report(pct, msg)

    if hasattr(session, "mount"):
        try:
            adapter = requests.adapters.HTTPAdapter(pool_connections=16, pool_maxsize=16)
            session.mount("https://", adapter)
            session.mount("http://", adapter)
        except Exception:
            pass

    if not _url_resolved:
        url = resolve_facebook_share_url(url, session)

    session.headers.update({
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/146.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "none",
        "Sec-Fetch-User": "?1",
        "Upgrade-Insecure-Requests": "1",
    })

    try:
        response = session.get(url, allow_redirects=True, timeout=(10, 25))
    except Exception as exc:
        report(0.08, f"Facebook request failed: {exc}")
        return None

    if response.status_code != 200:
        try:
            fb_headers = dict(session.headers)
            fb_headers["User-Agent"] = "facebookexternalhit/1.1"
            retry_resp = session.get(url, headers=fb_headers, allow_redirects=True, timeout=(10, 25))
            if retry_resp.status_code == 200:
                response = retry_resp
        except Exception:
            pass

    if response.status_code != 200:
        return None

    final_url = response.url
    if "/login" in final_url.lower():
        global _CACHED_FACEBOOK_SESSION
        _CACHED_FACEBOOK_SESSION = None
        if found_browser:
            report(0.08, f"Facebook redirected to login despite {found_browser.title()} session.")
        else:
            report(0.08, "Facebook redirected to login. This post or album requires a logged-in browser session.")
        return None

    html = response.text
    title_match = re.search(r"<title>(.*?)</title>", html, re.IGNORECASE)
    raw_title = title_match.group(1) if title_match else ""
    raw_title = re.sub(r"\s*[\-\|]\s*Facebook.*$", "", raw_title, flags=re.IGNORECASE).strip()
    title = sanitize_filename(raw_title, max_length=60)
    if not title or title == "media_file":
        og_title = _extract_meta_tag_content(html, "property", "og:title")
        if og_title:
            title = sanitize_filename(og_title, max_length=60)
    if not title or title == "media_file":
        title = "Facebook Post"

    og_type = _extract_meta_tag_content(html, "property", "og:type").lower()
    og_url = _extract_meta_tag_content(html, "property", "og:url")
    is_video_page = (
        og_type.startswith("video")
        or _is_facebook_video_url(final_url)
        or _is_facebook_video_url(og_url)
    )

    photos: dict[str, dict[str, Any]] = {}
    has_video = False

    def _add_photo(p_id: str, raw_uri: str, w: int = 0, h: int = 0):
        if not p_id or not p_id.isdigit():
            return
        if not raw_uri or not ("fbcdn.net" in raw_uri or "fbsbx.com" in raw_uri):
            return
        if "/t45." in raw_uri or "1997-6" in raw_uri or "emoji.php" in raw_uri:
            return
        raw_uri = raw_uri.replace("\\/", "/")
        full_uri = _clean_fb_photo_url(raw_uri)
        alts = [raw_uri] if raw_uri != full_uri else []
        width_val = max(w, 1080)
        existing = photos.get(p_id)
        if existing is None:
            photos[p_id] = {
                "id": p_id,
                "url": full_uri,
                "width": width_val,
                "alternates": alts,
            }
        else:
            if width_val > existing["width"]:
                existing["url"] = full_uri
                existing["width"] = width_val
            existing_alts = existing.setdefault("alternates", [])
            for cand in [raw_uri, full_uri]:
                if cand and cand != existing["url"] and cand not in existing_alts:
                    existing_alts.append(cand)

    # Resolve target post identifiers from final_url and original url
    target_post_id = None
    target_fbid = None
    target_mediaset = None

    for candidate_url in (final_url, url):
        if not candidate_url:
            continue
        parsed_cand = urllib.parse.urlsplit(candidate_url)
        cand_qs = urllib.parse.parse_qs(parsed_cand.query)

        m_group = re.search(r'/groups/[^/]+/(?:permalink|posts)/(\d+)', parsed_cand.path)
        if m_group and not target_post_id:
            target_post_id = m_group.group(1)
        m_posts = re.search(r'/posts/([^/?&#]+)', parsed_cand.path)
        if m_posts and not target_post_id:
            target_post_id = m_posts.group(1)
        if "story_fbid" in cand_qs and not target_post_id:
            target_post_id = cand_qs["story_fbid"][0]
        if "fbid" in cand_qs and not target_fbid:
            target_fbid = cand_qs["fbid"][0]
        if "set" in cand_qs and not target_mediaset:
            target_mediaset = cand_qs["set"][0]

    if not target_post_id:
        st_match = re.search(r'"story_token"\s*:\s*"([^"]+)"', html)
        if st_match:
            target_post_id = st_match.group(1)
        else:
            share_token_m = re.search(r'/share/[pv]/([^/?&#]+)', url)
            if share_token_m:
                tok = share_token_m.group(1)
                idx = html.find(tok)
                if idx != -1:
                    ctx = html[max(0, idx - 1000):min(len(html), idx + 1000)]
                    p_m = re.search(r'posts[\\/]+([^/?&#"\\]+)', ctx)
                    if p_m:
                        target_post_id = p_m.group(1)

    # Find scoped JSON blocks belonging specifically to the target post
    target_blocks: list[str] = []
    seen_blocks: set[str] = set()
    if target_post_id:
        for m in re.finditer(re.escape(target_post_id), html, re.IGNORECASE):
            pos = m.start()
            chunk_back = html[max(0, pos - 15000):pos]
            story_start = -1
            for marker in (
                '"__typename":"Story"',
                'adp_CometSinglePostDialogContentQuery',
                'adp_CometGroupPermalinkFeedRoot',
                'CometFeedStoryDefaultContentStrategy',
            ):
                idx = chunk_back.rfind(marker)
                if idx != -1:
                    story_start = max(0, pos - 15000 + idx)
                    break
            if story_start != -1:
                brace_pos = html.rfind('{', max(0, story_start - 200), story_start + 1)
                if brace_pos != -1:
                    json_str = _extract_balanced_json(html, '{', '}', start=brace_pos)
                    if json_str and (target_post_id in json_str or target_post_id.lower() in json_str.lower()) and json_str not in seen_blocks:
                        seen_blocks.add(json_str)
                        target_blocks.append(json_str)

    # Refine title if target post has a specific author or message
    for b in target_blocks:
        author_m = re.search(r'"(?:owning_profile|actors)"\s*:\s*(?:\[\s*)?\{[^{}]*?"name"\s*:\s*"([^"]+)"', b)
        if author_m:
            try:
                raw_author = author_m.group(1)
                try:
                    decoded_author = json.loads(f'"{raw_author}"')
                except (json.JSONDecodeError, ValueError):
                    decoded_author = re.sub(
                        r"\\u([0-9a-fA-F]{4})",
                        lambda m: chr(int(m.group(1), 16)),
                        raw_author,
                    ).replace(r"\/", "/")
                author_name = sanitize_filename(decoded_author, max_length=50)
                if author_name and author_name not in title:
                    title = f"{title} - {author_name}" if title != "Facebook Post" else author_name
            except Exception:
                pass
            break

    # Determine valid mediaset_token scoped strictly to target post
    valid_mediaset = None
    if target_mediaset:
        valid_mediaset = target_mediaset
    elif target_post_id:
        for b in target_blocks:
            m_token = re.search(r'"mediaset_token"\s*:\s*"([^"]+)"', b)
            if m_token:
                valid_mediaset = m_token.group(1)
                break
        if not valid_mediaset:
            for m in re.finditer(re.escape(target_post_id), html, re.IGNORECASE):
                window = html[max(0, m.start() - 2500):min(len(html), m.start() + 2500)]
                m_tok = re.search(r'"mediaset_token"\s*:\s*"([^"]+)"', window)
                if m_tok:
                    valid_mediaset = m_tok.group(1)
                    break
        if not valid_mediaset:
            m_set = re.search(rf'set=((?:gm|pcb)\.{re.escape(target_post_id)})', html, re.IGNORECASE)
            if m_set:
                valid_mediaset = m_set.group(1)
    elif not target_post_id:
        m_token = re.search(r'"mediaset_token"\s*:\s*"([^"]+)"', html)
        if m_token:
            valid_mediaset = m_token.group(1)

    scoped_search_blocks = target_blocks if target_blocks else [html]
    expected_subattachment_count = 0
    seed_ids: list[str] = []
    seen_seed_ids: set[str] = set()

    def _add_seed_id(pid: str) -> None:
        if pid and PHOTO_ID_RE.fullmatch(pid) and pid not in seen_seed_ids:
            seen_seed_ids.add(pid)
            seed_ids.append(pid)

    if target_fbid:
        _add_seed_id(target_fbid)

    for b in scoped_search_blocks:
        for m in re.finditer(r'"all_subattachments"\s*:\s*(\{)', b):
            obj_str = _extract_balanced_json(b, "{", "}", start=m.start(1))
            if not obj_str:
                continue
            try:
                sub_obj = json.loads(obj_str)
                cnt = int(sub_obj.get("count") or 0)
                if 1 <= cnt <= MAX_PHOTOS:
                    expected_subattachment_count = max(expected_subattachment_count, cnt)
                for node in sub_obj.get("nodes") or []:
                    media = node.get("media") or {}
                    if media.get("__typename") == "Photo" and not media.get("is_playable"):
                        _add_seed_id(str(media.get("id") or "").strip())
            except Exception:
                pass

    if target_blocks or not seed_ids:
        for b in scoped_search_blocks:
            for m in re.finditer(r'"__typename"\s*:\s*"Photo"[^\}]{0,160}"id"\s*:\s*"(\d{5,30})"', b):
                _add_seed_id(m.group(1))
            for m in re.finditer(r'(?:photo(?:\.php)?/?\?fbid=|fbid=)(\d{5,30})(?:&(?:amp;)?([^"\'<>\s]*))?', b):
                qs_tail = (m.group(2) or "").lower()
                if qs_tail.startswith("set=p.") or "comment_id=" in qs_tail or "reply_comment_id=" in qs_tail:
                    continue
                _add_seed_id(m.group(1))

    is_photostream_url = (
        "sk=photos" in url.lower()
        or "/photos" in url.lower()
        or "sk=photos" in final_url.lower()
        or "/photos" in final_url.lower()
        or "/media/set" in url.lower()
        or "/media/set" in final_url.lower()
    )
    is_multi_photo = bool(
        (valid_mediaset and (valid_mediaset.startswith("pcb.") or valid_mediaset.startswith("gm.")))
        or expected_subattachment_count >= 2
        or len(seed_ids) >= 2
    )
    skip_guest_mediaset = bool(
        found_browser is None
        and valid_mediaset
        and valid_mediaset.startswith("pcb.")
        and seed_ids
        and "/media/set" not in final_url.lower()
    )
    mediaset_complete = False
    viewer_walk_complete = False

    # 1. Check for complete album via valid_mediaset
    if valid_mediaset and not skip_guest_mediaset:
        target_album_url = f"https://www.facebook.com/media/set/?set={valid_mediaset}"
        album_html = html if final_url.lower().startswith(target_album_url.lower()) else None
        if album_html is None:
            try:
                report(0.07, "Loading complete Facebook album...")
                a_resp = session.get(target_album_url, allow_redirects=True, timeout=(10, 25))
                if a_resp.status_code == 200 and len(a_resp.text) > 100:
                    album_html = a_resp.text
            except Exception:
                pass
        if album_html:
            edges_match = (
                re.search(r'"grid_media"\s*:\s*\{"edges"\s*:\s*(\[)', album_html)
                or re.search(r'"media"\s*:\s*\{"edges"\s*:\s*(\[)', album_html)
            )
            if edges_match:
                # Refine album title from JSON if page title was generic
                if not title or title in ("media_file", "Facebook", "Facebook Post"):
                    album_title_m = (
                        re.search(r'"__isMediaSet"\s*:\s*"Album"[^}]*?"title"\s*:\s*\{"text"\s*:\s*"([^"]+)"', album_html)
                        or re.search(r'"title"\s*:\s*\{"text"\s*:\s*"([^"]+)"', album_html)
                        or re.search(r'"album_title"\s*:\s*"([^"]+)"', album_html)
                    )
                    if album_title_m:
                        title = sanitize_filename(album_title_m.group(1), max_length=60)

                start_pos = edges_match.start(1)
                arr_str = _extract_balanced_json(album_html, "[", "]", start=start_pos)
                if arr_str:
                    try:
                        edges = json.loads(arr_str)
                        for edge in edges:
                            node = edge.get("node") or {}
                            if node.get("is_playable") or node.get("__typename") == "Video":
                                has_video = True
                                continue
                            p_id = str(node.get("id") or "").strip()
                            viewer_img = node.get("viewer_image") or {}
                            img = node.get("image") or node.get("photo_image") or {}
                            raw_uri = viewer_img.get("uri") or img.get("uri") or ""
                            w = int(viewer_img.get("width") or img.get("width") or 0)
                            h = int(viewer_img.get("height") or img.get("height") or 0)
                            _add_photo(p_id, raw_uri, w, h)
                    except Exception:
                        pass

                    # Paginate remaining album photos via Comet GraphQL
                    try:
                        end_of_arr = start_pos + len(arr_str)
                        trailing_chunk = album_html[end_of_arr : end_of_arr + 2000]
                        page_info_match = re.search(r'"page_info"\s*:\s*\{([^}]+)\}', trailing_chunk)
                        cursor = None
                        has_next = False
                        if page_info_match:
                            pi = json.loads("{" + page_info_match.group(1) + "}")
                            cursor = pi.get("end_cursor")
                            has_next = bool(pi.get("has_next_page"))

                        id_m = re.search(r'"id"\s*:\s*"([^"]+)"', trailing_chunk)
                        album_node_id = id_m.group(1) if id_m else None
                        if not album_node_id and valid_mediaset:
                            digits_m = re.search(r'\d{5,30}', valid_mediaset)
                            if digits_m:
                                album_node_id = digits_m.group(0)
                            else:
                                album_node_id = base64.b64encode(f"mediaset:{valid_mediaset}".encode()).decode()

                        dtsg_m = (
                            re.search(r'"DTSGInitialData"[^>]*?\{"token"\s*:\s*"([^"]+)"', album_html)
                            or re.search(r'"DTSGInitialData"[^>]*?\{"token"\s*:\s*"([^"]+)"', html)
                            or re.search(r'"token":"([a-zA-Z0-9_\-:]+)"', album_html)
                            or re.search(r'"token":"([a-zA-Z0-9_\-:]+)"', html)
                        )
                        fb_dtsg = dtsg_m.group(1) if dtsg_m else None

                        user_m = (
                            re.search(r'__user=(\d+)', album_html)
                            or re.search(r'"USER_ID":"(\d+)"', album_html)
                            or re.search(r'"actorID":"(\d+)"', album_html)
                        )
                        user_id = user_m.group(1) if user_m else "0"
                        jazoest = f"2{sum(ord(c) for c in fb_dtsg)}" if fb_dtsg else "25474"

                        query_name, doc_id = _resolve_facebook_pagination_query(album_html, session)

                        hs_m = re.search(r'"haste_session"\s*:\s*"([^"]+)"', album_html) or re.search(r'__hs=([^&"\']+)', album_html)
                        haste_session = hs_m.group(1) if hs_m else "19738.HYP:comet_pkg.2.1..0.0"
                        rev_m = re.search(r'"server_revision"\s*:\s*(\d+)', album_html) or re.search(r'"__spin_r"\s*:\s*(\d+)', album_html)
                        server_rev = str(rev_m.group(1)) if rev_m else "1019000000"
                        hsi_m = re.search(r'"hsi"\s*:\s*"([^"]+)"', album_html) or re.search(r'"__hsi"\s*:\s*"([^"]+)"', album_html)
                        hsi_val = hsi_m.group(1) if hsi_m else None

                        page = 1
                        while has_next and cursor and album_node_id and fb_dtsg and len(photos) < MAX_PHOTOS and page <= MAX_PAGINATION_PAGES:
                            if abort_event and abort_event.is_set():
                                break
                            page += 1
                            report(0.07, f"Loading Facebook album photos (found {len(photos)} so far)...")
                            variables_dict = {
                                "count": 50,
                                "cursor": cursor,
                                "id": album_node_id,
                                "scale": 1,
                            }
                            if query_name == "CometAlbumPhotoCollagePaginationQuery":
                                variables_dict["renderLocation"] = "permalink"
                                variables_dict["__relay_internal__pv__GHLShouldChangeSponsoredDataFieldNamerelayprovider"] = True

                            payload = {
                                "av": user_id,
                                "__user": user_id,
                                "__a": "1",
                                "__req": str(page),
                                "__hs": haste_session,
                                "dpr": "1",
                                "__ccg": "EXCELLENT",
                                "__rev": server_rev,
                                "__comet_req": "15",
                                "fb_dtsg": fb_dtsg,
                                "jazoest": jazoest,
                                "fb_api_caller_class": "RelayModern",
                                "fb_api_req_friendly_name": query_name,
                                "variables": json.dumps(variables_dict),
                                "doc_id": doc_id,
                            }
                            if hsi_val:
                                payload["__hsi"] = hsi_val

                            graphql_resp = session.post(
                                "https://www.facebook.com/api/graphql/",
                                data=payload,
                                timeout=(10, 25),
                                headers={
                                    "Origin": "https://www.facebook.com",
                                    "Referer": target_album_url,
                                    "Sec-Fetch-Dest": "empty",
                                    "Sec-Fetch-Mode": "cors",
                                    "Sec-Fetch-Site": "same-origin",
                                },
                            )
                            if graphql_resp.status_code != 200:
                                break
                            res_data = graphql_resp.json()
                            node = res_data.get("data", {}).get("node", {}) if isinstance(res_data, dict) else {}
                            media = (node.get("grid_media") or node.get("media") or {}) if isinstance(node, dict) else {}
                            edges = media.get("edges", []) if isinstance(media, dict) else []
                            if not edges:
                                # Invalidate cache if query was rejected
                                if isinstance(res_data, dict) and res_data.get("errors"):
                                    _CACHED_FB_PAGINATION.clear()
                                break
                            new_count = 0
                            for edge in edges:
                                edge_node = edge.get("node") or {}
                                if edge_node.get("is_playable") or edge_node.get("__typename") == "Video":
                                    has_video = True
                                    continue
                                p_id = str(edge_node.get("id") or "").strip()
                                viewer_img = edge_node.get("viewer_image") or {}
                                img = edge_node.get("image") or edge_node.get("photo_image") or {}
                                raw_uri = viewer_img.get("uri") or img.get("uri") or ""
                                w = int(viewer_img.get("width") or img.get("width") or 0)
                                h = int(viewer_img.get("height") or img.get("height") or 0)
                                if p_id and p_id not in photos:
                                    new_count += 1
                                _add_photo(p_id, raw_uri, w, h)
                            if new_count == 0:
                                break
                            pi = media.get("page_info", {}) if isinstance(media, dict) else {}
                            has_next = bool(pi.get("has_next_page"))
                            cursor = pi.get("end_cursor")
                        if edges_match and photos and not has_next:
                            mediaset_complete = True
                    except Exception:
                        pass

    # 2. Inspect subattachments and attachments inside scoped target blocks (or fallback to global)
    if not photos:

        for b in scoped_search_blocks:
            for m in re.finditer(r'"all_subattachments"\s*:\s*(\{)', b):
                start_pos = m.start(1)
                obj_str = _extract_balanced_json(b, "{", "}", start=start_pos)
                if obj_str:
                    try:
                        data = json.loads(obj_str)
                        nodes = data.get("nodes") or []
                        for n in nodes:
                            media = n.get("media") or {}
                            if media.get("is_playable") or media.get("__typename") == "Video":
                                has_video = True
                                continue
                            p_id = str(media.get("id") or n.get("deduplication_key") or "").strip()
                            viewer_img = media.get("viewer_image") or {}
                            img = media.get("image") or media.get("photo_image") or {}
                            raw_uri = viewer_img.get("uri") or img.get("uri") or ""
                            w = int(viewer_img.get("width") or img.get("width") or 0)
                            h = int(viewer_img.get("height") or img.get("height") or 0)
                            _add_photo(p_id, raw_uri, w, h)
                        if photos and target_blocks:
                            break
                    except Exception:
                        pass

    if not photos:
        for b in scoped_search_blocks:
            for m in re.finditer(r'"attachments"\s*:\s*(\[)', b):
                start_pos = m.start(1)
                arr_str = _extract_balanced_json(b, "[", "]", start=start_pos)
                if arr_str:
                    try:
                        attachments = json.loads(arr_str)
                        for att in attachments:
                            media_candidates = [
                                att.get("media") or {},
                                att.get("styles", {}).get("attachment", {}).get("media") or {},
                            ]
                            for media in media_candidates:
                                if media.get("is_playable") or media.get("__typename") == "Video":
                                    has_video = True
                                    continue
                                p_id = str(media.get("id") or att.get("target", {}).get("id") or "").strip()
                                viewer_img = media.get("viewer_image") or {}
                                img = media.get("image") or media.get("photo_image") or {}
                                raw_uri = viewer_img.get("uri") or img.get("uri") or ""
                                w = int(viewer_img.get("width") or img.get("width") or 0)
                                h = int(viewer_img.get("height") or img.get("height") or 0)
                                if p_id and raw_uri:
                                    _add_photo(p_id, raw_uri, w, h)
                        if photos and target_blocks:
                            break
                    except Exception:
                        pass

    # 3. Inspect singular "attachment" object for single-photo posts
    if not photos:
        for b in scoped_search_blocks:
            for m in re.finditer(r'"attachment"\s*:\s*(\{)', b):
                start_pos = m.start(1)
                obj_str = _extract_balanced_json(b, "{", "}", start=start_pos)
                if obj_str:
                    try:
                        att_data = json.loads(obj_str)
                        media = att_data.get("media") or {}
                        if media.get("is_playable") or media.get("__typename") == "Video":
                            has_video = True
                            continue
                        p_id = str(media.get("id") or att_data.get("target", {}).get("id") or "").strip()
                        viewer_img = media.get("viewer_image") or {}
                        img = media.get("photo_image") or media.get("image") or {}
                        raw_uri = viewer_img.get("uri") or img.get("uri") or ""
                        w = int(viewer_img.get("width") or img.get("width") or 0)
                        h = int(viewer_img.get("height") or img.get("height") or 0)
                        if p_id and raw_uri:
                            _add_photo(p_id, raw_uri, w, h)
                        if photos and target_blocks:
                            break
                    except Exception:
                        pass

    # 3.5. Fast parallel HTTP /photo/ viewer walker for public posts whose full-res URIs are not inline
    if (not photos or (expected_subattachment_count > 1 and len(photos) < expected_subattachment_count)) and seed_ids and not is_photostream_url:
        walk_set = valid_mediaset if (valid_mediaset and (valid_mediaset.startswith("pcb.") or valid_mediaset.startswith("gm."))) else ""
        if not is_multi_photo and not walk_set:
            viewer_walk_complete = _walk_facebook_photo_viewer_http(
                session,
                [seed_ids[0]],
                "",
                1,
                _add_photo,
                photos,
                report,
                abort_event,
            )
        else:
            viewer_walk_complete = _walk_facebook_photo_viewer_http(
                session,
                seed_ids,
                walk_set,
                expected_subattachment_count,
                _add_photo,
                photos,
                report,
                abort_event,
            )

    # 4. Fallback to OpenGraph / Twitter meta tags for single photo posts
    if not photos and not has_video and not is_video_page:
        og_raw = (
            _extract_meta_tag_content(html, "property", "og:image")
            or _extract_meta_tag_content(html, "name", "twitter:image")
        )
        if og_raw:
            og_uri = og_raw.replace("&amp;", "&").replace(r"\/", "/")
            if "/t15.5256-10/" in og_uri:
                has_video = True
            elif "fbcdn.net" in og_uri or "fbsbx.com" in og_uri:
                cand_id = target_post_id or target_fbid or "photo_1"
                id_match = re.search(r'_(\d{10,25})_', og_uri)
                if id_match:
                    cand_id = id_match.group(1)
                _add_photo(cand_id, og_uri, 1080)

    # 4. For profile photostreams or photo lists, extract all unique Photo nodes from scripts
    if not photos and ("sk=photos" in url.lower() or "/photos" in url.lower() or "sk=photos" in final_url.lower() or "/photos" in final_url.lower()):
        for script_match in re.finditer(r'"__typename"\s*:\s*"Photo"', html):
            pos = script_match.start()
            chunk = html[max(0, pos - 100):min(len(html), pos + 2500)]
            id_m = re.search(r'"id"\s*:\s*"(\d{5,30})"', chunk)
            if not id_m:
                continue
            p_id = id_m.group(1)
            uri_m = (
                re.search(r'"viewer_image"\s*:\s*\{[^}]*?"uri"\s*:\s*"(https:[^"]*?(?:fbcdn\.net|fbsbx\.com)[^"]*?)"', chunk)
                or re.search(r'"photo_image"\s*:\s*\{[^}]*?"uri"\s*:\s*"(https:[^"]*?(?:fbcdn\.net|fbsbx\.com)[^"]*?)"', chunk)
                or re.search(r'"image"\s*:\s*\{[^}]*?"uri"\s*:\s*"(https:[^"]*?(?:fbcdn\.net|fbsbx\.com)[^"]*?)"', chunk)
            )
            if uri_m:
                raw_val = uri_m.group(1)
                try:
                    raw_uri = json.loads(f'"{raw_val}"')
                except Exception:
                    raw_uri = raw_val.replace(r"\/", "/")
                w_m = re.search(r'"width"\s*:\s*(\d+)', chunk)
                w = int(w_m.group(1)) if w_m else 1080
                _add_photo(p_id, raw_uri, w)

    # 5. If URL requested a specific fbid (e.g. photo.php?fbid=...)
    if target_fbid and target_fbid in photos:
        photos = {target_fbid: photos[target_fbid]}
    elif target_fbid and not photos:
        try:
            pattern = rf'"id"\s*:\s*"{target_fbid}"'
            for m in re.finditer(pattern, html):
                context = html[max(0, m.start() - 500):min(len(html), m.end() + 1500)]
                uri_m = re.search(r'"(?:viewer_image|image|photo_image)"\s*:\s*\{[^}]*?"uri"\s*:\s*"(https:[^"]*?(?:fbcdn\.net|fbsbx\.com)[^"]*?)"', context)
                if uri_m:
                    raw_val = uri_m.group(1)
                    try:
                        raw_uri = json.loads(f'"{raw_val}"').replace("\\/", "/")
                    except (json.JSONDecodeError, ValueError):
                        raw_uri = re.sub(
                            r"\\u([0-9a-fA-F]{4})",
                            lambda um: chr(int(um.group(1), 16)),
                            raw_val,
                        ).replace("\\/", "/")
                    w_m = re.search(r'"width"\s*:\s*(\d+)', context)
                    w = int(w_m.group(1)) if w_m else 1080
                    _add_photo(target_fbid, raw_uri, w)
                    if photos:
                        break
        except Exception:
            pass

    if not photos:
        scoped_html = "".join(target_blocks) if target_blocks else html
        target_has_video = (
            has_video
            or is_video_page
            or '"playable_url_quality_hd"' in scoped_html
            or '"dash_manifest"' in scoped_html
            or (target_blocks and ('"playable_url"' in scoped_html or '"video_id"' in scoped_html))
        )
        if target_has_video:
            return {"platform": "facebook", "title": title, "photos": [], "media_kind": "video"}
        return None

    expected_total = expected_subattachment_count if expected_subattachment_count > 0 else len(photos)
    complete = False
    if viewer_walk_complete or mediaset_complete:
        complete = True
    elif expected_subattachment_count > 0:
        complete = len(photos) >= expected_subattachment_count
    elif not is_multi_photo and len(photos) == 1 and not is_photostream_url:
        complete = True

    report(0.24 if viewer_walk_complete else 0.08, f"Found {len(photos)} photos in '{title}'. Starting download...")
    return {
        "platform": "facebook",
        "title": title,
        "photos": list(photos.values()),
        "media_kind": "photo",
        "complete": complete,
        "expected_count": expected_total,
    }


def _purge_legacy_facebook_session_file() -> None:
    from .paths import APP_DATA_DIR
    p = os.path.join(APP_DATA_DIR, "cache", "facebook_session.json")
    if os.path.isfile(p):
        try:
            os.remove(p)
        except OSError:
            pass


def fetch_facebook_manifest(
    url: str,
    browser: Optional[str] = None,
    progress_callback: Optional[Callable[[float, str], None]] = None,
    abort_event: Optional[Any] = None,
) -> Optional[dict[str, Any]]:
    """Extract photo metadata from a Facebook post using guest requests or local browser session cookies."""
    requests = _get_requests()
    url = resolve_facebook_share_url(url)

    def report(pct: float, msg: str):
        if progress_callback:
            progress_callback(pct, msg)

    raw_browser = str(browser or "").strip().lower()
    if raw_browser in ("none", "disabled", "off", "false"):
        return None
    is_explicit_guest = raw_browser in ("guest", "public", "public only")
    is_explicit_browser = raw_browser in (
        "vivaldi", "firefox", "chrome", "edge", "brave", "opera", "chromium", "safari"
    )

    def _close_session(sess: Any) -> None:
        close_fn = getattr(sess, "close", None)
        if callable(close_fn):
            close_fn()

    if is_explicit_guest:
        guest_session = requests.Session()
        try:
            report(0.04, "Connecting to Facebook via guest session...")
            return _fetch_facebook_manifest_with_session(
                guest_session, url, found_browser=None, report=report, abort_event=abort_event, _url_resolved=True
            )
        finally:
            _close_session(guest_session)

    _patch_cookie_reader()
    import yt_dlp

    global _CACHED_FACEBOOK_SESSION

    # 1. In-process cache check
    cached_session = None
    with _FB_SESSION_LOCK:
        if _CACHED_FACEBOOK_SESSION:
            cached_ts = _CACHED_FACEBOOK_SESSION.get("timestamp", 0)
            cached_browser = _CACHED_FACEBOOK_SESSION.get("browser")
            cached_jar = _CACHED_FACEBOOK_SESSION.get("jar")
            if time.time() - cached_ts < 900 and cached_jar and (not raw_browser or raw_browser == str(cached_browser).lower()):
                cached_session = (cached_browser, cached_jar)
    if cached_session:
        cached_browser, cached_jar = cached_session
        report(0.04, f"Reusing active Facebook session via {str(cached_browser).title()}...")
        warm_session = requests.Session()
        try:
            for c in cached_jar:
                if "facebook.com" in getattr(c, "domain", ""):
                    warm_session.cookies.set(c.name, c.value, domain=c.domain, path=c.path)
            warm_manifest = _fetch_facebook_manifest_with_session(
                warm_session, url, found_browser=cached_browser, report=report, abort_event=abort_event, _url_resolved=True
            )
            if warm_manifest:
                with _FB_SESSION_LOCK:
                    if _CACHED_FACEBOOK_SESSION is not None:
                        _CACHED_FACEBOOK_SESSION["timestamp"] = time.time()
                return warm_manifest
        finally:
            close_sess = getattr(warm_session, "close", None)
            if callable(close_sess):
                close_sess()
        with _FB_SESSION_LOCK:
            _CACHED_FACEBOOK_SESSION = None

    _purge_legacy_facebook_session_file()

    # 2. Detect running browsers with ultra-fast Win32 snapshot (17ms)
    running = detect_running_browsers()
    candidates = get_ordered_browser_candidates(preferred=raw_browser, running=running)

    # 4. If no browsers with auth are running, try guest path
    if not is_explicit_browser and not running:
        guest_session = requests.Session()
        try:
            report(0.04, "Connecting to Facebook via guest session...")
            guest_manifest = _fetch_facebook_manifest_with_session(
                guest_session, url, found_browser=None, report=report, abort_event=abort_event, _url_resolved=True
            )
            if guest_manifest:
                return guest_manifest
        finally:
            _close_session(guest_session)

    scored_candidates = []
    app_bound_noted = False
    now = time.time()

    report(0.05, "Searching desktop browsers for an active Facebook session...")

    for b in candidates:
        cand_jar = None
        # Try up to 3 rapid attempts with 35ms backoff to handle transient SQLite file locks
        for attempt in range(3):
            ydl = None
            try:
                ydl = yt_dlp.YoutubeDL({"cookiesfrombrowser": (b, None, None, None), "quiet": True})
                cand_jar = filter_cookie_jar_for_domains(ydl.cookiejar, ("facebook.com", "fbcdn.net"))
                if cand_jar and len(list(cand_jar)) > 0:
                    break
            except Exception:
                if attempt < 2 and b in running:
                    time.sleep(0.035)
                continue
            finally:
                if ydl is not None:
                    close_fn = getattr(ydl, "close", None)
                    if callable(close_fn):
                        close_fn()

        if not cand_jar:
            if b in running and b in ("edge", "chrome", "brave") and not app_bound_noted:
                report(0.06, f"{b.title()} is active, but its session database is protected by Windows App-Bound Encryption.")
                app_bound_noted = True
            continue

        try:
            fb_cookies = [c for c in cand_jar if "facebook.com" in getattr(c, "domain", "")]
            auth_cookies = [c for c in fb_cookies if getattr(c, "name", None) in ("c_user", "xs")]
            has_auth = len(auth_cookies) >= 2
            unexpired_auth = [c for c in auth_cookies if getattr(c, "expires", None) is None or c.expires > now]

            score = 0
            if has_auth and len(unexpired_auth) >= 2:
                score += 1000
            elif has_auth:
                score += 500
            elif fb_cookies:
                score += 50

            if fb_cookies and b in running:
                score += 200

            if score > 0:
                scored_candidates.append((score, b, cand_jar))
                if score >= 1000:
                    break
        except Exception:
            continue

    jar = None
    found_browser = None
    if scored_candidates:
        scored_candidates.sort(key=lambda x: x[0], reverse=True)
        _, found_browser, jar = scored_candidates[0]

    session = requests.Session()
    try:
        if jar and found_browser:
            with _FB_SESSION_LOCK:
                _CACHED_FACEBOOK_SESSION = {
                    "timestamp": time.time(),
                    "browser": found_browser,
                    "jar": jar,
                }
            report(0.06, f"Connected to Facebook session via {found_browser.title()}. Loading post...")
            for c in jar:
                if "facebook.com" in getattr(c, "domain", ""):
                    session.cookies.set(c.name, c.value, domain=c.domain, path=c.path)
        else:
            report(0.06, "Connecting to Facebook via guest session...")

        manifest = _fetch_facebook_manifest_with_session(
            session, url, found_browser=found_browser, report=report, abort_event=abort_event, _url_resolved=True
        )
    finally:
        _close_session(session)
    if not manifest and found_browser and not is_explicit_browser:
        report(0.06, f"Facebook session via {found_browser.title()} returned no media. Trying guest session...")
        guest_session = requests.Session()
        try:
            manifest = _fetch_facebook_manifest_with_session(
                guest_session, url, found_browser=None, report=report, abort_event=abort_event, _url_resolved=True
            )
        finally:
            _close_session(guest_session)
    return manifest


