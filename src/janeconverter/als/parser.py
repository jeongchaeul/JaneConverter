"""
Parser for Ableton Live (.als) gzip-compressed XML projects.
"""

from __future__ import annotations

import gzip
import io
import os
import re
import xml.etree.ElementTree as ET
from typing import Optional

from .models import AlsProject

MAX_ALS_FILE_SIZE = 256 * 1024 * 1024  # 256 MB safety ceiling


class AlsParseError(ValueError):
    """Raised when an ALS file cannot be decompressed or parsed."""
    pass


def _reject_unsafe_xml(xml_bytes: bytes) -> None:
    """Reject XML DTDs and entity declarations across UTF-8 and UTF-16 encodings."""
    prolog = xml_bytes[:4096].replace(b"\x00", b"").lower()
    if b"<!doctype" in prolog or b"<!entity" in prolog:
        raise AlsParseError("Unsafe XML DOCTYPE or ENTITY declarations are not permitted in ALS files.")


def _decompress_als_bytes(data: bytes) -> bytes:
    """Validate and decompress raw ALS bytes into XML bytes."""
    if not data:
        raise AlsParseError("ALS file is empty.")
    if len(data) > MAX_ALS_FILE_SIZE:
        raise AlsParseError(f"ALS data size ({len(data)} bytes) exceeds maximum ceiling ({MAX_ALS_FILE_SIZE} bytes).")

    # Decompress gzip stream with bounded ceiling to prevent decompression bombs
    try:
        if data[:2] == b"\x1f\x8b":
            with gzip.GzipFile(fileobj=io.BytesIO(data), mode="rb") as gz_file:
                xml_bytes = gz_file.read(MAX_ALS_FILE_SIZE + 1)
        elif b"<Ableton" in data[:200] or b"<\x00A\x00b\x00l\x00e\x00t\x00o\x00n\x00" in data[:400]:
            # Plain uncompressed XML (rare, but supported by Ableton in some dev/test builds)
            xml_bytes = data
        else:
            raise AlsParseError("File is not a valid gzip-compressed Ableton Live project.")
    except AlsParseError:
        raise
    except Exception as exc:
        raise AlsParseError(f"Could not decompress ALS project: {exc}") from exc

    if len(xml_bytes) > MAX_ALS_FILE_SIZE:
        raise AlsParseError(
            f"Decompressed ALS XML size ({len(xml_bytes)} bytes) exceeds maximum ceiling ({MAX_ALS_FILE_SIZE} bytes)."
        )
    _reject_unsafe_xml(xml_bytes)
    return xml_bytes


def _decode_xml_bytes(xml_bytes: bytes) -> str:
    """Decode XML bytes into a string using UTF-16/UTF-8/Latin-1 detection."""
    try:
        if xml_bytes.startswith((b"\xff\xfe", b"\xfe\xff")) or b"\x00" in xml_bytes[:100]:
            return xml_bytes.decode("utf-16", errors="replace")
        return xml_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return xml_bytes.decode("latin-1", errors="replace")


