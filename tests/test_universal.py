"""Hermetic unit tests for the universal conversion package."""

import csv
import importlib.util
import io
import os
import stat
import sys
import tarfile
import types
import zipfile

import pytest

from janeconverter.universal import (
    UniversalConversionError,
    batch_convert_universal,
    convert_universal,
    detect_universal_capabilities,
    detect_universal_family,
    supported_targets_for,
)
from janeconverter.universal import archives as archives_module
from janeconverter.universal import data as data_module
from janeconverter.universal import documents as documents_module
from janeconverter.universal import fonts as fonts_module


@pytest.fixture
def no_external_docs(monkeypatch):
    monkeypatch.setattr(
        documents_module,
        "detect_pandoc",
        lambda *_a, **_k: {"available": False, "path": "", "version": ""},
    )
    monkeypatch.setattr(
        documents_module,
        "detect_libreoffice",
        lambda *_a, **_k: {"available": False, "path": "", "version": ""},
    )


def _build_zip(path, files):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, payload in files.items():
            archive.writestr(name, payload)


# ---------------------------------------------------------------------------
# Data family
# ---------------------------------------------------------------------------


def test_data_chain_round_trip(tmp_path, monkeypatch):
    monkeypatch.setattr(data_module, "_has_yaml", lambda: False)
    monkeypatch.setattr(data_module, "_has_openpyxl", lambda: False)
    source = tmp_path / "people.csv"
    source.write_text(
        'name,age,city\nAlice,30,Seoul\nBob,25,"New York, NY"\nCara,41,\n',
        encoding="utf-8",
    )
    steps = ["json", "jsonl", "tsv", "xml", "sqlite", "xlsx", "csv"]
    current = str(source)
    for target in steps:
        result = convert_universal(current, target, output_dir=str(tmp_path))
        assert result["success"] is True
        assert result["family"] == "data"
        assert result["targetFormat"] == target
        current = result["outputPath"]
        assert os.path.isfile(current)
        assert result["outputSizeBytes"] == os.path.getsize(current)

    assert source.read_text(encoding="utf-8").startswith("name,age,city")
    with open(current, encoding="utf-8") as handle:
        final_rows = list(csv.DictReader(handle))
    assert final_rows == [
        {"name": "Alice", "age": "30", "city": "Seoul"},
        {"name": "Bob", "age": "25", "city": "New York, NY"},
        {"name": "Cara", "age": "41", "city": ""},
    ]


def test_toml_write_and_read_round_trip(tmp_path):
    payload = {
        "title": "JaneConverter",
        "version": 5,
        "enabled": True,
        "nested": {"alpha": 1, "tags": ["a", "b"]},
        "items": [
            {"name": "one", "value": 1.5},
            {"name": "two", "value": 2.0},
        ],
    }
    toml_path = tmp_path / "config.toml"
    data_module.save_data(payload, "toml", str(toml_path))
    text = toml_path.read_text(encoding="utf-8")
    assert 'title = "JaneConverter"' in text
    assert "[nested]" in text
    assert "[[items]]" in text
    loaded = data_module.load_data(str(toml_path))
    assert loaded == payload


def test_toml_fallback_parser_handles_tables_and_arrays():
    text = (
        'title = "x"\n'
        "[nested]\n"
        "a = 1\n"
        "[[items]]\n"
        'name = "one"\n'
        "[[items]]\n"
        'name = "two"\n'
    )
    parsed = data_module._toml_loads_fallback(text)
    assert parsed == {
        "title": "x",
        "nested": {"a": 1},
        "items": [{"name": "one"}, {"name": "two"}],
    }


def test_yaml_fallback_round_trip(tmp_path, monkeypatch):
    monkeypatch.setattr(data_module, "_has_yaml", lambda: False)
    payload = {
        "service": "jane",
        "enabled": True,
        "count": 3,
        "ratio": 1.25,
        "empty": None,
        "quoted": "30",
        "note": "hello: world",
        "nested": {"items": ["one", "two"], "flag": False},
        "rows": [
            {"name": "Alice", "age": "30"},
            {"name": "Bob", "age": "25"},
        ],
    }
    yaml_path = tmp_path / "config.yaml"
    data_module.save_data(payload, "yaml", str(yaml_path))
    loaded = data_module.load_data(str(yaml_path))
    assert loaded == payload


