"""Universal document conversion with built-in pure-Python converters.

Supported formats: ``md``, ``html``, ``txt``, ``rst``, ``rtf``, ``docx``,
``odt``, ``epub``, ``pdf``.

Built-in zero-dependency converters cover Markdown/HTML/TXT interconversion,
DOCX reading/writing, and PDF text generation. Optional external tools
(Pandoc and LibreOffice) are auto-detected like Blender and used for richer
cross-format conversions when installed.
"""

from __future__ import annotations

import glob
import html
import os
import re
import shutil
import sys
import tempfile
import zipfile
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Optional

from ..binaries import run_subprocess_binary
from ..paths import BASE_DIR
from . import UniversalConversionError

ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))

DOCUMENT_FORMATS = ("md", "html", "txt", "rst", "rtf", "docx", "odt", "epub", "pdf")
DOCUMENT_FORMAT_ALIASES = {
    "markdown": "md",
    "htm": "html",
    "xhtml": "html",
    "text": "txt",
    "plain": "txt",
    "rest": "rst",
    "restructuredtext": "rst",
}
EXTRA_SOURCE_FORMATS = ("doc", "ppt", "pptx")
LIBREOFFICE_SOURCE_FORMATS = ("doc", "docx", "odt", "pptx", "ppt", "xlsx", "rtf")
LIBREOFFICE_TARGET_FORMATS = ("pdf", "odt", "docx")

PANDOC_ENV_VAR = "JANECONVERTER_PANDOC_PATH"
SOFFICE_ENV_VAR = "JANECONVERTER_SOFFICE_PATH"
TOOL_PROBE_TIMEOUT = 8.0
TOOL_CONVERT_TIMEOUT = 180.0
MAX_DOCUMENT_BYTES = 64 * 1024 * 1024

PANDOC_READERS = {
    "md": "markdown",
    "html": "html",
    "txt": "markdown",
    "rst": "rst",
    "rtf": "rtf",
    "docx": "docx",
    "odt": "odt",
    "epub": "epub",
}
PANDOC_WRITERS = {
    "md": "markdown",
    "html": "html",
    "txt": "plain",
    "rst": "rst",
    "rtf": "rtf",
    "docx": "docx",
    "odt": "odt",
    "epub": "epub",
}

_BUILTIN_TARGETS = {
    "md": ("html", "txt", "docx", "pdf"),
    "html": ("md", "txt", "docx", "pdf"),
    "txt": ("md", "html", "docx", "pdf"),
    "docx": ("txt", "md", "html"),
}

_XML_DOCTYPE_RE = re.compile(rb"<!\s*(?:DOCTYPE|ENTITY)", re.IGNORECASE)
_XML_ILLEGAL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_W = "{" + _W_NS + "}"


def normalize_document_format(fmt: Any) -> str:
    """Normalize a document format name or extension (lenient, no validation)."""
    value = str(fmt or "").strip().lower().lstrip(".")
    return DOCUMENT_FORMAT_ALIASES.get(value, value)


def _is_executable_file(path: Optional[str]) -> bool:
    return bool(path) and os.path.isfile(path) and os.access(path, os.X_OK)


def _resolve_binary_hint(hint: Any, names: tuple[str, ...]) -> Optional[str]:
    if not hint:
        return None
    expanded = os.path.expanduser(os.path.expandvars(str(hint).strip().strip('"')))
    if not expanded:
        return None
    if os.path.isfile(expanded):
        return os.path.abspath(expanded)
    if os.path.isdir(expanded):
        for name in names:
            candidate = os.path.join(expanded, name)
            if _is_executable_file(candidate):
                return os.path.abspath(candidate)
    return None


def _standard_pandoc_locations() -> list[str]:
    home = os.path.expanduser("~")
    if os.name == "nt":
        return [
            os.path.expandvars(r"%ProgramFiles%\Pandoc\pandoc.exe"),
            os.path.expandvars(r"%ProgramFiles(x86)%\Pandoc\pandoc.exe"),
            os.path.expandvars(r"%LOCALAPPDATA%\Pandoc\pandoc.exe"),
            os.path.join(home, "AppData", "Local", "Pandoc", "pandoc.exe"),
        ]
    if sys.platform == "darwin":
        return ["/opt/homebrew/bin/pandoc", "/usr/local/bin/pandoc", "/usr/bin/pandoc"]
    return ["/usr/bin/pandoc", "/usr/local/bin/pandoc", "/snap/bin/pandoc"]


