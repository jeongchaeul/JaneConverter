"""Universal data-format conversion backed by the Python standard library.

Supported formats: ``csv``, ``tsv``, ``json``, ``jsonl``, ``xml``, ``toml``,
``yaml``, ``xlsx``, ``sqlite``.

Every format has a pure-Python stdlib implementation so conversions work out of
the box without third-party packages. Optional permissive libraries (``PyYAML``
for YAML and ``openpyxl`` for XLSX) are used when installed, with clean stdlib
fallbacks otherwise.
"""

from __future__ import annotations

import csv
import importlib.util
import json
import os
import re
import sqlite3
import xml.etree.ElementTree as ET
import zipfile
from typing import Any, Optional
from xml.sax.saxutils import escape as xml_escape

from . import UniversalConversionError

try:  # Python 3.11+
    import tomllib  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - Python 3.10 fallback
    tomllib = None  # type: ignore[assignment]

MAX_DATA_FILE_BYTES = 128 * 1024 * 1024

DATA_FORMATS = (
    "csv",
    "tsv",
    "json",
    "jsonl",
    "xml",
    "toml",
    "yaml",
    "xlsx",
    "sqlite",
)

DATA_FORMAT_ALIASES = {
    "yml": "yaml",
    "ndjson": "jsonl",
    "sqlite3": "sqlite",
}

_XML_DOCTYPE_RE = re.compile(rb"<!\s*(?:DOCTYPE|ENTITY)", re.IGNORECASE)
_XML_ILLEGAL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_XML_TAG_INVALID_RE = re.compile(r"[^A-Za-z0-9_.\-]")
_YAML_NUMBER_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")
_YAML_INT_RE = re.compile(r"^[+-]?\d+$")
_YAML_PLAIN_KEY_RE = re.compile(r"^[A-Za-z0-9_./\-]+$")


def _module_available(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def _has_yaml() -> bool:
    return _module_available("yaml")


def _has_openpyxl() -> bool:
    return _module_available("openpyxl")


def normalize_data_format(fmt: Any) -> str:
    """Normalize a data format name or extension to a canonical format id."""
    value = str(fmt or "").strip().lower().lstrip(".")
    value = DATA_FORMAT_ALIASES.get(value, value)
    if value not in DATA_FORMATS:
        raise UniversalConversionError(
            f"Unsupported data format: {fmt!r}. Supported formats: {', '.join(DATA_FORMATS)}"
        )
    return value


def _check_size(path: str, max_bytes: int) -> None:
    try:
        size = os.path.getsize(path)
    except OSError as exc:
        raise UniversalConversionError(f"Unable to read data file {path}: {exc}") from exc
    if max_bytes is not None and size > max_bytes:
        raise UniversalConversionError(
            f"Data file exceeds the maximum allowed size ({size} bytes > {max_bytes} bytes): {path}"
        )


def _stringify_cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)):
        return str(value)
    try:
        return json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(value)


def _collect_fieldnames(rows: list[dict[str, Any]]) -> list[str]:
    names: list[str] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        for key in row:
            name = str(key)
            if name not in seen:
                seen.add(name)
                names.append(name)
    return names