def test_xlsx_stdlib_writer_produces_ooxml_parts(tmp_path, monkeypatch):
    monkeypatch.setattr(data_module, "_has_openpyxl", lambda: False)
    path = tmp_path / "sheet.xlsx"
    data_module.save_data(
        [{"name": "Alice", "age": 30, "active": True}],
        "xlsx",
        str(path),
    )
    with zipfile.ZipFile(path) as archive:
        names = set(archive.namelist())
    assert {
        "[Content_Types].xml",
        "_rels/.rels",
        "xl/workbook.xml",
        "xl/worksheets/sheet1.xml",
        "xl/sharedStrings.xml",
    } <= names
    rows = data_module.load_data(str(path), "xlsx")
    assert rows == [{"name": "Alice", "age": 30, "active": True}]


def test_xml_rejects_doctype_entity_expansion(tmp_path):
    malicious = tmp_path / "evil.xml"
    malicious.write_text(
        '<?xml version="1.0"?>'
        '<!DOCTYPE lolz [<!ENTITY lol "lol">]>'
        "<data><row><a>&lol;</a></row></data>",
        encoding="utf-8",
    )
    with pytest.raises(UniversalConversionError, match="DOCTYPE"):
        data_module.load_data(str(malicious), "xml")


def test_data_size_ceiling_enforced(tmp_path):
    big = tmp_path / "big.json"
    big.write_text('{"a": "' + "x" * 2000 + '"}', encoding="utf-8")
    with pytest.raises(UniversalConversionError, match="maximum allowed size"):
        data_module.load_data(str(big), "json", max_bytes=100)
    with pytest.raises(UniversalConversionError, match="maximum allowed size"):
        convert_universal(str(big), "csv", output_dir=str(tmp_path), max_bytes=100)


# ---------------------------------------------------------------------------
# Archives family
# ---------------------------------------------------------------------------


def test_archive_round_trip_zip_targz_tarxz_zip(tmp_path):
    source = tmp_path / "bundle.zip"
    binary_payload = b"\x00\x01\x02binary" * 100
    _build_zip(
        source,
        {
            "readme.txt": b"hello archive\n",
            "nested/data.bin": binary_payload,
            "empty.txt": b"",
        },
    )
    tgz = convert_universal(str(source), "tar.gz", output_dir=str(tmp_path))
    assert tgz["family"] == "archives"
    assert tgz["targetFormat"] == "tar.gz"
    assert tgz["outputPath"].endswith(".tar.gz")
    txz = convert_universal(tgz["outputPath"], "tar.xz", output_dir=str(tmp_path))
    assert txz["targetFormat"] == "tar.xz"
    assert txz["outputPath"].endswith(".tar.xz")
    final = convert_universal(txz["outputPath"], "zip", output_dir=str(tmp_path))
    assert final["targetFormat"] == "zip"
    with zipfile.ZipFile(final["outputPath"]) as archive:
        assert set(archive.namelist()) == {"readme.txt", "nested/data.bin", "empty.txt"}
        assert archive.read("readme.txt") == b"hello archive\n"
        assert archive.read("nested/data.bin") == binary_payload
        assert archive.read("empty.txt") == b""


def test_archive_tar_bz2_round_trip(tmp_path):
    source = tmp_path / "src.tar"
    payload = b"note content"
    with tarfile.open(source, "w") as archive:
        info = tarfile.TarInfo("docs/note.txt")
        info.size = len(payload)
        archive.addfile(info, io.BytesIO(payload))
    result = convert_universal(str(source), "tar.bz2", output_dir=str(tmp_path))
    assert result["outputPath"].endswith(".tar.bz2")
    with tarfile.open(result["outputPath"], "r:bz2") as archive:
        extracted = archive.extractfile("docs/note.txt")
        assert extracted is not None
        assert extracted.read() == payload