def get_pandoc_binary(custom_path: Optional[str] = None) -> Optional[str]:
    """Resolve the Pandoc executable, or None when it is not installed."""
    names = ("pandoc.exe", "pandoc") if os.name == "nt" else ("pandoc",)
    for hint in (custom_path, os.environ.get(PANDOC_ENV_VAR, "")):
        resolved = _resolve_binary_hint(hint, names)
        if resolved:
            return resolved
    exe = "pandoc.exe" if os.name == "nt" else "pandoc"
    for candidate in (
        os.path.join(BASE_DIR, exe),
        os.path.join(BASE_DIR, "bin", exe),
        os.path.join(ENGINE_DIR, exe),
        os.path.join(ENGINE_DIR, "bin", exe),
    ):
        if _is_executable_file(candidate):
            return os.path.abspath(candidate)
    which_path = shutil.which("pandoc")
    if which_path:
        return which_path
    for candidate in _standard_pandoc_locations():
        if _is_executable_file(candidate):
            return os.path.abspath(candidate)
    return None


def detect_pandoc(custom_path: Optional[str] = None) -> dict[str, Any]:
    """Report whether Pandoc is usable; never raises when it is missing."""
    info: dict[str, Any] = {"available": False, "path": "", "version": ""}
    try:
        binary = get_pandoc_binary(custom_path)
    except OSError:
        return info
    if not binary:
        return info
    info["path"] = binary
    try:
        code, stdout, stderr = run_subprocess_binary([binary, "--version"], timeout=TOOL_PROBE_TIMEOUT)
    except OSError:
        return info
    output = f"{stdout}\n{stderr}".strip()
    first_line = output.splitlines()[0].strip() if output else ""
    version = first_line if first_line.lower().startswith("pandoc") else ""
    if code == 0 or version:
        info["available"] = True
        info["version"] = version or first_line
    return info


def _standard_libreoffice_locations() -> list[str]:
    home = os.path.expanduser("~")
    if os.name == "nt":
        locations = [
            os.path.expandvars(r"%ProgramFiles%\LibreOffice\program\soffice.exe"),
            os.path.expandvars(r"%ProgramFiles(x86)%\LibreOffice\program\soffice.exe"),
            os.path.join(home, "AppData", "Local", "Programs", "LibreOffice", "program", "soffice.exe"),
            r"C:\Program Files\LibreOffice\program\soffice.exe",
            r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
        ]
        for pattern in (
            r"C:\LibreOffice*\program\soffice.exe",
            r"D:\Program Files\LibreOffice*\program\soffice.exe",
            r"D:\Programs\LibreOffice*\program\soffice.exe",
        ):
            locations.extend(sorted(glob.glob(pattern), reverse=True))
        return locations
    if sys.platform == "darwin":
        return ["/Applications/LibreOffice.app/Contents/MacOS/soffice"]
    return [
        "/usr/bin/soffice",
        "/usr/bin/libreoffice",
        "/usr/lib/libreoffice/program/soffice",
        "/snap/bin/libreoffice",
        "/opt/libreoffice/program/soffice",
    ] + sorted(glob.glob("/opt/libreoffice*/program/soffice"), reverse=True)


def get_libreoffice_binary(custom_path: Optional[str] = None) -> Optional[str]:
    """Resolve the LibreOffice ``soffice`` executable, or None when absent."""
    names = ("soffice.exe", "soffice.com", "soffice") if os.name == "nt" else ("soffice", "libreoffice")
    for hint in (custom_path, os.environ.get(SOFFICE_ENV_VAR, "")):
        resolved = _resolve_binary_hint(hint, names)
        if resolved:
            return resolved
    exe = "soffice.exe" if os.name == "nt" else "soffice"
    for candidate in (
        os.path.join(BASE_DIR, exe),
        os.path.join(BASE_DIR, "bin", exe),
        os.path.join(BASE_DIR, "LibreOffice", "program", exe),
        os.path.join(ENGINE_DIR, exe),
        os.path.join(ENGINE_DIR, "bin", exe),
    ):
        if _is_executable_file(candidate):
            return os.path.abspath(candidate)
    for name in ("soffice", "libreoffice"):
        which_path = shutil.which(name)
        if which_path:
            return which_path
    for candidate in _standard_libreoffice_locations():
        if _is_executable_file(candidate):
            return os.path.abspath(candidate)
    return None


def detect_libreoffice(custom_path: Optional[str] = None) -> dict[str, Any]:
    """Report whether LibreOffice is usable; never raises when it is missing."""
    info: dict[str, Any] = {"available": False, "path": "", "version": ""}
    try:
        binary = get_libreoffice_binary(custom_path)
    except OSError:
        return info
    if not binary:
        return info
    info["path"] = binary
    try:
        code, stdout, stderr = run_subprocess_binary([binary, "--version"], timeout=TOOL_PROBE_TIMEOUT)
    except OSError:
        return info
    output = f"{stdout}\n{stderr}".strip()
    first_line = output.splitlines()[0].strip() if output else ""
    if code == 0 or "libreoffice" in output.lower():
        info["available"] = True
        info["version"] = first_line
    return info


