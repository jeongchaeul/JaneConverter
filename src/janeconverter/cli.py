"""
Main Pipeline Runner and CLI Driver for JaneConverter
Orchestrates stream fetching, Spotify/Apple Music catalog resolution, and FFmpeg transcode.
"""

import os
import sys
import re
import uuid
import shutil
import json
import hashlib
import argparse
import importlib
import time
import threading
from collections import deque
from typing import TYPE_CHECKING, Optional, Dict, Any, Callable

if TYPE_CHECKING:
    from .extractor import (
        download_and_convert_thumbnail,
        fetch_media_stream,
        fetch_playlist_entries,
        identify_source_type,
        is_ephemeral_story_url,
        is_playlist_url,
        is_url,
        resolve_entry_thumbnail,
        sanitize_filename,
    )
    from .catalog import format_duration
    from .converter import convert_media, get_best_hardware_encoder
    from .updater import (
        apply_engine_update,
        check_for_engine_updates,
        check_for_ffmpeg_updates,
        check_for_repo_updates,
    )
    from .facebook_capture import (
        download_facebook_photo_manifest,
        fetch_facebook_manifest,
        is_facebook_post_url,
    )
    from .social_photo_capture import (
        MEDIA_HOSTS as SOCIAL_PHOTO_MEDIA_HOSTS,
        download_social_photo_manifest,
        fetch_instagram_manifest,
        fetch_pinterest_collection_manifest,
        fetch_twitter_manifest,
        is_instagram_post_url,
        is_pinterest_collection_url,
        is_pinterest_pin_url,
        is_twitter_post_url,
    )

for _stream in (sys.stdin, sys.stdout, sys.stderr):
    if _stream is None or not hasattr(_stream, "reconfigure"):
        continue
    try:
        if _stream is sys.stdin:
            _stream.reconfigure(encoding="utf-8")
        else:
            _stream.reconfigure(encoding="utf-8", errors="replace")
    except (OSError, ValueError):
        pass

from .session_pacer import pace_request
from .constants import (
    HARDWARE_VIDEO_FORMATS,
    SUPPORTED_AUDIO_FORMATS,
    SUPPORTED_IMAGE_FORMATS,
    SUPPORTED_VIDEO_FORMATS,
    SUPPORTED_VIDEO_CODECS,
    SUPPORTED_COLOR_DEPTHS,
    SUPPORTED_HDR_MODES,
    SUPPORTED_AUDIO_CHANNELS,
    SUPPORTED_SUBTITLE_MODES,
    SUPPORTED_SUBTITLE_FORMATS,
    SUPPORTED_ROTATIONS,
    SUPPORTED_DEINTERLACE_MODES,
    SUPPORTED_WATERMARK_POSITIONS,
    SUPPORTED_SAMPLE_RATES,
    VIDEO_CODEC_CONTAINERS,
    sanitize_time_offset,
    parse_time_offset_seconds,
)
from .version import __version__
from .paths import DEFAULT_CONVERTED_DIR, DEFAULT_TEMP_DIR, clean_windows_path, initialize_app_data
from .auth import normalize_browser_session
from .browser_session_fallback import BrowserSessionError
from .extraction_recovery import classify_extraction, ExtractionCategory, humanize_extraction_error

# Heavy extractor, catalog, converter, updater, and social-capture modules are
# imported lazily so utility commands and local-only conversions avoid loading
# requests, Pillow, sqlite patches, and yt-dlp when they are not needed.
_LAZY_EXPORTS: Dict[str, tuple[str, str]] = {
    "is_url": (".extractor", "is_url"),
    "sanitize_filename": (".extractor", "sanitize_filename"),
    "fetch_media_stream": (".extractor", "fetch_media_stream"),
    "is_playlist_url": (".extractor", "is_playlist_url"),
    "fetch_playlist_entries": (".extractor", "fetch_playlist_entries"),
    "download_and_convert_thumbnail": (".extractor", "download_and_convert_thumbnail"),
    "format_duration": (".catalog", "format_duration"),
    "resolve_entry_thumbnail": (".extractor", "resolve_entry_thumbnail"),
    "identify_source_type": (".extractor", "identify_source_type"),
    "is_ephemeral_story_url": (".extractor", "is_ephemeral_story_url"),
    "convert_media": (".converter", "convert_media"),
    "get_best_hardware_encoder": (".converter", "get_best_hardware_encoder"),
    "apply_engine_update": (".updater", "apply_engine_update"),
    "check_for_engine_updates": (".updater", "check_for_engine_updates"),
    "check_for_ffmpeg_updates": (".updater", "check_for_ffmpeg_updates"),
    "check_for_repo_updates": (".updater", "check_for_repo_updates"),
    "download_facebook_photo_manifest": (".facebook_capture", "download_facebook_photo_manifest"),
    "is_facebook_post_url": (".facebook_capture", "is_facebook_post_url"),
    "fetch_facebook_manifest": (".facebook_capture", "fetch_facebook_manifest"),
    "SOCIAL_PHOTO_MEDIA_HOSTS": (".social_photo_capture", "MEDIA_HOSTS"),
    "download_social_photo_manifest": (".social_photo_capture", "download_social_photo_manifest"),
    "is_pinterest_collection_url": (".social_photo_capture", "is_pinterest_collection_url"),
    "is_pinterest_pin_url": (".social_photo_capture", "is_pinterest_pin_url"),
    "fetch_pinterest_collection_manifest": (".social_photo_capture", "fetch_pinterest_collection_manifest"),
    "is_instagram_post_url": (".social_photo_capture", "is_instagram_post_url"),
    "fetch_instagram_manifest": (".social_photo_capture", "fetch_instagram_manifest"),
    "is_twitter_post_url": (".social_photo_capture", "is_twitter_post_url"),
    "fetch_twitter_manifest": (".social_photo_capture", "fetch_twitter_manifest"),
    "get_hardware_snapshot": (".hardware_snapshot", "get_hardware_snapshot"),
}


def _load_lazy_names(*names: str) -> None:
    """Populate module globals for lazily imported names without overwriting test patches."""
    for name in names:
        if name in globals():
            continue
        module_name, attr_name = _LAZY_EXPORTS[name]
        module = importlib.import_module(module_name, __package__)
        globals()[name] = getattr(module, attr_name)


def _load_runtime_dependencies() -> None:
    _load_lazy_names(*_LAZY_EXPORTS)


def __getattr__(name: str) -> Any:
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = target
    module = importlib.import_module(module_name, __package__)
    value = getattr(module, attr_name)
    globals()[name] = value
    return value

MIN_FREE_DISK_BYTES = 256 * 1024 * 1024  # keep a reasonable minimum without rejecting small conversions


def media_library_folder(
    output_dir: str,
    target_format: str,
    source_type: str,
    content_category: Optional[str] = None,
) -> str:
    """Return the organized library folder for a converted item."""
    output_dir = clean_windows_path(output_dir)
    normalized_format = target_format.lower().strip(".")
    category = str(content_category or "").strip().lower()
    if category == "audio":
        media_kind = "Audio"
    elif category == "music" or normalized_format in SUPPORTED_AUDIO_FORMATS:
        media_kind = "Music"
    elif category in ("image", "images") or normalized_format in SUPPORTED_IMAGE_FORMATS:
        media_kind = "Images"
    else:
        media_kind = "Videos"
    if category in ("miscellaneous", "misc"):
        misc_kind = "Audio" if media_kind in ("Music", "Audio") else "Images" if media_kind == "Images" else "Videos"
        return os.path.join(output_dir, "Miscellaneous", misc_kind)
    source_labels = {
        "spotify": "Spotify",
        "apple_music": "Apple Music",
        "youtube": "YouTube",
        "soundcloud": "SoundCloud",
        "tiktok": "TikTok",
        "twitter": "Twitter",
        "instagram": "Instagram",
        "facebook": "Facebook",
        "reddit": "Reddit",
        "tumblr": "Tumblr",
        "pinterest": "Pinterest",
        "twitch": "Twitch",
        "local": "Local Files",
        "local_file": "Local Files",
        "generic_url": "Other Sources",
    }
    source_key = str(source_type or "other").lower().strip()
    source_label = source_labels.get(source_key, "Other Sources")
    return os.path.join(output_dir, media_kind, source_label)


def _unique_directory_path(parent: str, name: str) -> str:
    """Return a new directory path without merging two exports with the same title."""
    candidate = os.path.join(parent, name)
    if not os.path.exists(candidate):
        return candidate
    index = 2
    while True:
        candidate = os.path.join(parent, f"{name} ({index})")
        if not os.path.exists(candidate):
            return candidate
        index += 1


def _metadata_folder(parent: str, source: str, title: str) -> str:
    """Give each single export an isolated metadata directory."""
    _load_lazy_names("sanitize_filename")
    token = hashlib.sha256(f"{source}\0{title}".encode("utf-8", errors="replace")).hexdigest()[:10]
    return os.path.join(parent, "metadata", f"{sanitize_filename(title, max_length=60)}_{token}")


def strip_playlist_track_prefix(raw_title: str) -> str:
    """Cleans preexisting numeric track prefixes (e.g. '01. Title', '1 - Title', '01_Title').

    Requires an explicit delimiter (dot, hyphen, dash, underscore, colon, paren/bracket)
    so legitimate song titles starting with numbers (e.g. '3 am', '24 hours', '7 rings')
    are never stripped of their numbers.
    """
    _load_lazy_names("sanitize_filename")
    sanitized = sanitize_filename(raw_title)
    if not sanitized:
        return "media_file"
    cleaned = re.sub(r'^(?:\[\d{1,4}\]|\(\d{1,4}\)|\d{1,4}\s*[\.\-–—_:|)])\s*', '', sanitized).strip()
    return cleaned if cleaned else sanitized


def playlist_source_type(selected_entries: list) -> str:
    """Infer the source platform for a playlist batch from its first item."""
    _load_lazy_names("identify_source_type")
    for entry in selected_entries:
        source = entry.get("url", "") if isinstance(entry, dict) else ""
        if source:
            return identify_source_type(source)
    return "other"

def ensure_free_disk_space(path: str, min_free_bytes: int = MIN_FREE_DISK_BYTES,
                           estimated_bytes: int = 0):
    """Raises RuntimeError if the drive holding `path` has less than the required free space."""
    required = max(min_free_bytes, int(estimated_bytes or 0) * 2)
    try:
        usage = shutil.disk_usage(path)
    except Exception:
        return  # Un probing-able path; let downstream operations surface real errors
    if usage.free < required:
        free_gb = usage.free / (1024 ** 3)
        raise RuntimeError(
            f"Not enough disk space at '{os.path.abspath(path)}' "
            f"({free_gb:.1f} GB free; about {required / (1024 ** 3):.1f} GB is recommended). "
            "Free up space and try again."
        )

def write_credits_file(output_path: str, meta: Dict[str, Any]) -> str:
    """
    Writes a formatted, human-readable credits and metadata file.
    """
    _load_lazy_names("format_duration")
    title = meta.get("title", "Unknown Title")
    artist = meta.get("artist", "Unknown Artist")
    album = meta.get("album", "")
    track = meta.get("track", "")
    year = meta.get("year", "")
    source_url = meta.get("source_url", "") or meta.get("webpage_url", "")
    platform = meta.get("platform", "") or meta.get("source_type", "")
    dur_val = meta.get("duration", 0)
    dur_str = meta.get("duration_str", "") or (format_duration(dur_val) if dur_val else "")
    description = meta.get("description", "").strip()
    tags = meta.get("tags", [])
    categories = meta.get("categories", [])

    lines = [
        "=" * 80,
        "JANECONVERTER - MEDIA CREDITS & METADATA",
        "=" * 80,
        f"Title:        {title}",
        f"Artist:       {artist}",
    ]
    if album:
        lines.append(f"Album:        {album}")
    if track:
        lines.append(f"Track:        {track}")
    if year:
        lines.append(f"Release Date: {year}")
    if dur_str:
        lines.append(f"Duration:     {dur_str}")
    if platform:
        lines.append(f"Platform:     {platform.replace('_', ' ').title()}")
    if source_url:
        lines.append(f"Source URL:   {source_url}")
    if meta.get("requested_catalog_url"):
        lines.append(f"Requested catalog: {meta['requested_catalog_url']}")
        lines.append(f"Matched public recording: {meta.get('webpage_url', '')}")
        lines.append(f"Source title: {meta.get('matched_source_title', '')}")
        lines.append("Match evidence: title, artist, version and available duration; audio identity is not fingerprint-verified.")

    if description:
        lines.extend([
            "",
            "-" * 80,
            "CREDITS & DESCRIPTION",
            "-" * 80,
            description
        ])

    if tags or categories:
        lines.extend([
            "",
            "-" * 80,
            "TAGS & CATEGORIES",
            "-" * 80
        ])
        if tags:
            tag_str = ", ".join(tags) if isinstance(tags, list) else str(tags)
            lines.append(f"Tags:       {tag_str}")
        if categories:
            cat_str = ", ".join(categories) if isinstance(categories, list) else str(categories)
            lines.append(f"Categories: {cat_str}")

    lines.extend([
        "=" * 80,
        ""
    ])

    content = "\n".join(lines)
    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        f.write(content)
    return output_path


def _warn_optional_output(label: str, error: Exception) -> None:
    print(f"[!] {label} could not be saved ({type(error).__name__}).")


def _print_available_updates(prefix: str = "Update") -> None:
    _load_lazy_names("check_for_engine_updates", "check_for_ffmpeg_updates")
    engine_info = check_for_engine_updates()
    if engine_info.get("has_update"):
        print(
            f"[{prefix}] Extractor engine update available: "
            f"v{engine_info.get('current_version')} -> v{engine_info.get('latest_version')}."
        )
    ffmpeg_info = check_for_ffmpeg_updates()
    if ffmpeg_info.get("has_update"):
        print(
            f"[{prefix}] FFmpeg transcoder update available: "
            f"v{ffmpeg_info.get('current_version')} -> v{ffmpeg_info.get('latest_version')}."
        )

