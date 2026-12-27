"""
Binary parser for Image-Line FL Studio (.flp) projects.
Parses FLhd header and FLdt event stream into structured objects.
"""

import io
import os
import struct
from typing import BinaryIO, FrozenSet, List, Tuple
from .models import FLPEvent, FLPProject

MAX_FLP_FILE_SIZE = 512 * 1024 * 1024  # 512 MB safety ceiling for project metadata
_U32_STRUCT = struct.Struct("<I")
_FLHD_STRUCT = struct.Struct("<HHH")


class FLPParseError(ValueError):
    """Raised when an FLP file has invalid headers or corrupted byte stream."""
    pass


def parse_varint(stream: BinaryIO) -> int:
    """Read a little-endian 7-bit variable length quantity (Varint) from a stream."""
    value = 0
    shift = 0
    while True:
        b_raw = stream.read(1)
        if not b_raw:
            raise FLPParseError("Unexpected end of file while reading variable length integer.")
        b = b_raw[0]
        value |= (b & 0x7F) << shift
        shift += 7
        if (b & 0x80) == 0:
            break
        if shift > 35:  # Safeguard against malformed streams
            raise FLPParseError("Varint overflow detected in FLP event.")
    return value


def _read_varint(buf: bytes | bytearray | memoryview, pos: int, end: int) -> Tuple[int, int]:
    """Read a little-endian 7-bit varint from ``buf[pos:end]``, returning ``(value, new_pos)``."""
    value = 0
    shift = 0
    while True:
        if pos >= end:
            raise FLPParseError("Unexpected end of file while reading variable length integer.")
        b = buf[pos]
        pos += 1
        value |= (b & 0x7F) << shift
        shift += 7
        if (b & 0x80) == 0:
            return value, pos
        if shift > 35:
            raise FLPParseError("Varint overflow detected in FLP event.")


def count_flp_events(data: bytes | bytearray | memoryview) -> int:
    """Count events in raw FLP bytes without allocating FLPEvent objects or payloads."""
    total_len = len(data)
    if total_len < 8 or data[:4] != b"FLhd":
        raise FLPParseError("Invalid FLP header magic: expected b'FLhd'.")
    flhd_len = _U32_STRUCT.unpack_from(data, 4)[0]
    if flhd_len < 6 or flhd_len > max(0, total_len - 8):
        raise FLPParseError(f"Invalid FLhd chunk length: {flhd_len}.")

    pos = 8 + flhd_len
    count = 0
    view = memoryview(data) if not isinstance(data, memoryview) else data
    while pos < total_len:
        if pos + 4 > total_len:
            raise FLPParseError("Truncated chunk header.")
        chunk_magic = view[pos : pos + 4]
        pos += 4
        if pos + 4 > total_len:
            raise FLPParseError("Truncated chunk length.")
        chunk_len = _U32_STRUCT.unpack_from(view, pos)[0]
        pos += 4
        chunk_end = pos + chunk_len
        if chunk_end > total_len:
            raise FLPParseError(
                f"Chunk declared length {chunk_len} exceeds remaining size ({total_len - pos} bytes)."
            )
        if chunk_magic == b"FLdt":
            while pos < chunk_end:
                ev_id = view[pos]
                pos += 1
                if ev_id < 64:
                    if pos + 1 > chunk_end:
                        raise FLPParseError(f"Truncated 1-byte event payload for event {ev_id}.")
                    pos += 1
                elif ev_id < 128:
                    if pos + 2 > chunk_end:
                        raise FLPParseError(f"Truncated 2-byte event payload for event {ev_id}.")
                    pos += 2
                elif ev_id < 192:
                    if pos + 4 > chunk_end:
                        raise FLPParseError(f"Truncated 4-byte event payload for event {ev_id}.")
                    pos += 4
                else:
                    var_len, pos = _read_varint(view, pos, chunk_end)
                    if var_len > chunk_end - pos:
                        raise FLPParseError(
                            f"Truncated variable-length payload for event {ev_id}: expected {var_len} bytes, "
                            f"but only {chunk_end - pos} remain in chunk."
                        )
                    pos += var_len
                count += 1
        else:
            pos = chunk_end
    return count


