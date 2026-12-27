"""
Archival Vault Indexing & Recovery Module for JaneConverter.

When a media source (especially YouTube) is deleted, private, or hidden, this module
provides a multi-stage archival recovery pipeline:
  Phase 1: Metadata Fingerprinting (Filmot index, Wayback Machine CDX, Archive.today)
  Phase 2: Stream & Media Recovery (Archive.org collections, Ghostarchive, Wayback CDX streams)
"""

from __future__ import annotations

import concurrent.futures
from dataclasses import dataclass
import json
import logging
import os
import re
import tempfile
import threading
import time
from typing import TYPE_CHECKING, Any, Callable, Dict, Optional
import urllib.parse

if TYPE_CHECKING:
    import requests

logger = logging.getLogger(__name__)


def _get_requests() -> Any:
    mod = globals().get("requests")
    if mod is not None:
        return mod
    import requests as _requests
    globals()["requests"] = _requests
    return _requests


def __getattr__(name: str) -> Any:
    if name == "requests":
        return _get_requests()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _http_client(session: Optional[Any] = None) -> tuple[Any, bool]:
    if session is not None:
        return session, False
    reqs = _get_requests()
    is_mocked = (
        getattr(getattr(reqs, "get", None), "__module__", "") != "requests.api"
        or getattr(getattr(reqs, "head", None), "__module__", "") != "requests.api"
        or getattr(getattr(getattr(reqs, "Session", None), "get", None), "__module__", "") != "requests.sessions"
    )
    if is_mocked:
        return reqs, False
    return reqs.Session(), True

# Common timeout for archival HTTP queries to avoid hanging
ARCHIVE_TIMEOUT = 2.5

_ARCHIVAL_CACHE: Dict[str, Optional['ArchivalStreamResult']] = {}
_ARCHIVAL_CACHE_LOCK = threading.Lock()
_MAX_ARCHIVAL_CACHE_ENTRIES = 128
_DISK_CACHE_LOCK = threading.Lock()
_MAX_DISK_CACHE_ENTRIES = 500
_DISK_CACHE_MEM: Optional[Dict[str, Any]] = None


def _report_progress(
    report: Optional[Callable[..., None]],
    progress: float,
    message: str,
    *,
    force: bool = False,
) -> None:
    if not report:
        return
    if force:
        try:
            report(progress, message, force=True)
            return
        except TypeError:
            pass
    report(progress, message)


def _get_cached_archival_result(video_id: str) -> tuple[bool, Optional['ArchivalStreamResult']]:
    with _ARCHIVAL_CACHE_LOCK:
        if video_id in _ARCHIVAL_CACHE:
            return True, _ARCHIVAL_CACHE[video_id]
    return False, None


def _set_cached_archival_result(video_id: str, value: Optional['ArchivalStreamResult']) -> None:
    with _ARCHIVAL_CACHE_LOCK:
        if len(_ARCHIVAL_CACHE) >= _MAX_ARCHIVAL_CACHE_ENTRIES and video_id not in _ARCHIVAL_CACHE:
            _ARCHIVAL_CACHE.pop(next(iter(_ARCHIVAL_CACHE)))
        _ARCHIVAL_CACHE[video_id] = value


def _get_disk_cache_path() -> str:
    try:
        from .paths import APP_DATA_DIR
        cache_dir = os.path.join(APP_DATA_DIR, "cache")
        os.makedirs(cache_dir, exist_ok=True)
        return os.path.join(cache_dir, "archival_vault_cache.json")
    except Exception:
        return ""