def _coerce_records(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        if not payload:
            return []
        if all(isinstance(item, dict) for item in payload):
            return [dict(item) for item in payload]
        return [{"value": item} for item in payload]
    if isinstance(payload, dict):
        if len(payload) == 1:
            only = next(iter(payload.values()))
            if isinstance(only, list) and only and all(isinstance(item, dict) for item in only):
                return [dict(item) for item in only]
        return [dict(payload)]
    if payload is None:
        return []
    return [{"value": payload}]


# ---------------------------------------------------------------------------
# CSV / TSV
# ---------------------------------------------------------------------------


def _read_delimited(path: str, delimiter: str, max_bytes: int) -> list[dict[str, Any]]:
    _check_size(path, max_bytes)
    try:
        with open(path, "r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle, delimiter=delimiter)
            if not reader.fieldnames:
                return []
            rows: list[dict[str, Any]] = []
            for raw in reader:
                row: dict[str, Any] = {}
                for key, value in raw.items():
                    name = "" if key is None else str(key)
                    if isinstance(value, list):
                        value = delimiter.join(str(item) for item in value)
                    row[name] = "" if value is None else value
                rows.append(row)
            return rows
    except (OSError, csv.Error) as exc:
        raise UniversalConversionError(f"Failed to read delimited data file {path}: {exc}") from exc


def _write_delimited(rows: Any, path: str, delimiter: str) -> None:
    records = _coerce_records(rows)
    fieldnames = _collect_fieldnames(records)
    if not fieldnames:
        with open(path, "w", encoding="utf-8", newline=""):
            return
    with open(path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=fieldnames,
            delimiter=delimiter,
            extrasaction="ignore",
            restval="",
        )
        writer.writeheader()
        for record in records:
            writer.writerow({name: _stringify_cell(record.get(name)) for name in fieldnames})


# ---------------------------------------------------------------------------
# JSON / JSONL
# ---------------------------------------------------------------------------


def _read_json(path: str, max_bytes: int) -> Any:
    _check_size(path, max_bytes)
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            return json.load(handle)
    except (OSError, ValueError) as exc:
        raise UniversalConversionError(f"Invalid JSON file {path}: {exc}") from exc


def _write_json(payload: Any, path: str) -> None:
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, ensure_ascii=False)
        handle.write("\n")


def _read_jsonl(path: str, max_bytes: int) -> list[Any]:
    _check_size(path, max_bytes)
    records: list[Any] = []
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            for line_number, line in enumerate(handle, start=1):
                stripped = line.strip()
                if not stripped:
                    continue
                try:
                    records.append(json.loads(stripped))
                except ValueError as exc:
                    raise UniversalConversionError(
                        f"Invalid JSONL at line {line_number} in {path}: {exc}"
                    ) from exc
    except OSError as exc:
        raise UniversalConversionError(f"Failed to read JSONL file {path}: {exc}") from exc
    return records


def _write_jsonl(payload: Any, path: str) -> None:
    items = payload if isinstance(payload, list) else [payload]
    with open(path, "w", encoding="utf-8") as handle:
        for item in items:
            handle.write(json.dumps(item, ensure_ascii=False))
            handle.write("\n")


# ---------------------------------------------------------------------------
# XML
# ---------------------------------------------------------------------------


def _xml_text(value: Any) -> str:
    return _XML_ILLEGAL_RE.sub("", _stringify_cell(value))


def _sanitize_xml_tag(key: Any) -> str:
    tag = _XML_TAG_INVALID_RE.sub("_", str(key if key is not None else ""))
    if not tag:
        tag = "field"
    if not re.match(r"[A-Za-z_]", tag[0]):
        tag = "f_" + tag
    return tag


def _xml_append(parent: ET.Element, key: Any, value: Any) -> None:
    element = ET.SubElement(parent, _sanitize_xml_tag(key))
    if isinstance(value, dict):
        for child_key, child_value in value.items():
            _xml_append(element, child_key, child_value)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _xml_append(element, "item", item)
    else:
        element.text = _xml_text(value)


def _element_to_value(element: ET.Element) -> Any:
    children = list(element)
    if not children:
        return element.text if element.text is not None else ""
    result: dict[str, Any] = {}
    for child in children:
        tag = _local_name(child.tag)
        value = _element_to_value(child)
        if tag in result:
            existing = result[tag]
            if isinstance(existing, list):
                existing.append(value)
            else:
                result[tag] = [existing, value]
        else:
            result[tag] = value
    return result


def _read_xml(path: str, max_bytes: int) -> Any:
    _check_size(path, max_bytes)
    try:
        with open(path, "rb") as handle:
            raw = handle.read()
    except OSError as exc:
        raise UniversalConversionError(f"Failed to read XML file {path}: {exc}") from exc
    if _XML_DOCTYPE_RE.search(raw):
        raise UniversalConversionError(
            "XML DOCTYPE/ENTITY declarations are rejected for safety (entity expansion protection)"
        )
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise UniversalConversionError(f"Invalid XML file {path}: {exc}") from exc
    children = list(root)
    if root.tag == "data":
        if not children:
            return []
        if all(_local_name(child.tag) == "row" for child in children):
            rows: list[Any] = []
            for row in children:
                value = _element_to_value(row)
                rows.append(value if isinstance(value, dict) else {"value": value})
            return rows
        value = _element_to_value(root)
        return value if isinstance(value, dict) else {"value": value}
    return {_local_name(root.tag): _element_to_value(root)}


def _write_xml(payload: Any, path: str) -> None:
    root = ET.Element("data")
    if isinstance(payload, list):
        for item in payload:
            row = ET.SubElement(root, "row")
            if isinstance(item, dict):
                for key, value in item.items():
                    _xml_append(row, key, value)
            else:
                _xml_append(row, "value", item)
    elif isinstance(payload, dict):
        for key, value in payload.items():
            _xml_append(root, key, value)
    else:
        _xml_append(root, "value", payload)
    ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)


# ---------------------------------------------------------------------------
# TOML
# ---------------------------------------------------------------------------


def _toml_key(key: Any) -> str:
    text = str(key)
    if re.fullmatch(r"[A-Za-z0-9_\-]+", text or ""):
        return text
    return json.dumps(text, ensure_ascii=False)


def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_toml_value(item) for item in value) + "]"
    if isinstance(value, dict):
        inner = ", ".join(f"{_toml_key(k)} = {_toml_value(v)}" for k, v in value.items())
        return "{ " + inner + " }"
    if value is None:
        raise UniversalConversionError(
            "TOML cannot represent null values; remove or replace null fields before converting to TOML"
        )
    return json.dumps(str(value), ensure_ascii=False)


def _is_toml_table_array(value: Any) -> bool:
    return isinstance(value, (list, tuple)) and bool(value) and all(isinstance(item, dict) for item in value)


def _toml_emit_table(lines: list[str], table: dict[str, Any], path: list[str], header: bool) -> None:
    if header:
        if lines and lines[-1] != "":
            lines.append("")
        lines.append("[" + ".".join(_toml_key(part) for part in path) + "]")
    for key, value in table.items():
        if isinstance(value, dict) or _is_toml_table_array(value):
            continue
        lines.append(f"{_toml_key(key)} = {_toml_value(value)}")
    for key, value in table.items():
        if isinstance(value, dict):
            _toml_emit_table(lines, value, path + [key], True)
        elif _is_toml_table_array(value):
            for item in value:
                _toml_emit_table_array(lines, item, path + [key])