def parse_flp_selected_stream(
    stream: BinaryIO, total_len: int, keep_ids: FrozenSet[int]
) -> Tuple[int, int, int, List[FLPEvent], int]:
    """Parse header and materialize only events whose ID is in ``keep_ids``.

    Returns ``(format, channels, ppq, kept_events, total_event_count)``.
    """
    flhd_magic = stream.read(4)
    if flhd_magic != b"FLhd":
        raise FLPParseError(f"Invalid FLP header magic: expected b'FLhd', got {flhd_magic!r}")

    flhd_len_raw = stream.read(4)
    if len(flhd_len_raw) < 4:
        raise FLPParseError("Truncated FLhd header length.")
    flhd_len = _U32_STRUCT.unpack(flhd_len_raw)[0]
    if flhd_len < 6 or flhd_len > max(0, total_len - 8):
        raise FLPParseError(f"Invalid FLhd chunk length: {flhd_len}.")

    flhd_data = stream.read(flhd_len)
    if len(flhd_data) < flhd_len:
        raise FLPParseError("Truncated FLhd chunk payload.")

    fmt, channels, ppq = _FLHD_STRUCT.unpack_from(flhd_data, 0)

    events: List[FLPEvent] = []
    append_event = events.append
    total_events = 0
    while True:
        chunk_magic = stream.read(4)
        if not chunk_magic:
            break
        if len(chunk_magic) < 4:
            raise FLPParseError(f"Truncated chunk header: {chunk_magic!r}")
        chunk_len_raw = stream.read(4)
        if len(chunk_len_raw) < 4:
            raise FLPParseError(f"Truncated chunk length for {chunk_magic!r}.")
        chunk_len = _U32_STRUCT.unpack(chunk_len_raw)[0]
        remaining = total_len - stream.tell()
        if chunk_len > remaining:
            raise FLPParseError(
                f"Chunk {chunk_magic!r} declared length {chunk_len} exceeds remaining stream size ({remaining} bytes)."
            )

        if chunk_magic == b"FLdt":
            chunk_bytes = stream.read(chunk_len)
            if len(chunk_bytes) < chunk_len:
                raise FLPParseError("Truncated FLdt chunk payload.")
            pos = 0
            while pos < chunk_len:
                ev_id = chunk_bytes[pos]
                pos += 1
                if ev_id < 64:
                    end = pos + 1
                    if end > chunk_len:
                        raise FLPParseError(f"Truncated 1-byte event payload for event {ev_id}.")
                elif ev_id < 128:
                    end = pos + 2
                    if end > chunk_len:
                        raise FLPParseError(f"Truncated 2-byte event payload for event {ev_id}.")
                elif ev_id < 192:
                    end = pos + 4
                    if end > chunk_len:
                        raise FLPParseError(f"Truncated 4-byte event payload for event {ev_id}.")
                else:
                    var_len, pos = _read_varint(chunk_bytes, pos, chunk_len)
                    end = pos + var_len
                    if end > chunk_len:
                        raise FLPParseError(
                            f"Truncated variable-length payload for event {ev_id}: expected {var_len} bytes, "
                            f"but only {chunk_len - pos} remain in chunk."
                        )
                if ev_id in keep_ids:
                    append_event(FLPEvent(event_id=ev_id, data=chunk_bytes[pos:end]))
                pos = end
                total_events += 1
        else:
            stream.seek(chunk_len, io.SEEK_CUR)

    return fmt, channels, ppq, events, total_events