def _load_from_disk_cache(video_id: str) -> Optional[tuple[bool, Optional['ArchivalStreamResult']]]:
    """Check persistent on-disk cache. Returns (is_cached, result) or None if absent/expired."""
    global _DISK_CACHE_MEM
    disk_path = _get_disk_cache_path()
    if not disk_path:
        return None
    with _DISK_CACHE_LOCK:
        try:
            if _DISK_CACHE_MEM is None or not os.path.exists(disk_path):
                if not os.path.exists(disk_path):
                    _DISK_CACHE_MEM = {}
                    return None
                with open(disk_path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                _DISK_CACHE_MEM = loaded if isinstance(loaded, dict) else {}
            data = _DISK_CACHE_MEM
            if video_id in data:
                entry = data[video_id]
                if not entry.get("found"):
                    if time.time() - float(entry.get("ts", 0)) < 7 * 86400:
                        return (True, None)
                    return None
                return (True, ArchivalStreamResult(
                    found=True,
                    source_name=entry.get("source_name", "Archival Vault"),
                    stream_url=entry.get("stream_url", ""),
                    title=entry.get("title", ""),
                    uploader=entry.get("uploader", ""),
                    description=entry.get("description", ""),
                    ext=entry.get("ext", "mp4"),
                    duration=entry.get("duration"),
                    thumbnail_url=entry.get("thumbnail_url"),
                    is_direct_media=entry.get("is_direct_media", True),
                    item_identifier=entry.get("item_identifier"),
                ))
        except Exception as exc:
            logger.debug(f"Failed to read archival disk cache: {exc}")
    return None


def _save_to_disk_cache(video_id: str, res: Optional['ArchivalStreamResult']) -> None:
    """Save positive or negative archival probe outcome to disk cache for sub-millisecond future hits."""
    global _DISK_CACHE_MEM
    disk_path = _get_disk_cache_path()
    if not disk_path:
        return
    with _DISK_CACHE_LOCK:
        try:
            if _DISK_CACHE_MEM is None:
                if os.path.exists(disk_path):
                    try:
                        with open(disk_path, "r", encoding="utf-8") as f:
                            loaded = json.load(f)
                        _DISK_CACHE_MEM = loaded if isinstance(loaded, dict) else {}
                    except Exception:
                        _DISK_CACHE_MEM = {}
                else:
                    _DISK_CACHE_MEM = {}
            data = _DISK_CACHE_MEM
            if res is None:
                data[video_id] = {"found": False, "ts": time.time()}
            else:
                data[video_id] = {
                    "found": True,
                    "source_name": res.source_name,
                    "stream_url": res.stream_url,
                    "title": res.title,
                    "uploader": res.uploader,
                    "description": res.description,
                    "ext": res.ext,
                    "duration": res.duration,
                    "thumbnail_url": res.thumbnail_url,
                    "is_direct_media": res.is_direct_media,
                    "item_identifier": res.item_identifier,
                    "ts": time.time(),
                }
            if len(data) > _MAX_DISK_CACHE_ENTRIES:
                sorted_keys = sorted(
                    data.keys(),
                    key=lambda k: float(data[k].get("ts", 0)) if isinstance(data.get(k), dict) else 0.0,
                    reverse=True,
                )
                _DISK_CACHE_MEM = {k: data[k] for k in sorted_keys[:_MAX_DISK_CACHE_ENTRIES]}
                data = _DISK_CACHE_MEM
            cache_dir = os.path.dirname(os.path.abspath(disk_path))
            os.makedirs(cache_dir, exist_ok=True)
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=cache_dir, delete=False) as tf:
                temp_name = tf.name
                try:
                    json.dump(data, tf, separators=(",", ":"))
                except Exception:
                    try:
                        tf.close()
                    except OSError:
                        pass
                    if os.path.exists(temp_name):
                        try:
                            os.remove(temp_name)
                        except OSError:
                            pass
                    raise
            try:
                os.replace(temp_name, disk_path)
            finally:
                if os.path.exists(temp_name):
                    try:
                        os.remove(temp_name)
                    except OSError:
                        pass
        except Exception as exc:
            logger.debug(f"Failed to write archival disk cache: {exc}")


def clear_archival_cache() -> None:
    global _DISK_CACHE_MEM
    with _ARCHIVAL_CACHE_LOCK:
        _ARCHIVAL_CACHE.clear()
    disk_path = _get_disk_cache_path()
    with _DISK_CACHE_LOCK:
        _DISK_CACHE_MEM = None
        if disk_path and os.path.exists(disk_path):
            try:
                os.remove(disk_path)
            except Exception:
                pass

# Standard browser User-Agent for archival queries
ARCHIVE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36 JaneConverter/2.3"
    ),
    "Accept": "application/json,text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


@dataclass
class ArchivalMetadata:
    video_id: str
    title: Optional[str] = None
    uploader: Optional[str] = None
    description: Optional[str] = None
    duration: Optional[int] = None
    upload_date: Optional[str] = None
    thumbnail_url: Optional[str] = None
    source_service: Optional[str] = None


@dataclass
class ArchivalStreamResult:
    found: bool
    source_name: str
    stream_url: str
    title: str
    uploader: str
    description: str
    ext: str
    duration: Optional[int] = None
    thumbnail_url: Optional[str] = None
    is_direct_media: bool = True
    item_identifier: Optional[str] = None


def extract_youtube_id(url_or_id: str) -> Optional[str]:
    """Extract standard 11-character YouTube video ID from various URL formats or raw ID."""
    if not url_or_id:
        return None
    raw = str(url_or_id).strip()

    # Raw 11-char ID check (alphanumeric, -, _)
    if re.fullmatch(r"[a-zA-Z0-9_-]{11}", raw):
        return raw

    patterns = (
        r"(?:https?://)?(?:www\.|m\.|music\.)?youtube\.com/watch\?(?:[^&]+&)*v=([a-zA-Z0-9_-]{11})",
        r"(?:https?://)?(?:www\.|m\.)?youtu\.be/([a-zA-Z0-9_-]{11})",
        r"(?:https?://)?(?:www\.|m\.)?youtube\.com/shorts/([a-zA-Z0-9_-]{11})",
        r"(?:https?://)?(?:www\.|m\.)?youtube\.com/embed/([a-zA-Z0-9_-]{11})",
        r"(?:https?://)?(?:www\.|m\.)?youtube\.com/v/([a-zA-Z0-9_-]{11})",
        r"(?:https?://)?(?:www\.|m\.)?youtube\.com/live/([a-zA-Z0-9_-]{11})",
    )
    for p in patterns:
        m = re.search(p, raw)
        if m:
            return m.group(1)
    return None