def process_conversion(
    source: str,
    output_dir: Optional[str] = None,
    target_format: str = "mp3",
    bitrate: str = "320k",
    sample_rate: int = 48000,
    normalize_audio: bool = False,
    resolution: str = "original",
    use_nvenc: bool = True,
    use_gpu: Optional[bool] = None,
    save_cover_art: bool = True,
    save_metadata: bool = True,
    keep_temp: bool = False,
    check_updates: bool = False,
    abort_event: Optional[Any] = None,
    progress_callback: Optional[Callable[[float, str], None]] = None,
    content_category: Optional[str] = None,
    auth_browser: Optional[str] = None,
    browser_media_path: Optional[str] = None,
    facebook_photo_manifest: Optional[Dict[str, Any]] = None,
    social_photo_manifest: Optional[Dict[str, Any]] = None,
    facebook_refresh_candidates: Optional[Callable[[str], list[str]]] = None,
    allow_lossless_png_recovery: bool = False,
    start_time: Optional[str] = None,
    end_time: Optional[str] = None,
    reconstruct_frequency_loss: bool = False,
    allow_ephemeral_stories: bool = False,
    archival_fallback: bool = False,
    audio_bitrate: Optional[str] = None,
    video_codec: str = "auto",
    color_depth: str = "auto",
    hdr_mode: str = "auto",
    video_profile: Optional[str] = None,
    audio_tracks: str = "default",
    audio_channels: str = "preserve",
    subtitle_mode: str = "auto",
    subtitle_file: Optional[str] = None,
    crop: Optional[str] = None,
    rotate: str = "none",
    deinterlace: str = "off",
    watermark: Optional[str] = None,
    watermark_pos: str = "bottom-right",
    custom_vf: Optional[str] = None,
    custom_af: Optional[str] = None,
    image_lossless: bool = False,
    image_resize: Optional[str] = None,
    strip_metadata: bool = False,
    max_image_mp: float = 100.0,
    max_frames: int = 500,
) -> str:
    """
    Orchestrates downloading/extracting stream, embedding cover art, exporting credits,
    and transcoding into the desired format.
    """
    if abort_event and abort_event.is_set():
        raise KeyboardInterrupt("Conversion aborted by user.")

    _load_lazy_names("is_ephemeral_story_url")

    if is_ephemeral_story_url(source) and not allow_ephemeral_stories:
        raise RuntimeError(
            "Ephemeral story extraction is disabled by default. "
            "To convert Instagram or Facebook stories, you must acknowledge the Legal Disclaimer & Acceptable Use Policy "
            "in DISCLAIMER.md by enabling 'Ephemeral Stories Extraction' in Settings, or passing --allow-ephemeral-stories in the CLI."
        )

    if check_updates:
        _print_available_updates("Update")

    if not output_dir:
        output_dir = DEFAULT_CONVERTED_DIR
    output_dir = clean_windows_path(output_dir)
    os.makedirs(output_dir, exist_ok=True)
    os.makedirs(DEFAULT_TEMP_DIR, exist_ok=True)
    estimated_size = 0
    estimated_source = browser_media_path or source
    if os.path.isfile(estimated_source):
        try:
            estimated_size = os.path.getsize(estimated_source)
        except OSError:
            pass
    ensure_free_disk_space(output_dir, estimated_bytes=estimated_size)

    active_gpu = use_gpu if use_gpu is not None else use_nvenc

    last_report = [0.0, 0.0]

    def report(pct: float, msg: str):
        pct = max(last_report[1], max(0.0, min(1.0, float(pct))))
        now = time.monotonic()
        if pct >= 1.0 or now - last_report[0] >= 0.15 or int(pct * 100) != int(last_report[1] * 100):
            last_report[:] = [now, pct]
            if progress_callback:
                progress_callback(pct, msg)
            print(f"[{int(pct * 100)}%] {msg}", flush=True)

    target_format = target_format.lower().strip(".")
    is_audio_target = target_format in SUPPORTED_AUDIO_FORMATS or (
        target_format in ("source", "original") and str(content_category or "").lower() in ("audio", "music")
    )
    is_video_target = target_format in SUPPORTED_VIDEO_FORMATS or (
        target_format in ("source", "original") and str(content_category or "").lower() in ("video", "videos")
    )
    is_image_target = target_format in SUPPORTED_IMAGE_FORMATS
    skip_fb_photo_capture = is_video_target or target_format in SUPPORTED_AUDIO_FORMATS
    source_lower = str(source or "").lower()

    check_facebook = (
        facebook_photo_manifest is not None
        or "is_facebook_post_url" in globals()
        or "facebook" in source_lower
        or "fb.watch" in source_lower
    )
    if check_facebook:
        _load_lazy_names("is_facebook_post_url")
        if facebook_photo_manifest is None and is_facebook_post_url(source) and not skip_fb_photo_capture:
            _load_lazy_names("fetch_facebook_manifest")
            try:
                report(0.02, "Reading Facebook album / post...")
                fb_browser = auth_browser if auth_browser and auth_browser.lower() not in ("none", "disabled", "off", "false") else "guest"
                fb_manifest = fetch_facebook_manifest(
                    source,
                    browser=fb_browser,
                    progress_callback=report,
                    abort_event=abort_event,
                )
                if fb_manifest and fb_manifest.get("photos"):
                    facebook_photo_manifest = fb_manifest
            except Exception as fb_err:
                report(0.05, f"Facebook browser session bypassed ({type(fb_err).__name__}). Proceeding to standard stream extractor...")

        if facebook_photo_manifest is None and is_facebook_post_url(source) and is_image_target:
            raise RuntimeError(
                "Could not extract photos from this Facebook post or profile. "
                "If this content requires a logged-in account, enable browser session access in Settings."
            )

    if facebook_photo_manifest is not None:
        _load_lazy_names("download_facebook_photo_manifest")
        photo_format = target_format if is_image_target else None
        photo_folder = media_library_folder(output_dir, photo_format or "source", "facebook", "Images")
        album = download_facebook_photo_manifest(
            facebook_photo_manifest,
            photo_folder,
            progress_callback=report,
            abort_event=abort_event,
            target_format=photo_format,
            quality=bitrate if photo_format else "best",
            refresh_candidates=facebook_refresh_candidates,
        )
        report(1.0, f"Downloaded {'all ' if album['photo_count'] > 1 else ''}{album['photo_count']} public Facebook photo{'s' if album['photo_count'] != 1 else ''}.")
        print("\n" + "=" * 60)
        print(f"DONE! Exported: {album['folder_path']}")
        print("=" * 60)
        return album["folder_path"]

    if social_photo_manifest is None and (
        "is_pinterest_collection_url" in globals()
        or "is_pinterest_pin_url" in globals()
        or "pinterest" in source_lower
        or "pin.it" in source_lower
    ):
        _load_lazy_names("is_pinterest_collection_url", "is_pinterest_pin_url")
        if is_pinterest_collection_url(source) or is_pinterest_pin_url(source):
            _load_lazy_names("fetch_pinterest_collection_manifest")
            try:
                report(0.02, "Reading Pinterest media via browser session...")
                pin_manifest = fetch_pinterest_collection_manifest(
                    source,
                    browser=auth_browser,
                    progress_callback=report,
                )
                if pin_manifest and pin_manifest.get("media_kind") != "video":
                    social_photo_manifest = pin_manifest
            except Exception as pin_err:
                report(0.05, f"Pinterest direct API bypassed ({type(pin_err).__name__}). Proceeding to standard stream extractor...")

    if social_photo_manifest is None and (
        "is_instagram_post_url" in globals()
        or "instagram" in source_lower
        or "instagr.am" in source_lower
    ):
        _load_lazy_names("is_instagram_post_url")
        if is_instagram_post_url(source):
            _load_lazy_names("fetch_instagram_manifest")
            try:
                report(0.02, "Reading Instagram post via browser session API...")
                ig_manifest = fetch_instagram_manifest(
                    source,
                    browser=auth_browser,
                    progress_callback=report,
                )
                if ig_manifest and ig_manifest.get("photos"):
                    social_photo_manifest = ig_manifest
            except Exception as ig_err:
                report(0.05, f"Instagram direct API bypassed ({type(ig_err).__name__}). Proceeding to standard stream extractor...")

    if social_photo_manifest is None and (
        "is_twitter_post_url" in globals()
        or "twitter" in source_lower
        or "x.com" in source_lower
    ):
        _load_lazy_names("is_twitter_post_url")
        if is_twitter_post_url(source):
            _load_lazy_names("fetch_twitter_manifest")
            try:
                report(0.02, "Reading X/Twitter post metadata...")
                tw_manifest = fetch_twitter_manifest(
                    source,
                    browser=auth_browser,
                    progress_callback=report,
                )
                if tw_manifest and tw_manifest.get("photos"):
                    social_photo_manifest = tw_manifest
                elif tw_manifest and tw_manifest.get("media_kind") == "video":
                    report(0.05, "This X/Twitter post contains video. Proceeding to standard stream extractor...")
                    if tw_manifest.get("browser") and (not auth_browser or str(auth_browser).lower() in ("none", "auto", "default")):
                        auth_browser = tw_manifest["browser"]
            except Exception as tw_err:
                report(0.05, f"X/Twitter direct extraction bypassed ({type(tw_err).__name__}). Proceeding to standard stream extractor...")

    if social_photo_manifest is not None:
        _load_lazy_names("SOCIAL_PHOTO_MEDIA_HOSTS", "download_social_photo_manifest")
        platform = social_photo_manifest.get("platform")
        source_type = platform if platform in SOCIAL_PHOTO_MEDIA_HOSTS else "other"
        photo_format = target_format if is_image_target else None
        photo_folder = media_library_folder(output_dir, photo_format or "source", source_type, "Images")
        album = download_social_photo_manifest(
            social_photo_manifest,
            photo_folder,
            progress_callback=report,
            abort_event=abort_event,
            target_format=photo_format,
            quality=bitrate if photo_format else "best",
        )
        report(1.0, f"Downloaded all {album['photo_count']} {platform} photos.")
        print("\n" + "=" * 60)
        print(f"DONE! Exported: {album['folder_path']}")
        print("=" * 60)
        return album["folder_path"]

    job_id = uuid.uuid4().hex[:8]
    work_dir = os.path.join(DEFAULT_TEMP_DIR, f"job_{job_id}")
    os.makedirs(work_dir, exist_ok=True)

    _load_lazy_names("is_url", "sanitize_filename", "format_duration", "fetch_media_stream", "convert_media")
    if active_gpu and target_format in HARDWARE_VIDEO_FORMATS:
        _load_lazy_names("get_best_hardware_encoder")
        enc_info = get_best_hardware_encoder()
    else:
        enc_info = {"has_gpu": False}
    gpu_desc = f"{enc_info['short_name']} ({enc_info['encoder_label']})" if active_gpu and enc_info.get("has_gpu") else "CPU Multi-Core"

    print("=" * 60)
    print("[*] JANECONVERTER PIPELINE")
    print(f"Source: {'Online media' if is_url(source) else 'Local file'}")
    print(f"Target Format: {target_format.upper()}")
    print(f"Output Directory: {output_dir}")
    print(f"Hardware Acceleration: {active_gpu} [{gpu_desc}]")
    print(f"Cover Art: {save_cover_art} | Metadata: {save_metadata}")
    print("=" * 60)

    try:
        # Stage 1: Stream Extraction or File Ingestion
        report(0.05, "Analyzing source link and fetching media stream...")
        stream_info = fetch_media_stream(
            source=source,
            output_dir=work_dir,
            audio_only=is_audio_target,
            resolution=resolution,
            abort_event=abort_event,
            progress_callback=report,
            auth_browser=auth_browser,
            browser_media_path=browser_media_path,
            allow_ephemeral_stories=allow_ephemeral_stories,
            archival_fallback=archival_fallback,
            target_format=target_format,
            save_cover_art=save_cover_art,
        )

        multi_items = stream_info.get("multi_items")
        if isinstance(multi_items, list) and len(multi_items) > 1:
            collection_title = stream_info.get("collection_title") or stream_info.get("title") or "Media Collection"
            source_type = stream_info.get("source_type", "other")
            organized_output_dir = media_library_folder(
                output_dir, target_format, source_type, content_category
            )
            os.makedirs(organized_output_dir, exist_ok=True)
            safe_folder = sanitize_filename(collection_title, max_length=60) or "Media_Collection"
            collection_dir = _unique_directory_path(organized_output_dir, safe_folder)
            metadata_dir = os.path.join(collection_dir, "metadata")
            os.makedirs(collection_dir, exist_ok=True)
            if save_cover_art or save_metadata:
                os.makedirs(metadata_dir, exist_ok=True)

            total_items = len(multi_items)
            print(f"Playlist: {collection_title}", flush=True)
            print(f"Target Directory: {collection_dir}", flush=True)
            for idx, item in enumerate(multi_items, start=1):
                item_title = strip_playlist_track_prefix(item.get("title") or f"{collection_title} #{idx}")
                item_artist = item.get("artist") or ""
                item_thumb = item.get("thumbnail_url") or ""
                item_url = item.get("webpage_url") or source
                print(
                    f"[*] Track #{idx} Manifest: {item_title}\t{item_artist}\t{item_thumb}\t{item_url}",
                    flush=True,
                )

            collection_cover_dest = os.path.join(metadata_dir, "cover.jpg")
            converted_files: list[str] = []
            failed_items: list[Dict[str, Any]] = []
            last_item_error: Optional[Exception] = None

            for idx, item in enumerate(multi_items, start=1):
                if abort_event and abort_event.is_set():
                    raise KeyboardInterrupt("Conversion aborted by user.")

                item_title = strip_playlist_track_prefix(item.get("title") or f"{collection_title} #{idx}")
                item_artist = item.get("artist") or ""
                item_year = item.get("year") or ""
                item_desc = item.get("description") or ""
                item_cover = item.get("thumbnail_path")
                ordered_filename = f"{idx}. {sanitize_filename(item_title, max_length=80)}"

                if save_cover_art and item_cover and os.path.exists(item_cover):
                    track_jpg = os.path.join(metadata_dir, f"{ordered_filename}.jpg")
                    try:
                        shutil.copy2(item_cover, track_jpg)
                        print(f"[*] Track #{idx} Cover: {track_jpg}", flush=True)
                    except OSError as exc:
                        _warn_optional_output(f"Track #{idx} cover art", exc)
                    if not os.path.exists(collection_cover_dest):
                        try:
                            shutil.copy2(item_cover, collection_cover_dest)
                            print(f"[*] Playlist Cover Art: {collection_cover_dest}", flush=True)
                        except OSError as exc:
                            _warn_optional_output("Collection cover art", exc)

                if save_metadata:
                    track_credits = os.path.join(metadata_dir, f"{ordered_filename}_credits.txt")
                    try:
                        write_credits_file(track_credits, {
                            "title": item_title,
                            "artist": item_artist,
                            "album": collection_title,
                            "year": item_year,
                            "source_url": source,
                            "platform": item.get("platform") or source_type,
                            "duration": item.get("duration", 0),
                            "duration_str": format_duration(item.get("duration", 0)),
                            "description": item_desc,
                            "tags": item.get("tags", []),
                            "categories": item.get("categories", []),
                            "webpage_url": item.get("webpage_url") or source,
                        })
                    except (OSError, TypeError, ValueError) as exc:
                        _warn_optional_output(f"Track #{idx} credits", exc)

                item_metadata = {
                    "title": item_title,
                    "artist": item_artist,
                    "album": collection_title,
                    "track": str(idx),
                    "date": str(item_year) if item_year else "",
                    "comment": "Converted by JaneConverter",
                }

                def _make_item_progress(cur_idx: int, cur_title: str, done_so_far: int):
                    def _cb(sub_frac: float, sub_msg: str):
                        base = 0.70 + (0.29 * (done_so_far + max(0.0, min(1.0, float(sub_frac)))) / max(1, total_items))
                        detail = f" — {sub_msg}" if sub_msg else f" ({int(sub_frac * 100)}%)"
                        report(base, f"[{done_so_far}/{total_items}] #{cur_idx}: {cur_title}{detail}")
                    return _cb

                try:
                    item_result = convert_media(
                        input_path=item["media_path"],
                        output_dir=collection_dir,
                        output_filename=ordered_filename,
                        target_format=target_format,
                        bitrate=bitrate,
                        sample_rate=sample_rate,
                        normalize_audio=normalize_audio,
                        resolution=resolution,
                        use_nvenc=active_gpu,
                        use_gpu=active_gpu,
                        metadata=item_metadata,
                        cover_path=item_cover if save_cover_art else None,
                        abort_event=abort_event,
                        progress_callback=_make_item_progress(idx, item_title, len(converted_files)),
                        allow_lossless_png_recovery=allow_lossless_png_recovery,
                        start_time=start_time,
                        end_time=end_time,
                        reconstruct_frequency_loss=reconstruct_frequency_loss,
                        expected_category=content_category,
                        audio_bitrate=audio_bitrate,
                        source_duration=item.get("duration"),
                        video_codec=video_codec,
                        color_depth=color_depth,
                        hdr_mode=hdr_mode,
                        video_profile=video_profile,
                        audio_tracks=audio_tracks,
                        audio_channels=audio_channels,
                        subtitle_mode=subtitle_mode,
                        subtitle_file=subtitle_file,
                        crop=crop,
                        rotate=rotate,
                        deinterlace=deinterlace,
                        watermark=watermark,
                        watermark_pos=watermark_pos,
                        custom_vf=custom_vf,
                        custom_af=custom_af,
                        image_lossless=image_lossless,
                        image_resize=image_resize,
                        strip_metadata=strip_metadata,
                        max_image_mp=max_image_mp,
                        max_frames=max_frames,
                    )
                    converted_files.append(item_result)
                    print(f"[+] Converted: {os.path.basename(item_result)}", flush=True)
                    done_frac = 0.70 + (0.29 * len(converted_files) / max(1, total_items))
                    report(done_frac, f"[{len(converted_files)}/{total_items}] Converted #{idx}: {item_title}")
                except KeyboardInterrupt:
                    raise
                except Exception as item_err:
                    last_item_error = item_err
                    failed_items.append({"index": idx, "title": item_title, "error": str(item_err)})
                    print(f"[!] Error converting track #{idx} '{item_title}': {item_err}", flush=True)

            if not converted_files and last_item_error is not None:
                raise last_item_error

            if save_metadata:
                summary_credits_path = os.path.join(metadata_dir, "playlist_credits.txt")
                try:
                    pl_lines = [
                        "=" * 80,
                        f"PLAYLIST: {collection_title}",
                        "=" * 80,
                        f"Total Tracks Converted: {len(converted_files)} / {total_items}",
                        f"Format: {target_format.upper()} | Bitrate: {bitrate}",
                        "-" * 80,
                        "TRACK LISTING:",
                        "-" * 80,
                    ]
                    for idx, item in enumerate(multi_items, start=1):
                        t_tit = item.get("title", f"Item {idx}")
                        t_art = item.get("artist", "")
                        t_dur = format_duration(item.get("duration", 0))
                        pl_lines.append(f"{idx}. {t_tit} - {t_art} ({t_dur})")
                    pl_lines.extend(["=" * 80, ""])
                    with open(summary_credits_path, "w", encoding="utf-8") as f:
                        f.write("\n".join(pl_lines))
                except (OSError, TypeError, ValueError) as exc:
                    _warn_optional_output("Collection credits summary", exc)

                try:
                    with open(os.path.join(metadata_dir, "manifest.json"), "w", encoding="utf-8") as manifest_file:
                        json.dump({
                            "playlist_title": collection_title,
                            "source": source,
                            "source_type": source_type,
                            "category": content_category or ("Music" if is_audio_target else "Images" if is_image_target else "Videos"),
                            "playlist_dir": os.path.abspath(collection_dir),
                            "metadata_dir": os.path.abspath(metadata_dir),
                            "total_selected": total_items,
                            "converted_files": [os.path.abspath(p) for p in converted_files],
                            "failed_files": failed_items,
                        }, manifest_file, indent=2, ensure_ascii=False)
                except OSError as exc:
                    _warn_optional_output("Collection manifest", exc)

            report(1.0, f"Ready! Exported {len(converted_files)}/{total_items} items to: {os.path.basename(collection_dir)}")
            print("\n" + "=" * 60)
            print(f"Export Directory: {os.path.abspath(collection_dir)}")
            print(f"DONE! Exported: {os.path.abspath(collection_dir)}")
            print("=" * 60)
            return os.path.abspath(collection_dir)

        input_media = stream_info["media_path"]
        title = stream_info.get("title", "converted_media")
        safe_title = sanitize_filename(title)
        artist = stream_info.get("artist", "")
        album = stream_info.get("album", "")
        year = stream_info.get("year", "")
        description = stream_info.get("description", "")
        cover_path = stream_info.get("thumbnail_path")
        cover_url = stream_info.get("thumbnail_url")
        if cover_url:
            print(f"[*] Media Thumbnail URL: {cover_url}", flush=True)

        # Keep the export root tidy and make the origin obvious at a glance.
        organized_output_dir = media_library_folder(
            output_dir, target_format, stream_info.get("source_type", "other"), content_category
        )
        os.makedirs(organized_output_dir, exist_ok=True)
        metadata_dir = _metadata_folder(organized_output_dir, source, title)
        if save_cover_art or save_metadata:
            os.makedirs(metadata_dir, exist_ok=True)

        # Save standalone cover art image if requested
        if save_cover_art and cover_path and os.path.exists(cover_path):
            standalone_cover = os.path.join(metadata_dir, f"{safe_title}.jpg")
            try:
                shutil.copy2(cover_path, standalone_cover)
                print(f"[+] Saved cover art: {os.path.basename(standalone_cover)}")
                print(f"[*] Media Thumbnail: {standalone_cover}", flush=True)
            except OSError as exc:
                _warn_optional_output("Standalone cover art", exc)

        # Save metadata text file if requested
        if save_metadata:
            meta_path = os.path.join(metadata_dir, f"{safe_title}_info.txt")
            try:
                write_credits_file(meta_path, {
                    "title": title,
                    "artist": artist,
                    "album": album,
                    "year": year,
                    "source_url": source,
                    "platform": stream_info.get("platform") or stream_info.get("source_type", ""),
                    "duration": stream_info.get("duration", 0),
                    "duration_str": stream_info.get("duration_str", ""),
                    "description": description,
                    "tags": stream_info.get("tags", []),
                    "categories": stream_info.get("categories", []),
                    "requested_catalog_url": stream_info.get("requested_catalog_url"),
                    "webpage_url": stream_info.get("webpage_url"),
                    "matched_source_title": stream_info.get("matched_source_title"),
                })
                print(f"[+] Saved metadata: {os.path.basename(meta_path)}")
            except (OSError, TypeError, ValueError) as exc:
                _warn_optional_output("Media credits", exc)

        # Stage 2: Transcode & Cover Art Embedding
        if target_format in ("source", "original"):
            report(0.70, "Exporting raw media stream without re-encoding...")
        else:
            report(0.70, f"Transcoding to {target_format.upper()} (Bitrate: {bitrate})...")
        metadata = {
            "title": title,
            "artist": artist,
            "album": album,
            "date": str(year) if year else "",
            "comment": "Converted by JaneConverter"
        }

        result_path = convert_media(
            input_path=input_media,
            output_dir=organized_output_dir,
            output_filename=safe_title,
            target_format=target_format,
            bitrate=bitrate,
            sample_rate=sample_rate,
            normalize_audio=normalize_audio,
            resolution=resolution,
            use_nvenc=active_gpu,
            use_gpu=active_gpu,
            metadata=metadata,
            cover_path=cover_path if save_cover_art else None,
            abort_event=abort_event,
            progress_callback=report,
            allow_lossless_png_recovery=allow_lossless_png_recovery,
            start_time=start_time,
            end_time=end_time,
            reconstruct_frequency_loss=reconstruct_frequency_loss,
            expected_category=content_category,
            audio_bitrate=audio_bitrate,
            source_duration=stream_info.get("duration"),
            video_codec=video_codec,
            color_depth=color_depth,
            hdr_mode=hdr_mode,
            video_profile=video_profile,
                        audio_tracks=audio_tracks,
                        audio_channels=audio_channels,
                        subtitle_mode=subtitle_mode,
                        subtitle_file=subtitle_file,
                        crop=crop,
                        rotate=rotate,
                        deinterlace=deinterlace,
                        watermark=watermark,
                        watermark_pos=watermark_pos,
                        custom_vf=custom_vf,
                        custom_af=custom_af,
                        image_lossless=image_lossless,
                        image_resize=image_resize,
                        strip_metadata=strip_metadata,
                        max_image_mp=max_image_mp,
                        max_frames=max_frames,
        )

        report(1.0, f"Ready! File exported to: {os.path.basename(result_path)}")
        print("\n" + "=" * 60)
        print(f"DONE! Exported: {os.path.abspath(result_path)}")
        print("=" * 60)
        if save_metadata:
            manifest_path = os.path.join(metadata_dir, "manifest.json")
            try:
                with open(manifest_path, "w", encoding="utf-8") as manifest_file:
                    json.dump({
                        "media_path": os.path.abspath(result_path),
                        "metadata_dir": os.path.abspath(metadata_dir),
                        "source": source,
                        "source_type": stream_info.get("source_type", "other"),
                        "category": content_category or ("Music" if is_audio_target else "Images" if is_image_target else "Videos"),
                        "title": title,
                    }, manifest_file, indent=2, ensure_ascii=False)
            except OSError as exc:
                print(f"[!] Could not write metadata manifest: {exc}")
        return result_path

    finally:
        if not keep_temp and os.path.exists(work_dir):
            shutil.rmtree(work_dir, ignore_errors=True)