def test_validate_member_path_blocks_escapes(tmp_path):
    assert archives_module.validate_member_path("docs/readme.txt", str(tmp_path)) == "docs/readme.txt"
    assert (
        archives_module.validate_member_path("./docs//readme.txt", str(tmp_path))
        == "docs/readme.txt"
    )
    with pytest.raises(UniversalConversionError):
        archives_module.validate_member_path("../outside.txt", str(tmp_path))
    with pytest.raises(UniversalConversionError):
        archives_module.validate_member_path("/absolute.txt", str(tmp_path))
    with pytest.raises(UniversalConversionError):
        archives_module.validate_member_path("C:/Windows/evil.txt", str(tmp_path))


def test_zip_slip_relative_traversal_rejected(tmp_path):
    evil_zip = tmp_path / "evil.zip"
    _build_zip(evil_zip, {"../evil.txt": b"pwned"})
    out = tmp_path / "out.zip"
    with pytest.raises(UniversalConversionError):
        archives_module.convert_archive(str(evil_zip), "zip", str(out))
    assert not (tmp_path.parent / "evil.txt").exists()
    assert not out.exists()


@pytest.mark.parametrize(
    "member",
    [
        "/tmp/evil.txt",
        "C:/Windows/evil.txt",
        "C:\\Windows\\evil.txt",
        "..\\evil.txt",
        "dir/../../evil.txt",
        "\\\\server\\share\\evil.txt",
    ],
)
def test_archive_path_traversal_variants_rejected(tmp_path, member):
    evil_zip = tmp_path / "evil.zip"
    _build_zip(evil_zip, {member: b"x"})
    with pytest.raises(UniversalConversionError):
        archives_module.convert_archive(str(evil_zip), "zip", str(tmp_path / "out.zip"))


def test_zip_symlink_member_rejected(tmp_path):
    evil_zip = tmp_path / "symlink.zip"
    with zipfile.ZipFile(evil_zip, "w") as archive:
        info = zipfile.ZipInfo("link")
        info.create_system = 3
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        archive.writestr(info, "target.txt")
    with pytest.raises(UniversalConversionError, match="symbolic link"):
        archives_module.convert_archive(str(evil_zip), "tar", str(tmp_path / "out.tar"))


def test_tar_symlink_and_hardlink_rejected(tmp_path):
    for link_type, label in ((tarfile.SYMTYPE, "symbolic link"), (tarfile.LNKTYPE, "hard link")):
        evil = tmp_path / f"link_{link_type}.tar"
        with tarfile.open(evil, "w") as archive:
            info = tarfile.TarInfo("link")
            info.type = link_type
            info.linkname = "target.txt"
            archive.addfile(info)
        with pytest.raises(UniversalConversionError, match=label):
            archives_module.convert_archive(str(evil), "zip", str(tmp_path / "out.zip"))


def test_archive_uncompressed_byte_ceiling_rejected(tmp_path):
    bomb = tmp_path / "bomb.zip"
    _build_zip(bomb, {"zeros.bin": b"\x00" * 4096})
    with pytest.raises(UniversalConversionError, match="maximum uncompressed size"):
        archives_module.convert_archive(
            str(bomb),
            "tar.gz",
            str(tmp_path / "out.tar.gz"),
            max_uncompressed_bytes=1024,
        )


def test_archive_compression_ratio_bomb_rejected(tmp_path):
    bomb = tmp_path / "ratio.zip"
    _build_zip(bomb, {"zeros.bin": b"\x00" * (2 * 1024 * 1024)})
    with pytest.raises(UniversalConversionError, match="compression ratio"):
        archives_module.convert_archive(str(bomb), "zip", str(tmp_path / "out.zip"))


def test_archive_file_count_limit_rejected(tmp_path):
    many = tmp_path / "many.zip"
    _build_zip(many, {f"f{index}.txt": b"x" for index in range(5)})
    with pytest.raises(UniversalConversionError, match="maximum allowed 2 entries"):
        archives_module.convert_archive(
            str(many), "tar", str(tmp_path / "out.tar"), max_files=2
        )


