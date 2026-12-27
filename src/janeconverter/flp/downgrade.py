"""
Downgrade engine for FL Studio (.flp) projects.
Performs binary surgical patching of version signatures, build numbers,
extended playlist records, and chunk lengths with bit-perfect reliability.
"""

import os
import re
import shutil
import struct
import threading
from typing import Any, Dict, Optional, Tuple

from .models import FLPProject, KNOWN_FL_VERSIONS, write_varint
from .parser import _read_varint, count_flp_events, parse_flp


TARGET_PROFILES: Dict[str, Dict[str, Any]] = {
    "24": {
        "major": 24,
        "version": "24.1.2",
        "build": 4398,
        "version_string": "24.1.2.4398\x00",
        "label": "FL Studio 24 (24.1.2 [build 4398])",
    },
    "21": {
        "major": 21,
        "version": "21.2.3",
        "build": 4004,
        "version_string": "21.2.3.4004\x00",
        "label": "FL Studio 21 (21.2.3 [build 4004])",
    },
    "20": {
        "major": 20,
        "version": "20.9.2",
        "build": 2963,
        "version_string": "20.9.2.2963\x00",
        "label": "FL Studio 20 (20.9.2 [build 2963])",
    },
    "12": {
        "major": 12,
        "version": "12.5.1",
        "build": 165,
        "version_string": "12.5.1.165\x00",
        "label": "FL Studio 12 (12.5.1 [build 165])",
    },
}


def normalize_target_key(target: str) -> str:
    """Normalize target string (e.g., '24', 'fl24', '24.1' -> '24')."""
    clean = target.lower().replace("fl studio", "").replace("fl", "").replace("studio", "").strip()
    if clean.startswith("24"):
        return "24"
    if clean.startswith("21"):
        return "21"
    if clean.startswith("20"):
        return "20"
    if clean.startswith("12"):
        return "12"
    return clean if clean in TARGET_PROFILES else "21"


def resolve_target(
    target_version: str,
    target_build: Optional[int] = None,
) -> Tuple[str, int, int, str, str]:
    """
    Resolve target version string and build number.
    Returns (version_str, build_int, major_int, label_str, profile_key).
    """
    clean_target = (
        target_version.lower()
        .replace("fl studio", "")
        .replace("fl", "")
        .replace("studio", "")
        .strip()
    )

    # 1. Target profile key direct match (e.g. "24", "21", "20", "12")
    norm_key = normalize_target_key(target_version)
    if clean_target in TARGET_PROFILES and target_build is None:
        profile = TARGET_PROFILES[clean_target]
        return (
            profile["version"],
            profile["build"],
            profile["major"],
            profile["label"],
            clean_target,
        )

    # 2. If target string has 4 segments (e.g. "21.2.3.4004")
    parts = clean_target.split(".")
    if len(parts) >= 4 and parts[3].isdigit():
        base_ver = ".".join(parts[:3])
        build = int(parts[3]) if target_build is None else int(target_build)
        major = int(parts[0]) if parts[0].isdigit() else 21
        key = str(major)
        return base_ver, build, major, f"FL Studio {base_ver} (Build {build})", key

    # 3. If explicit target_build was supplied with version string
    if target_build is not None and target_build > 0:
        base_ver = clean_target or "21.2.3"
        major = int(base_ver.split(".")[0]) if base_ver.split(".")[0].isdigit() else 21
        key = str(major)
        return base_ver, int(target_build), major, f"FL Studio {base_ver} (Build {target_build})", key

    # 4. Match exact version against KNOWN_FL_VERSIONS
    for entry in KNOWN_FL_VERSIONS:
        if entry["version"] == clean_target:
            b_ver = entry["version"]
            b_build = entry["build"]
            b_maj = int(b_ver.split(".")[0])
            return b_ver, b_build, b_maj, f"FL Studio {b_ver} (Build {b_build})", str(b_maj)

    # 5. Target profile fallback
    profile = TARGET_PROFILES.get(norm_key, TARGET_PROFILES["21"])
    return (
        profile["version"],
        profile["build"],
        profile["major"],
        profile["label"],
        norm_key,
    )