def lookup_historical_metadata(
    video_id: str,
    report: Optional[Callable[[float, str], None]] = None,
    session: Optional[Any] = None,
) -> ArchivalMetadata:
    """
    Probe public archival metadata indexes (Filmot, Wayback Machine CDX)
    to uncover the original title, channel, description, and upload date.
    """
    meta = ArchivalMetadata(video_id=video_id)
    client, owns_client = _http_client(session)
    try:
        # 1. Filmot Index (tracks over 1B+ videos including deleted/private videos and captions)
        if report:
            report(0.18, "Probing Filmot historical index for original metadata...")
        try:
            filmot_url = f"https://filmot.com/api/getvideo?key=&id={video_id}"
            resp = client.get(filmot_url, headers=ARCHIVE_HEADERS, timeout=ARCHIVE_TIMEOUT)
            try:
                if resp.status_code == 200:
                    try:
                        data = resp.json()
                        if isinstance(data, dict) and data.get("title"):
                            meta.title = data.get("title")
                            meta.uploader = data.get("channel_name") or data.get("channel_title")
                            meta.description = data.get("description")
                            meta.duration = data.get("duration")
                            meta.upload_date = data.get("upload_date")
                            meta.source_service = "Filmot"
                            return meta
                    except json.JSONDecodeError:
                        pass
            finally:
                close_fn = getattr(resp, "close", None)
                if callable(close_fn):
                    close_fn()
        except Exception as exc:
            logger.debug(f"Filmot metadata lookup failed: {exc}")

        # 2. Wayback Machine CDX API (lookup last 200 OK snapshot of the watch page)
        if report:
            report(0.20, "Querying Wayback Machine CDX for watch page snapshots...")
        try:
            cdx_url = (
                f"https://web.archive.org/cdx/search/cdx?"
                f"url=youtube.com/watch?v={video_id}&output=json&fl=timestamp,original,statuscode&filter=statuscode:200&limit=5"
            )
            resp = client.get(cdx_url, headers=ARCHIVE_HEADERS, timeout=ARCHIVE_TIMEOUT)
            try:
                if resp.status_code == 200:
                    rows = resp.json()
                    if len(rows) > 1:  # row 0 is header ["timestamp", "original", "statuscode"]
                        latest = rows[-1]
                        ts = latest[0]
                        snapshot_url = f"https://web.archive.org/web/{ts}id_/https://www.youtube.com/watch?v={video_id}"
                        snap_resp = client.get(snapshot_url, headers=ARCHIVE_HEADERS, timeout=ARCHIVE_TIMEOUT)
                        try:
                            if snap_resp.status_code == 200:
                                html = snap_resp.text
                                # Extract title
                                m_title = re.search(r'<meta\s+name="title"\s+content="([^"]+)"', html) or \
                                          re.search(r'<meta\s+property="og:title"\s+content="([^"]+)"', html) or \
                                          re.search(r'<title>([^<]+)</title>', html)
                                if m_title:
                                    title_clean = m_title.group(1).replace(" - YouTube", "").strip()
                                    if title_clean and title_clean.lower() != "youtube":
                                        meta.title = title_clean

                                # Extract uploader/channel
                                m_chan = re.search(r'<link\s+itemprop="name"\s+content="([^"]+)"', html) or \
                                         re.search(r'"ownerChannelName"\s*:\s*"([^"]+)"', html) or \
                                         re.search(r'"author"\s*:\s*"([^"]+)"', html)
                                if m_chan:
                                    meta.uploader = m_chan.group(1).strip()

                                # Extract description
                                m_desc = re.search(r'<meta\s+property="og:description"\s+content="([^"]+)"', html) or \
                                         re.search(r'<meta\s+name="description"\s+content="([^"]+)"', html)
                                if m_desc:
                                    meta.description = m_desc.group(1).strip()

                                meta.source_service = "Wayback Machine"
                                if meta.title:
                                    return meta
                        finally:
                            close_snap = getattr(snap_resp, "close", None)
                            if callable(close_snap):
                                close_snap()
            finally:
                close_fn = getattr(resp, "close", None)
                if callable(close_fn):
                    close_fn()
        except Exception as exc:
            logger.debug(f"Wayback CDX metadata lookup failed: {exc}")

        return meta
    finally:
        if owns_client:
            close_c = getattr(client, "close", None)
            if callable(close_c):
                close_c()