def test_optional_archive_formats_report_missing_dependencies(tmp_path):
    source = tmp_path / "src.zip"
    _build_zip(source, {"a.txt": b"hello"})
    if not archives_module.has_py7zr():
        with pytest.raises(UniversalConversionError, match="py7zr"):
            convert_universal(str(source), "7z", output_dir=str(tmp_path))
    if not archives_module.has_zstandard():
        with pytest.raises(UniversalConversionError, match="zstandard"):
            convert_universal(str(source), "tar.zst", output_dir=str(tmp_path))


# ---------------------------------------------------------------------------
# Documents family
# ---------------------------------------------------------------------------


def test_markdown_to_html_to_txt_round_trip(tmp_path, no_external_docs):
    md = tmp_path / "note.md"
    md.write_text(
        "# Title\n\n"
        "Hello **world** with *emphasis* and `code`.\n\n"
        "- first item\n- second item\n\n"
        "[Link](https://example.com)\n",
        encoding="utf-8",
    )
    html_result = convert_universal(str(md), "html", output_dir=str(tmp_path))
    assert html_result["backend"] == "builtin"
    assert html_result["family"] == "documents"
    html_text = (tmp_path / "note.html").read_text(encoding="utf-8")
    assert "<h1>Title</h1>" in html_text
    assert "<strong>world</strong>" in html_text
    assert "<em>emphasis</em>" in html_text
    assert "<code>code</code>" in html_text
    assert '<a href="https://example.com">Link</a>' in html_text
    assert "<li>first item</li>" in html_text
    assert "<li>second item</li>" in html_text

    txt_result = convert_universal(html_result["outputPath"], "txt", output_dir=str(tmp_path))
    assert txt_result["targetFormat"] == "txt"
    txt_text = (tmp_path / "note.txt").read_text(encoding="utf-8")
    assert "Title" in txt_text
    assert "Hello world with emphasis and code." in txt_text
    assert "first item" in txt_text
    assert "<" not in txt_text


def test_markdown_to_html_escapes_raw_html_and_blocks_javascript_links(tmp_path, no_external_docs):
    md = tmp_path / "safe.md"
    md.write_text("<script>alert(1)</script>\n\n[click](javascript:alert)\n", encoding="utf-8")
    result = convert_universal(str(md), "html", output_dir=str(tmp_path))
    with open(result["outputPath"], encoding="utf-8") as handle:
        html_text = handle.read()
    assert "<script>" not in html_text
    assert "&lt;script&gt;" in html_text
    assert 'href="#"' in html_text
    assert "javascript:" not in html_text


def test_markdown_to_docx_to_txt(tmp_path, no_external_docs):
    md = tmp_path / "report.md"
    md.write_text(
        "# Report Heading\n\nFirst paragraph.\n\n- Bullet one\n- Bullet two\n",
        encoding="utf-8",
    )
    docx_result = convert_universal(str(md), "docx", output_dir=str(tmp_path))
    assert docx_result["backend"] == "builtin"
    docx_path = docx_result["outputPath"]
    with zipfile.ZipFile(docx_path) as archive:
        names = set(archive.namelist())
        assert {"[Content_Types].xml", "_rels/.rels", "word/document.xml"} <= names
        document_xml = archive.read("word/document.xml").decode("utf-8")
    assert "Report Heading" in document_xml
    assert "First paragraph." in document_xml

    convert_universal(docx_path, "txt", output_dir=str(tmp_path))
    txt_text = (tmp_path / "report.txt").read_text(encoding="utf-8")
    assert "Report Heading" in txt_text
    assert "First paragraph." in txt_text
    assert "Bullet one" in txt_text
    assert "Bullet two" in txt_text


def test_txt_to_pdf_builtin(tmp_path, no_external_docs):
    txt = tmp_path / "letter.txt"
    long_line = " ".join(f"word{index}" for index in range(120))
    txt.write_text(
        "JaneConverter PDF test\n\n" + long_line + "\n\nFinal line.",
        encoding="utf-8",
    )
    result = convert_universal(str(txt), "pdf", output_dir=str(tmp_path))
    assert result["backend"] == "builtin"
    data = (tmp_path / "letter.pdf").read_bytes()
    assert data.startswith(b"%PDF-1.4")
    assert b"%%EOF" in data
    assert data.rstrip().endswith(b"%%EOF")
    assert b"startxref" in data
    assert b"xref\n0 " in data
    assert b"JaneConverter PDF test" in data
    assert b"Final line." in data