def _toml_emit_table_array(lines: list[str], item: dict[str, Any], path: list[str]) -> None:
    if lines and lines[-1] != "":
        lines.append("")
    lines.append("[[" + ".".join(_toml_key(part) for part in path) + "]]")
    for key, value in item.items():
        if isinstance(value, dict) or _is_toml_table_array(value):
            continue
        lines.append(f"{_toml_key(key)} = {_toml_value(value)}")
    for key, value in item.items():
        if isinstance(value, dict):
            _toml_emit_table(lines, value, path + [key], True)
        elif _is_toml_table_array(value):
            for sub_item in value:
                _toml_emit_table_array(lines, sub_item, path + [key])


def _toml_dumps(data: Any) -> str:
    if isinstance(data, list) and all(isinstance(item, dict) for item in data):
        data = {"items": data}
    if not isinstance(data, dict):
        raise UniversalConversionError(
            "TOML output requires a mapping (dict) or list of dicts at the top level"
        )
    lines: list[str] = []
    _toml_emit_table(lines, data, [], False)
    return "\n".join(lines).rstrip() + "\n"


def _strip_toml_comment(line: str) -> str:
    quote: Optional[str] = None
    escaped = False
    for index, char in enumerate(line):
        if quote:
            if escaped:
                escaped = False
            elif char == "\\" and quote == '"':
                escaped = True
            elif char == quote:
                quote = None
            continue
        if char in ("'", '"'):
            quote = char
        elif char == "#":
            return line[:index]
    return line


def _split_toml_path(text: str) -> list[str]:
    parts: list[str] = []
    current: list[str] = []
    quote: Optional[str] = None
    for char in text:
        if quote:
            current.append(char)
            if char == quote:
                quote = None
            continue
        if char in ("'", '"'):
            quote = char
            current.append(char)
        elif char == ".":
            parts.append("".join(current).strip())
            current = []
        else:
            current.append(char)
    tail = "".join(current).strip()
    if tail:
        parts.append(tail)
    return [_unquote_toml_key(part) for part in parts if part]


def _unquote_toml_key(text: str) -> str:
    text = text.strip()
    if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        try:
            return str(json.loads(text))
        except ValueError:
            return text[1:-1]
    if len(text) >= 2 and text[0] == "'" and text[-1] == "'":
        return text[1:-1]
    return text


def _split_toml_inline(text: str) -> list[str]:
    parts: list[str] = []
    current: list[str] = []
    quote: Optional[str] = None
    depth = 0
    escaped = False
    for char in text:
        if quote:
            current.append(char)
            if escaped:
                escaped = False
            elif char == "\\" and quote == '"':
                escaped = True
            elif char == quote:
                quote = None
            continue
        if char in ("'", '"'):
            quote = char
            current.append(char)
        elif char in "[{":
            depth += 1
            current.append(char)
        elif char in "]}":
            depth = max(0, depth - 1)
            current.append(char)
        elif char == "," and depth == 0:
            parts.append("".join(current).strip())
            current = []
        else:
            current.append(char)
    tail = "".join(current).strip()
    if tail:
        parts.append(tail)
    return [part for part in parts if part]


def _toml_parse_value(text: str) -> Any:
    text = text.strip()
    if not text:
        raise UniversalConversionError("Invalid empty TOML value")
    if text[0] == '"' and text[-1] == '"':
        try:
            return json.loads(text)
        except ValueError as exc:
            raise UniversalConversionError(f"Invalid TOML string: {text!r}") from exc
    if text[0] == "'" and text[-1] == "'":
        return text[1:-1]
    if text.startswith("[") and text.endswith("]"):
        return [_toml_parse_value(part) for part in _split_toml_inline(text[1:-1])]
    if text.startswith("{") and text.endswith("}"):
        result: dict[str, Any] = {}
        for part in _split_toml_inline(text[1:-1]):
            if "=" not in part:
                raise UniversalConversionError(f"Invalid TOML inline table entry: {part!r}")
            key, value = part.split("=", 1)
            result[_unquote_toml_key(key)] = _toml_parse_value(value)
        return result
    lowered = text.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    cleaned = text.replace("_", "")
    if _YAML_INT_RE.match(cleaned):
        try:
            return int(cleaned)
        except ValueError:
            pass
    if _YAML_NUMBER_RE.match(cleaned):
        try:
            return float(cleaned)
        except ValueError:
            pass
    raise UniversalConversionError(f"Unsupported TOML value in fallback parser: {text!r}")


def _toml_loads_fallback(text: str) -> dict[str, Any]:
    data: dict[str, Any] = {}
    current: dict[str, Any] = data
    for raw_line in text.splitlines():
        line = _strip_toml_comment(raw_line).strip()
        if not line:
            continue
        if line.startswith("[[") and line.endswith("]]"):
            path = _split_toml_path(line[2:-2].strip())
            if not path:
                raise UniversalConversionError("Invalid TOML table array header")
            parent: dict[str, Any] = data
            for part in path[:-1]:
                node = parent.get(part)
                if not isinstance(node, dict):
                    node = {}
                    parent[part] = node
                parent = node
            items = parent.get(path[-1])
            if not isinstance(items, list):
                items = []
                parent[path[-1]] = items
            current = {}
            items.append(current)
        elif line.startswith("[") and line.endswith("]"):
            path = _split_toml_path(line[1:-1].strip())
            if not path:
                raise UniversalConversionError("Invalid TOML table header")
            parent = data
            for part in path:
                node = parent.get(part)
                if not isinstance(node, dict):
                    node = {}
                    parent[part] = node
                parent = node
            current = parent
        elif "=" in line:
            key, value = line.split("=", 1)
            current[_unquote_toml_key(key)] = _toml_parse_value(value)
        else:
            raise UniversalConversionError(f"Invalid TOML line: {line!r}")
    return data


