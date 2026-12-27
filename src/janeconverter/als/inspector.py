"""
Metadata inspector for Ableton Live (.als) project files.
"""

from __future__ import annotations

import gzip
import os
import re
import xml.etree.ElementTree as ET
from typing import Any, BinaryIO, Dict, Optional
from . import parser as _als_parser
from .models import AlsProject


class _BoundedXmlStream:
    """File-like wrapper enforcing a decompressed byte ceiling and safe prolog."""

    __slots__ = ("_stream", "_limit", "_total", "_prefix")

    def __init__(self, stream: BinaryIO, limit: int) -> None:
        self._stream = stream
        self._limit = limit
        self._total = 0
        prefix = stream.read(4096)
        if not prefix:
            raise _als_parser.AlsParseError("ALS file is empty.")
        self._total = len(prefix)
        if self._total > limit:
            raise _als_parser.AlsParseError(
                f"Decompressed ALS XML size ({self._total} bytes) exceeds maximum ceiling ({limit} bytes)."
            )
        _als_parser._reject_unsafe_xml(prefix)
        self._prefix = prefix

    def read(self, size: int = -1) -> bytes:
        if self._prefix:
            chunk = self._prefix
            if size is not None and size >= 0 and size < len(chunk):
                self._prefix = chunk[size:]
                return chunk[:size]
            self._prefix = b""
            return chunk
        if size is None or size < 0:
            chunk = self._stream.read(self._limit - self._total + 1)
        else:
            chunk = self._stream.read(size)
        if chunk:
            self._total += len(chunk)
            if self._total > self._limit:
                raise _als_parser.AlsParseError(
                    f"Decompressed ALS XML size ({self._total} bytes) exceeds maximum ceiling ({self._limit} bytes)."
                )
        return chunk


def inspect_als(project: AlsProject, file_path: Optional[str] = None) -> Dict[str, Any]:
    """Inspect an AlsProject and return structured project metadata."""
    effective_path = file_path or project.file_path or ""
    file_name = os.path.basename(effective_path) if effective_path else "Untitled Project.als"
    file_size = project.file_size
    if effective_path and os.path.isfile(effective_path):
        file_size = os.path.getsize(effective_path)

    project_title = os.path.splitext(file_name)[0] if file_name else "Untitled Project"

    return {
        "filePath": effective_path,
        "fileName": file_name,
        "fileSize": file_size,
        "creator": project.creator,
        "version": project.minor_version,
        "majorVersion": project.detected_major,
        "schemaChangeCount": project.schema_change_count,
        "revision": project.revision,
        "title": project_title,
        "bpm": project.bpm,
        "tracksCount": project.tracks_count,
        "tracks": project.track_names,
        "pluginsCount": project.plugins_count,
        "plugins": project.plugin_names,
    }