def test_markdown_to_pdf_builtin(tmp_path, no_external_docs):
    md = tmp_path / "memo.md"
    md.write_text("# Memo\n\nBody text here.\n", encoding="utf-8")
    result = convert_universal(str(md), "pdf", output_dir=str(tmp_path))
    assert result["backend"] == "builtin"
    data = (tmp_path / "memo.pdf").read_bytes()
    assert data.startswith(b"%PDF-1.4")
    assert b"Memo" in data
    assert b"Body text here." in data


def test_pandoc_dispatch_used_when_available(tmp_path, monkeypatch):
    monkeypatch.setattr(
        documents_module,
        "detect_pandoc",
        lambda *_a, **_k: {"available": True, "path": "pandoc", "version": "pandoc 3.1"},
    )
    calls = []

    def fake_run(command, timeout=None):
        calls.append(command)
        output_path = command[command.index("-o") + 1]
        with open(output_path, "wb") as handle:
            handle.write(b"EPUBDATA")
        return 0, "", ""

    monkeypatch.setattr(documents_module, "run_subprocess_binary", fake_run)
    md = tmp_path / "book.md"
    md.write_text("# Chapter\n\nText.\n", encoding="utf-8")
    result = convert_universal(str(md), "epub", output_dir=str(tmp_path))
    assert result["family"] == "documents"
    assert result["backend"] == "pandoc"
    assert result["outputPath"].endswith(".epub")
    assert calls and calls[0][0] == "pandoc"
    assert "--standalone" in calls[0]
    assert calls[0][calls[0].index("-f") + 1] == "markdown"
    assert calls[0][calls[0].index("-t") + 1] == "epub"
    assert os.path.isfile(result["outputPath"])


def test_pandoc_failure_raises_actionable_error(tmp_path, monkeypatch):
    monkeypatch.setattr(
        documents_module,
        "detect_pandoc",
        lambda *_a, **_k: {"available": True, "path": "pandoc", "version": "pandoc 3.1"},
    )
    monkeypatch.setattr(
        documents_module,
        "run_subprocess_binary",
        lambda *_a, **_k: (1, "", "pandoc: unknown reader"),
    )
    md = tmp_path / "book.md"
    md.write_text("# Chapter\n", encoding="utf-8")
    with pytest.raises(UniversalConversionError, match="Pandoc failed"):
        documents_module.convert_document(str(md), "epub", str(tmp_path / "book.epub"))


def test_libreoffice_dispatch_for_docx_to_pdf(tmp_path, monkeypatch):
    monkeypatch.setattr(
        documents_module,
        "detect_pandoc",
        lambda *_a, **_k: {"available": False, "path": "", "version": ""},
    )
    monkeypatch.setattr(
        documents_module,
        "detect_libreoffice",
        lambda *_a, **_k: {"available": True, "path": "soffice", "version": "LibreOffice 24.2"},
    )
    calls = []

    def fake_run(command, timeout=None):
        calls.append(command)
        out_dir = command[command.index("--outdir") + 1]
        target = command[command.index("--convert-to") + 1]
        source = command[-1]
        stem = os.path.splitext(os.path.basename(source))[0]
        with open(os.path.join(out_dir, f"{stem}.{target}"), "wb") as handle:
            handle.write(b"%PDF-1.4 fake")
        return 0, "", ""

    monkeypatch.setattr(documents_module, "run_subprocess_binary", fake_run)
    docx = tmp_path / "input.docx"
    docx.write_bytes(b"placeholder")
    result = documents_module.convert_document(str(docx), "pdf", str(tmp_path / "input.pdf"))
    assert result["backend"] == "libreoffice"
    assert calls[0][0] == "soffice"
    assert "--headless" in calls[0]
    assert calls[0][calls[0].index("--convert-to") + 1] == "pdf"
    assert (tmp_path / "input.pdf").read_bytes() == b"%PDF-1.4 fake"