def _read_toml(path: str, max_bytes: int) -> Any:
    _check_size(path, max_bytes)
    try:
        with open(path, "rb") as handle:
            raw = handle.read()
    except OSError as exc:
        raise UniversalConversionError(f"Failed to read TOML file {path}: {exc}") from exc
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise UniversalConversionError(f"TOML file is not valid UTF-8: {exc}") from exc
    try:
        if tomllib is not None:
            return tomllib.loads(text)
        return _toml_loads_fallback(text)
    except UniversalConversionError:
        raise
    except Exception as exc:
        raise UniversalConversionError(f"Invalid TOML file {path}: {exc}") from exc


def _write_toml(payload: Any, path: str) -> None:
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(_toml_dumps(payload))


# ---------------------------------------------------------------------------
# YAML
# ---------------------------------------------------------------------------


def _yaml_scalar(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    text = str(value)
    if text == "":
        return '""'
    needs_quote = (
        text.strip() != text
        or any(ch in text for ch in "\n\r\t")
        or text.lower() in ("null", "~", "true", "false", "yes", "no", "on", "off")
        or text[0] in "-?:,[]{}#&*!|>'\"%@`"
        or ": " in text
        or " #" in text
        or text.endswith(":")
        or bool(_YAML_NUMBER_RE.match(text))
    )
    if needs_quote:
        return json.dumps(text, ensure_ascii=False)
    return text


def _yaml_key(key: Any) -> str:
    text = str(key)
    if (
        text
        and _YAML_PLAIN_KEY_RE.match(text)
        and text.lower() not in ("null", "true", "false", "yes", "no", "on", "off")
        and not _YAML_NUMBER_RE.match(text)
    ):
        return text
    return json.dumps(text, ensure_ascii=False)


def _yaml_emit_mapping(mapping: dict[str, Any], indent: int, lines: list[str]) -> None:
    prefix = " " * indent
    for key, item in mapping.items():
        name = _yaml_key(key)
        if isinstance(item, dict):
            if item:
                lines.append(f"{prefix}{name}:")
                _yaml_emit_mapping(item, indent + 2, lines)
            else:
                lines.append(f"{prefix}{name}: {{}}")
        elif isinstance(item, (list, tuple)):
            if item:
                lines.append(f"{prefix}{name}:")
                _yaml_emit_list(item, indent + 2, lines)
            else:
                lines.append(f"{prefix}{name}: []")
        else:
            lines.append(f"{prefix}{name}: {_yaml_scalar(item)}")


def _yaml_emit_list(items: list[Any] | tuple[Any, ...], indent: int, lines: list[str]) -> None:
    prefix = " " * indent
    for item in items:
        if isinstance(item, dict):
            if not item:
                lines.append(prefix + "- {}")
                continue
            first = True
            for key, value in item.items():
                name = _yaml_key(key)
                lead = (prefix + "- ") if first else (" " * (indent + 2))
                if isinstance(value, dict):
                    if value:
                        lines.append(f"{lead}{name}:")
                        _yaml_emit_mapping(value, indent + 4, lines)
                    else:
                        lines.append(f"{lead}{name}: {{}}")
                elif isinstance(value, (list, tuple)):
                    if value:
                        lines.append(f"{lead}{name}:")
                        _yaml_emit_list(value, indent + 4, lines)
                    else:
                        lines.append(f"{lead}{name}: []")
                else:
                    lines.append(f"{lead}{name}: {_yaml_scalar(value)}")
                first = False
        elif isinstance(item, (list, tuple)):
            lines.append(prefix + "-")
            _yaml_emit_list(item, indent + 2, lines)
        else:
            lines.append(f"{prefix}- {_yaml_scalar(item)}")


def _yaml_dumps_fallback(payload: Any) -> str:
    lines: list[str] = []
    if isinstance(payload, dict):
        if payload:
            _yaml_emit_mapping(payload, 0, lines)
        else:
            lines.append("{}")
    elif isinstance(payload, (list, tuple)):
        if payload:
            _yaml_emit_list(payload, 0, lines)
        else:
            lines.append("[]")
    else:
        lines.append(_yaml_scalar(payload))
    return "\n".join(lines) + "\n"


def _yaml_split_key_value(content: str) -> tuple[str, bool, str]:
    quote: Optional[str] = None
    for index, char in enumerate(content):
        if quote:
            if char == quote:
                quote = None
            continue
        if char in ("'", '"'):
            quote = char
        elif char == ":" and (index + 1 == len(content) or content[index + 1] in (" ", "\t")):
            return content[:index], True, content[index + 1:]
    return content, False, ""


def _yaml_split_flow(text: str) -> list[str]:
    parts: list[str] = []
    current: list[str] = []
    quote: Optional[str] = None
    depth = 0
    for char in text:
        if quote:
            current.append(char)
            if char == quote:
                quote = None
            continue
        if char in ("'", '"'):
            quote = char
            current.append(char)
        elif char in "[{":
            depth += 1
            current.append(char)
        elif char in "]}":
            depth = max(0, depth - 1)
            current.append(char)
        elif char == "," and depth == 0:
            parts.append("".join(current).strip())
            current = []
        else:
            current.append(char)
    tail = "".join(current).strip()
    if tail:
        parts.append(tail)
    return [part for part in parts if part]


def _yaml_parse_key(text: str) -> str:
    stripped = text.strip()
    if len(stripped) >= 2 and stripped[0] == stripped[-1] and stripped[0] in ("'", '"'):
        value = _yaml_parse_scalar(stripped)
        return "" if value is None else str(value)
    return stripped


def _yaml_parse_scalar(text: str) -> Any:
    text = text.strip()
    if text == "":
        return None
    if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        try:
            return json.loads(text)
        except ValueError:
            return text[1:-1]
    if len(text) >= 2 and text[0] == "'" and text[-1] == "'":
        return text[1:-1].replace("''", "'")
    if text.startswith("[") and text.endswith("]"):
        inner = text[1:-1].strip()
        if not inner:
            return []
        return [_yaml_parse_scalar(part) for part in _yaml_split_flow(inner)]
    if text.startswith("{") and text.endswith("}"):
        inner = text[1:-1].strip()
        if not inner:
            return {}
        result: dict[str, Any] = {}
        for part in _yaml_split_flow(inner):
            key, found, value = _yaml_split_key_value(part.strip())
            if not found:
                raise UniversalConversionError(f"Invalid YAML inline mapping entry: {part!r}")
            result[_yaml_parse_key(key)] = _yaml_parse_scalar(value)
        return result
    lowered = text.lower()
    if lowered in ("null", "~"):
        return None
    if lowered in ("true", "false"):
        return lowered == "true"
    if _YAML_INT_RE.match(text):
        try:
            return int(text)
        except ValueError:
            pass
    if _YAML_NUMBER_RE.match(text):
        try:
            return float(text)
        except ValueError:
            pass
    return text


def _yaml_preprocess(text: str) -> list[tuple[int, str]]:
    lines: list[tuple[int, str]] = []
    for raw in text.splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#") or stripped in ("---", "..."):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        if raw[:indent].count("\t") or "\t" in raw[:indent]:
            raise UniversalConversionError("YAML fallback parser does not support tab indentation")
        lines.append((indent, stripped))
    return lines


def _yaml_parse_block(
    lines: list[tuple[int, str]], index: int, indent: int
) -> tuple[Any, int]:
    if index >= len(lines):
        return None, index
    content = lines[index][1]
    if content == "-" or content.startswith("- "):
        return _yaml_parse_list(lines, index, indent)
    return _yaml_parse_map(lines, index, indent)


def _yaml_parse_map(
    lines: list[tuple[int, str]], index: int, indent: int
) -> tuple[dict[str, Any], int]:
    result: dict[str, Any] = {}
    while index < len(lines):
        ind, content = lines[index]
        if ind < indent:
            break
        if ind > indent:
            raise UniversalConversionError(f"Invalid YAML indentation near: {content!r}")
        if content == "-" or content.startswith("- "):
            break
        key_raw, found, rest = _yaml_split_key_value(content)
        if not found:
            raise UniversalConversionError(f"Invalid YAML mapping line: {content!r}")
        key = _yaml_parse_key(key_raw)
        rest = rest.strip()
        if rest == "":
            if index + 1 < len(lines) and lines[index + 1][0] > ind:
                value, index = _yaml_parse_block(lines, index + 1, lines[index + 1][0])
            else:
                value = None
                index += 1
        else:
            value = _yaml_parse_scalar(rest)
            index += 1
        result[key] = value
    return result, index


def _yaml_parse_list(
    lines: list[tuple[int, str]], index: int, indent: int
) -> tuple[list[Any], int]:
    items: list[Any] = []
    while index < len(lines):
        ind, content = lines[index]
        if ind < indent:
            break
        if ind > indent:
            raise UniversalConversionError(f"Invalid YAML indentation near: {content!r}")
        if not (content == "-" or content.startswith("- ")):
            break
        rest = content[1:].strip()
        if rest == "":
            if index + 1 < len(lines) and lines[index + 1][0] > ind:
                item, index = _yaml_parse_block(lines, index + 1, lines[index + 1][0])
            else:
                item = None
                index += 1
            items.append(item)
            continue
        key_raw, found, _value = _yaml_split_key_value(rest)
        is_inline_mapping = (
            found
            and not rest.startswith(("'", '"', "{", "["))
            and bool(key_raw.strip())
        )
        if is_inline_mapping:
            sub_lines = [(ind + 2, rest)]
            cursor = index + 1
            while cursor < len(lines) and lines[cursor][0] > ind:
                sub_lines.append(lines[cursor])
                cursor += 1
            item, _ = _yaml_parse_map(sub_lines, 0, ind + 2)
            items.append(item)
            index = cursor
        else:
            items.append(_yaml_parse_scalar(rest))
            index += 1
    return items, index


def _yaml_loads_fallback(text: str) -> Any:
    lines = _yaml_preprocess(text)
    if not lines:
        return {}
    value, index = _yaml_parse_block(lines, 0, lines[0][0])
    if index < len(lines):
        raise UniversalConversionError(f"Invalid YAML: unexpected trailing content near {lines[index][1]!r}")
    return value


def _read_yaml(path: str, max_bytes: int) -> Any:
    _check_size(path, max_bytes)
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            text = handle.read()
    except OSError as exc:
        raise UniversalConversionError(f"Failed to read YAML file {path}: {exc}") from exc
    if _has_yaml():
        try:
            import yaml  # type: ignore[import-not-found]

            value = yaml.safe_load(text)
            return {} if value is None else value
        except ImportError:
            pass
        except Exception as exc:
            raise UniversalConversionError(f"Invalid YAML file {path}: {exc}") from exc
    try:
        return _yaml_loads_fallback(text)
    except UniversalConversionError:
        raise
    except Exception as exc:
        raise UniversalConversionError(f"Invalid YAML file {path}: {exc}") from exc


def _write_yaml(payload: Any, path: str) -> None:
    if _has_yaml():
        try:
            import yaml  # type: ignore[import-not-found]

            with open(path, "w", encoding="utf-8", newline="\n") as handle:
                yaml.safe_dump(payload, handle, allow_unicode=True, sort_keys=False)
                return
        except ImportError:
            pass
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(_yaml_dumps_fallback(payload))


# ---------------------------------------------------------------------------
# XLSX (OOXML zip, stdlib fallback + optional openpyxl)
# ---------------------------------------------------------------------------

_XLSX_CONTENT_TYPES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    '<Override PartName="/xl/workbook.xml" '
    'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
    '<Override PartName="/xl/worksheets/sheet1.xml" '
    'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
    '<Override PartName="/xl/sharedStrings.xml" '
    'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'
    "</Types>"
)