# ---------------------------------------------------------------------------
# Built-in Markdown / HTML / plain-text conversion
# ---------------------------------------------------------------------------

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
_HR_RE = re.compile(r"^(?:-{3,}|\*{3,}|_{3,})$")
_UL_RE = re.compile(r"^\s*[-*+]\s+(.*)$")
_OL_RE = re.compile(r"^\s*\d+[.)]\s+(.*)$")
_INLINE_CODE_RE = re.compile(r"`([^`]+)`")
_INLINE_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
_BOLD_RE = re.compile(r"\*\*(.+?)\*\*|__(.+?)__")
_ITALIC_RE = re.compile(r"(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)|(?<!_)_(?!_)(.+?)(?<!_)_(?!_)")


def _normalize_newlines(text: str) -> str:
    return str(text).replace("\r\n", "\n").replace("\r", "\n")


def _md_inline_to_html(text: str) -> str:
    placeholders: list[str] = []

    def stash(fragment: str) -> str:
        token = f"\x00{len(placeholders)}\x00"
        placeholders.append(fragment)
        return token

    def code_replace(match: re.Match) -> str:
        return stash("<code>" + html.escape(match.group(1), quote=False) + "</code>")

    text = _INLINE_CODE_RE.sub(code_replace, text)
    text = html.escape(text, quote=False)

    def link_replace(match: re.Match) -> str:
        label = match.group(1)
        url = match.group(2).replace("&amp;", "&")
        if url.lower().startswith(("javascript:", "data:", "vbscript:")):
            safe_url = "#"
        else:
            safe_url = url
        return stash(f'<a href="{html.escape(safe_url, quote=True)}">{label}</a>')

    text = _INLINE_LINK_RE.sub(link_replace, text)
    text = _BOLD_RE.sub(lambda m: f"<strong>{m.group(1) or m.group(2)}</strong>", text)
    text = _ITALIC_RE.sub(lambda m: f"<em>{m.group(1) or m.group(2)}</em>", text)
    for index, fragment in enumerate(placeholders):
        text = text.replace(f"\x00{index}\x00", fragment)
    return text


def markdown_to_html(markdown_text: str) -> str:
    """Convert Markdown text to clean HTML using only the standard library."""
    lines = _normalize_newlines(markdown_text).split("\n")
    output: list[str] = []
    paragraph: list[str] = []
    index = 0
    total = len(lines)

    def flush_paragraph() -> None:
        if paragraph:
            joined = " ".join(line.strip() for line in paragraph).strip()
            if joined:
                output.append(f"<p>{_md_inline_to_html(joined)}</p>")
            paragraph.clear()

    while index < total:
        line = lines[index]
        stripped = line.strip()
        if stripped.startswith("```"):
            flush_paragraph()
            code_lines: list[str] = []
            index += 1
            while index < total and not lines[index].strip().startswith("```"):
                code_lines.append(lines[index])
                index += 1
            if index < total:
                index += 1
            code = html.escape("\n".join(code_lines), quote=False)
            output.append(f"<pre><code>{code}</code></pre>")
            continue
        heading = _HEADING_RE.match(stripped)
        if heading:
            flush_paragraph()
            level = len(heading.group(1))
            output.append(f"<h{level}>{_md_inline_to_html(heading.group(2).strip())}</h{level}>")
            index += 1
            continue
        if _HR_RE.match(stripped):
            flush_paragraph()
            output.append("<hr>")
            index += 1
            continue
        if stripped.startswith(">"):
            flush_paragraph()
            quote_lines: list[str] = []
            while index < total and lines[index].strip().startswith(">"):
                quote_lines.append(re.sub(r"^>\s?", "", lines[index].strip()))
                index += 1
            output.append(
                "<blockquote><p>"
                + _md_inline_to_html(" ".join(quote_lines))
                + "</p></blockquote>"
            )
            continue
        ul_match = _UL_RE.match(line)
        ol_match = _OL_RE.match(line)
        if ul_match or ol_match:
            flush_paragraph()
            ordered = bool(ol_match)
            pattern = _OL_RE if ordered else _UL_RE
            items: list[str] = []
            while index < total:
                item_match = pattern.match(lines[index])
                if not item_match:
                    break
                items.append(f"<li>{_md_inline_to_html(item_match.group(1).strip())}</li>")
                index += 1
            tag = "ol" if ordered else "ul"
            output.append(f"<{tag}>" + "".join(items) + f"</{tag}>")
            continue
        if not stripped:
            flush_paragraph()
            index += 1
            continue
        paragraph.append(line)
        index += 1
    flush_paragraph()
    body = "\n".join(output)
    return body + ("\n" if body else "")