def test_unavailable_external_tool_raises_actionable_error(tmp_path, no_external_docs):
    docx = tmp_path / "input.docx"
    docx.write_bytes(b"placeholder")
    with pytest.raises(UniversalConversionError, match="LibreOffice"):
        documents_module.convert_document(str(docx), "pdf", str(tmp_path / "input.pdf"))
    pdf = tmp_path / "input.pdf"
    pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
    with pytest.raises(UniversalConversionError, match="Pandoc"):
        documents_module.convert_document(str(pdf), "docx", str(tmp_path / "out.docx"))
    epub = tmp_path / "book.epub"
    epub.write_bytes(b"epub")
    with pytest.raises(UniversalConversionError, match="Pandoc"):
        documents_module.convert_document(str(epub), "pdf", str(tmp_path / "book.pdf"))


def test_detect_pandoc_and_libreoffice_never_raise_when_missing(monkeypatch):
    monkeypatch.setattr(documents_module, "get_pandoc_binary", lambda *_a, **_k: None)
    monkeypatch.setattr(documents_module, "get_libreoffice_binary", lambda *_a, **_k: None)
    assert documents_module.detect_pandoc() == {"available": False, "path": "", "version": ""}
    assert documents_module.detect_libreoffice() == {
        "available": False,
        "path": "",
        "version": "",
    }


def test_detect_pandoc_and_libreoffice_parse_versions(monkeypatch):
    monkeypatch.setattr(documents_module, "get_pandoc_binary", lambda *_a, **_k: "/fake/pandoc")
    monkeypatch.setattr(documents_module, "get_libreoffice_binary", lambda *_a, **_k: "/fake/soffice")

    def fake_run(command, timeout=None):
        if command[0].endswith("pandoc"):
            return 0, "pandoc 3.1.11\nFeatures: ...", ""
        return 0, "LibreOffice 24.2.5.2 abc\n", ""

    monkeypatch.setattr(documents_module, "run_subprocess_binary", fake_run)
    pandoc = documents_module.detect_pandoc()
    assert pandoc["available"] is True
    assert pandoc["path"] == "/fake/pandoc"
    assert "3.1.11" in pandoc["version"]
    soffice = documents_module.detect_libreoffice()
    assert soffice["available"] is True
    assert "24.2" in soffice["version"]


# ---------------------------------------------------------------------------
# Fonts family
# ---------------------------------------------------------------------------


def test_fonttools_capability_probe_matches_modules():
    support = fonts_module.has_fonttools_support()
    assert {"fontTools", "brotli", "ttf", "otf", "woff", "woff2"} <= set(support)
    expected_fonttools = importlib.util.find_spec("fontTools") is not None
    expected_brotli = importlib.util.find_spec("brotli") is not None
    assert support["fontTools"] is expected_fonttools
    assert support["brotli"] is expected_brotli
    assert support["woff2"] is (expected_fonttools and expected_brotli)


def test_convert_font_without_fonttools_raises_actionable_error(tmp_path, monkeypatch):
    source = tmp_path / "font.ttf"
    source.write_bytes(b"\x00\x01\x00\x00fake")
    monkeypatch.setattr(
        fonts_module,
        "has_fonttools_support",
        lambda: {
            "fontTools": False,
            "brotli": False,
            "ttf": False,
            "otf": False,
            "woff": False,
            "woff2": False,
        },
    )
    with pytest.raises(UniversalConversionError, match="fonttools"):
        fonts_module.convert_font(str(source), "woff2", str(tmp_path / "font.woff2"))


def test_convert_font_woff2_without_brotli_raises(tmp_path, monkeypatch):
    source = tmp_path / "font.ttf"
    source.write_bytes(b"fake")
    monkeypatch.setattr(
        fonts_module,
        "has_fonttools_support",
        lambda: {
            "fontTools": True,
            "brotli": False,
            "ttf": True,
            "otf": True,
            "woff": True,
            "woff2": False,
        },
    )
    with pytest.raises(UniversalConversionError, match="brotli"):
        fonts_module.convert_font(str(source), "woff2", str(tmp_path / "font.woff2"))