_XLSX_RELS = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" '
    'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
    'Target="xl/workbook.xml"/>'
    "</Relationships>"
)

_XLSX_WORKBOOK = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
    '<sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets>'
    "</workbook>"
)

_XLSX_WORKBOOK_RELS = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" '
    'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
    'Target="worksheets/sheet1.xml"/>'
    '<Relationship Id="rId2" '
    'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" '
    'Target="sharedStrings.xml"/>'
    "</Relationships>"
)


def _local_name(tag: Any) -> str:
    text = str(tag)
    if "}" in text:
        return text.rsplit("}", 1)[-1]
    return text


def _xlsx_col_letter(index: int) -> str:
    letters = ""
    number = index + 1
    while number:
        number, remainder = divmod(number - 1, 26)
        letters = chr(65 + remainder) + letters
    return letters


def _xlsx_col_index(letters: str) -> int:
    index = 0
    for char in letters.upper():
        index = index * 26 + (ord(char) - 64)
    return index - 1


def _xlsx_write_stdlib(rows: list[dict[str, Any]], path: str) -> None:
    fieldnames = _collect_fieldnames(rows)
    shared: list[str] = []
    shared_index: dict[str, int] = {}

    def sst_index(text: str) -> int:
        if text not in shared_index:
            shared_index[text] = len(shared)
            shared.append(text)
        return shared_index[text]

    sheet_rows: list[str] = []
    if fieldnames:
        header_cells = [
            f'<c r="{_xlsx_col_letter(col)}{1}" t="s"><v>{sst_index(str(name))}</v></c>'
            for col, name in enumerate(fieldnames)
        ]
        sheet_rows.append('<row r="1">' + "".join(header_cells) + "</row>")
    for row_number, record in enumerate(rows, start=2):
        cells: list[str] = []
        for col, name in enumerate(fieldnames):
            value = record.get(name)
            ref = f"{_xlsx_col_letter(col)}{row_number}"
            if value is None:
                cells.append(f'<c r="{ref}"/>')
            elif isinstance(value, bool):
                cells.append(f'<c r="{ref}" t="b"><v>{1 if value else 0}</v></c>')
            elif isinstance(value, (int, float)):
                cells.append(f'<c r="{ref}"><v>{value}</v></c>')
            else:
                idx = sst_index(_xml_text(_stringify_cell(value)))
                cells.append(f'<c r="{ref}" t="s"><v>{idx}</v></c>')
        sheet_rows.append(f'<row r="{row_number}">' + "".join(cells) + "</row>")

    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
        + "".join(sheet_rows)
        + "</sheetData></worksheet>"
    )
    shared_items = "".join(
        f'<si><t xml:space="preserve">{xml_escape(text)}</t></si>' for text in shared
    )
    shared_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        f'count="{len(shared)}" uniqueCount="{len(shared)}">'
        + shared_items
        + "</sst>"
    )
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", _XLSX_CONTENT_TYPES)
        archive.writestr("_rels/.rels", _XLSX_RELS)
        archive.writestr("xl/workbook.xml", _XLSX_WORKBOOK)
        archive.writestr("xl/_rels/workbook.xml.rels", _XLSX_WORKBOOK_RELS)
        archive.writestr("xl/worksheets/sheet1.xml", sheet_xml)
        archive.writestr("xl/sharedStrings.xml", shared_xml)