def _safe_request(
    method: str,
    url: str,
    *,
    headers: Optional[Dict[str, str]] = None,
    timeout: float = ARCHIVE_TIMEOUT,
    stream: bool = False,
    max_redirects: int = 5,
    session: Optional[Any] = None,
) -> requests.Response:
    from .extractor import _is_safe_public_url

    client = session if session is not None else _get_requests()
    current_url = url
    resp = None
    for _ in range(max(1, max_redirects + 1)):
        if not _is_safe_public_url(current_url):
            raise ValueError(f"Unsafe target URL: {current_url}")
        if method.upper() == "HEAD":
            resp = client.head(current_url, headers=headers, timeout=timeout, allow_redirects=False)
        else:
            resp = client.get(current_url, headers=headers, timeout=timeout, stream=stream, allow_redirects=False)

        is_redirect = getattr(resp, "is_redirect", False)
        status = getattr(resp, "status_code", 200)
        if (is_redirect or status in (301, 302, 303, 307, 308)) and hasattr(resp, "headers") and "Location" in resp.headers:
            location = resp.headers["Location"]
            current_url = urllib.parse.urljoin(current_url, location)
            if hasattr(resp, "close"):
                resp.close()
            continue
        return resp
    if hasattr(resp, "close"):
        resp.close()
    raise ValueError(f"Too many redirects ({max_redirects}) for URL: {url}")


def _is_safe_response_target(response: Any) -> bool:
    from .extractor import _is_safe_public_url
    target_url = getattr(response, "url", None)
    if isinstance(target_url, str) and not _is_safe_public_url(target_url):
        return False
    history = getattr(response, "history", None)
    if isinstance(history, (list, tuple)):
        for item in history:
            item_url = getattr(item, "url", None)
            if isinstance(item_url, str) and not _is_safe_public_url(item_url):
                return False
    return True


def query_archive_org_collections(
    video_id: str,
    metadata: ArchivalMetadata,
    report: Optional[Callable[[float, str], None]] = None,
    session: Optional[Any] = None,
) -> Optional[ArchivalStreamResult]:
    """
    Search Internet Archive (archive.org) collections (e.g. archiveteam_youtube, youtube-archive)
    for raw media files (.mp4, .mkv, .webm, .m4a) preserved under the video ID.
    """
    if report:
        report(0.25, f"Searching Internet Archive collections for '{video_id}'...")

    search_query = (
        f'identifier:(*{video_id}*) OR title:("{video_id}") OR description:("{video_id}") '
        f'OR external-identifier:("urn:youtube:{video_id}")'
    )
    search_url = (
        f"https://archive.org/advancedsearch.php?"
        f"q={urllib.parse.quote(search_query)}&fl[]=identifier,title,mediatype,collection&rows=10&output=json"
    )

    client, owns_client = _http_client(session)
    try:
        resp = client.get(search_url, headers=ARCHIVE_HEADERS, timeout=ARCHIVE_TIMEOUT)
        try:
            if resp.status_code != 200:
                return None
            data = resp.json()
        finally:
            close_fn = getattr(resp, "close", None)
            if callable(close_fn):
                close_fn()
        docs = data.get("response", {}).get("docs", [])
        if not docs:
            return None

        for doc in docs:
            item_id = doc.get("identifier")
            if not item_id:
                continue

            # Query files metadata for this item
            meta_url = f"https://archive.org/metadata/{urllib.parse.quote(item_id)}/files"
            m_resp = client.get(meta_url, headers=ARCHIVE_HEADERS, timeout=ARCHIVE_TIMEOUT)
            try:
                if m_resp.status_code != 200:
                    continue
                files_data = m_resp.json()
            finally:
                close_m = getattr(m_resp, "close", None)
                if callable(close_m):
                    close_m()
            file_list = files_data.get("result", [])
            if not file_list:
                continue

            # Find matching video/audio files
            media_files = []
            for f in file_list:
                fname = f.get("name", "")
                fext = fname.rsplit(".", 1)[-1].lower() if "." in fname else ""
                if fext in ("mp4", "mkv", "webm", "m4a", "opus", "mp3"):
                    fsize = int(f.get("size") or 0)
                    media_files.append((fname, fext, fsize))

            if not media_files:
                continue

            # Prefer file explicitly matching video_id, then largest file
            matching_files = [mf for mf in media_files if video_id in mf[0]]
            chosen_file = (
                max(matching_files, key=lambda x: x[2])
                if matching_files
                else max(media_files, key=lambda x: x[2])
            )

            fname, fext, fsize = chosen_file
            stream_url = f"https://archive.org/download/{urllib.parse.quote(item_id)}/{urllib.parse.quote(fname)}"

            # Verify accessibility
            head_resp = _safe_request("HEAD", stream_url, headers=ARCHIVE_HEADERS, timeout=ARCHIVE_TIMEOUT, session=client)
            try:
                if head_resp.status_code in (200, 206, 302):
                    if not _is_safe_response_target(head_resp):
                        return None
                    resolved_title = (
                        metadata.title
                        or doc.get("title")
                        or f"Archived YouTube Video ({video_id})"
                    )
                    collection_val = doc.get("collection")
                    if isinstance(collection_val, list):
                        resolved_collection = str(collection_val[0]) if collection_val else ""
                    else:
                        resolved_collection = str(collection_val or "")
                    resolved_uploader = (
                        metadata.uploader
                        or resolved_collection
                        or "Internet Archive"
                    )
                    return ArchivalStreamResult(
                        found=True,
                        source_name="Internet Archive",
                        stream_url=stream_url,
                        title=resolved_title,
                        uploader=resolved_uploader,
                        description=metadata.description or f"Recovered from Internet Archive item {item_id}",
                        ext=fext,
                        duration=metadata.duration,
                        thumbnail_url=metadata.thumbnail_url,
                        is_direct_media=True,
                        item_identifier=item_id,
                    )
            finally:
                if hasattr(head_resp, "close"):
                    head_resp.close()
    except Exception as exc:
        logger.debug(f"Archive.org search error: {exc}")
    finally:
        if owns_client:
            close_c = getattr(client, "close", None)
            if callable(close_c):
                close_c()

    return None