class _HTMLConverter(HTMLParser):
    SKIP_TAGS = {"script", "style", "head", "title", "meta", "link"}
    BLOCK_TAGS = {
        "p", "div", "section", "article", "header", "footer", "main", "aside",
        "table", "tr", "ul", "ol", "blockquote", "figure", "figcaption",
    }
    HEADING_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6"}

    def __init__(self, mode: str = "md") -> None:
        super().__init__(convert_charrefs=True)
        self.mode = mode
        self.parts: list[str] = []
        self._skip_depth = 0
        self._href_stack: list[str] = []
        self._pre_depth = 0

    def _emit(self, text: str) -> None:
        if self._skip_depth == 0 and text:
            self.parts.append(text)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        tag = tag.lower()
        if tag in self.SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        attributes = {name.lower(): value or "" for name, value in attrs}
        if tag in self.HEADING_TAGS:
            level = int(tag[1])
            prefix = ("#" * level + " ") if self.mode == "md" else ""
            self._emit("\n\n" + prefix)
        elif tag == "p":
            self._emit("\n\n")
        elif tag == "br":
            self._emit("\n")
        elif tag == "hr":
            self._emit("\n\n" + ("---" if self.mode == "md" else "") + "\n\n")
        elif tag == "li":
            self._emit("\n" + ("- " if self.mode == "md" else ""))
        elif tag in ("ul", "ol", "blockquote"):
            self._emit("\n")
        elif tag in ("strong", "b"):
            if self.mode == "md":
                self._emit("**")
        elif tag in ("em", "i"):
            if self.mode == "md":
                self._emit("*")
        elif tag == "code":
            if self.mode == "md" and self._pre_depth == 0:
                self._emit("`")
        elif tag == "pre":
            self._pre_depth += 1
            self._emit("\n\n```\n" if self.mode == "md" else "\n\n")
        elif tag == "a":
            href = attributes.get("href", "")
            self._href_stack.append(href)
            if self.mode == "md" and href:
                self._emit("[")
        elif tag in ("td", "th"):
            self._emit(" | " if self.mode == "md" else "\t")
        elif tag in self.BLOCK_TAGS:
            self._emit("\n")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in self.SKIP_TAGS:
            if self._skip_depth:
                self._skip_depth -= 1
            return
        if self._skip_depth:
            return
        if tag in self.HEADING_TAGS or tag in self.BLOCK_TAGS or tag in ("li",):
            self._emit("\n\n")
        elif tag in ("strong", "b"):
            if self.mode == "md":
                self._emit("**")
        elif tag in ("em", "i"):
            if self.mode == "md":
                self._emit("*")
        elif tag == "code":
            if self.mode == "md" and self._pre_depth == 0:
                self._emit("`")
        elif tag == "pre":
            self._pre_depth = max(0, self._pre_depth - 1)
            self._emit("\n```\n\n" if self.mode == "md" else "\n\n")
        elif tag == "a":
            href = self._href_stack.pop() if self._href_stack else ""
            if self.mode == "md" and href:
                self._emit(f"]({href})")

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            return
        if self._pre_depth == 0:
            data = re.sub(r"[ \t\r\n]+", " ", data)
        self._emit(data)


def _clean_text_output(text: str) -> str:
    normalized = _normalize_newlines(text)
    lines = [line.strip() for line in normalized.split("\n")]
    cleaned = "\n".join(lines)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip() + ("\n" if cleaned.strip() else "")


def html_to_markdown(html_text: str) -> str:
    """Convert HTML to Markdown using only the standard library."""
    parser = _HTMLConverter("md")
    parser.feed(str(html_text))
    parser.close()
    return _clean_text_output("".join(parser.parts))


def html_to_text(html_text: str) -> str:
    """Convert HTML to plain text using only the standard library."""
    parser = _HTMLConverter("txt")
    parser.feed(str(html_text))
    parser.close()
    return _clean_text_output("".join(parser.parts))


def markdown_to_text(markdown_text: str) -> str:
    """Convert Markdown to plain text."""
    return html_to_text(markdown_to_html(markdown_text))


def text_to_html(text: str) -> str:
    """Convert plain text to simple HTML paragraphs."""
    normalized = _normalize_newlines(text)
    blocks = [block for block in re.split(r"\n\s*\n", normalized) if block.strip()]
    if not blocks and normalized.strip():
        blocks = [normalized]
    parts: list[str] = []
    for block in blocks:
        escaped = html.escape(block.strip(), quote=False)
        escaped = escaped.replace("\n", "<br>\n")
        parts.append(f"<p>{escaped}</p>")
    return "\n".join(parts) + ("\n" if parts else "")


def text_to_markdown(text: str) -> str:
    """Convert plain text to Markdown (plain text is valid Markdown)."""
    normalized = _normalize_newlines(text).strip()
    return normalized + ("\n" if normalized else "")


# ---------------------------------------------------------------------------
# DOCX (OOXML zip, pure Python)
# ---------------------------------------------------------------------------

_DOCX_CONTENT_TYPES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    '<Override PartName="/word/document.xml" '
    'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
    "</Types>"
)

_DOCX_RELS = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" '
    'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
    'Target="word/document.xml"/>'
    "</Relationships>"
)