def _retry_operation(operation: Callable[[], Any], label: str, max_retries: int) -> Any:
    """Retry one playlist operation with bounded exponential backoff."""
    last_error = None
    for attempt in range(max_retries + 1):
        try:
            return operation()
        except KeyboardInterrupt:
            raise
        except Exception as exc:
            last_error = exc
            if isinstance(exc, BrowserSessionError) or classify_extraction(exc) in (ExtractionCategory.ACCESS, ExtractionCategory.REMOVED):
                break
            if attempt >= max_retries:
                break
            delay = min(2 ** attempt, 4)
            print(f"[!] {label} failed: {exc}. Retrying in {delay}s...")
            time.sleep(delay)
    raise last_error

def process_playlist_conversion(
    playlist_title: str,
    selected_entries: list,
    output_dir: Optional[str] = None,
    target_format: str = "mp3",
    bitrate: str = "320k",
    sample_rate: int = 48000,
    normalize_audio: bool = False,
    resolution: str = "original",
    use_nvenc: bool = True,
    use_gpu: Optional[bool] = None,
    save_cover_art: bool = True,
    save_metadata: bool = True,
    keep_temp: bool = False,
    check_updates: bool = False,
    source_type: Optional[str] = None,
    abort_event: Optional[Any] = None,
    progress_callback: Optional[Callable[[float, str], None]] = None,
    content_category: Optional[str] = None,
    auth_browser: Optional[str] = None,
    max_retries: int = 2,
    reconstruct_frequency_loss: bool = False,
    allow_ephemeral_stories: bool = False,
    archival_fallback: bool = False,
    concurrency: int = 4,
    audio_bitrate: Optional[str] = None,
    video_codec: str = "auto",
    color_depth: str = "auto",
    hdr_mode: str = "auto",
    video_profile: Optional[str] = None,
    audio_tracks: str = "default",
    audio_channels: str = "preserve",
    subtitle_mode: str = "auto",
    subtitle_file: Optional[str] = None,
    crop: Optional[str] = None,
    rotate: str = "none",
    deinterlace: str = "off",
    watermark: Optional[str] = None,
    watermark_pos: str = "bottom-right",
    custom_vf: Optional[str] = None,
    custom_af: Optional[str] = None,
    image_lossless: bool = False,
    image_resize: Optional[str] = None,
    strip_metadata: bool = False,
    max_image_mp: float = 100.0,
    max_frames: int = 500,
) -> Dict[str, Any]:
    """
    Batch-downloads and transcodes selected playlist items into a dedicated playlist folder.
    Embeds cover art, writes credits files, and names output files strictly by playlist order.
    """
    if abort_event and abort_event.is_set():
        raise KeyboardInterrupt("Playlist conversion aborted by user.")
    _load_lazy_names(
        "is_url",
        "sanitize_filename",
        "format_duration",
        "fetch_media_stream",
        "convert_media",
        "resolve_entry_thumbnail",
        "identify_source_type",
    )
    if save_cover_art:
        _load_lazy_names("download_and_convert_thumbnail")
    target_format = target_format.lower().strip(".")

    if check_updates:
        _print_available_updates("Update")

    if not output_dir:
        output_dir = DEFAULT_CONVERTED_DIR
    output_dir = clean_windows_path(output_dir)
    ensure_free_disk_space(output_dir)

    active_gpu = use_gpu if use_gpu is not None else use_nvenc
    try:
        max_retries = max(0, min(5, int(max_retries)))
    except (TypeError, ValueError):
        max_retries = 2

    source_type = source_type or playlist_source_type(selected_entries)
    organized_output_dir = media_library_folder(output_dir, target_format, source_type, content_category)
    safe_folder = sanitize_filename(playlist_title, max_length=60) or "Playlist_Media"
    playlist_dir = _unique_directory_path(organized_output_dir, safe_folder)
    metadata_dir = os.path.join(playlist_dir, "metadata")
    os.makedirs(playlist_dir, exist_ok=True)
    os.makedirs(DEFAULT_TEMP_DIR, exist_ok=True)
    if save_metadata or save_cover_art:
        os.makedirs(metadata_dir, exist_ok=True)

    is_audio_target = target_format in SUPPORTED_AUDIO_FORMATS
    is_image_target = target_format in SUPPORTED_IMAGE_FORMATS

    total_items = len(selected_entries)
    if total_items == 0:
        raise ValueError("No playlist items selected for conversion.")

    # Concurrency bounds: at least 1, at most total_items, bounded by concurrency argument (default 4)
    try:
        worker_count = max(1, min(int(concurrency), total_items, 16))
    except (TypeError, ValueError):
        worker_count = max(1, min(4, total_items))

    # Adaptive Concurrency: Detect rate-sensitive social platforms or authenticated sessions
    all_pre_extracted = bool(selected_entries) and all(e.get("_info_dict") for e in selected_entries)
    is_sensitive_source = (
        allow_ephemeral_stories
        or any("instagram.com" in str(e.get("url", "")).lower() or "facebook.com" in str(e.get("url", "")).lower() for e in selected_entries)
        or (auth_browser and str(auth_browser).lower() not in ("none", "disabled", "off", "public", "public only"))
    )
    if is_sensitive_source and worker_count > 1:
        if all_pre_extracted:
            worker_count = max(1, min(int(concurrency), total_items, 2))
            print(f"[*] Adaptive Engine: Direct CDN stream manifests resolved. Pipeline concurrency set to {worker_count} worker(s).", flush=True)
        else:
            reason = "social media (Instagram / Facebook)" if (allow_ephemeral_stories or any("instagram.com" in str(e.get("url", "")).lower() or "facebook.com" in str(e.get("url", "")).lower() for e in selected_entries)) else f"authenticated session ({auth_browser})"
            print(f"[*] Adaptive Engine: Rate-sensitive {reason} detected. Adapting to safe sequential execution to prevent session throttling.", flush=True)
            worker_count = 1

    if active_gpu and target_format in HARDWARE_VIDEO_FORMATS:
        _load_lazy_names("get_best_hardware_encoder")
        enc_info = get_best_hardware_encoder()
    else:
        enc_info = {"has_gpu": False}
    gpu_desc = f"{enc_info['short_name']} ({enc_info['encoder_label']})" if active_gpu and enc_info.get("has_gpu") else "CPU Multi-Core"

    print("=" * 60)
    print("[*] JANECONVERTER PLAYLIST BATCH PIPELINE")
    print(f"Playlist: {playlist_title}")
    print(f"Selected Items: {total_items}")
    print(f"Target Directory: {playlist_dir}")
    print(f"Format: {target_format.upper()} | Bitrate: {bitrate}")
    print(f"Hardware Acceleration: {active_gpu} [{gpu_desc}]")
    print(f"Cover Art: {save_cover_art} | Metadata: {save_metadata}")
    print(f"Pipeline Workers: {worker_count} concurrent thread(s)")
    print("=" * 60)

    # Emit live track manifest so In Progress View immediately displays real titles and live thumbnails
    for entry in selected_entries:
        e_idx = entry.get("index")
        if e_idx is None:
            continue
        e_title = strip_playlist_track_prefix(entry.get("title", f"Track_{e_idx}"))
        e_artist = entry.get("artist", "")
        e_thumb = resolve_entry_thumbnail(entry, "")
        e_url = entry.get("url") or (f"https://www.youtube.com/watch?v={entry.get('id')}" if entry.get("id") else "")
        print(f"[*] Track #{e_idx} Manifest: {e_title}\t{e_artist}\t{e_thumb}\t{e_url}", flush=True)

    # Pre-fetch album / playlist cover art if available
    playlist_cover_dest = os.path.join(metadata_dir, "cover.jpg")
    if save_cover_art and not os.path.exists(playlist_cover_dest):
        first_thumb = next((e.get("thumbnail") for e in selected_entries if e.get("thumbnail")), None)
        if first_thumb:
            try:
                download_and_convert_thumbnail(first_thumb, playlist_cover_dest)
            except Exception as exc:
                _warn_optional_output("Playlist cover art", exc)
    if os.path.exists(playlist_cover_dest):
        print(f"[*] Playlist Cover Art: {playlist_cover_dest}", flush=True)

    converted_files = []
    failed_files = []
    deferred_queue = []
    active_gpu_state = [active_gpu]
    consecutive_network_failures = [0]
    MAX_CONSECUTIVE_NETWORK_FAILURES = 5
    network_aborted = [False]

    progress_lock = threading.Lock()
    state_lock = threading.Lock()
    last_report = [0.0, 0.0]
    track_progress = [0.0] * total_items
    completed_counter = [0]
    counted_indices: set[int] = set()

    def report_overall(frac: float, msg: str, force: bool = False):
        with progress_lock:
            frac = max(last_report[1], max(0.0, min(1.0, float(frac))))
            now = time.monotonic()
            if force or frac >= 1.0 or now - last_report[0] >= 0.15 or int(frac * 100) != int(last_report[1] * 100):
                last_report[:] = [now, frac]
                if progress_callback:
                    try:
                        progress_callback(frac, msg)
                    except Exception:
                        pass
                print(f"[{int(frac * 100)}%] {msg}", flush=True)

    def get_overall_progress():
        with progress_lock:
            denom = max(1, len(track_progress))
            return sum(track_progress) / denom, completed_counter[0]

    def _process_single_track(i: int, entry: dict):
        if abort_event and abort_event.is_set():
            raise KeyboardInterrupt("Playlist conversion aborted by user.")
        if network_aborted[0]:
            return

        idx = entry.get("index", i + 1)
        raw_title = entry.get("title", f"Track_{idx}")
        artist = entry.get("artist", "")
        item_url = entry.get("url", "")
        is_cdn_url = any(cdn in str(item_url).lower() for cdn in ("cdninstagram.com", "fbcdn.net", "fbsbx.com"))
        if not item_url or not is_url(item_url) or is_cdn_url:
            e_id = entry.get("id", "")
            if e_id and (source_type == "instagram" or "instagram.com" in playlist_title.lower() or "story by" in playlist_title.lower()):
                m_story = re.search(r"story by ([^/?#\s]+)", playlist_title.lower())
                if m_story:
                    story_user = m_story.group(1)
                    pk = str(e_id)
                    if not pk.isdigit():
                        try:
                            import yt_dlp.extractor.instagram as ig
                            pk = str(ig._id_to_pk(e_id))
                        except Exception:
                            pk = str(e_id)
                    if pk and pk.isdigit():
                        item_url = f"https://www.instagram.com/stories/{story_user}/{pk}/"
                    else:
                        item_url = f"https://www.instagram.com/p/{e_id}/"
                else:
                    item_url = f"https://www.instagram.com/p/{e_id}/"
            elif e_id and is_url(f"https://{e_id}"):
                item_url = f"https://{e_id}"

        clean_title = strip_playlist_track_prefix(raw_title)
        ordered_filename = f"{idx}. {clean_title}"

        def item_progress_hook(sub_frac: float, sub_msg: str):
            if abort_event and abort_event.is_set():
                raise KeyboardInterrupt("Playlist conversion aborted by user.")
            with progress_lock:
                track_progress[i] = max(track_progress[i], max(0.0, min(0.95, float(sub_frac))))
                denom = max(1, len(track_progress))
                overall_frac = sum(track_progress) / denom
                done = completed_counter[0]
            msg_detail = f" — {sub_msg}" if sub_msg else f" ({int(sub_frac * 100)}%)"
            report_overall(overall_frac, f"[{done}/{total_items}] #{idx}: {clean_title}{msg_detail}")

        pre_extracted_info = entry.get("_info_dict")
        if item_url and is_url(item_url) and not pre_extracted_info:
            pace_request(item_url, abort_event=abort_event)

        current_frac, current_done = get_overall_progress()
        report_overall(current_frac, f"[{current_done}/{total_items}] Fetching #{idx}: {clean_title}...", force=True)

        track_work_dir = None
        fetch_attempts = 0

        def fetch_attempt():
            nonlocal track_work_dir, fetch_attempts
            fetch_attempts += 1
            track_job_id = uuid.uuid4().hex[:8]
            track_work_dir = os.path.join(DEFAULT_TEMP_DIR, f"track_{track_job_id}")
            os.makedirs(track_work_dir, exist_ok=True)
            try:
                return fetch_media_stream(
                    source=item_url,
                    output_dir=track_work_dir,
                    audio_only=is_audio_target,
                    resolution=resolution,
                    fallback_title=raw_title,
                    fallback_artist=artist,
                    abort_event=abort_event,
                    progress_callback=item_progress_hook,
                    auth_browser=auth_browser,
                    allow_ephemeral_stories=allow_ephemeral_stories,
                    archival_fallback=archival_fallback,
                    target_format=target_format,
                    save_cover_art=save_cover_art,
                    pre_extracted_info=pre_extracted_info,
                )
            except Exception:
                if not keep_temp and track_work_dir and os.path.exists(track_work_dir):
                    shutil.rmtree(track_work_dir, ignore_errors=True)
                raise

        conversion_started = False
        try:
            stream_info = _retry_operation(fetch_attempt, f"Track #{idx} download", max_retries)

            input_media = stream_info["media_path"]
            track_artist = artist or stream_info.get("artist", "")
            track_cover = stream_info.get("thumbnail_path") or (playlist_cover_dest if os.path.exists(playlist_cover_dest) else None)

            # Save per-track cover image into metadata folder if desired
            if save_cover_art and stream_info.get("thumbnail_path"):
                track_jpg = os.path.join(metadata_dir, f"{ordered_filename}.jpg")
                try:
                    shutil.copy2(stream_info["thumbnail_path"], track_jpg)
                except OSError as exc:
                    _warn_optional_output(f"Track #{idx} cover art", exc)
                with state_lock:
                    if not os.path.exists(playlist_cover_dest):
                        try:
                            shutil.copy2(stream_info["thumbnail_path"], playlist_cover_dest)
                        except OSError as exc:
                            _warn_optional_output("Playlist cover art", exc)
            if track_cover and os.path.exists(track_cover):
                print(f"[*] Track #{idx} Cover: {track_cover}", flush=True)

            # Save per-track credits even when the provider has no description;
            # the file still records title, artist, source, and duration.
            if save_metadata:
                track_credits = os.path.join(metadata_dir, f"{ordered_filename}_credits.txt")
                try:
                    write_credits_file(track_credits, stream_info)
                except (OSError, TypeError, ValueError) as exc:
                    _warn_optional_output(f"Track #{idx} credits", exc)

            metadata = {
                "title": clean_title,
                "artist": track_artist,
                "album": playlist_title,
                "track": f"{idx}"
            }
            if stream_info.get("year"):
                metadata["date"] = stream_info["year"]
            if stream_info.get("description"):
                metadata["comment"] = stream_info["description"][:1000]

            conversion_started = True
            with state_lock:
                current_gpu = active_gpu_state[0]

            result_path = _retry_operation(
                lambda: convert_media(
                    input_path=input_media,
                    output_dir=playlist_dir,
                    output_filename=ordered_filename,
                    target_format=target_format,
                    bitrate=bitrate,
                    sample_rate=sample_rate,
                    normalize_audio=normalize_audio,
                    resolution=resolution,
                    use_nvenc=current_gpu,
                    use_gpu=current_gpu,
                    metadata=metadata,
                    cover_path=track_cover if save_cover_art else None,
                    abort_event=abort_event,
                    progress_callback=item_progress_hook,
                    reconstruct_frequency_loss=reconstruct_frequency_loss,
                    expected_category=content_category,
                    audio_bitrate=audio_bitrate,
                    source_duration=stream_info.get("duration") or entry.get("duration"),
                    video_codec=video_codec,
                    color_depth=color_depth,
                    hdr_mode=hdr_mode,
                    video_profile=video_profile,
                        audio_tracks=audio_tracks,
                        audio_channels=audio_channels,
                        subtitle_mode=subtitle_mode,
                        subtitle_file=subtitle_file,
                        crop=crop,
                        rotate=rotate,
                        deinterlace=deinterlace,
                        watermark=watermark,
                        watermark_pos=watermark_pos,
                        custom_vf=custom_vf,
                        custom_af=custom_af,
                        image_lossless=image_lossless,
                        image_resize=image_resize,
                        strip_metadata=strip_metadata,
                        max_image_mp=max_image_mp,
                        max_frames=max_frames,
                ),
                f"Track #{idx} conversion",
                0  # convert_media already selects and bounds distinct recovery methods
            )

            with state_lock:
                converted_files.append(result_path)
                consecutive_network_failures[0] = 0

            with progress_lock:
                track_progress[i] = 1.0
                if i not in counted_indices:
                    counted_indices.add(i)
                    completed_counter[0] += 1
                overall_frac = sum(track_progress) / total_items
                done = completed_counter[0]

            print(f"[+] Converted: {os.path.basename(result_path)}", flush=True)
            report_overall(overall_frac, f"[{done}/{total_items}] Converted #{idx}: {clean_title}", force=True)

        except KeyboardInterrupt:
            raise
        except Exception as e:
            if abort_event and abort_event.is_set():
                raise KeyboardInterrupt("Playlist conversion aborted by user.")
            with state_lock:
                failed_files.append({
                    "index": idx,
                    "title": raw_title,
                    "error": str(e),
                    "attempts": 1 if conversion_started else fetch_attempts,
                })
                if not conversion_started and classify_extraction(e) not in (ExtractionCategory.ACCESS, ExtractionCategory.REMOVED):
                    deferred_queue.append((entry, raw_title, artist, clean_title, ordered_filename, idx))
                if active_gpu_state[0] and any(w in str(e).lower() for w in ("nvenc", "amf", "qsv", "cuda", "hardware device", "no capable devices")):
                    print("[!] Hardware encoder failure detected. Adaptive Engine: Adapting session to CPU encoding for remaining tracks.", flush=True)
                    active_gpu_state[0] = False
                is_net_err = (
                    any(word in str(e).lower() for word in ("connection reset", "connection refused", "name or service not known", "nodename nor servname", "network is unreachable", "timed out"))
                    and not any(word in str(e).lower() for word in ("ffmpeg", "frame extraction", "transcode", "encoder"))
                )
                if is_net_err:
                    consecutive_network_failures[0] += 1
                    if consecutive_network_failures[0] >= MAX_CONSECUTIVE_NETWORK_FAILURES:
                        network_aborted[0] = True
                else:
                    consecutive_network_failures[0] = 0

            with progress_lock:
                track_progress[i] = 1.0
                if i not in counted_indices:
                    counted_indices.add(i)
                    completed_counter[0] += 1
                overall_frac = sum(track_progress) / total_items
                done = completed_counter[0]

            clean_err = humanize_extraction_error(e)
            print(f"[!] Error converting track #{idx} '{raw_title}': {clean_err}", flush=True)
            report_overall(overall_frac, f"[{done}/{total_items}] Failed #{idx}: {clean_title}", force=True)

        finally:
            if not keep_temp and track_work_dir and os.path.exists(track_work_dir):
                shutil.rmtree(track_work_dir, ignore_errors=True)

    pending_queue = deque((i, entry) for i, entry in enumerate(selected_entries))
    entry_by_index = {}
    for i, entry in enumerate(selected_entries):
        try:
            k = int(entry.get("index", i + 1))
            entry_by_index[k] = (i, entry)
        except (TypeError, ValueError):
            pass

    queue_cv = threading.Condition()
    active_workers = [0]
    stop_processing = [False]
    worker_exceptions = []

    def handle_requeue(req_idx: int, req_url: str = ""):
        with queue_cv:
            matched = entry_by_index.get(req_idx)
            if matched is None:
                with progress_lock:
                    orig_i = len(track_progress)
                    track_progress.append(0.0)
                matched = (orig_i, {"index": req_idx, "title": f"Track_{req_idx}", "url": req_url})
                entry_by_index[req_idx] = matched

            orig_i, entry = matched
            if req_url and not entry.get("url"):
                entry["url"] = req_url

            with state_lock:
                failed_files[:] = [f for f in failed_files if f.get("index") != req_idx]
                deferred_queue[:] = [d for d in deferred_queue if d[5] != req_idx]

            with progress_lock:
                if orig_i < len(track_progress):
                    track_progress[orig_i] = 0.0
                if orig_i in counted_indices:
                    counted_indices.remove(orig_i)
                    completed_counter[0] = max(0, completed_counter[0] - 1)

            # Filter out if already in pending_queue to prevent duplicates
            filtered = [item for item in pending_queue if item[1].get("index", item[0] + 1) != req_idx]
            pending_queue.clear()
            pending_queue.extend(filtered)

            # Insert at the FRONT of pending_queue so it runs immediately after the active track
            pending_queue.appendleft((orig_i, entry))
            queue_cv.notify_all()

            raw_t = entry.get("title", f"Track_{req_idx}")
            clean_t = strip_playlist_track_prefix(raw_t)
            print(f"[*] Requeuing track #{req_idx} ('{clean_t}') to run next after the active track.", flush=True)

    stdin_stop = threading.Event()

    def _stdin_listener():
        while not stdin_stop.is_set():
            try:
                line = sys.stdin.readline()
                if not line:
                    break
                line = line.strip()
                if line.startswith("__JANE_REQUEUE__\t"):
                    parts = line.split("\t")
                    if len(parts) >= 2:
                        try:
                            r_idx = int(parts[1])
                            r_url = parts[2] if len(parts) > 2 else ""
                            handle_requeue(r_idx, r_url)
                        except (TypeError, ValueError):
                            pass
            except Exception:
                break

    listener_thread = threading.Thread(target=_stdin_listener, daemon=True, name="JaneStdinListener")
    listener_thread.start()

    def _worker_loop():
        while True:
            if abort_event and abort_event.is_set():
                break
            if network_aborted[0] or stop_processing[0]:
                break
            with queue_cv:
                while not pending_queue and active_workers[0] > 0 and not (stop_processing[0] or (abort_event and abort_event.is_set()) or network_aborted[0]):
                    queue_cv.wait(timeout=0.2)
                if not pending_queue or stop_processing[0] or (abort_event and abort_event.is_set()) or network_aborted[0]:
                    break
                i, entry = pending_queue.popleft()
                active_workers[0] += 1

            try:
                _process_single_track(i, entry)
            except KeyboardInterrupt:
                with queue_cv:
                    stop_processing[0] = True
                    queue_cv.notify_all()
                worker_exceptions.append(KeyboardInterrupt("Playlist conversion aborted by user."))
                break
            except Exception as w_exc:
                worker_exceptions.append(w_exc)
            finally:
                with queue_cv:
                    active_workers[0] -= 1
                    queue_cv.notify_all()

    try:
        threads = [
            threading.Thread(target=_worker_loop, name=f"JanePlaylistWorker-{w+1}")
            for w in range(worker_count)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        if any(isinstance(e, KeyboardInterrupt) for e in worker_exceptions):
            raise KeyboardInterrupt("Playlist conversion aborted by user.")
    finally:
        stdin_stop.set()

    # Adaptive Resilience: Deferred Recovery Pass for un-downloaded tracks
    if deferred_queue and not (abort_event and abort_event.is_set()) and not network_aborted[0]:
        print(f"\n[*] Adaptive Recovery: Adapting and retrying {len(deferred_queue)} deferred track(s) with alternate route discovery...", flush=True)
        for def_item in deferred_queue:
            if abort_event and abort_event.is_set():
                raise KeyboardInterrupt("Playlist conversion aborted by user.")
            entry, raw_title, artist, clean_title, ordered_filename, idx = def_item
            item_url = entry.get("url", "")
            if not item_url or not is_url(item_url):
                e_id = entry.get("id", "")
                if e_id and (source_type == "instagram" or "instagram.com" in playlist_title.lower()):
                    item_url = f"https://www.instagram.com/p/{e_id}/"
                elif e_id and is_url(f"https://{e_id}"):
                    item_url = f"https://{e_id}"
            report_overall(1.0, f"[Adaptive Recovery] Retrying #{idx}: {clean_title} via alternate audio paths...", force=True)
            alt_title = re.sub(r'\s*[\(\[].*?[\)\]]', '', raw_title).strip()
            alt_artist = re.split(r'[,&]|\bfeat\b|\bft\b', str(artist or ""), flags=re.IGNORECASE)[0].strip()

            track_work_dir = None
            try:
                track_job_id = uuid.uuid4().hex[:8]
                track_work_dir = os.path.join(DEFAULT_TEMP_DIR, f"track_adaptive_{track_job_id}")
                os.makedirs(track_work_dir, exist_ok=True)
                stream_info = fetch_media_stream(
                    source=item_url,
                    output_dir=track_work_dir,
                    audio_only=is_audio_target,
                    resolution=resolution,
                    fallback_title=alt_title or raw_title,
                    fallback_artist=alt_artist or artist,
                    abort_event=abort_event,
                    auth_browser=auth_browser,
                    allow_ephemeral_stories=allow_ephemeral_stories,
                    archival_fallback=archival_fallback,
                )
                input_media = stream_info["media_path"]
                track_artist = artist or stream_info.get("artist", "")
                track_cover = stream_info.get("thumbnail_path") or (playlist_cover_dest if os.path.exists(playlist_cover_dest) else None)
                if save_cover_art and stream_info.get("thumbnail_path"):
                    track_jpg = os.path.join(metadata_dir, f"{ordered_filename}.jpg")
                    try:
                        shutil.copy2(stream_info["thumbnail_path"], track_jpg)
                    except OSError as exc:
                        _warn_optional_output(f"Track #{idx} cover art", exc)
                if save_metadata:
                    track_credits = os.path.join(metadata_dir, f"{ordered_filename}_credits.txt")
                    try:
                        write_credits_file(track_credits, stream_info)
                    except (OSError, TypeError, ValueError) as exc:
                        _warn_optional_output(f"Track #{idx} credits", exc)

                metadata = {
                    "title": clean_title,
                    "artist": track_artist,
                    "album": playlist_title,
                    "track": f"{idx}"
                }
                if stream_info.get("year"):
                    metadata["date"] = stream_info["year"]
                if stream_info.get("description"):
                    metadata["comment"] = stream_info["description"][:1000]

                result_path = convert_media(
                    input_path=input_media,
                    output_dir=playlist_dir,
                    output_filename=ordered_filename,
                    target_format=target_format,
                    bitrate=bitrate,
                    sample_rate=sample_rate,
                    normalize_audio=normalize_audio,
                    resolution=resolution,
                    use_nvenc=active_gpu_state[0],
                    use_gpu=active_gpu_state[0],
                    metadata=metadata,
                    cover_path=track_cover if save_cover_art else None,
                    abort_event=abort_event,
                    reconstruct_frequency_loss=reconstruct_frequency_loss,
                    expected_category=content_category,
                    audio_bitrate=audio_bitrate,
                    source_duration=stream_info.get("duration") or entry.get("duration"),
                    video_codec=video_codec,
                    color_depth=color_depth,
                    hdr_mode=hdr_mode,
                    video_profile=video_profile,
                        audio_tracks=audio_tracks,
                        audio_channels=audio_channels,
                        subtitle_mode=subtitle_mode,
                        subtitle_file=subtitle_file,
                        crop=crop,
                        rotate=rotate,
                        deinterlace=deinterlace,
                        watermark=watermark,
                        watermark_pos=watermark_pos,
                        custom_vf=custom_vf,
                        custom_af=custom_af,
                        image_lossless=image_lossless,
                        image_resize=image_resize,
                        strip_metadata=strip_metadata,
                        max_image_mp=max_image_mp,
                        max_frames=max_frames,
                )
                converted_files.append(result_path)
                failed_files[:] = [f for f in failed_files if f.get("index") != idx]
                print(f"[+] Adapted & Converted: {os.path.basename(result_path)}", flush=True)
            except Exception as retry_err:
                print(f"[!] Adaptive Pass: Track #{idx} '{raw_title}' could not be resolved: {retry_err}", flush=True)
            finally:
                if not keep_temp and track_work_dir and os.path.exists(track_work_dir):
                    shutil.rmtree(track_work_dir, ignore_errors=True)

    # Sort converted files and failed files by natural playlist track order
    def _track_sort_key(filepath: str) -> int:
        base = os.path.basename(filepath)
        m = re.match(r"^(\d+)\.", base)
        return int(m.group(1)) if m else 999999

    converted_files.sort(key=_track_sort_key)
    failed_files.sort(key=lambda item: item.get("index", 999999))

    # Save overall playlist credits index inside metadata folder
    if save_metadata:
        summary_credits_path = os.path.join(metadata_dir, "playlist_credits.txt")
        try:
            pl_lines = [
                "=" * 80,
                f"PLAYLIST: {playlist_title}",
                "=" * 80,
                f"Total Tracks Converted: {len(converted_files)} / {total_items}",
                f"Format: {target_format.upper()} | Bitrate: {bitrate}",
                "-" * 80,
                "TRACK LISTING:",
                "-" * 80
            ]
            for e in selected_entries:
                idx = e.get("index", "?")
                t_tit = e.get("title", "Track")
                t_art = e.get("artist", "")
                t_dur = e.get("duration_str", "")
                pl_lines.append(f"{idx}. {t_tit} - {t_art} ({t_dur})")
            pl_lines.extend(["=" * 80, ""])
            with open(summary_credits_path, "w", encoding="utf-8") as f:
                f.write("\n".join(pl_lines))
            print(f"[+] Exported playlist summary: {os.path.basename(summary_credits_path)}")
        except (OSError, TypeError, ValueError) as exc:
            _warn_optional_output("Playlist credits summary", exc)

    if save_metadata:
        try:
            with open(os.path.join(metadata_dir, "manifest.json"), "w", encoding="utf-8") as manifest_file:
                json.dump({
                    "playlist_title": playlist_title,
                    "source_type": source_type,
                    "category": content_category or ("Music" if is_audio_target else "Images" if is_image_target else "Videos"),
                    "playlist_dir": os.path.abspath(playlist_dir),
                    "metadata_dir": os.path.abspath(metadata_dir),
                    "total_selected": total_items,
                    "converted_files": [os.path.abspath(p) for p in converted_files],
                    "failed_files": failed_files,
                }, manifest_file, indent=2, ensure_ascii=False)
        except OSError as exc:
            print(f"[!] Could not write playlist manifest: {exc}")

    report_overall(1.0, f"Completed playlist! {len(converted_files)}/{total_items} tracks converted.")
    print("=" * 60)
    print(f"PLAYLIST SUMMARY: {len(converted_files)} succeeded, {len(failed_files)} failed.")
    if len(converted_files) > 0:
        print(f"Export Directory: {playlist_dir}")
    print("=" * 60)

    return {
        "playlist_dir": playlist_dir,
        "metadata_dir": metadata_dir,
        "total_selected": total_items,
        "successful_count": len(converted_files),
        "failed_count": len(failed_files),
        "converted_files": converted_files,
        "failed_files": failed_files
    }

CLI_FORMATS = sorted(
    SUPPORTED_AUDIO_FORMATS
    | SUPPORTED_VIDEO_FORMATS
    | SUPPORTED_IMAGE_FORMATS
    | SUPPORTED_SUBTITLE_FORMATS
    | {"source", "original"}
)
CLI_CATEGORIES = ("Music", "Audio", "Video", "Image", "Miscellaneous")
CLI_BITRATES = {"320k", "256k", "192k", "128k"}
CLI_BIT_DEPTHS = {"16-bit", "24-bit", "32-bit", "32-bit float"}
CLI_OGG_QUALITIES = {"q10", "q8", "q6", "q4"}
CLI_VIDEO_QUALITIES = {"original", "best", "high", "balanced", "small"}
CLI_AUDIO_BITRATES = {"original", "320k", "256k", "192k", "128k", "96k", "auto"}
CLI_SAMPLE_RATES = set(SUPPORTED_SAMPLE_RATES)
CLI_RESOLUTIONS = {"original", "4k", "1440p", "1080p", "720p", "480p"}


def _parse_sample_rate_arg(value: str) -> int:
    text = str(value).strip().lower()
    if text in ("original", "auto", "source", "preserve", "0"):
        return 0
    try:
        rate = int(float(text))
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError(
            f"Invalid sample rate '{value}'. Choose from: original, 0, 44100, 48000, 96000, 192000."
        )
    if rate < 0:
        raise argparse.ArgumentTypeError(f"Invalid sample rate '{value}'.")
    return rate

def parse_playlist_indexes(value: str, total: int, parser: argparse.ArgumentParser):
    """Parse a 1-based, comma-separated playlist selection safely."""
    indexes = []
    for item in (value or "").split(","):
        item = item.strip()
        if not item:
            continue
        try:
            index = int(item)
        except ValueError:
            parser.error("--playlist-indexes must contain comma-separated numbers.")
        if index < 1 or index > total:
            parser.error(f"Playlist item {index} is outside the available range 1-{total}.")
        if index not in indexes:
            indexes.append(index)
    if not indexes:
        parser.error("--playlist-indexes must select at least one playlist item.")
    return indexes

def validate_cli_args(args, parser: argparse.ArgumentParser):
    """Validates CLI argument combinations, exiting with a clear message on invalid input."""
    _load_lazy_names("is_url")
    fmt = args.format.lower().strip(".")
    bitrate = (getattr(args, "bitrate", "best") or "best").lower().strip()

    video_codec = str(getattr(args, "video_codec", "auto") or "auto").strip().lower()
    if video_codec not in SUPPORTED_VIDEO_CODECS:
        parser.error(
            f"Invalid video codec '{getattr(args, 'video_codec', '')}'. Choose from: {', '.join(sorted(SUPPORTED_VIDEO_CODECS))}"
        )
    args.video_codec = video_codec

    color_depth = str(getattr(args, "color_depth", "auto") or "auto").strip().lower()
    if color_depth not in SUPPORTED_COLOR_DEPTHS:
        parser.error(
            f"Invalid color depth '{getattr(args, 'color_depth', '')}'. Choose from: {', '.join(sorted(SUPPORTED_COLOR_DEPTHS))}"
        )
    args.color_depth = color_depth

    hdr_mode = str(getattr(args, "hdr_mode", "auto") or "auto").strip().lower()
    if hdr_mode not in SUPPORTED_HDR_MODES:
        parser.error(
            f"Invalid HDR mode '{getattr(args, 'hdr_mode', '')}'. Choose from: {', '.join(sorted(SUPPORTED_HDR_MODES))}"
        )
    args.hdr_mode = hdr_mode

    video_profile = getattr(args, "video_profile", None)
    if video_profile is not None:
        video_profile = str(video_profile).strip().lower() or None
    args.video_profile = video_profile

    audio_tracks = str(getattr(args, "audio_tracks", "default") or "default").strip().lower()
    if audio_tracks not in ("default", "all"):
        parts = [part.strip() for part in audio_tracks.split(",") if part.strip()]
        if not parts or any(not part.isdigit() for part in parts):
            parser.error(
                f"Invalid audio tracks '{getattr(args, 'audio_tracks', '')}'. "
                "Use 'default', 'all', or comma-separated indexes like '0,2'."
            )
        audio_tracks = ",".join(dict.fromkeys(parts))
    args.audio_tracks = audio_tracks

    audio_channels = str(getattr(args, "audio_channels", "preserve") or "preserve").strip().lower()
    if audio_channels not in SUPPORTED_AUDIO_CHANNELS:
        parser.error(
            f"Invalid audio channels mode '{getattr(args, 'audio_channels', '')}'. "
            f"Choose from: {', '.join(sorted(SUPPORTED_AUDIO_CHANNELS))}"
        )
    args.audio_channels = audio_channels

    subtitle_mode = str(getattr(args, "subtitle_mode", "auto") or "auto").strip().lower()
    if subtitle_mode not in SUPPORTED_SUBTITLE_MODES:
        parser.error(
            f"Invalid subtitle mode '{getattr(args, 'subtitle_mode', '')}'. "
            f"Choose from: {', '.join(sorted(SUPPORTED_SUBTITLE_MODES))}"
        )
    args.subtitle_mode = subtitle_mode

    rotate = str(getattr(args, "rotate", "none") or "none").strip().lower()
    if rotate not in SUPPORTED_ROTATIONS:
        parser.error(
            f"Invalid rotation '{getattr(args, 'rotate', '')}'. "
            f"Choose from: {', '.join(sorted(SUPPORTED_ROTATIONS))}"
        )
    args.rotate = rotate

    deinterlace = str(getattr(args, "deinterlace", "off") or "off").strip().lower()
    if deinterlace not in SUPPORTED_DEINTERLACE_MODES:
        parser.error(
            f"Invalid deinterlace mode '{getattr(args, 'deinterlace', '')}'. "
            f"Choose from: {', '.join(sorted(SUPPORTED_DEINTERLACE_MODES))}"
        )
    args.deinterlace = deinterlace

    watermark_pos = str(getattr(args, "watermark_pos", "bottom-right") or "bottom-right").strip().lower()
    if watermark_pos not in SUPPORTED_WATERMARK_POSITIONS:
        parser.error(
            f"Invalid watermark position '{getattr(args, 'watermark_pos', '')}'. "
            f"Choose from: {', '.join(sorted(SUPPORTED_WATERMARK_POSITIONS))}"
        )
    args.watermark_pos = watermark_pos

    fps = getattr(args, "fps", None)
    if fps is not None:
        try:
            fps = float(fps)
        except (TypeError, ValueError):
            parser.error(f"Invalid frame rate '{getattr(args, 'fps', '')}'.")
        if not (fps > 0):
            parser.error("--fps must be a positive number.")
        args.fps = fps

    crop = getattr(args, "crop", None)
    if crop is not None:
        crop_text = str(crop).strip()
        if crop_text and crop_text.lower() != "auto":
            match = re.fullmatch(r"(\d+):(\d+):(\d+):(\d+)", crop_text)
            if not match:
                parser.error(f"Invalid crop '{crop}'. Expected W:H:X:Y, for example 1920:1080:0:0.")
            width, height, x_pos, y_pos = (int(value) for value in match.groups())
            if width <= 0 or height <= 0 or x_pos < 0 or y_pos < 0:
                parser.error(f"Invalid crop '{crop}'. Width and height must be positive and X/Y non-negative.")
            args.crop = f"{width}:{height}:{x_pos}:{y_pos}"
        else:
            args.crop = crop_text or None

    from .transforms import validate_custom_filter
    for attr_name in ("custom_vf", "custom_af"):
        expr = getattr(args, attr_name, None)
        if expr is not None:
            try:
                setattr(args, attr_name, validate_custom_filter(expr, attr_name.split("_", 1)[1]))
            except ValueError as error:
                parser.error(str(error))

    watermark = getattr(args, "watermark", None)
    if watermark is not None:
        args.watermark = str(watermark).strip() or None
    subtitle_file = getattr(args, "subtitle_file", None)
    if subtitle_file is not None:
        args.subtitle_file = str(subtitle_file).strip() or None
    image_resize = getattr(args, "image_resize", None)
    if image_resize is not None:
        args.image_resize = str(image_resize).strip() or None
    max_image_mp = getattr(args, "max_image_mp", 100.0)
    if max_image_mp is not None:
        try:
            max_image_mp = float(max_image_mp)
        except (TypeError, ValueError):
            parser.error("--max-image-mp must be a positive number.")
        if max_image_mp <= 0:
            parser.error("--max-image-mp must be greater than zero.")
        args.max_image_mp = max_image_mp
    max_frames = getattr(args, "max_frames", 500)
    if max_frames is not None:
        try:
            max_frames = int(max_frames)
        except (TypeError, ValueError):
            parser.error("--max-frames must be a positive integer.")
        if max_frames < 1:
            parser.error("--max-frames must be at least 1.")
        args.max_frames = max_frames

    if fmt in ("source", "original"):
        if args.playlist and not is_url(args.source):
            parser.error("--playlist requires a URL; a local file path cannot be a playlist.")
        return fmt, bitrate

    if (
        fmt not in SUPPORTED_AUDIO_FORMATS
        and fmt not in SUPPORTED_VIDEO_FORMATS
        and fmt not in SUPPORTED_IMAGE_FORMATS
        and fmt not in SUPPORTED_SUBTITLE_FORMATS
    ):
        parser.error(f"Unsupported format '{args.format}'. Choose from: {', '.join(CLI_FORMATS)}")

    if fmt in SUPPORTED_VIDEO_FORMATS and video_codec != "auto":
        allowed_containers = VIDEO_CODEC_CONTAINERS.get(video_codec, set())
        if fmt not in allowed_containers:
            parser.error(
                f"Video codec '{video_codec}' is not compatible with format '{fmt}'. "
                f"Supported containers: {', '.join(sorted(allowed_containers))}"
            )

    bitrate = args.bitrate.lower().strip()
    if fmt in SUPPORTED_SUBTITLE_FORMATS:
        bitrate = bitrate or "best"
    elif fmt in SUPPORTED_IMAGE_FORMATS:
        if bitrate == "320k":
            bitrate = "best"
        if bitrate not in CLI_VIDEO_QUALITIES:
            parser.error(
                f"Invalid image quality '{args.bitrate}'. Choose from: {', '.join(sorted(CLI_VIDEO_QUALITIES))}"
            )
    elif fmt in SUPPORTED_VIDEO_FORMATS:
        if bitrate == "320k":
            # Video mode defaults to original quality unless overridden
            bitrate = "original"
        if bitrate not in CLI_VIDEO_QUALITIES:
            parser.error(
                f"Invalid video quality '{args.bitrate}'. Choose from: {', '.join(sorted(CLI_VIDEO_QUALITIES))}"
            )
    elif fmt in ("wav", "flac"):
        if bitrate not in CLI_BIT_DEPTHS:
            parser.error(f"Invalid bit depth '{args.bitrate}' for {fmt}. Choose from: {', '.join(sorted(CLI_BIT_DEPTHS))}")
    elif fmt in ("aiff", "aif", "alac", "caf", "au"):
        if bitrate not in CLI_BITRATES and bitrate != "best":
            parser.error(f"Invalid quality '{args.bitrate}' for {fmt}. Choose from: {', '.join(sorted(CLI_BITRATES | {'best'}))}")
        bitrate = "best"
    elif fmt == "ogg":
        if bitrate not in CLI_OGG_QUALITIES and bitrate not in CLI_BITRATES:
            parser.error(
                f"Invalid quality '{args.bitrate}' for ogg. Choose from: {', '.join(sorted(CLI_OGG_QUALITIES))}"
            )
    else:
        if bitrate not in CLI_BITRATES:
            parser.error(f"Invalid bitrate '{args.bitrate}'. Choose from: {', '.join(sorted(CLI_BITRATES))}")

    if getattr(args, "audio_bitrate", None):
        a_br = args.audio_bitrate.lower().strip()
        if a_br not in CLI_AUDIO_BITRATES:
            parser.error(
                f"Invalid audio bitrate '{args.audio_bitrate}'. Choose from: {', '.join(sorted(CLI_AUDIO_BITRATES))}"
            )
        args.audio_bitrate = a_br

    raw_sample_rate = getattr(args, "sample_rate", 48000)
    if isinstance(raw_sample_rate, str):
        sr_text = raw_sample_rate.strip().lower()
        if sr_text in ("original", "auto", "source", "preserve", ""):
            raw_sample_rate = 0
        else:
            try:
                raw_sample_rate = int(float(sr_text))
            except ValueError:
                parser.error(
                    f"Invalid sample rate {raw_sample_rate}. Choose from: original, {', '.join(str(r) for r in sorted(CLI_SAMPLE_RATES))}"
                )
    args.sample_rate = raw_sample_rate
    if args.sample_rate not in CLI_SAMPLE_RATES:
        parser.error(f"Invalid sample rate {args.sample_rate}. Choose from: original, {', '.join(str(r) for r in sorted(CLI_SAMPLE_RATES))}")

    if args.resolution not in CLI_RESOLUTIONS:
        parser.error(f"Invalid resolution '{args.resolution}'. Choose from: {', '.join(sorted(CLI_RESOLUTIONS))}")

    if hasattr(args, "concurrency") and args.concurrency is not None:
        if args.concurrency < 1:
            parser.error("--concurrency must be at least 1.")
        if args.concurrency > 16:
            parser.error("--concurrency cannot exceed 16.")

    if args.playlist and not is_url(args.source):
        parser.error("--playlist requires a URL; a local file path cannot be a playlist.")

    if getattr(args, "start_time", None):
        try:
            args.start_time = sanitize_time_offset(args.start_time)
        except ValueError as e:
            parser.error(str(e))
    if getattr(args, "end_time", None):
        try:
            args.end_time = sanitize_time_offset(args.end_time)
        except ValueError as e:
            parser.error(str(e))
    if getattr(args, "start_time", None) and getattr(args, "end_time", None):
        s = parse_time_offset_seconds(args.start_time)
        e = parse_time_offset_seconds(args.end_time)
        if s is not None and e is not None and s >= e:
            parser.error(f"Start time ({args.start_time}) must be before end time ({args.end_time}).")

    return fmt, bitrate

# Kept local instead of importing janeconverter.renderware.constants at module
# load: Python executes renderware/__init__.py first, which imports Pillow.
_RW_3D_INPUT_EXTENSIONS = (
    ".pmx",
    ".pmd",
    ".obj",
    ".fbx",
    ".gltf",
    ".glb",
    ".dae",
    ".stl",
    ".ply",
    ".blend",
    ".x3d",
    ".zip",
)
# A .zip is ambiguous with ordinary media downloads, so it is only claimed by
# --rw-convert and never rejected on the media path.
_RW_ARCHIVE_INPUT_EXTENSIONS = (".zip",)
_RW_ASSET_EXTENSIONS = (".dff", ".txd")


def _reject_renderware_source_misuse(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    """Reject 3D/RenderWare inputs and RenderWare-only flags on the media path."""
    raw_source = str(getattr(args, "source", "") or "").strip()
    is_remote = raw_source.lower().startswith(("http://", "https://"))
    if raw_source and not is_remote:
        extension = os.path.splitext(raw_source)[1].lower()
        # A .zip can be an ordinary download or a packed 3D model, so the media
        # path keeps it; only the unambiguous model extensions are redirected.
        if extension in _RW_3D_INPUT_EXTENSIONS and extension not in _RW_ARCHIVE_INPUT_EXTENSIONS:
            output_dir = str(getattr(args, "rw_output_dir", "") or "").strip() or "rw_out"
            parser.error(
                f"Wrong converter mode: '{extension}' is a 3D model, not audio/video. "
                f'Use: JaneConverterEngine --rw-convert "{raw_source}" --rw-output-dir {output_dir}'
            )
        if extension in _RW_ASSET_EXTENSIONS:
            parser.error(
                f"Wrong converter mode: '{extension}' is a RenderWare asset, not audio/video. "
                f'Use: JaneConverterEngine --rw-inspect "{raw_source}"'
            )
    if getattr(args, "rw_output_dir", None):
        parser.error(
            "Wrong converter mode: --rw-output-dir is only for RenderWare 3D conversions. "
            "Use --rw-convert <model> --rw-output-dir <dir> instead of --source."
        )
    stray_flags = []
    if getattr(args, "rw_max_size_mb", None) is not None:
        stray_flags.append("--rw-max-size-mb")
    if getattr(args, "rw_verify_preview", False):
        stray_flags.append("--rw-verify-preview")
    if getattr(args, "rw_preset", "gtasa") not in (None, "gtasa"):
        stray_flags.append("--rw-preset")
    if getattr(args, "rw_blender_path", None):
        stray_flags.append("--rw-blender-path")
    if getattr(args, "rw_batch", None):
        stray_flags.append("--rw-batch")
    if stray_flags:
        parser.error(
            f"Wrong converter mode: {', '.join(stray_flags)} only apply to RenderWare commands. "
            "Use --rw-convert <model> --rw-output-dir <dir> or --rw-inspect <file>."
        )


def main():
    parser = argparse.ArgumentParser(description="JaneConverter: Universal Media Downloader & Converter")
    parser.add_argument("--source", "-s", help="Media URL (YouTube, Spotify, Apple Music, SoundCloud, TikTok, Twitter, etc.) or local file path")
    parser.add_argument("--format", "-f", default="mp3", help=f"Target output format ({', '.join(CLI_FORMATS)})")
    parser.add_argument("--output", "-o", default=DEFAULT_CONVERTED_DIR, help="Destination directory for converted files")
    parser.add_argument("--bitrate", "-b", default="320k", help="Audio bitrate, lossless bit depth, OGG quality, or video quality (original, best, high, balanced, small)")
    parser.add_argument("--audio-bitrate", default=None, help="Audio bitrate for video conversions (original, 320k, 256k, 192k, 128k, 96k)")
    parser.add_argument("--sample-rate", "-r", type=_parse_sample_rate_arg, default=48000, help="Audio sample rate in Hz (original, 0, 44100, 48000, 96000, 192000)")
    parser.add_argument("--normalize", "-n", action="store_true", help="Apply EBU R128 loudness normalization")
    parser.add_argument(
        "--harmonic-exciter",
        "--reconstruct-frequency-loss",
        dest="reconstruct_frequency_loss",
        action="store_true",
        help="Apply FFmpeg harmonic exciter (aexciter) to synthesize subtle high-frequency air (7.5–20 kHz) on lossy audio",
    )
    parser.add_argument("--resolution", default="original", help="Video resolution (original, 4k, 1440p, 1080p, 720p, 480p)")
    parser.add_argument("--video-codec", default="auto", help=f"Video codec ({', '.join(sorted(SUPPORTED_VIDEO_CODECS))})")
    parser.add_argument("--video-profile", default=None, help="Video codec profile (e.g. ProRes proxy/lt/standard/hq/4444, DNxHR lb/sq/hq/hqx)")
    parser.add_argument("--color-depth", default="auto", help=f"Video color depth ({', '.join(sorted(SUPPORTED_COLOR_DEPTHS))})")
    parser.add_argument("--hdr-mode", default="auto", help=f"HDR handling ({', '.join(sorted(SUPPORTED_HDR_MODES))})")
    parser.add_argument("--start-time", help="Start time offset for media clipping/trimming (e.g. 01:30, 90, 00:01:30)")
    parser.add_argument("--end-time", help="End time offset for media clipping/trimming (e.g. 03:45, 225, 00:03:45)")
    parser.add_argument("--no-gpu", action="store_true", help="Disable hardware GPU acceleration (use multi-core CPU libx264)")
    parser.add_argument("--allow-lossless-png-recovery", action="store_true", help="If source image validation fails, allow a validated PNG output and show the format change")
    parser.add_argument("--archival-fallback", action="store_true", help="Search archival vaults (Wayback Machine, Archive.org, Ghostarchive, Filmot) if target media is deleted or hidden")
    parser.add_argument("--keep-temp", action="store_true", help="Keep intermediate downloaded stream files in temp directory")
    parser.add_argument(
        "--concurrency",
        "--workers",
        dest="concurrency",
        type=int,
        default=4,
        help="Maximum concurrent worker threads for playlist batch conversion (1-16; default: 4).",
    )
    parser.add_argument("--playlist", "-p", action="store_true", help="Force treat input source as playlist")
    parser.add_argument("--list-playlist", action="store_true", help="List playlist entries for a graphical frontend and exit")
    parser.add_argument("--playlist-indexes", help="Convert only selected 1-based playlist items, e.g. 1,3,5")
    parser.add_argument(
        "--retries",
        type=int,
        default=2,
        help="Retry each failed playlist item this many times (0-5; default: 2).",
    )
    parser.add_argument("--no-cover-art", action="store_true", help="Disable downloading and embedding cover art")
    parser.add_argument("--no-metadata", action="store_true", help="Disable exporting credits and metadata text files")
    parser.add_argument("--category", choices=CLI_CATEGORIES, default=None,
                        help="Library category. Image captures are stored under Images; Miscellaneous stores media under Audio or Videos.")
    parser.add_argument(
        "--browser-session",
        choices=("none", "auto", "default", "chrome", "edge", "firefox", "brave", "vivaldi", "opera", "chromium", "safari"),
        default="none",
        help="Use an existing logged-in browser session for authorized content; no password or cookie file is stored.",
    )
    parser.add_argument(
        "--no-browser-cookies",
        action="store_true",
        help="Disable reading browser session cookies; restrict conversion to public access only.",
    )
    parser.add_argument(
        "--browser-cookies",
        action="store_true",
        help="Enable reading browser session cookies from local browser profiles when sign-in is required.",
    )
    parser.add_argument(
        "--allow-ephemeral-stories",
        action="store_true",
        help="Acknowledge the Terms of Use & Legal Disclaimer in DISCLAIMER.md and allow extracting temporary stories (Instagram and Facebook)",
    )
    parser.add_argument("--browser-media-path", help=argparse.SUPPRESS)
    parser.add_argument("--facebook-photo-manifest-stdin", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--facebook-capture-id", help=argparse.SUPPRESS)
    parser.add_argument("--facebook-guest-probe", help=argparse.SUPPRESS)
    parser.add_argument("--social-photo-manifest-stdin", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--no-update", action="store_true", help="Skip the read-only yt-dlp update availability check on startup")
    parser.add_argument("--self-update", action="store_true", help="Download, verify, and update the standalone JaneConverterEngine binary from the continuous release.")
    parser.add_argument("--check-updates", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--check-engine-updates", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--update-engine", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--check-ffmpeg-updates", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--hardware-snapshot-json", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--hardware-target-pid", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--validate-browser-capture", help=argparse.SUPPRESS)
    parser.add_argument("--capture-kind", choices=("image", "audio", "video", "stream", "model"), help=argparse.SUPPRESS)
    parser.add_argument("--compatibility-info", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--flp-inspect", help="Inspect an FL Studio project (.flp) and output JSON metadata")
    parser.add_argument("--flp-downgrade", help="Downgrade an FL Studio project (.flp) to a target version")
    parser.add_argument("--flp-target", default="21.2.3", help="Target FL Studio version or profile (e.g. 21.2.3, 24.2.2, 20.9.2, 12.5.1; default: 21.2.3)")
    parser.add_argument("--flp-build", type=int, default=None, help="Explicit target FL Studio build number (e.g. 4004)")
    parser.add_argument("--flp-output", help="Optional destination path for downgraded .flp project")
    parser.add_argument("--flp-overwrite", action="store_true", help="Overwrite original .flp file in-place (creates .bak backup)")
    parser.add_argument("--flp-detect-installed", action="store_true", help="Detect installed FL Studio versions and output JSON")
    parser.add_argument("--als-inspect", help="Inspect an Ableton Live project (.als) and output JSON metadata")
    parser.add_argument("--als-migrate", help="Migrate an Ableton Live project (.als) to a target version")
    parser.add_argument("--als-target", default="11", help="Target Ableton Live version or profile (e.g. 11, 10, 9; default: 11)")
    parser.add_argument("--als-output", help="Optional destination path for migrated .als project")
    parser.add_argument("--als-overwrite", action="store_true", help="Overwrite original .als file in-place (creates .backup)")
    parser.add_argument(
        "--rw-blender-detect",
        action="store_true",
        help="Detect the headless Blender install used by the RenderWare (.dff/.txd) pipeline and output JSON",
    )
    parser.add_argument("--rw-blender-path", default=None, help="Explicit Blender executable or install folder for the RenderWare pipeline")
    parser.add_argument(
        "--rw-setup-addons",
        action="store_true",
        help="Install and enable the mmd_tools and DragonFF Blender add-ons for the RenderWare pipeline, then output JSON",
    )
    parser.add_argument("--rw-inspect", default=None, help="Inspect a RenderWare .dff or .txd file and output JSON metadata")
    parser.add_argument("--rw-convert", default=None, help="Convert a 3D asset (.obj .stl .pmx .pmd .fbx .glb .gltf .dae .ply .blend .x3d), a model folder, or a .zip of one into a RenderWare .dff + .txd pair")
    parser.add_argument(
        "--rw-batch",
        nargs="+",
        metavar="PATH",
        default=None,
        help="Convert several 3D assets, .zip archives, or folders of models/.zip files into RenderWare .dff + .txd pairs and output JSON; exits 1 when any item fails",
    )
    parser.add_argument("--rw-output-dir", default=None, help="Optional destination folder for the converted .dff and .txd files")
    parser.add_argument("--rw-max-size-mb", type=float, default=None, help="Combined .dff + .txd size budget in MB for the RenderWare pair (default: the preset budget, 3.2 MB, or 8.0 MB for rw36/samp_skin)")
    parser.add_argument("--rw-verify-preview", action="store_true", help="Deeply validate the written RenderWare stream after conversion")
    parser.add_argument(
        "--rw-preset",
        default="gtasa",
        help="Target engine preset for conversion: gtasa (GTA: San Andreas), samp_skin (GTA SA / SA-MP rigged ped), gtavc (GTA: Vice City), gta3 (GTA III), rw36 (generic RenderWare 3.6); default: gtasa",
    )
    # Phase 2: multi-track streams, subtitles, surround audio, transform filters
    parser.add_argument("--probe-streams", metavar="PATH", default=None, help="Probe a media file and print detailed video/audio/subtitle/chapter JSON, then exit")
    parser.add_argument("--audio-tracks", default="default", help="Audio track selection: default, all, or comma-separated stream indexes like 0,2")
    parser.add_argument("--audio-channels", default="preserve", choices=sorted(SUPPORTED_AUDIO_CHANNELS), help="Audio channel handling: preserve, stereo, or mono")
    parser.add_argument("--subtitle-mode", default="auto", choices=sorted(SUPPORTED_SUBTITLE_MODES), help="Subtitle handling mode: auto, copy, convert, burn, extract, or strip")
    parser.add_argument("--subtitle-file", default=None, help="External subtitle file for copy, convert, or burn modes")
    parser.add_argument("--fps", type=float, default=None, help="Output video frame rate (positive number)")
    parser.add_argument("--crop", default=None, help="Crop video using W:H:X:Y or 'auto' cropdetect")
    parser.add_argument("--rotate", default="none", choices=sorted(SUPPORTED_ROTATIONS), help="Rotate or flip video")
    parser.add_argument("--deinterlace", default="off", choices=sorted(SUPPORTED_DEINTERLACE_MODES), help="Deinterlace filter mode")
    parser.add_argument("--watermark", default=None, help="Path to a watermark image overlaid on video")
    parser.add_argument("--watermark-pos", default="bottom-right", choices=sorted(SUPPORTED_WATERMARK_POSITIONS), help="Watermark overlay position")
    parser.add_argument("--custom-vf", default=None, help="Safe custom video filter chain (validated allowlist)")
    parser.add_argument("--custom-af", default=None, help="Safe custom audio filter chain (validated allowlist)")
    parser.add_argument("--concat", nargs="+", metavar="PATH", default=None, help="Concatenate multiple media files and print JSON status")
    parser.add_argument("--concat-output", default=None, help="Optional output path for --concat")
    # Phase 3b: image controls
    parser.add_argument("--image-capabilities", action="store_true", help="Print image format capability JSON and exit")
    parser.add_argument("--image-lossless", action="store_true", help="Encode images losslessly where the format supports it")
    parser.add_argument("--image-resize", default=None, help="Resize images using WxH or WxH:fit, WxH:fill, WxH:exact")
    parser.add_argument("--strip-metadata", action="store_true", help="Strip EXIF/XMP/GPS metadata from image output while keeping ICC profiles")
    parser.add_argument("--max-image-mp", type=float, default=100.0, help="Maximum image megapixel safety limit (default: 100)")
    parser.add_argument("--max-frames", type=int, default=500, help="Maximum animated image frames to keep (default: 500)")
    # Phase 4: general 3D mesh interchange
    parser.add_argument("--mesh-convert", default=None, help="Convert a 3D mesh file to another format and print JSON result")
    parser.add_argument("--mesh-format", default=None, help="Target 3D mesh format extension (glb, gltf, fbx, obj, stl, ply, dae, usdz, abc)")
    parser.add_argument("--mesh-output-dir", default=None, help="Optional output directory for --mesh-convert")
    parser.add_argument("--mesh-decimate", type=float, default=None, help="Optional decimation ratio for --mesh-convert (0.05-1.0)")
    parser.add_argument("--mesh-pack-textures", action="store_true", help="Pack textures alongside the converted 3D mesh")
    parser.add_argument("--mesh-blender-path", default=None, help="Explicit Blender executable or install folder for mesh conversion")
    # Phase 5: universal documents, data, archives, fonts
    parser.add_argument("--universal-detect", action="store_true", help="Print universal conversion capability JSON and exit")
    parser.add_argument("--universal-convert", default=None, help="Convert a document, data, archive, or font file and print JSON result")
    parser.add_argument("--to", dest="to", default=None, help="Target format extension for --universal-convert")
    parser.add_argument("--universal-output-dir", default=None, help="Optional output directory for --universal-convert")
    parser.add_argument("--version", action="version", version=f"JaneConverter {__version__}")

    args = parser.parse_args()
    if args.probe_streams:
        from .media_probe import probe_media_streams_detailed
        try:
            print(json.dumps(probe_media_streams_detailed(args.probe_streams)))
        except Exception as error:
            print(json.dumps({"error": str(error)}))
            sys.exit(1)
        return
    if args.image_capabilities:
        from .image_format import detect_image_capabilities
        try:
            print(json.dumps(detect_image_capabilities()))
        except Exception as error:
            print(json.dumps({"error": str(error)}))
            sys.exit(1)
        return
    if args.concat:
        from .transforms import concat_media_files
        try:
            inputs = list(args.concat)
            first_ext = os.path.splitext(inputs[0])[1].lower().lstrip(".") if inputs else ""
            target_format = str(args.format or "").strip().lower().lstrip(".")
            if (
                target_format in ("", "source", "original")
                or target_format not in SUPPORTED_AUDIO_FORMATS | SUPPORTED_VIDEO_FORMATS | SUPPORTED_SUBTITLE_FORMATS
                or (target_format == "mp3" and first_ext in SUPPORTED_VIDEO_FORMATS)
            ):
                target_format = first_ext
            output_path = args.concat_output
            if not output_path:
                concat_dir = args.output or DEFAULT_CONVERTED_DIR
                os.makedirs(concat_dir, exist_ok=True)
                stem = os.path.splitext(os.path.basename(inputs[0]))[0] or "concat"
                extension = target_format or "mkv"
                output_path = os.path.join(concat_dir, f"{stem}_concat.{extension}")
            result_path = concat_media_files(inputs, output_path, target_format=target_format or None)
            print(json.dumps({
                "success": True,
                "outputPath": result_path,
                "inputs": inputs,
                "targetFormat": target_format,
            }))
        except Exception as error:
            print(json.dumps({"success": False, "error": str(error)}))
            sys.exit(1)
        return
    if args.mesh_convert:
        from .mesh3d import convert_mesh
        source = str(args.mesh_convert).strip()
        target = str(args.mesh_format or "").strip().lstrip(".").lower()
        try:
            if not source or source.startswith("-"):
                raise ValueError(f"Source path cannot start with '-': {source}" if source else "Choose a 3D model file to convert.")
            if not target:
                raise ValueError("Choose a target 3D format.")
            if args.mesh_output_dir and str(args.mesh_output_dir).strip().startswith("-"):
                raise ValueError(f"Output directory cannot start with '-': {args.mesh_output_dir}")
            if args.mesh_blender_path and str(args.mesh_blender_path).strip().startswith("-"):
                raise ValueError(f"Blender path cannot start with '-': {args.mesh_blender_path}")
            result = convert_mesh(
                source,
                target,
                output_dir=args.mesh_output_dir,
                decimate_ratio=args.mesh_decimate,
                pack_textures=args.mesh_pack_textures,
                blender_path=args.mesh_blender_path,
            )
            print(json.dumps(result))
            if not result.get("success", False):
                sys.exit(1)
        except Exception as error:
            source_abs = os.path.abspath(source) if source else ""
            print(json.dumps({
                "success": False,
                "sourcePath": source_abs,
                "outputPath": "",
                "sourceFormat": os.path.splitext(source)[1].lower().lstrip("."),
                "targetFormat": target,
                "backend": "",
                "vertexCount": 0,
                "triangleCount": 0,
                "outputSizeBytes": 0,
                "error": str(error),
            }))
            sys.exit(1)
        return
    if args.universal_detect:
        from .universal import detect_universal_capabilities
        try:
            raw = detect_universal_capabilities()
            font_support = raw.get("fonttools") if isinstance(raw.get("fonttools"), dict) else {}
            pandoc = raw.get("pandoc") if isinstance(raw.get("pandoc"), dict) else {}
            libreoffice = raw.get("libreoffice") if isinstance(raw.get("libreoffice"), dict) else {}
            print(json.dumps({
                "families": ["documents", "data", "archives", "fonts"],
                "pandoc": {
                    "available": bool(pandoc.get("available")),
                    "path": str(pandoc.get("path") or ""),
                    "version": str(pandoc.get("version") or ""),
                },
                "libreoffice": {
                    "available": bool(libreoffice.get("available")),
                    "path": str(libreoffice.get("path") or ""),
                    "version": str(libreoffice.get("version") or ""),
                },
                "fonttools": bool(font_support.get("fontTools")) if font_support else bool(raw.get("fonttools")),
                "brotli": bool(font_support.get("brotli")) if font_support else bool(raw.get("brotli")),
                "py7zr": bool(raw.get("py7zr")),
                "zstandard": bool(raw.get("zstandard")),
            }))
        except Exception as error:
            print(json.dumps({"error": str(error)}))
            sys.exit(1)
        return
    if args.universal_convert:
        from .universal import convert_universal
        source = str(args.universal_convert).strip()
        target = str(args.to or "").strip().lstrip(".").lower()
        try:
            if not source or source.startswith("-"):
                raise ValueError(f"Source path cannot start with '-': {source}" if source else "Choose a document, data, archive or font file to convert.")
            if not target:
                raise ValueError("Choose a target format.")
            if args.universal_output_dir and str(args.universal_output_dir).strip().startswith("-"):
                raise ValueError(f"Output directory cannot start with '-': {args.universal_output_dir}")
            result = convert_universal(source, target, output_dir=args.universal_output_dir)
            print(json.dumps(result))
            if not result.get("success", False):
                sys.exit(1)
        except Exception as error:
            source_abs = os.path.abspath(source) if source else ""
            print(json.dumps({
                "success": False,
                "family": "",
                "sourcePath": source_abs,
                "outputPath": "",
                "sourceFormat": os.path.splitext(source)[1].lower().lstrip("."),
                "targetFormat": target,
                "backend": "",
                "outputSizeBytes": 0,
                "error": str(error),
            }))
            sys.exit(1)
        return
    if args.flp_detect_installed:
        from .flp import detect_installed_fl_studios
        try:
            installs = detect_installed_fl_studios()
            print(json.dumps(installs))
        except Exception as error:
            print(json.dumps({"error": str(error)}))
            sys.exit(1)
        return
    if args.flp_inspect:
        from .flp import inspect_flp_file
        try:
            info = inspect_flp_file(args.flp_inspect)
            print(json.dumps(info))
        except Exception as error:
            print(json.dumps({"error": str(error)}))
            sys.exit(1)
        return
    if args.flp_downgrade:
        from .flp import downgrade_flp_file
        try:
            summary = downgrade_flp_file(
                input_path=args.flp_downgrade,
                target_version_key=args.flp_target,
                target_build=args.flp_build,
                output_path=args.flp_output,
                overwrite=args.flp_overwrite,
            )
            print(json.dumps(summary))
        except Exception as error:
            print(json.dumps({"error": str(error)}))
            sys.exit(1)
        return
    if args.als_inspect:
        from .als import inspect_als_file
        try:
            info = inspect_als_file(args.als_inspect)
            print(json.dumps(info))
        except Exception as error:
            print(json.dumps({"error": str(error)}))
            sys.exit(1)
        return
    if args.als_migrate:
        from .als import migrate_als_file
        try:
            summary = migrate_als_file(
                source_path=args.als_migrate,
                target_version=args.als_target,
                output_path=args.als_output,
                overwrite=args.als_overwrite,
            )
            print(json.dumps(summary))
        except Exception as error:
            print(json.dumps({"error": str(error)}))
            sys.exit(1)
        return
    if args.rw_blender_detect:
        from .binaries import detect_blender_info
        from .renderware import blender_info_payload
        try:
            payload = blender_info_payload(detect_blender_info(args.rw_blender_path))
            print(json.dumps(payload))
        except Exception as error:
            print(json.dumps({"error": str(error)}))
            sys.exit(1)
        return
    if args.rw_setup_addons:
        from .renderware import setup_blender_addons
        try:
            payload = setup_blender_addons(blender_path=args.rw_blender_path)
            print(json.dumps(payload))
            if not payload.get("success"):
                sys.exit(1)
        except Exception as error:
            print(json.dumps({"success": False, "installed": [], "errors": [str(error)], "message": str(error), "blender": {}}))
            sys.exit(1)
        return
    if args.rw_inspect:
        from .renderware import inspect_rw_file
        try:
            print(json.dumps(inspect_rw_file(args.rw_inspect).to_camel_dict()))
        except Exception as error:
            print(json.dumps({"error": str(error)}))
            sys.exit(1)
        return
    if args.rw_convert:
        from .renderware import convert_3d_to_renderware, get_rw_preset
        try:
            max_size_mb = args.rw_max_size_mb
            if max_size_mb is None:
                max_size_mb = float(get_rw_preset(args.rw_preset)["default_max_size_mb"])
            result = convert_3d_to_renderware(
                input_path=args.rw_convert,
                output_dir=args.rw_output_dir,
                max_size_mb=max_size_mb,
                blender_path=args.rw_blender_path,
                verify_preview=args.rw_verify_preview,
                preset=args.rw_preset,
            )
            print(json.dumps(result.to_camel_dict()))
            if not result.success:
                sys.exit(1)
        except Exception as error:
            print(json.dumps({"success": False, "error": str(error)}))
            sys.exit(1)
        return
    if args.rw_batch:
        from .renderware import convert_3d_batch_to_renderware
        try:
            payload = convert_3d_batch_to_renderware(
                args.rw_batch,
                output_dir=args.rw_output_dir,
                max_size_mb=args.rw_max_size_mb,
                blender_path=args.rw_blender_path,
                verify_preview=args.rw_verify_preview,
                preset=args.rw_preset,
            )
            print(json.dumps(payload))
            if not payload["success"]:
                sys.exit(1)
        except Exception as error:
            print(json.dumps({"success": False, "error": str(error), "total": 0, "succeeded": 0, "failed": 0, "results": []}))
            sys.exit(1)
        return
    if args.compatibility_info:
        from .engine_override import get_active_yt_dlp_version
        extractor_version = get_active_yt_dlp_version() or "unknown"
        print(json.dumps({"applicationVersion": __version__, "bridgeProtocol": 2, "extractorVersion": extractor_version,
                          "captureValidation": True, "automaticBrowserSession": True}))
        return
    if args.validate_browser_capture:
        from .capture_validation import validate_capture
        print(json.dumps(validate_capture(args.validate_browser_capture, args.capture_kind)))
        return
    if args.hardware_snapshot_json:
        if not args.hardware_target_pid or args.hardware_target_pid < 1:
            parser.error("A valid target process is required for hardware telemetry.")
        from .hardware_snapshot import get_hardware_snapshot
        print(json.dumps(get_hardware_snapshot(args.hardware_target_pid)))
        return

    facebook_photo_manifest = None
    social_photo_manifest = None
    if args.facebook_photo_manifest_stdin:
        if args.playlist or args.list_playlist:
            parser.error("Facebook photo manifests cannot be combined with playlist mode.")
        try:
            facebook_photo_manifest = json.loads(sys.stdin.readline())
        except (json.JSONDecodeError, OSError) as error:
            parser.error(f"Could not read the Facebook photo manifest: {error}")
    if args.social_photo_manifest_stdin:
        if args.playlist or args.list_playlist or facebook_photo_manifest is not None:
            parser.error("Social photo manifests cannot be combined with playlist mode or Facebook photo manifests.")
        try:
            social_photo_manifest = json.loads(sys.stdin.readline())
        except (json.JSONDecodeError, OSError) as error:
            parser.error(f"Could not read the social photo manifest: {error}")
    if args.check_engine_updates:
        _load_lazy_names("check_for_engine_updates", "check_for_ffmpeg_updates")
        print(json.dumps({
            "engine": check_for_engine_updates(),
            "ffmpeg": check_for_ffmpeg_updates(),
        }))
        return
    if args.update_engine:
        _load_lazy_names("apply_engine_update")
        result = apply_engine_update()
        print(json.dumps(result))
        if not result.get("success"):
            sys.exit(1)
        return
    if args.facebook_guest_probe:
        _load_lazy_names("fetch_facebook_manifest")

        def _probe_progress(pct: float, msg: str) -> None:
            clean_msg = str(msg or "").replace("\r", " ").replace("\n", " ").strip()
            sys.stderr.write(f"__JANE_CAPTURE_PROGRESS__\t{float(pct):.4f}\t{clean_msg}\n")
            sys.stderr.flush()

        try:
            manifest = fetch_facebook_manifest(
                args.facebook_guest_probe,
                browser="guest",
                progress_callback=_probe_progress,
            )
            if manifest and manifest.get("media_kind") == "video":
                print(json.dumps({
                    "ok": True,
                    "media_kind": "video",
                    "title": manifest.get("title") or "Facebook Video",
                }))
            elif (
                manifest
                and manifest.get("media_kind") == "photo"
                and manifest.get("complete") is True
                and isinstance(manifest.get("photos"), list)
                and len(manifest["photos"]) >= 1
            ):
                print(json.dumps({
                    "ok": True,
                    "media_kind": "photo",
                    "title": manifest.get("title") or "Facebook Post",
                    "photos": manifest["photos"],
                }))
            else:
                print(json.dumps({"ok": False, "reason": "incomplete_or_unavailable"}))
        except Exception as error:
            print(json.dumps({"ok": False, "reason": str(error)}))
        return
    if args.check_ffmpeg_updates:
        _load_lazy_names("check_for_ffmpeg_updates")
        print(json.dumps({"ffmpeg": check_for_ffmpeg_updates()}))
        return
    if args.check_updates:
        _load_lazy_names("check_for_engine_updates", "check_for_ffmpeg_updates", "check_for_repo_updates")
        print(json.dumps({
            "engine": check_for_engine_updates(),
            "ffmpeg": check_for_ffmpeg_updates(),
            "repo": check_for_repo_updates(),
        }))
        return
    if args.self_update:
        from .updater import self_update_cli_engine
        result = self_update_cli_engine()
        print(json.dumps(result))
        sys.exit(0 if result.get("success") else 1)
    if not args.source:
        parser.error("the following arguments are required: --source/-s")
    _reject_renderware_source_misuse(args, parser)
    _load_lazy_names("is_url")
    args.format, args.bitrate = validate_cli_args(args, parser)

    if args.list_playlist and not is_url(args.source):
        parser.error("--list-playlist requires a URL.")

    try:
        initialize_app_data()
    except OSError as error:
        parser.error(str(error))

    if not args.no_update:
        _print_available_updates("AutoUpdate")

    save_cover = not args.no_cover_art
    save_meta = not args.no_metadata
    use_gpu = not args.no_gpu

    if args.no_browser_cookies:
        args.browser_session = "none"
    elif args.browser_cookies and args.browser_session in (None, "none"):
        args.browser_session = "auto"

    args.browser_session = normalize_browser_session(args.browser_session)

    if args.list_playlist:
        _load_lazy_names("fetch_playlist_entries")
        pdata = fetch_playlist_entries(
            args.source,
            auth_browser=args.browser_session,
            allow_ephemeral_stories=args.allow_ephemeral_stories,
            archival_fallback=args.archival_fallback,
        )
        def clean_field(value):
            return str(value or "").replace("\t", " ").replace("\r", " ").replace("\n", " ").strip()
        print(f"PLAYLIST\t{clean_field(pdata.get('playlist_title'))}")
        for entry in pdata.get("entries", []):
            print("ENTRY\t{}\t{}\t{}\t{}\t{}".format(
                entry.get("index", 0),
                clean_field(entry.get("title")),
                clean_field(entry.get("artist")),
                entry.get("duration_str", ""),
                clean_field(entry.get("url")),
            ))
        return

    if not args.playlist:
        _load_lazy_names("is_playlist_url")
    if args.playlist or is_playlist_url(args.source):
        _load_lazy_names("fetch_playlist_entries")
        print("[*] Detected playlist source. Fetching items...")
        pdata = fetch_playlist_entries(
            args.source,
            auth_browser=args.browser_session,
            allow_ephemeral_stories=args.allow_ephemeral_stories,
            archival_fallback=args.archival_fallback,
        )
        selected_entries = pdata["entries"]
        if args.playlist_indexes:
            selected_indexes = parse_playlist_indexes(args.playlist_indexes, len(selected_entries), parser)
            selected_entries = [entry for entry in selected_entries if entry.get("index") in selected_indexes]
        print(f"[*] Found {len(pdata['entries'])} tracks in '{pdata['playlist_title']}'. Converting {len(selected_entries)}...")
        summary = process_playlist_conversion(
            playlist_title=pdata["playlist_title"],
            selected_entries=selected_entries,
            output_dir=args.output,
            target_format=args.format,
            bitrate=args.bitrate,
            sample_rate=args.sample_rate,
            normalize_audio=args.normalize,
            resolution=args.resolution,
            use_nvenc=use_gpu,
            use_gpu=use_gpu,
            save_cover_art=save_cover,
            save_metadata=save_meta,
            keep_temp=args.keep_temp,
            content_category=args.category,
            auth_browser=args.browser_session,
            max_retries=args.retries,
            reconstruct_frequency_loss=args.reconstruct_frequency_loss,
            allow_ephemeral_stories=args.allow_ephemeral_stories,
            archival_fallback=args.archival_fallback,
            concurrency=args.concurrency,
            audio_bitrate=args.audio_bitrate,
            video_codec=args.video_codec,
            color_depth=args.color_depth,
            hdr_mode=args.hdr_mode,
            video_profile=args.video_profile,
                        audio_tracks=args.audio_tracks,
                        audio_channels=args.audio_channels,
                        subtitle_mode=args.subtitle_mode,
                        subtitle_file=args.subtitle_file,
                        crop=args.crop,
                        rotate=args.rotate,
                        deinterlace=args.deinterlace,
                        watermark=args.watermark,
                        watermark_pos=args.watermark_pos,
                        custom_vf=args.custom_vf,
                        custom_af=args.custom_af,
                        image_lossless=args.image_lossless,
                        image_resize=args.image_resize,
                        strip_metadata=args.strip_metadata,
                        max_image_mp=args.max_image_mp,
                        max_frames=args.max_frames,
        )
        failed = summary.get("failed_count", 0)
        successful = summary.get("successful_count", 0)
        if failed:
            print(f"[!] {failed} track(s) failed to convert.", flush=True)
            if successful == 0:
                sys.exit(1)
            else:
                print(f"[*] Partial completion: {successful} tracks converted, {failed} failed.", flush=True)
    else:
        refresh_callback = None
        if facebook_photo_manifest is not None and args.facebook_capture_id:
            fb_rpc_lock = threading.Lock()

            def request_facebook_refresh(photo_id: str) -> list[str]:
                request_id = uuid.uuid4().hex
                with fb_rpc_lock:
                    print(
                        f"__JANE_FB_REFRESH__{request_id}\t{photo_id}",
                        flush=True,
                    )
                    response_line = sys.stdin.readline()
                if not response_line:
                    return []
                try:
                    response = json.loads(response_line)
                except json.JSONDecodeError:
                    return []
                if not isinstance(response, dict) or response.get("requestId") != request_id:
                    return []
                urls = response.get("urls")
                if not isinstance(urls, list):
                    return []
                return [url for url in urls[:4] if isinstance(url, str)]

            refresh_callback = request_facebook_refresh

        process_conversion(
            source=args.source,
            output_dir=args.output,
            target_format=args.format,
            bitrate=args.bitrate,
            sample_rate=args.sample_rate,
            normalize_audio=args.normalize,
            resolution=args.resolution,
            use_nvenc=use_gpu,
            use_gpu=use_gpu,
            save_cover_art=save_cover,
            save_metadata=save_meta,
            keep_temp=args.keep_temp,
            content_category=args.category,
            auth_browser=args.browser_session,
            browser_media_path=args.browser_media_path,
            facebook_photo_manifest=facebook_photo_manifest,
            social_photo_manifest=social_photo_manifest,
            facebook_refresh_candidates=refresh_callback,
            allow_lossless_png_recovery=args.allow_lossless_png_recovery,
            start_time=args.start_time,
            end_time=args.end_time,
            reconstruct_frequency_loss=args.reconstruct_frequency_loss,
            allow_ephemeral_stories=args.allow_ephemeral_stories,
            archival_fallback=args.archival_fallback,
            audio_bitrate=args.audio_bitrate,
            video_codec=args.video_codec,
            color_depth=args.color_depth,
            hdr_mode=args.hdr_mode,
            video_profile=args.video_profile,
                        audio_tracks=args.audio_tracks,
                        audio_channels=args.audio_channels,
                        subtitle_mode=args.subtitle_mode,
                        subtitle_file=args.subtitle_file,
                        crop=args.crop,
                        rotate=args.rotate,
                        deinterlace=args.deinterlace,
                        watermark=args.watermark,
                        watermark_pos=args.watermark_pos,
                        custom_vf=args.custom_vf,
                        custom_af=args.custom_af,
                        image_lossless=args.image_lossless,
                        image_resize=args.image_resize,
                        strip_metadata=args.strip_metadata,
                        max_image_mp=args.max_image_mp,
                        max_frames=args.max_frames,
        )

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n[!] Interrupted by user.")
        sys.exit(130)
    except Exception as e:
        print(f"\n[!] Error: {e}")
        sys.exit(1)