def test_convert_font_mocked_fonttools(tmp_path, monkeypatch):
    source = tmp_path / "font.ttf"
    source.write_bytes(b"\x00\x01\x00\x00fake")
    saved = {}
    subset_calls = {}

    class FakeFont:
        def __init__(self, path):
            self.path = path
            self.sfntVersion = "\x00\x01\x00\x00"
            self.flavor = None

        def save(self, output_path):
            saved["flavor"] = self.flavor
            saved["output_path"] = output_path
            with open(output_path, "wb") as handle:
                handle.write(b"FAKEWOFF")

        def close(self):
            saved["closed"] = True

    class FakeSubsetter:
        def __init__(self, options=None):
            self.options = options

        def populate(self, text=None):
            subset_calls["text"] = text

        def subset(self, font):
            subset_calls["subset"] = True

    fake_ttlib = types.ModuleType("fontTools.ttLib")
    fake_ttlib.TTFont = FakeFont
    fake_subset = types.ModuleType("fontTools.subset")
    fake_subset.Options = lambda: object()
    fake_subset.Subsetter = FakeSubsetter
    fake_root = types.ModuleType("fontTools")
    fake_root.ttLib = fake_ttlib
    fake_root.subset = fake_subset
    monkeypatch.setitem(sys.modules, "fontTools", fake_root)
    monkeypatch.setitem(sys.modules, "fontTools.ttLib", fake_ttlib)
    monkeypatch.setitem(sys.modules, "fontTools.subset", fake_subset)
    monkeypatch.setattr(
        fonts_module,
        "has_fonttools_support",
        lambda: {
            "fontTools": True,
            "brotli": True,
            "ttf": True,
            "otf": True,
            "woff": True,
            "woff2": True,
        },
    )

    result = fonts_module.convert_font(
        str(source), "woff2", str(tmp_path / "font.woff2"), subset_text="Hello"
    )
    assert result["backend"] == "fonttools"
    assert result["subsetted"] is True
    assert result["targetFormat"] == "woff2"
    assert saved["flavor"] == "woff2"
    assert subset_calls.get("text") == "Hello"
    assert subset_calls.get("subset") is True
    assert os.path.isfile(tmp_path / "font.woff2")

    unified = convert_universal(str(source), "woff", output_dir=str(tmp_path))
    assert unified["family"] == "fonts"
    assert unified["backend"] == "fonttools"
    assert saved["flavor"] == "woff"
    assert os.path.isfile(tmp_path / "font.woff")


# ---------------------------------------------------------------------------
# Unified dispatcher
# ---------------------------------------------------------------------------


def test_detect_universal_family_variants():
    assert detect_universal_family("report.md") == "documents"
    assert detect_universal_family("REPORT.DOCX") == "documents"
    assert detect_universal_family("data.csv") == "data"
    assert detect_universal_family("config.yml") == "data"
    assert detect_universal_family("sheet.xlsx") == "data"
    assert detect_universal_family("backup.tar.gz") == "archives"
    assert detect_universal_family("archive.tgz") == "archives"
    assert detect_universal_family("font.woff2") == "fonts"
    assert detect_universal_family("csv") == "data"
    assert detect_universal_family("unknown.xyz") is None
    assert detect_universal_family("") is None
    assert detect_universal_family(None) is None


def test_supported_targets_for_data_and_archives():
    data_targets = supported_targets_for("data.csv")
    assert "json" in data_targets
    assert "xlsx" in data_targets
    assert "sqlite" in data_targets
    assert "csv" not in data_targets

    archive_targets = supported_targets_for("bundle.zip")
    assert "tar.gz" in archive_targets
    assert "zip" not in archive_targets
    if not archives_module.has_py7zr():
        assert "7z" not in archive_targets
    if not archives_module.has_zstandard():
        assert "tar.zst" not in archive_targets
    assert supported_targets_for("unknown.xyz") == []


def test_supported_targets_for_documents_builtin(no_external_docs):
    assert supported_targets_for("note.md") == ["html", "txt", "docx", "pdf"]
    assert supported_targets_for("sheet.docx") == ["md", "html", "txt"]