class _BlockCollector(HTMLParser):
    BLOCK_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "pre", "blockquote"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.blocks: list[tuple[str, str]] = []
        self._current: Optional[list[Any]] = None
        self._skip_depth = 0

    def _flush(self) -> None:
        if self._current is not None:
            kind, parts = self._current
            text = "".join(parts)
            if kind == "pre":
                text = text.strip("\n")
            else:
                text = re.sub(r"[ \t\r\n]+", " ", text).strip()
            if text:
                self.blocks.append((kind, text))
        self._current = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        tag = tag.lower()
        if tag in ("script", "style"):
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        if tag in self.BLOCK_TAGS:
            self._flush()
            kind = "p" if tag == "blockquote" else tag
            self._current = [kind, []]
        elif tag == "br" and self._current is not None:
            self._current[1].append("\n")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in ("script", "style"):
            if self._skip_depth:
                self._skip_depth -= 1
            return
        if self._skip_depth:
            return
        if tag in self.BLOCK_TAGS and self._current is not None:
            self._flush()

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            return
        if self._current is not None:
            self._current[1].append(data)
        elif data.strip():
            self._current = ["p", [data]]
            self._flush()


def html_to_blocks(html_text: str) -> list[tuple[str, str]]:
    collector = _BlockCollector()
    collector.feed(str(html_text))
    collector.close()
    collector._flush()
    return collector.blocks


def text_to_blocks(text: str) -> list[tuple[str, str]]:
    normalized = _normalize_newlines(text)
    blocks: list[tuple[str, str]] = []
    for chunk in re.split(r"\n\s*\n", normalized):
        chunk = chunk.strip("\n")
        if chunk.strip():
            blocks.append(("p", chunk.strip()))
    return blocks


def _docx_document_xml(blocks: list[tuple[str, str]]) -> bytes:
    ET.register_namespace("w", _W_NS)
    document = ET.Element(_W + "document")
    body = ET.SubElement(document, _W + "body")
    for kind, text in blocks:
        paragraph = ET.SubElement(body, _W + "p")
        heading_level = None
        if kind in ("h1", "h2", "h3", "h4", "h5", "h6"):
            heading_level = int(kind[1])
            properties = ET.SubElement(paragraph, _W + "pPr")
            style = ET.SubElement(properties, _W + "pStyle")
            style.set(_W + "val", f"Heading{heading_level}")
        lines = text.split("\n")
        for line_index, line in enumerate(lines):
            run = ET.SubElement(paragraph, _W + "r")
            run_properties = ET.SubElement(run, _W + "rPr")
            if heading_level is not None:
                ET.SubElement(run_properties, _W + "b")
                size = ET.SubElement(run_properties, _W + "sz")
                size.set(_W + "val", str(max(20, 34 - heading_level * 2)))
            if line_index > 0:
                ET.SubElement(run, _W + "br")
            text_node = ET.SubElement(run, _W + "t")
            text_node.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
            text_node.text = _XML_ILLEGAL_RE.sub("", line)
    ET.SubElement(body, _W + "sectPr")
    return ET.tostring(document, encoding="utf-8", xml_declaration=True)