def downgrade_flp_bytes(
    raw_data: bytes,
    target_version: str = "21.2.3",
    target_build: Optional[int] = None,
) -> Tuple[bytes, Dict[str, Any]]:
    """
    Downgrade binary FLP project data in-place with bit-perfect surgical precision.
    Returns (downgraded_bytes, summary_dict).
    """
    if len(raw_data) < 22 or raw_data[:4] != b"FLhd":
        raise ValueError("Invalid FLP header: not a valid FL Studio project file.")

    flhd_len = struct.unpack("<I", raw_data[4:8])[0]
    if flhd_len < 6 or 8 + flhd_len > len(raw_data):
        raise ValueError("Invalid FLP header: truncated FLhd chunk.")

    fldt_idx = raw_data.find(b"FLdt", 8 + flhd_len)
    if fldt_idx == -1:
        fldt_idx = raw_data.find(b"FLdt")
    if fldt_idx == -1 or fldt_idx + 8 > len(raw_data):
        raise ValueError("Invalid FLP structure: missing or truncated FLdt data chunk.")

    orig_fldt_len = struct.unpack("<I", raw_data[fldt_idx + 4 : fldt_idx + 8])[0]
    trailing_chunk_len = max(0, len(raw_data) - (fldt_idx + 8 + orig_fldt_len))

    base_ver, target_b_int, target_maj, target_lbl, profile_key = resolve_target(
        target_version, target_build
    )

    data = bytearray(raw_data)
    records_adjusted = 0

    # 1. Parse source version and event 0xC7 (FLVersion ASCII string)
    search_start = (fldt_idx + 8) if (0 <= fldt_idx < len(data)) else 0
    match_c7 = re.search(rb"\xc7([\x01-\x7f])([0-9]+\.[0-9]+\.[0-9]+[^\x00]*\x00)", data[search_start:search_start + 1024])
    c7_offset_bias = search_start
    source_ver_full = "Unknown"
    source_major = 0
    source_build = 0

    if match_c7 and match_c7.group(1)[0] == len(match_c7.group(2)):
        source_ver_full = match_c7.group(2).rstrip(b"\x00").decode("ascii", errors="ignore")
        old_c7_match = match_c7.group(0)
        s_parts = source_ver_full.split(".")
        if s_parts and s_parts[0].isdigit():
            source_major = int(s_parts[0])
        if len(s_parts) >= 4 and s_parts[3].isdigit():
            source_build = int(s_parts[3])

        target_ver_str = f"{base_ver}.{target_b_int}\x00"
        target_ver_bytes = target_ver_str.encode("ascii")
        new_c7_event = b"\xc7" + write_varint(len(target_ver_bytes)) + target_ver_bytes

        # Replace 0xC7 in header in-place
        c7_pos = match_c7.start() + c7_offset_bias
        if 0 <= c7_pos < len(data):
            data[c7_pos : c7_pos + len(old_c7_match)] = new_c7_event

    # 2. Patch Event 0x9F (FLBuild DWORD) via event-aligned traversal first, falling back to raw scan
    new_build_payload = b"\x9f" + struct.pack("<I", target_b_int)
    patched_9f = False

    cur_fldt_idx = data.find(b"FLdt", 8 + flhd_len)
    if cur_fldt_idx == -1:
        cur_fldt_idx = data.find(b"FLdt")
    if cur_fldt_idx != -1 and cur_fldt_idx + 8 < len(data):
        scan_pos = cur_fldt_idx + 8
        scan_end = min(len(data), cur_fldt_idx + 4096)
        try:
            for _ in range(64):
                if scan_pos >= scan_end:
                    break
                ev_pos = scan_pos
                ev_id = data[scan_pos]
                scan_pos += 1
                if ev_id < 64:
                    if scan_pos + 1 > scan_end:
                        break
                    scan_pos += 1
                elif ev_id < 128:
                    if scan_pos + 2 > scan_end:
                        break
                    scan_pos += 2
                elif ev_id < 192:
                    if scan_pos + 4 > scan_end:
                        break
                    if ev_id == 0x9F:
                        cur_val = struct.unpack_from("<I", data, scan_pos)[0]
                        if 10 <= cur_val <= 99999:
                            data[ev_pos : ev_pos + 5] = new_build_payload
                            patched_9f = True
                            break
                    scan_pos += 4
                else:
                    vlen, scan_pos = _read_varint(data, scan_pos, scan_end)
                    if scan_pos + vlen > scan_end:
                        break
                    scan_pos += vlen
        except Exception:
            pass

    if not patched_9f and source_build > 0:
        old_build_payload = b"\x9f" + struct.pack("<I", source_build)
        pos_9f = data.find(old_build_payload)
        if pos_9f != -1 and pos_9f < 1024:
            data[pos_9f : pos_9f + len(old_build_payload)] = new_build_payload
            patched_9f = True

    # 3. Patch UTF-16LE version strings in header (Events 0xC0, 0xC8, etc.)
    fl_needle = "FL Studio ".encode("utf-16le")
    search_window = min(4096, len(data))
    header_portion = bytes(data[:search_window])
    idx = header_portion.find(fl_needle)

    if idx != -1:
        ev_start = idx - 1
        while ev_start >= max(0, idx - 4):
            if data[ev_start] in (0xC0, 0xC8, 0xC7):
                break
            ev_start -= 1

        if ev_start >= 0 and data[ev_start] in (0xC0, 0xC8):
            ev_id = data[ev_start]
            str_end = idx
            while str_end + 1 < search_window:
                if data[str_end : str_end + 2] == b"\x00\x00":
                    str_end += 2
                    break
                str_end += 2

            expected_varint = write_varint(str_end - idx)
            if bytes(data[ev_start + 1 : idx]) == expected_varint and str_end <= search_window:
                try:
                    old_text = bytes(data[idx:str_end]).decode("utf-16le").rstrip("\x00")
                    has_double_build = old_text.count(".") >= 4
                    if has_double_build:
                        new_text = f"FL Studio {base_ver}.{target_b_int}.{target_b_int}\x00"
                    else:
                        new_text = f"FL Studio {base_ver}.{target_b_int}\x00"

                    new_text_bytes = new_text.encode("utf-16le")
                    new_chunk = (
                        bytes([ev_id])
                        + write_varint(len(new_text_bytes))
                        + new_text_bytes
                    )

                    data[ev_start:str_end] = new_chunk
                except (ValueError, KeyError, IndexError):
                    pass

    # Synchronize FLdt chunk length after header event edits before Step 4
    new_fldt_idx = data.find(b"FLdt", 8 + flhd_len)
    if new_fldt_idx == -1:
        new_fldt_idx = data.find(b"FLdt")
    if new_fldt_idx != -1 and len(data) >= new_fldt_idx + 8:
        pre_step4_len = max(0, len(data) - (new_fldt_idx + 8) - trailing_chunk_len)
        data[new_fldt_idx + 4 : new_fldt_idx + 8] = struct.pack("<I", pre_step4_len)

    # 4. Truncate modern 80-byte playlist clip arrangement records (Event 0xD4 / 212)
    if source_major >= 25 and target_maj <= 24:
        if new_fldt_idx != -1 and len(data) >= new_fldt_idx + 8:
            old_fldt_len = struct.unpack_from("<I", data, new_fldt_idx + 4)[0]
            fldt_start = new_fldt_idx + 8
            fldt_end = fldt_start + old_fldt_len
            view = memoryview(data)
            pos = fldt_start
            out_buf: bytearray | None = None
            changed_records = 0

            try:
                while pos < fldt_end:
                    ev_start = pos
                    ev_id = view[pos]
                    pos += 1
                    if ev_id < 64:
                        if pos + 1 > fldt_end:
                            raise ValueError("Truncated 1-byte FLP event")
                        pos += 1
                    elif ev_id < 128:
                        if pos + 2 > fldt_end:
                            raise ValueError("Truncated 2-byte FLP event")
                        pos += 2
                    elif ev_id < 192:
                        if pos + 4 > fldt_end:
                            raise ValueError("Truncated 4-byte FLP event")
                        pos += 4
                    else:
                        var_len, payload_start = _read_varint(view, pos, fldt_end)
                        payload_end = payload_start + var_len
                        if payload_end > fldt_end:
                            raise ValueError("Truncated variable-length FLP event")
                        pos = payload_end
                        if ev_id == 212 and var_len > 0 and var_len % 80 == 0:
                            num_recs = var_len // 80
                            if out_buf is None:
                                out_buf = bytearray()
                                out_buf.extend(view[fldt_start:ev_start])
                            new_payload_len = num_recs * 60
                            out_buf.append(212)
                            out_buf.extend(write_varint(new_payload_len))
                            for r in range(num_recs):
                                rec_off = payload_start + r * 80
                                out_buf.extend(view[rec_off : rec_off + 60])
                            changed_records += num_recs
                            continue
                    if out_buf is not None:
                        out_buf.extend(view[ev_start:pos])

                del view
                if changed_records > 0 and out_buf is not None:
                    data[fldt_start:fldt_end] = out_buf
                    records_adjusted += changed_records
            except Exception:
                del view

    # 5. Synchronize FLdt chunk length
    new_fldt_idx = data.find(b"FLdt", 8 + flhd_len)
    if new_fldt_idx == -1:
        new_fldt_idx = data.find(b"FLdt")
    if new_fldt_idx != -1 and len(data) >= new_fldt_idx + 8:
        payload_length = max(0, len(data) - (new_fldt_idx + 8) - trailing_chunk_len)
        data[new_fldt_idx + 4 : new_fldt_idx + 8] = struct.pack("<I", payload_length)

    summary = {
        "success": True,
        "sourceVersion": source_ver_full,
        "sourceMajor": source_major,
        "sourceBuild": source_build,
        "targetVersion": base_ver,
        "targetBuild": target_b_int,
        "targetMajor": target_maj,
        "targetProfile": profile_key,
        "targetLabel": target_lbl,
        "recordsAdjusted": records_adjusted,
        "eventsCount": 0,
        "outputSizeBytes": len(data),
    }

    return bytes(data), summary