def _extract_als_metadata(root: ET.Element) -> dict:
    """Extract version, BPM, track names, and plugin names in a single tree pass."""
    creator = root.attrib.get("Creator", "Unknown")
    major_ver = root.attrib.get("MajorVersion", "5")
    minor_ver = root.attrib.get("MinorVersion", "Unknown")
    schema_count = root.attrib.get("SchemaChangeCount", "0")
    revision = root.attrib.get("Revision", "")

    detected_major = 0
    m_creator = re.search(r"Live\s+(\d+)", creator, re.I)
    if m_creator:
        detected_major = int(m_creator.group(1))
    elif minor_ver:
        m_minor = re.match(r"^(\d+)\.", minor_ver)
        if m_minor:
            detected_major = int(m_minor.group(1))

    bpm = 120.0
    found_bpm = False
    tracks_found = False
    track_names: list[str] = []
    plugin_names: set[str] = set()

    # Iterative DFS in document order: (element, in_tempo, track_slot_idx, parent_is_name)
    # track_slot_idx >= 0 means we are inside track_names[track_slot_idx]
    track_eff: list[str] = []
    track_user: list[str] = []
    track_tags: list[str] = []

    stack: list[tuple[ET.Element, bool, int, bool]] = [(root, False, -1, False)]
    while stack:
        elem, in_tempo, track_idx, parent_is_name = stack.pop()
        tag = elem.tag

        if in_tempo and not found_bpm and tag == "Manual" and "Value" in elem.attrib:
            try:
                bpm = round(float(elem.attrib["Value"]), 2)
            except (ValueError, TypeError):
                pass
            found_bpm = True

        if tag == "PlugName":
            val = elem.attrib.get("Value")
            if val:
                plugin_names.add(val)
        elif tag == "PresetName":
            val = elem.attrib.get("Value")
            if val:
                plugin_names.add(val)

        if track_idx >= 0 and parent_is_name:
            if tag == "EffectiveName" and not track_eff[track_idx]:
                val = elem.attrib.get("Value")
                if val:
                    track_eff[track_idx] = val
            elif tag == "UserName" and not track_user[track_idx]:
                val = elem.attrib.get("Value")
                if val:
                    track_user[track_idx] = val

        next_in_tempo = in_tempo or tag == "Tempo"
        next_parent_is_name = tag == "Name"

        if not tracks_found and tag == "Tracks":
            tracks_found = True
            children = list(elem)
            for child in reversed(children):
                if "track" in child.tag.lower():
                    idx = len(track_tags)
                    track_tags.append(child.tag)
                    track_eff.append("")
                    track_user.append("")
                    stack.append((child, next_in_tempo, idx, False))
                else:
                    stack.append((child, next_in_tempo, -1, False))
            continue

        children = list(elem)
        if children:
            for child in reversed(children):
                stack.append((child, next_in_tempo, track_idx, next_parent_is_name))

    # Reverse track entries because children were pushed in reversed order
    for idx in range(len(track_tags) - 1, -1, -1):
        name_val = track_eff[idx] or track_user[idx] or track_tags[idx]
        track_names.append(name_val)

    return {
        "creator": creator,
        "major_version": major_ver,
        "minor_version": minor_ver,
        "schema_change_count": schema_count,
        "revision": revision,
        "detected_major": detected_major,
        "bpm": bpm,
        "track_names": track_names,
        "plugin_names": sorted(plugin_names),
    }


def parse_als_with_root(data: bytes, file_path: Optional[str] = None, *, keep_raw_xml: bool = False) -> tuple[AlsProject, ET.Element]:
    """Parse raw ALS bytes into ``(AlsProject, root_element)`` without double-parsing."""
    xml_bytes = _decompress_als_bytes(data)
    xml_text = _decode_xml_bytes(xml_bytes) if keep_raw_xml else ""
    try:
        root = ET.fromstring(xml_text if keep_raw_xml else xml_bytes)
    except ET.ParseError as exc:
        raise AlsParseError(f"Corrupted XML structure in ALS project: {exc}") from exc

    if root.tag != "Ableton":
        raise AlsParseError(f"Expected root tag <Ableton>, got <{root.tag}>.")

    meta = _extract_als_metadata(root)
    project = AlsProject(
        file_path=file_path,
        file_size=len(data),
        creator=meta["creator"],
        major_version=meta["major_version"],
        minor_version=meta["minor_version"],
        schema_change_count=meta["schema_change_count"],
        revision=meta["revision"],
        detected_major=meta["detected_major"],
        bpm=meta["bpm"],
        tracks_count=len(meta["track_names"]),
        track_names=meta["track_names"],
        plugins_count=len(meta["plugin_names"]),
        plugin_names=meta["plugin_names"],
        raw_xml=xml_text,
    )
    return project, root


def parse_als(data: bytes, file_path: Optional[str] = None, *, keep_raw_xml: bool = True) -> AlsProject:
    """Parse raw bytes of an Ableton Live (.als) project into an AlsProject."""
    project, _root = parse_als_with_root(data, file_path=file_path, keep_raw_xml=keep_raw_xml)
    return project


def parse_als_file(path: str) -> AlsProject:
    """Read and parse an Ableton Live (.als) project from disk."""
    if not os.path.isfile(path):
        raise FileNotFoundError(f"ALS file not found: {path}")

    size = os.path.getsize(path)
    if size > MAX_ALS_FILE_SIZE:
        raise AlsParseError(f"ALS file size ({size} bytes) exceeds maximum ceiling ({MAX_ALS_FILE_SIZE} bytes).")

    with open(path, "rb") as f:
        data = f.read()

    return parse_als(data, file_path=os.path.abspath(path))