def _xlsx_shared_text(node: ET.Element) -> str:
    return "".join(
        child.text or "" for child in node.iter() if _local_name(child.tag) == "t"
    )


def _xlsx_first_sheet_path(archive: zipfile.ZipFile, names: list[str]) -> str:
    fallback = None
    for name in names:
        if name.startswith("xl/worksheets/sheet") and name.endswith(".xml"):
            fallback = name
            break
    try:
        workbook_root = ET.fromstring(archive.read("xl/workbook.xml"))
        rel_id = None
        for node in workbook_root.iter():
            if _local_name(node.tag) == "sheet":
                for attr_name, attr_value in node.attrib.items():
                    if attr_name == "id" or attr_name.endswith("}id"):
                        rel_id = attr_value
                        break
                if rel_id:
                    break
        if rel_id and "xl/_rels/workbook.xml.rels" in names:
            rels_root = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
            for rel in rels_root.iter():
                if _local_name(rel.tag) == "Relationship" and rel.attrib.get("Id") == rel_id:
                    target = rel.attrib.get("Target", "")
                    candidate = target.lstrip("/") if target.startswith("/") else "xl/" + target.lstrip("./")
                    if candidate in names:
                        return candidate
    except (ET.ParseError, KeyError):
        pass
    if fallback:
        return fallback
    raise UniversalConversionError("Invalid XLSX file: no worksheet found")