def query_ghostarchive(
    video_id: str,
    metadata: ArchivalMetadata,
    report: Optional[Callable[[float, str], None]] = None,
    session: Optional[Any] = None,
) -> Optional[ArchivalStreamResult]:
    """
    Search Ghostarchive (ghostarchive.org) for preserved YouTube video streams.
    """
    if report:
        report(0.32, "Searching Ghostarchive varchive index...")

    url = f"https://ghostarchive.org/varchive/{video_id}"
    client, owns_client = _http_client(session)
    try:
        resp = client.get(url, headers=ARCHIVE_HEADERS, timeout=ARCHIVE_TIMEOUT)
        try:
            if resp.status_code != 200:
                return None
            html = resp.text
        finally:
            close_fn = getattr(resp, "close", None)
            if callable(close_fn):
                close_fn()

        # Look for video src or download link
        m_video = (
            re.search(r'<video[^>]+src="([^"]+)"', html)
            or re.search(r'<source[^>]+src="([^"]+)"', html)
            or re.search(r'<a[^>]+href="([^"]+\.mp4)"[^>]*download', html)
        )
        if not m_video:
            return None

        video_href = m_video.group(1)
        if video_href.startswith("/"):
            stream_url = f"https://ghostarchive.org{video_href}"
        else:
            stream_url = video_href

        from .extractor import _is_safe_public_url
        if not _is_safe_public_url(stream_url):
            return None

        # Verify accessibility
        try:
            head_resp = _safe_request("HEAD", stream_url, headers=ARCHIVE_HEADERS, timeout=ARCHIVE_TIMEOUT, session=client)
            try:
                if head_resp.status_code in (200, 206, 302):
                    if not _is_safe_response_target(head_resp):
                        return None
                    return ArchivalStreamResult(
                        found=True,
                        source_name="Ghostarchive",
                        stream_url=stream_url,
                        title=metadata.title or f"Ghostarchive Video ({video_id})",
                        uploader=metadata.uploader or "Ghostarchive Vault",
                        description=metadata.description or "Recovered from Ghostarchive preservation index.",
                        ext="mp4",
                        duration=metadata.duration,
                        thumbnail_url=metadata.thumbnail_url,
                        is_direct_media=True,
                    )
            finally:
                if hasattr(head_resp, "close"):
                    head_resp.close()
        except Exception as head_err:
            logger.debug(f"Ghostarchive stream HEAD probe failed: {head_err}")
    except Exception as exc:
        logger.debug(f"Ghostarchive query error: {exc}")
    finally:
        if owns_client:
            close_c = getattr(client, "close", None)
            if callable(close_c):
                close_c()

    return None