def downgrade_flp(
    project: FLPProject,
    target_version_key: str = "24",
    target_build: Optional[int] = None,
    source_path: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Downgrade an FLPProject in-memory to target version profile.
    Returns (new_project, summary_dict) with object model compatibility.
    """
    raw_bytes = project.to_bytes()
    downgraded_bytes, summary = downgrade_flp_bytes(
        raw_bytes,
        target_version=target_version_key,
        target_build=target_build,
    )
    new_project = parse_flp(downgraded_bytes)
    summary["eventsCount"] = len(new_project.events)

    return {
        "project": new_project,
        "summary": summary,
    }


def downgrade_flp_file(
    input_path: str,
    target_version_key: str = "21.2.3",
    target_build: Optional[int] = None,
    output_path: Optional[str] = None,
    overwrite: bool = False,
) -> Dict[str, Any]:
    """Read an FLP file, downgrade it to target version & build, and write to disk."""
    from .parser import FLPParseError, MAX_FLP_FILE_SIZE
    if not os.path.exists(input_path):
        raise FileNotFoundError(f"Input FLP file not found: {input_path}")
    file_size = os.path.getsize(input_path)
    if file_size > MAX_FLP_FILE_SIZE:
        raise FLPParseError(f"FLP file size ({file_size} bytes) exceeds maximum limit ({MAX_FLP_FILE_SIZE} bytes).")

    with open(input_path, "rb") as f:
        raw_bytes = f.read()

    downgraded_bytes, summary = downgrade_flp_bytes(
        raw_bytes,
        target_version=target_version_key,
        target_build=target_build,
    )

    backup_path: Optional[str] = None

    if overwrite or (output_path and os.path.abspath(output_path) == os.path.abspath(input_path)):
        target_dest = input_path
        backup_path = f"{input_path}.bak"
        if os.path.exists(backup_path):
            idx = 2
            while os.path.exists(f"{input_path}.bak.{idx}"):
                idx += 1
            backup_path = f"{input_path}.bak.{idx}"
        shutil.copy2(input_path, backup_path)
    elif output_path:
        target_dest = output_path
    else:
        base, ext = os.path.splitext(input_path)
        target_dest = f"{base}_downgraded_FL{summary['targetVersion']}{ext}"

    out_dir = os.path.dirname(os.path.abspath(target_dest))
    if out_dir and not os.path.exists(out_dir):
        os.makedirs(out_dir, exist_ok=True)

    temp_target = f"{target_dest}.tmp.{os.getpid()}.{threading.get_ident()}"
    try:
        with open(temp_target, "wb") as f:
            f.write(downgraded_bytes)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp_target, target_dest)
    except Exception:
        if os.path.exists(temp_target):
            try:
                os.remove(temp_target)
            except OSError:
                pass
        raise

    # Calculate actual event count for summary without full object allocation
    try:
        summary["eventsCount"] = count_flp_events(downgraded_bytes)
    except Exception:
        summary["eventsCount"] = 0

    summary["sourcePath"] = input_path
    summary["outputPath"] = target_dest
    summary["backupPath"] = backup_path
    summary["outputSizeBytes"] = len(downgraded_bytes)

    return summary