def _xlsx_parse_sheet(sheet_root: ET.Element, shared: list[str]) -> list[list[Any]]:
    rows: list[list[Any]] = []
    for node in sheet_root.iter():
        if _local_name(node.tag) != "row":
            continue
        row_cells: dict[int, Any] = {}
        for cell in node:
            if _local_name(cell.tag) != "c":
                continue
            ref = cell.attrib.get("r", "")
            match = re.match(r"([A-Za-z]+)", ref)
            col_idx = _xlsx_col_index(match.group(1)) if match else len(row_cells)
            cell_type = cell.attrib.get("t", "")
            value_text: Optional[str] = None
            inline_text: Optional[str] = None
            for child in cell:
                lname = _local_name(child.tag)
                if lname == "v":
                    value_text = child.text or ""
                elif lname == "is":
                    inline_text = "".join(
                        t.text or "" for t in child.iter() if _local_name(t.tag) == "t"
                    )
            if cell_type == "s":
                try:
                    idx = int(value_text) if value_text is not None else -1
                except ValueError:
                    idx = -1
                value: Any = shared[idx] if 0 <= idx < len(shared) else ""
            elif cell_type == "inlineStr":
                value = inline_text or ""
            elif cell_type == "b":
                value = value_text == "1"
            elif cell_type in ("str", "e"):
                value = value_text or ""
            elif value_text in (None, ""):
                value = ""
            else:
                try:
                    value = int(value_text)
                except ValueError:
                    try:
                        value = float(value_text)
                    except ValueError:
                        value = value_text
            row_cells[col_idx] = value
        if row_cells:
            width = max(row_cells) + 1
            rows.append([row_cells.get(i, "") for i in range(width)])
    return rows


def _rows_to_records(rows: list[list[Any]]) -> list[dict[str, Any]]:
    if not rows:
        return []
    headers: list[str] = []
    for idx, value in enumerate(rows[0]):
        name = _stringify_cell(value).strip()
        if not name:
            name = f"column{idx + 1}"
        elif name in headers:
            name = f"{name}_{idx + 1}"
        headers.append(name)
    records: list[dict[str, Any]] = []
    for row in rows[1:]:
        if all(cell in (None, "") for cell in row):
            continue
        record: dict[str, Any] = {}
        for idx, name in enumerate(headers):
            value = row[idx] if idx < len(row) else ""
            record[name] = "" if value is None else value
        records.append(record)
    return records


def _xlsx_read_stdlib(path: str, max_bytes: int) -> list[dict[str, Any]]:
    _check_size(path, max_bytes)
    try:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            shared: list[str] = []
            if "xl/sharedStrings.xml" in names:
                sst_root = ET.fromstring(archive.read("xl/sharedStrings.xml"))
                for node in sst_root:
                    if _local_name(node.tag) == "si":
                        shared.append(_xlsx_shared_text(node))
            sheet_path = _xlsx_first_sheet_path(archive, names)
            sheet_root = ET.fromstring(archive.read(sheet_path))
    except zipfile.BadZipFile as exc:
        raise UniversalConversionError(f"Invalid XLSX file {path}: {exc}") from exc
    except ET.ParseError as exc:
        raise UniversalConversionError(f"Invalid XLSX XML in {path}: {exc}") from exc
    return _rows_to_records(_xlsx_parse_sheet(sheet_root, shared))


def _xlsx_write_openpyxl(rows: list[dict[str, Any]], path: str) -> None:
    from openpyxl import Workbook  # type: ignore[import-not-found]

    fieldnames = _collect_fieldnames(rows)
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Sheet1"
    if fieldnames:
        sheet.append(fieldnames)
        for record in rows:
            values = []
            for name in fieldnames:
                value = record.get(name)
                if isinstance(value, (dict, list, tuple)):
                    value = json.dumps(value, ensure_ascii=False)
                values.append(value)
            sheet.append(values)
    workbook.save(path)


def _xlsx_read_openpyxl(path: str) -> list[dict[str, Any]]:
    from openpyxl import load_workbook  # type: ignore[import-not-found]

    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        if not workbook.worksheets:
            return []
        sheet = workbook.worksheets[0]
        raw_rows: list[list[Any]] = []
        for row in sheet.iter_rows(values_only=True):
            raw_rows.append(list(row))
    finally:
        workbook.close()
    return _rows_to_records(raw_rows)


def _write_xlsx(payload: Any, path: str) -> None:
    rows = _coerce_records(payload)
    if _has_openpyxl():
        try:
            _xlsx_write_openpyxl(rows, path)
            return
        except ImportError:
            pass
    _xlsx_write_stdlib(rows, path)


def _read_xlsx(path: str, max_bytes: int) -> list[dict[str, Any]]:
    _check_size(path, max_bytes)
    if _has_openpyxl():
        try:
            return _xlsx_read_openpyxl(path)
        except ImportError:
            pass
    return _xlsx_read_stdlib(path, max_bytes)