def query_wayback_machine_stream(
    video_id: str,
    metadata: ArchivalMetadata,
    report: Optional[Callable[[float, str], None]] = None,
    session: Optional[Any] = None,
) -> Optional[ArchivalStreamResult]:
    """
    Probe Wayback Machine CDX API for direct googlevideo playback streams or archived watch captures.
    """
    if report:
        report(0.38, "Searching Wayback Machine for direct playback streams...")

    # 1. Search for archived googlevideo playback streams
    cdx_googlevideo_url = (
        f"https://web.archive.org/cdx/search/cdx?"
        f"url=*.googlevideo.com/videoplayback*&filter=original:.*{video_id}.*&fl=timestamp,original,statuscode&filter=statuscode:200&limit=3&output=json"
    )
    client, owns_client = _http_client(session)
    try:
        resp = client.get(cdx_googlevideo_url, headers=ARCHIVE_HEADERS, timeout=ARCHIVE_TIMEOUT)
        try:
            if resp.status_code != 200:
                return None
            rows = resp.json()
        finally:
            close_fn = getattr(resp, "close", None)
            if callable(close_fn):
                close_fn()
        if len(rows) > 1:
            latest = rows[-1]
            ts, orig_url = latest[0], latest[1]
            stream_url = f"https://web.archive.org/web/{ts}id_/{orig_url}"
            try:
                head_resp = _safe_request("HEAD", stream_url, headers=ARCHIVE_HEADERS, timeout=ARCHIVE_TIMEOUT, session=client)
                try:
                    if head_resp.status_code in (200, 206, 302):
                        if not _is_safe_response_target(head_resp):
                            return None
                        return ArchivalStreamResult(
                            found=True,
                            source_name="Wayback Machine Playback",
                            stream_url=stream_url,
                            title=metadata.title or f"Archived Playback ({video_id})",
                            uploader=metadata.uploader or "Wayback Machine",
                            description=metadata.description or "Recovered via Wayback Machine googlevideo playback snapshot.",
                            ext="mp4",
                            duration=metadata.duration,
                            thumbnail_url=metadata.thumbnail_url,
                            is_direct_media=True,
                        )
                finally:
                    if hasattr(head_resp, "close"):
                        head_resp.close()
            except Exception as head_err:
                logger.debug(f"Wayback stream HEAD probe failed: {head_err}")
    except Exception as exc:
        logger.debug(f"Wayback googlevideo CDX error: {exc}")
    finally:
        if owns_client:
            close_c = getattr(client, "close", None)
            if callable(close_c):
                close_c()

    return None


def probe_archival_vaults(
    source: str,
    report: Optional[Callable[[float, str], None]] = None,
    parallel: bool = True,
) -> Optional[ArchivalStreamResult]:
    """
    Main entry point for Archival Recovery.
    Given a URL or ID, systematically discovers historical metadata and attempts
    to locate preserved video streams across Internet Archive, Ghostarchive, and Wayback Machine.
    Supports high-speed concurrent multi-vault probing (parallel=True) or sequential ladder (parallel=False).
    """
    video_id = extract_youtube_id(source)
    if not video_id:
        return None

    hit, cached_val = _get_cached_archival_result(video_id)
    if hit:
        return cached_val

    disk_entry = _load_from_disk_cache(video_id)
    if disk_entry is not None:
        is_cached, cached_res = disk_entry
        if is_cached:
            _set_cached_archival_result(video_id, cached_res)
            return cached_res

    _report_progress(report, 0.16, f"Initiating Archival Recovery Protocol for '{video_id}'...", force=True)

    if parallel:
        return _probe_archival_vaults_concurrent(video_id, report=report)
    return _probe_archival_vaults_sequential(video_id, report=report)