def write_docx(blocks: list[tuple[str, str]], output_path: str) -> None:
    document_xml = _docx_document_xml(blocks)
    with zipfile.ZipFile(output_path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", _DOCX_CONTENT_TYPES)
        archive.writestr("_rels/.rels", _DOCX_RELS)
        archive.writestr("word/document.xml", document_xml)


def read_docx_blocks(source_path: str) -> list[tuple[str, list[tuple[str, bool, bool]]]]:
    """Read a DOCX into ``(kind, [(text, bold, italic), ...])`` blocks."""
    try:
        with zipfile.ZipFile(source_path) as archive:
            if "word/document.xml" not in archive.namelist():
                raise UniversalConversionError(
                    "Invalid DOCX file: missing word/document.xml"
                )
            document_xml = archive.read("word/document.xml")
    except UniversalConversionError:
        raise
    except zipfile.BadZipFile as exc:
        raise UniversalConversionError(f"Invalid DOCX file {source_path}: {exc}") from exc
    if len(document_xml) > MAX_DOCUMENT_BYTES:
        raise UniversalConversionError("DOCX document.xml exceeds the maximum supported size")
    if _XML_DOCTYPE_RE.search(document_xml):
        raise UniversalConversionError(
            "DOCX document.xml contains a forbidden DOCTYPE/ENTITY declaration"
        )
    try:
        root = ET.fromstring(document_xml)
    except ET.ParseError as exc:
        raise UniversalConversionError(f"Invalid DOCX XML in {source_path}: {exc}") from exc
    blocks: list[tuple[str, list[tuple[str, bool, bool]]]] = []
    for paragraph in root.iter(_W + "p"):
        style = ""
        paragraph_properties = paragraph.find(_W + "pPr")
        if paragraph_properties is not None:
            style_node = paragraph_properties.find(_W + "pStyle")
            if style_node is not None:
                style = style_node.get(_W + "val", "") or ""
        kind = "p"
        if style.lower().startswith("heading"):
            digits = re.findall(r"\d+", style)
            kind = "h" + (digits[0] if digits else "1")
        runs: list[tuple[str, bool, bool]] = []
        for run in paragraph.iter(_W + "r"):
            run_properties = run.find(_W + "rPr")
            bold = run_properties is not None and run_properties.find(_W + "b") is not None
            italic = run_properties is not None and run_properties.find(_W + "i") is not None
            chunks: list[str] = []
            for child in run:
                if child.tag == _W + "t":
                    chunks.append(child.text or "")
                elif child.tag == _W + "tab":
                    chunks.append("\t")
                elif child.tag in (_W + "br", _W + "cr"):
                    chunks.append("\n")
            text = "".join(chunks)
            if text:
                runs.append((text, bold, italic))
        if runs:
            blocks.append((kind, runs))
    return blocks


def render_docx_blocks(
    blocks: list[tuple[str, list[tuple[str, bool, bool]]]], target_format: str
) -> str:
    rendered: list[str] = []
    for kind, runs in blocks:
        if target_format == "txt":
            rendered.append("".join(run[0] for run in runs))
        elif target_format == "md":
            parts: list[str] = []
            for text, bold, italic in runs:
                if bold and italic:
                    text = f"***{text}***"
                elif bold:
                    text = f"**{text}**"
                elif italic:
                    text = f"*{text}*"
                parts.append(text)
            line = "".join(parts)
            if kind in ("h1", "h2", "h3", "h4", "h5", "h6"):
                line = "#" * int(kind[1]) + " " + line
            rendered.append(line)
        else:
            parts = []
            for text, bold, italic in runs:
                escaped = html.escape(text, quote=False)
                if bold:
                    escaped = f"<strong>{escaped}</strong>"
                if italic:
                    escaped = f"<em>{escaped}</em>"
                parts.append(escaped)
            tag = kind if kind in ("h1", "h2", "h3", "h4", "h5", "h6") else "p"
            rendered.append(f"<{tag}>{''.join(parts)}</{tag}>")
    if target_format == "html":
        body = "\n".join(rendered)
        return body + ("\n" if body else "")
    return "\n\n".join(rendered) + ("\n" if rendered else "")


# ---------------------------------------------------------------------------
# PDF 1.4 text writer (pure Python)
# ---------------------------------------------------------------------------


def _pdf_escape_line(line: str) -> str:
    line = _normalize_newlines(line).replace("\t", "    ")
    escaped: list[str] = []
    for char in line:
        code = ord(char)
        if char in ("\\", "(", ")"):
            escaped.append("\\" + char)
        elif 32 <= code <= 126 or 160 <= code <= 255:
            escaped.append(char)
        else:
            escaped.append("?")
    return "".join(escaped)


def _wrap_pdf_lines(text: str, max_chars: int = 88) -> list[str]:
    text = _normalize_newlines(text).replace("\t", "    ")
    lines: list[str] = []
    for raw_line in text.split("\n"):
        if raw_line == "":
            lines.append("")
            continue
        current = ""
        for word in raw_line.split(" "):
            if not current:
                current = word
            elif len(current) + 1 + len(word) <= max_chars:
                current = current + " " + word
            else:
                lines.append(current)
                current = word
            while len(current) > max_chars:
                lines.append(current[:max_chars])
                current = current[max_chars:]
        lines.append(current)
    if not lines:
        lines = [""]
    return lines


def build_pdf_bytes(text: str) -> bytes:
    """Build a valid PDF 1.4 text document with proper xref table."""
    lines = _wrap_pdf_lines(text)
    lines_per_page = 50
    pages = [lines[i:i + lines_per_page] for i in range(0, len(lines), lines_per_page)]
    if not pages:
        pages = [[""]]

    objects: dict[int, bytes] = {}
    page_entries: list[tuple[int, int]] = []
    content_streams: list[tuple[int, bytes]] = []
    next_id = 4
    for page_lines in pages:
        page_id = next_id
        content_id = next_id + 1
        next_id += 2
        page_entries.append((page_id, content_id))
        stream_parts = [b"BT\n/F1 11 Tf\n50 782 Td\n14 TL\n"]
        for line in page_lines:
            escaped = _pdf_escape_line(line).encode("latin-1", errors="replace")
            stream_parts.append(b"(" + escaped + b") Tj\nT*\n")
        stream_parts.append(b"ET\n")
        content_streams.append((content_id, b"".join(stream_parts)))

    objects[1] = b"<< /Type /Catalog /Pages 2 0 R >>"
    kids = " ".join(f"{page_id} 0 R" for page_id, _ in page_entries)
    objects[2] = f"<< /Type /Pages /Kids [{kids}] /Count {len(page_entries)} >>".encode("ascii")
    objects[3] = (
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"
    )
    for page_id, content_id in page_entries:
        objects[page_id] = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {content_id} 0 R >>"
        ).encode("ascii")
    for content_id, stream in content_streams:
        objects[content_id] = (
            b"<< /Length " + str(len(stream)).encode("ascii") + b" >>\nstream\n" + stream + b"endstream"
        )

    max_id = max(objects)
    output = bytearray()
    output += b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n"
    offsets: dict[int, int] = {}
    for object_id in range(1, max_id + 1):
        offsets[object_id] = len(output)
        output += f"{object_id} 0 obj\n".encode("ascii")
        output += objects[object_id]
        output += b"\nendobj\n"
    xref_offset = len(output)
    output += f"xref\n0 {max_id + 1}\n".encode("ascii")
    output += b"0000000000 65535 f \n"
    for object_id in range(1, max_id + 1):
        output += f"{offsets[object_id]:010d} 00000 n \n".encode("ascii")
    output += (
        f"trailer\n<< /Size {max_id + 1} /Root 1 0 R >>\nstartxref\n{xref_offset}\n%%EOF\n"
    ).encode("ascii")
    return bytes(output)