def test_supported_targets_for_fonts(monkeypatch):
    monkeypatch.setattr(
        fonts_module,
        "has_fonttools_support",
        lambda: {
            "fontTools": False,
            "brotli": False,
            "ttf": False,
            "otf": False,
            "woff": False,
            "woff2": False,
        },
    )
    assert supported_targets_for("font.ttf") == []
    monkeypatch.setattr(
        fonts_module,
        "has_fonttools_support",
        lambda: {
            "fontTools": True,
            "brotli": True,
            "ttf": True,
            "otf": True,
            "woff": True,
            "woff2": True,
        },
    )
    assert supported_targets_for("font.ttf") == ["otf", "woff", "woff2"]


def test_convert_universal_result_shape(tmp_path):
    source = tmp_path / "sample.tsv"
    source.write_text("name\tvalue\nx\t1\n", encoding="utf-8")
    result = convert_universal(str(source), "json", output_dir=str(tmp_path / "nested"))
    expected_output = tmp_path / "nested" / "sample.json"
    assert result == {
        "success": True,
        "family": "data",
        "sourcePath": os.path.abspath(str(source)),
        "outputPath": os.path.abspath(str(expected_output)),
        "sourceFormat": "tsv",
        "targetFormat": "json",
        "backend": "stdlib",
        "outputSizeBytes": expected_output.stat().st_size,
    }


def test_convert_universal_same_format_does_not_overwrite_source(tmp_path):
    source = tmp_path / "data.csv"
    source.write_text("a\n1\n", encoding="utf-8")
    result = convert_universal(str(source), "csv", output_dir=str(tmp_path))
    assert result["outputPath"] != result["sourcePath"]
    assert result["outputPath"].endswith("data_converted.csv")
    assert source.read_text(encoding="utf-8") == "a\n1\n"


def test_convert_universal_errors(tmp_path):
    with pytest.raises(UniversalConversionError, match="not found"):
        convert_universal(str(tmp_path / "missing.csv"), "json")
    unknown = tmp_path / "file.xyz"
    unknown.write_text("x", encoding="utf-8")
    with pytest.raises(UniversalConversionError, match="Unsupported universal source format"):
        convert_universal(str(unknown), "json")
    csv_file = tmp_path / "data.csv"
    csv_file.write_text("a\n1\n", encoding="utf-8")
    with pytest.raises(UniversalConversionError, match="Unsupported data target format"):
        convert_universal(str(csv_file), "rar", output_dir=str(tmp_path))


def test_batch_convert_universal_reports_success_and_failures(tmp_path):
    first = tmp_path / "one.csv"
    second = tmp_path / "two.csv"
    first.write_text("a,b\n1,2\n", encoding="utf-8")
    second.write_text("a,b\n3,4\n", encoding="utf-8")
    bad = tmp_path / "broken.xyz"
    bad.write_text("nope", encoding="utf-8")
    out_dir = tmp_path / "out"
    summary = batch_convert_universal(
        [str(first), str(second), str(bad)], "json", output_dir=str(out_dir)
    )
    assert summary["total"] == 3
    assert summary["succeeded"] == 2
    assert summary["failed"] == 1
    assert summary["success"] is False
    assert len(summary["errors"]) == 1
    assert summary["errors"][0]["sourcePath"].endswith("broken.xyz")
    assert (out_dir / "one.json").is_file()
    assert (out_dir / "two.json").is_file()
    successes = [item for item in summary["results"] if item["success"]]
    assert all(item["family"] == "data" for item in successes)


def test_detect_universal_capabilities(monkeypatch):
    monkeypatch.setattr(
        documents_module,
        "detect_pandoc",
        lambda *_a, **_k: {"available": False, "path": "", "version": ""},
    )
    monkeypatch.setattr(
        documents_module,
        "detect_libreoffice",
        lambda *_a, **_k: {"available": False, "path": "", "version": ""},
    )
    caps = detect_universal_capabilities()
    assert caps["families"]["data"]["builtin"] is True
    assert caps["families"]["archives"]["builtin"] is True
    assert caps["families"]["documents"]["builtin"] is True
    assert caps["families"]["documents"]["pandoc"]["available"] is False
    assert caps["pandoc"]["available"] is False
    assert caps["libreoffice"]["available"] is False
    assert isinstance(caps["fonttools"], dict)
    assert isinstance(caps["py7zr"], bool)
    assert isinstance(caps["zstandard"], bool)
    assert "data" in caps["builtinFamilies"]