def _probe_archival_vaults_concurrent(
    video_id: str,
    report: Optional[Callable[[float, str], None]] = None,
) -> Optional[ArchivalStreamResult]:
    """Execute metadata discovery and stream vault probing concurrently with early exit."""
    metadata_placeholder = ArchivalMetadata(video_id=video_id)
    timeout = ARCHIVE_TIMEOUT + 0.5
    deadline = time.monotonic() + timeout
    executor = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="jc_archival")
    fut_meta = executor.submit(lookup_historical_metadata, video_id, None)
    fut_ia = executor.submit(query_archive_org_collections, video_id, metadata_placeholder, None)
    fut_ga = executor.submit(query_ghostarchive, video_id, metadata_placeholder, None)
    fut_wb = executor.submit(query_wayback_machine_stream, video_id, metadata_placeholder, None)
    stream_futures = (fut_ia, fut_ga, fut_wb)
    pending: set[concurrent.futures.Future] = {fut_meta, *stream_futures}
    grace_deadline: Optional[float] = None
    try:
        while pending:
            now = time.monotonic()
            active_deadline = min(deadline, grace_deadline) if grace_deadline is not None else deadline
            remaining = active_deadline - now
            if remaining <= 0:
                break
            done, pending = concurrent.futures.wait(
                pending,
                timeout=remaining,
                return_when=concurrent.futures.FIRST_COMPLETED,
            )
            if not done:
                break
            found_ia = False
            if fut_ia.done() and not fut_ia.cancelled():
                try:
                    ia_candidate = fut_ia.result()
                    found_ia = bool(ia_candidate and ia_candidate.found)
                except Exception:
                    pass
            if found_ia and fut_meta.done():
                break
            found_stream = found_ia
            if not found_stream:
                for sf in stream_futures:
                    if sf.done() and not sf.cancelled():
                        try:
                            res = sf.result()
                            if res and res.found:
                                found_stream = True
                                break
                        except Exception:
                            pass
            if found_stream and grace_deadline is None:
                grace_deadline = min(deadline, time.monotonic() + 0.25)
    finally:
        executor.shutdown(wait=False, cancel_futures=True)

    def _safe_result(fut, default=None):
        if not fut.done() or fut.cancelled():
            return default
        try:
            return fut.result()
        except Exception:
            return default

    metadata = _safe_result(fut_meta, metadata_placeholder) or metadata_placeholder
    ia_res = _safe_result(fut_ia, None)
    ga_res = _safe_result(fut_ga, None)
    wb_res = _safe_result(fut_wb, None)

    chosen = None
    if ia_res and ia_res.found:
        chosen = ia_res
    elif ga_res and ga_res.found:
        chosen = ga_res
    elif wb_res and wb_res.found:
        chosen = wb_res

    if chosen:
        if metadata.title and (not chosen.title or chosen.title.startswith("Archived") or chosen.title.startswith("Ghostarchive")):
            chosen.title = metadata.title
        if metadata.uploader and (not chosen.uploader or chosen.uploader in ("Ghostarchive Vault", "Wayback Machine", "Internet Archive")):
            chosen.uploader = metadata.uploader
        if metadata.description and not chosen.description:
            chosen.description = metadata.description
        if metadata.duration and not chosen.duration:
            chosen.duration = metadata.duration

        _report_progress(report, 0.40, f"Found preserved media in {chosen.source_name}!", force=True)
        _set_cached_archival_result(video_id, chosen)
        _save_to_disk_cache(video_id, chosen)
        return chosen

    meta_info = f"'{metadata.title}'" if metadata.title else f"ID {video_id}"
    _report_progress(
        report,
        0.45,
        f"Archival search complete: no preserved video streams found across public archives for {meta_info}.",
        force=True,
    )
    _set_cached_archival_result(video_id, None)
    _save_to_disk_cache(video_id, None)
    return None


def _probe_archival_vaults_sequential(
    video_id: str,
    report: Optional[Callable[[float, str], None]] = None,
) -> Optional[ArchivalStreamResult]:
    """Sequential discovery ladder (Archive.org -> Ghostarchive -> Wayback Machine)."""
    # Phase 1: Metadata Fingerprinting
    metadata = lookup_historical_metadata(video_id, report=report)
    if metadata.title:
        _report_progress(
            report,
            0.22,
            f"Identified original metadata via {metadata.source_service}: '{metadata.title}'"
            + (f" by {metadata.uploader}" if metadata.uploader else ""),
            force=True,
        )

    # Phase 2: Direct Media Stream Recovery
    res = query_archive_org_collections(video_id, metadata, report=report)
    if res and res.found:
        _report_progress(report, 0.40, f"Found preserved media in Internet Archive item '{res.item_identifier}'!", force=True)
        _set_cached_archival_result(video_id, res)
        _save_to_disk_cache(video_id, res)
        return res

    res = query_ghostarchive(video_id, metadata, report=report)
    if res and res.found:
        _report_progress(report, 0.40, "Found preserved media in Ghostarchive vault!", force=True)
        _set_cached_archival_result(video_id, res)
        _save_to_disk_cache(video_id, res)
        return res

    res = query_wayback_machine_stream(video_id, metadata, report=report)
    if res and res.found:
        _report_progress(report, 0.40, f"Found capture in {res.source_name}!", force=True)
        _set_cached_archival_result(video_id, res)
        _save_to_disk_cache(video_id, res)
        return res

    meta_info = f"'{metadata.title}'" if metadata.title else f"ID {video_id}"
    _report_progress(
        report,
        0.45,
        f"Archival search complete: no preserved video streams found across public archives for {meta_info}.",
        force=True,
    )

    _set_cached_archival_result(video_id, None)
    _save_to_disk_cache(video_id, None)
    return None