def _stream_inspect_als(stream: BinaryIO, file_path: str, file_size: int) -> Dict[str, Any]:
    """Extract ALS metadata via streaming iterparse with prompt element clearing."""
    limit = _als_parser.MAX_ALS_FILE_SIZE
    bounded = _BoundedXmlStream(stream, limit)

    creator = "Unknown"
    minor_ver = "Unknown"
    schema_count = "0"
    revision = ""
    bpm = 120.0
    found_bpm = False
    root_seen = False

    stack: list[str] = []
    tempo_depth = 0
    tracks_elem_depth = -1
    tracks_seen = False
    track_names: list[str] = []
    current_track: Optional[list[str]] = None
    plugin_names: set[str] = set()

    try:
        for event, elem in ET.iterparse(bounded, events=("start", "end")):
            tag = elem.tag
            if event == "start":
                if not root_seen:
                    root_seen = True
                    if tag != "Ableton":
                        raise _als_parser.AlsParseError(
                            f"Expected root tag <Ableton>, got <{tag}>."
                        )
                    creator = elem.attrib.get("Creator", "Unknown")
                    minor_ver = elem.attrib.get("MinorVersion", "Unknown")
                    schema_count = elem.attrib.get("SchemaChangeCount", "0")
                    revision = elem.attrib.get("Revision", "")

                depth = len(stack)
                if tempo_depth > 0 and not found_bpm and tag == "Manual" and "Value" in elem.attrib:
                    try:
                        bpm = round(float(elem.attrib["Value"]), 2)
                    except (ValueError, TypeError):
                        pass
                    found_bpm = True

                if tag == "Tempo":
                    tempo_depth += 1

                if tag == "PlugName" or tag == "PresetName":
                    val = elem.attrib.get("Value")
                    if val:
                        plugin_names.add(val)

                if not tracks_seen and tag == "Tracks":
                    tracks_seen = True
                    tracks_elem_depth = depth
                elif tracks_elem_depth >= 0 and depth == tracks_elem_depth + 1:
                    if "track" in tag.lower():
                        current_track = [tag, "", ""]
                elif current_track is not None and stack and stack[-1] == "Name":
                    if tag == "EffectiveName" and not current_track[1]:
                        val = elem.attrib.get("Value")
                        if val:
                            current_track[1] = val
                    elif tag == "UserName" and not current_track[2]:
                        val = elem.attrib.get("Value")
                        if val:
                            current_track[2] = val

                stack.append(tag)
            else:
                stack.pop()
                depth = len(stack)
                if tag == "Tempo":
                    tempo_depth -= 1
                if tracks_elem_depth >= 0:
                    if depth == tracks_elem_depth:
                        tracks_elem_depth = -1
                    elif depth == tracks_elem_depth + 1 and current_track is not None:
                        track_names.append(
                            current_track[1] or current_track[2] or current_track[0]
                        )
                        current_track = None
                elem.clear()
    except _als_parser.AlsParseError:
        raise
    except ET.ParseError as exc:
        raise _als_parser.AlsParseError(
            f"Corrupted XML structure in ALS project: {exc}"
        ) from exc

    detected_major = 0
    m_creator = re.search(r"Live\s+(\d+)", creator, re.I)
    if m_creator:
        detected_major = int(m_creator.group(1))
    elif minor_ver:
        m_minor = re.match(r"^(\d+)\.", minor_ver)
        if m_minor:
            detected_major = int(m_minor.group(1))

    sorted_plugins = sorted(plugin_names)
    file_name = os.path.basename(file_path) if file_path else "Untitled Project.als"
    project_title = os.path.splitext(file_name)[0] if file_name else "Untitled Project"

    return {
        "filePath": file_path,
        "fileName": file_name,
        "fileSize": file_size,
        "creator": creator,
        "version": minor_ver,
        "majorVersion": detected_major,
        "schemaChangeCount": schema_count,
        "revision": revision,
        "title": project_title,
        "bpm": bpm,
        "tracksCount": len(track_names),
        "tracks": track_names,
        "pluginsCount": len(sorted_plugins),
        "plugins": sorted_plugins,
    }


def inspect_als_file(path: str) -> Dict[str, Any]:
    """Parse and inspect an Ableton Live project from disk with bounded streaming."""
    if not os.path.isfile(path):
        raise FileNotFoundError(f"ALS file not found: {path}")

    limit = _als_parser.MAX_ALS_FILE_SIZE
    size = os.path.getsize(path)
    if size > limit:
        raise _als_parser.AlsParseError(
            f"ALS file size ({size} bytes) exceeds maximum ceiling ({limit} bytes)."
        )

    abs_path = os.path.abspath(path)
    with open(path, "rb") as raw_f:
        head = raw_f.read(400)
        if not head:
            raise _als_parser.AlsParseError("ALS file is empty.")
        raw_f.seek(0)
        if head[:2] == b"\x1f\x8b":
            try:
                with gzip.GzipFile(fileobj=raw_f, mode="rb") as gz_file:
                    return _stream_inspect_als(gz_file, abs_path, size)
            except _als_parser.AlsParseError:
                raise
            except Exception as exc:
                raise _als_parser.AlsParseError(
                    f"Could not decompress ALS project: {exc}"
                ) from exc
        elif b"<Ableton" in head[:200] or b"<\x00A\x00b\x00l\x00e\x00t\x00o\x00n\x00" in head[:400]:
            return _stream_inspect_als(raw_f, abs_path, size)
        else:
            raise _als_parser.AlsParseError(
                "File is not a valid gzip-compressed Ableton Live project."
            )