def parse_flp_stream(stream: BinaryIO, total_len: int) -> FLPProject:
    """Parse an open binary stream into an FLPProject instance."""
    # 1. Read FLhd chunk
    flhd_magic = stream.read(4)
    if flhd_magic != b"FLhd":
        raise FLPParseError(f"Invalid FLP header magic: expected b'FLhd', got {flhd_magic!r}")

    flhd_len_raw = stream.read(4)
    if len(flhd_len_raw) < 4:
        raise FLPParseError("Truncated FLhd header length.")
    flhd_len = _U32_STRUCT.unpack(flhd_len_raw)[0]
    if flhd_len < 6 or flhd_len > max(0, total_len - 8):
        raise FLPParseError(f"Invalid FLhd chunk length: {flhd_len}.")

    flhd_data = stream.read(flhd_len)
    if len(flhd_data) < flhd_len:
        raise FLPParseError("Truncated FLhd chunk payload.")

    fmt, channels, ppq = _FLHD_STRUCT.unpack_from(flhd_data, 0)

    # 2. Find and read FLdt chunk(s)
    events: List[FLPEvent] = []
    append_event = events.append
    while True:
        chunk_magic = stream.read(4)
        if not chunk_magic:
            break
        if len(chunk_magic) < 4:
            raise FLPParseError(f"Truncated chunk header: {chunk_magic!r}")
        chunk_len_raw = stream.read(4)
        if len(chunk_len_raw) < 4:
            raise FLPParseError(f"Truncated chunk length for {chunk_magic!r}.")
        chunk_len = _U32_STRUCT.unpack(chunk_len_raw)[0]
        remaining = total_len - stream.tell()
        if chunk_len > remaining:
            raise FLPParseError(
                f"Chunk {chunk_magic!r} declared length {chunk_len} exceeds remaining stream size ({remaining} bytes)."
            )

        if chunk_magic == b"FLdt":
            chunk_bytes = stream.read(chunk_len)
            if len(chunk_bytes) < chunk_len:
                raise FLPParseError("Truncated FLdt chunk payload.")
            pos = 0
            while pos < chunk_len:
                ev_id = chunk_bytes[pos]
                pos += 1
                if ev_id < 64:
                    end = pos + 1
                    if end > chunk_len:
                        raise FLPParseError(f"Truncated 1-byte event payload for event {ev_id}.")
                elif ev_id < 128:
                    end = pos + 2
                    if end > chunk_len:
                        raise FLPParseError(f"Truncated 2-byte event payload for event {ev_id}.")
                elif ev_id < 192:
                    end = pos + 4
                    if end > chunk_len:
                        raise FLPParseError(f"Truncated 4-byte event payload for event {ev_id}.")
                else:
                    var_len, pos = _read_varint(chunk_bytes, pos, chunk_len)
                    end = pos + var_len
                    if end > chunk_len:
                        raise FLPParseError(
                            f"Truncated variable-length payload for event {ev_id}: expected {var_len} bytes, "
                            f"but only {chunk_len - pos} remain in chunk."
                        )
                append_event(FLPEvent(event_id=ev_id, data=chunk_bytes[pos:end]))
                pos = end
        else:
            # Skip unknown or auxiliary chunks (e.g., sample chunks or metadata)
            stream.seek(chunk_len, io.SEEK_CUR)

    return FLPProject(
        format=fmt,
        channels=channels,
        ppq=ppq,
        events=events,
    )


def parse_flp(data: bytes) -> FLPProject:
    """Parse raw FLP bytes into an FLPProject instance."""
    return parse_flp_stream(io.BytesIO(data), len(data))


def parse_flp_file(path: str) -> FLPProject:
    """Read and parse an FLP file from a local file path with size boundary enforcement."""
    if not os.path.exists(path):
        raise FileNotFoundError(f"FLP file does not exist: {path}")
    file_size = os.path.getsize(path)
    if file_size > MAX_FLP_FILE_SIZE:
        raise FLPParseError(
            f"FLP project file size ({file_size} bytes) exceeds maximum safe parsing limit ({MAX_FLP_FILE_SIZE} bytes)."
        )
    with open(path, "rb") as f:
        return parse_flp_stream(f, file_size)