# ---------------------------------------------------------------------------
# SQLite
# ---------------------------------------------------------------------------


def _sqlite_cell(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, bool):
        return 1 if value else 0
    if isinstance(value, (str, int, float)):
        return value
    return json.dumps(value, ensure_ascii=False)


def _write_sqlite(payload: Any, path: str) -> None:
    rows = _coerce_records(payload)
    fieldnames = _collect_fieldnames(rows) or ["value"]
    if os.path.exists(path):
        os.remove(path)
    connection = sqlite3.connect(path)
    try:
        columns = ", ".join(
            '"' + name.replace('"', '""') + '" TEXT' for name in fieldnames
        )
        connection.execute(f'CREATE TABLE "data" ({columns})')
        placeholders = ", ".join("?" for _ in fieldnames)
        insert_sql = f'INSERT INTO "data" VALUES ({placeholders})'
        if rows:
            connection.executemany(
                insert_sql,
                [[_sqlite_cell(record.get(name)) for name in fieldnames] for record in rows],
            )
        connection.commit()
    finally:
        connection.close()


def _read_sqlite(path: str, max_bytes: int) -> list[dict[str, Any]]:
    _check_size(path, max_bytes)
    try:
        connection = sqlite3.connect(path)
    except sqlite3.Error as exc:
        raise UniversalConversionError(f"Unable to open SQLite database {path}: {exc}") from exc
    try:
        cursor = connection.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table', 'view') "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
        tables = [row[0] for row in cursor.fetchall()]
        if not tables:
            raise UniversalConversionError(f"SQLite database contains no tables: {path}")
        table = tables[0]
        quoted = '"' + str(table).replace('"', '""') + '"'
        cursor = connection.execute(f"SELECT * FROM {quoted}")
        columns = [description[0] for description in cursor.description or []]
        return [dict(zip(columns, row)) for row in cursor.fetchall()]
    except sqlite3.Error as exc:
        raise UniversalConversionError(f"Failed to read SQLite database {path}: {exc}") from exc
    finally:
        connection.close()


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def load_data(source_path: str, fmt: Optional[str] = None, max_bytes: int = MAX_DATA_FILE_BYTES) -> Any:
    """Load a data file into a Python payload (records list for tabular formats)."""
    if not os.path.isfile(source_path):
        raise UniversalConversionError(f"Source data file not found: {source_path}")
    if fmt is None:
        fmt = normalize_data_format(os.path.splitext(source_path)[1] or source_path)
    else:
        fmt = normalize_data_format(fmt)
    if fmt == "csv":
        return _read_delimited(source_path, ",", max_bytes)
    if fmt == "tsv":
        return _read_delimited(source_path, "\t", max_bytes)
    if fmt == "json":
        return _read_json(source_path, max_bytes)
    if fmt == "jsonl":
        return _read_jsonl(source_path, max_bytes)
    if fmt == "xml":
        return _read_xml(source_path, max_bytes)
    if fmt == "toml":
        return _read_toml(source_path, max_bytes)
    if fmt == "yaml":
        return _read_yaml(source_path, max_bytes)
    if fmt == "xlsx":
        return _read_xlsx(source_path, max_bytes)
    if fmt == "sqlite":
        return _read_sqlite(source_path, max_bytes)
    raise UniversalConversionError(f"Unsupported data format: {fmt}")


def save_data(payload: Any, target_format: str, output_path: str) -> None:
    """Write a Python payload to a data file in the requested format."""
    target = normalize_data_format(target_format)
    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    if target == "csv":
        _write_delimited(payload, output_path, ",")
    elif target == "tsv":
        _write_delimited(payload, output_path, "\t")
    elif target == "json":
        _write_json(payload, output_path)
    elif target == "jsonl":
        _write_jsonl(payload, output_path)
    elif target == "xml":
        _write_xml(payload, output_path)
    elif target == "toml":
        _write_toml(payload, output_path)
    elif target == "yaml":
        _write_yaml(payload, output_path)
    elif target == "xlsx":
        _write_xlsx(payload, output_path)
    elif target == "sqlite":
        _write_sqlite(payload, output_path)
    else:  # pragma: no cover - guarded by normalize_data_format
        raise UniversalConversionError(f"Unsupported data format: {target}")


def convert_data(
    source_path: str,
    target_format: str,
    output_path: str,
    source_format: Optional[str] = None,
    max_bytes: int = MAX_DATA_FILE_BYTES,
) -> dict[str, Any]:
    """Convert a data file from one supported format to another."""
    if not os.path.isfile(source_path):
        raise UniversalConversionError(f"Source data file not found: {source_path}")
    if source_format is None:
        source_format = normalize_data_format(os.path.splitext(source_path)[1] or source_path)
    else:
        source_format = normalize_data_format(source_format)
    target = normalize_data_format(target_format)
    payload = load_data(source_path, source_format, max_bytes=max_bytes)
    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    save_data(payload, target, output_path)
    backend = "stdlib"
    if "xlsx" in (source_format, target) and _has_openpyxl():
        backend = "openpyxl"
    elif "yaml" in (source_format, target) and _has_yaml():
        backend = "pyyaml"
    return {
        "outputPath": output_path,
        "sourceFormat": source_format,
        "targetFormat": target,
        "backend": backend,
    }