def write_pdf(text: str, output_path: str) -> None:
    with open(output_path, "wb") as handle:
        handle.write(build_pdf_bytes(text))


def _read_text_file(source_path: str) -> str:
    try:
        size = os.path.getsize(source_path)
    except OSError as exc:
        raise UniversalConversionError(f"Unable to read document {source_path}: {exc}") from exc
    if size > MAX_DOCUMENT_BYTES:
        raise UniversalConversionError(
            f"Document exceeds the maximum supported size ({size} bytes > {MAX_DOCUMENT_BYTES} bytes)"
        )
    try:
        with open(source_path, "r", encoding="utf-8-sig", errors="replace") as handle:
            return handle.read()
    except OSError as exc:
        raise UniversalConversionError(f"Failed to read document {source_path}: {exc}") from exc


# ---------------------------------------------------------------------------
# Conversion dispatch
# ---------------------------------------------------------------------------


def _convert_builtin(
    source_path: str, source_format: str, target_format: str, output_path: str
) -> dict[str, Any]:
    html_text: Optional[str] = None
    text_content: Optional[str] = None
    markdown_text: Optional[str] = None
    docx_blocks: Optional[list[tuple[str, list[tuple[str, bool, bool]]]]] = None

    if source_format == "docx":
        docx_blocks = read_docx_blocks(source_path)
    else:
        raw = _read_text_file(source_path)
        if source_format == "md":
            html_text = markdown_to_html(raw)
            text_content = html_to_text(html_text)
            markdown_text = raw
        elif source_format == "html":
            html_text = raw
            text_content = html_to_text(raw)
            markdown_text = html_to_markdown(raw)
        elif source_format == "txt":
            text_content = raw
            html_text = text_to_html(raw)
            markdown_text = text_to_markdown(raw)
        else:  # pragma: no cover - guarded by dispatch table
            raise UniversalConversionError(f"No built-in converter for source format: {source_format}")

    if target_format == "html":
        if docx_blocks is not None:
            html_text = render_docx_blocks(docx_blocks, "html")
        with open(output_path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(html_text or "")
    elif target_format == "txt":
        if docx_blocks is not None:
            text_content = render_docx_blocks(docx_blocks, "txt")
        with open(output_path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text_content or "")
    elif target_format == "md":
        if docx_blocks is not None:
            markdown_text = render_docx_blocks(docx_blocks, "md")
        with open(output_path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(markdown_text or "")
    elif target_format == "docx":
        if html_text is None:
            html_text = text_to_html(text_content or "")
        blocks = html_to_blocks(html_text)
        if not blocks and text_content:
            blocks = text_to_blocks(text_content)
        write_docx(blocks, output_path)
    elif target_format == "pdf":
        write_pdf(text_content or "", output_path)
    else:  # pragma: no cover - guarded by dispatch table
        raise UniversalConversionError(f"No built-in converter for target format: {target_format}")
    return {"outputPath": output_path, "backend": "builtin"}


def _convert_with_pandoc(
    pandoc_path: str, source_path: str, source_format: str, target_format: str, output_path: str
) -> dict[str, Any]:
    command = [
        pandoc_path,
        source_path,
        "-f",
        PANDOC_READERS[source_format],
        "-t",
        PANDOC_WRITERS[target_format],
        "-o",
        output_path,
    ]
    if target_format in ("html", "epub"):
        command.insert(1, "--standalone")
    code, stdout, stderr = run_subprocess_binary(command, timeout=TOOL_CONVERT_TIMEOUT)
    if code != 0 or not os.path.isfile(output_path):
        detail = (stderr or stdout or "").strip().splitlines()
        message = detail[-1] if detail else f"exit code {code}"
        raise UniversalConversionError(
            f"Pandoc failed to convert {source_format} -> {target_format}: {message}"
        )
    return {"outputPath": output_path, "backend": "pandoc"}


def _convert_with_libreoffice(
    soffice_path: str, source_path: str, target_format: str, output_path: str
) -> dict[str, Any]:
    work_dir = tempfile.mkdtemp(prefix="janeconverter-soffice-")
    try:
        profile_dir = os.path.join(work_dir, "profile")
        out_dir = os.path.join(work_dir, "out")
        os.makedirs(profile_dir, exist_ok=True)
        os.makedirs(out_dir, exist_ok=True)
        profile_uri = Path(profile_dir).resolve().as_uri()
        command = [
            soffice_path,
            "--headless",
            "--norestore",
            f"-env:UserInstallation={profile_uri}",
            "--convert-to",
            target_format,
            "--outdir",
            out_dir,
            source_path,
        ]
        code, stdout, stderr = run_subprocess_binary(command, timeout=TOOL_CONVERT_TIMEOUT)
        if code != 0:
            detail = (stderr or stdout or "").strip().splitlines()
            message = detail[-1] if detail else f"exit code {code}"
            raise UniversalConversionError(
                f"LibreOffice failed to convert {source_path} -> {target_format}: {message}"
            )
        stem = os.path.splitext(os.path.basename(source_path))[0]
        produced = os.path.join(out_dir, f"{stem}.{target_format}")
        if not os.path.isfile(produced):
            for name in os.listdir(out_dir):
                if name.lower().endswith("." + target_format.lower()):
                    produced = os.path.join(out_dir, name)
                    break
        if not os.path.isfile(produced):
            raise UniversalConversionError(
                f"LibreOffice did not produce a {target_format} output file for {source_path}"
            )
        os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
        shutil.copyfile(produced, output_path)
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
    return {"outputPath": output_path, "backend": "libreoffice"}


def supported_document_targets(source_format: Any) -> list[str]:
    """List target formats achievable for a document source in this environment."""
    source = normalize_document_format(source_format)
    targets: set[str] = set(_BUILTIN_TARGETS.get(source, ()))
    if source in PANDOC_READERS and detect_pandoc().get("available"):
        targets.update(PANDOC_WRITERS.keys())
    if source in LIBREOFFICE_SOURCE_FORMATS and detect_libreoffice().get("available"):
        targets.update(LIBREOFFICE_TARGET_FORMATS)
    targets.discard(source)
    return [fmt for fmt in DOCUMENT_FORMATS if fmt in targets]


def convert_document(
    source_path: str,
    target_format: str,
    output_path: str,
    pandoc_path: Optional[str] = None,
    soffice_path: Optional[str] = None,
) -> dict[str, Any]:
    """Convert a document using built-in converters, Pandoc, or LibreOffice."""
    if not os.path.isfile(source_path):
        raise UniversalConversionError(f"Source document not found: {source_path}")
    source_format = normalize_document_format(os.path.splitext(source_path)[1] or source_path)
    target = normalize_document_format(target_format)
    if source_format not in DOCUMENT_FORMATS and source_format not in LIBREOFFICE_SOURCE_FORMATS:
        raise UniversalConversionError(
            f"Unsupported document source format: {source_format or source_path}"
        )
    if target not in DOCUMENT_FORMATS:
        raise UniversalConversionError(
            f"Unsupported document target format: {target}. Supported formats: {', '.join(DOCUMENT_FORMATS)}"
        )
    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)

    if source_format == target:
        shutil.copyfile(source_path, output_path)
        return {"outputPath": output_path, "backend": "copy"}

    if source_format in PANDOC_READERS and target in PANDOC_WRITERS:
        pandoc_info = detect_pandoc(pandoc_path)
        if pandoc_info.get("available") and pandoc_info.get("path"):
            return _convert_with_pandoc(
                pandoc_info["path"], source_path, source_format, target, output_path
            )

    if target in _BUILTIN_TARGETS.get(source_format, ()):
        return _convert_builtin(source_path, source_format, target, output_path)

    if source_format in LIBREOFFICE_SOURCE_FORMATS and target in LIBREOFFICE_TARGET_FORMATS:
        soffice_info = detect_libreoffice(soffice_path)
        if soffice_info.get("available") and soffice_info.get("path"):
            return _convert_with_libreoffice(
                soffice_info["path"], source_path, target, output_path
            )

    hints: list[str] = []
    if source_format in PANDOC_READERS and target in PANDOC_WRITERS:
        hints.append(
            "Install Pandoc (https://pandoc.org/installing.html) or set JANECONVERTER_PANDOC_PATH"
        )
    if source_format in LIBREOFFICE_SOURCE_FORMATS and target in LIBREOFFICE_TARGET_FORMATS:
        hints.append(
            "Install LibreOffice (https://www.libreoffice.org/download/) or set JANECONVERTER_SOFFICE_PATH"
        )
    builtin_targets = _BUILTIN_TARGETS.get(source_format, ())
    if builtin_targets:
        hints.append(
            f"Built-in conversion supports {source_format} -> {', '.join(builtin_targets)}"
        )
    if not hints or source_format == "pdf" or target == "pdf":
        hints.append(
            "Install Pandoc or LibreOffice for broader document format support"
        )
    raise UniversalConversionError(
        f"Unsupported document conversion: {source_format} -> {target}. " + ". ".join(hints) + "."
    )