def download_archival_stream(
    stream_result: ArchivalStreamResult,
    output_dir: str,
    abort_event: Optional[Any] = None,
    progress_callback: Optional[Callable[[float, str], None]] = None,
) -> Dict[str, Any]:
    """
    Download a discovered archival stream file and construct a valid JaneConverter stream dictionary.
    """
    from .converter import probe_media_streams

    os.makedirs(output_dir, exist_ok=True)
    ext = (stream_result.ext or "mp4").lstrip(".")
    safe_id = re.sub(r"[^a-zA-Z0-9_-]", "_", stream_result.item_identifier or "archived_media").strip("._") or "archived_media"
    dest_filename = f"{safe_id}.{ext}"
    dest_path = os.path.join(output_dir, dest_filename)

    if progress_callback:
        progress_callback(0.45, f"Downloading recovered stream from {stream_result.source_name}...")

    from .extractor import _is_safe_public_url
    from .constants import SAFE_FFMPEG_PROTOCOLS
    if not _is_safe_public_url(stream_result.stream_url):
        raise ValueError("Archival stream URL failed public safety verification.")

    if stream_result.is_direct_media:
        resp = _safe_request("GET", stream_result.stream_url, headers=ARCHIVE_HEADERS, stream=True, timeout=30)
        try:
            if not _is_safe_response_target(resp):
                raise ValueError("Archival stream URL redirected to an unsafe target.")
            if resp.status_code not in (200, 206):
                raise RuntimeError(f"Failed to download archival stream from {stream_result.source_name} (HTTP {resp.status_code})")

            try:
                total_len = int(resp.headers.get("content-length") or 0)
            except (ValueError, TypeError):
                total_len = 0
            downloaded = 0
            try:
                with open(dest_path, "wb") as f:
                    for chunk in resp.iter_content(chunk_size=128 * 1024):
                        if abort_event and abort_event.is_set():
                            raise KeyboardInterrupt("Archival stream download aborted by user.")
                        if chunk:
                            f.write(chunk)
                            downloaded += len(chunk)
                            if downloaded > 2 * 1024 * 1024 * 1024:
                                raise RuntimeError("Archival media stream exceeds the 2 GB limit.")
                            if total_len > 0 and progress_callback:
                                pct = 0.45 + (downloaded / total_len) * 0.30
                                progress_callback(
                                    pct,
                                    f"Downloading {stream_result.source_name} media: {downloaded // 1024} KB / {total_len // 1024} KB"
                                )
            except BaseException:
                if os.path.exists(dest_path):
                    try:
                        os.remove(dest_path)
                    except OSError:
                        pass
                raise
        finally:
            if hasattr(resp, "close"):
                resp.close()
    else:
        import yt_dlp
        ydl_opts = {
            "outtmpl": os.path.join(output_dir, "%(title)s.%(ext)s"),
            "quiet": True,
            "no_warnings": True,
            "external_downloader_args": {"ffmpeg_i": ["-protocol_whitelist", SAFE_FFMPEG_PROTOCOLS]},
            "postprocessor_args": {"ffmpeg": ["-protocol_whitelist", SAFE_FFMPEG_PROTOCOLS]},
        }
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            ydl.download([stream_result.stream_url])
        downloaded_files = [
            os.path.join(output_dir, f)
            for f in os.listdir(output_dir)
            if os.path.isfile(os.path.join(output_dir, f))
        ]
        if not downloaded_files:
            raise RuntimeError("Could not retrieve media file from Wayback snapshot.")
        dest_path = max(downloaded_files, key=os.path.getmtime)

    if progress_callback:
        progress_callback(0.75, "Archival stream download complete. Preparing conversion...")

    probe = probe_media_streams(dest_path)
    duration = stream_result.duration
    width = None
    height = None
    vcodec = ""
    acodec = ""

    if probe:
        fmt = probe.get("format", {})
        if not duration and fmt.get("duration"):
            try:
                duration = float(fmt["duration"])
            except (ValueError, TypeError):
                pass
        for s in probe.get("streams", []):
            codec_type = s.get("codec_type")
            if codec_type == "video" and not vcodec:
                vcodec = s.get("codec_name", "")
                width = s.get("width")
                height = s.get("height")
            elif codec_type == "audio" and not acodec:
                acodec = s.get("codec_name", "")

    thumb_path = None
    if stream_result.thumbnail_url:
        try:
            from .extractor import download_and_convert_thumbnail
            t_path = os.path.join(output_dir, "archived_cover.jpg")
            thumb_path = download_and_convert_thumbnail(stream_result.thumbnail_url, t_path)
        except Exception:
            pass

    return {
        "media_path": dest_path,
        "title": stream_result.title,
        "artist": stream_result.uploader,
        "album": f"Archived from {stream_result.source_name}",
        "year": "",
        "description": stream_result.description,
        "tags": ["archived", stream_result.source_name.lower().replace(" ", "-")],
        "categories": ["Archival"],
        "webpage_url": stream_result.stream_url,
        "thumbnail_url": stream_result.thumbnail_url or "",
        "thumbnail_path": thumb_path,
        "duration": duration or 0,
        "source_format": ext,
        "source_format_id": "archival",
        "source_width": width,
        "source_height": height,
        "source_video_codec": vcodec,
        "source_audio_codec": acodec,
        "source_type": "archival",
        "is_local": False,
        "recovered_from_archive": True,
        "archive_source": stream_result.source_name,
    }

