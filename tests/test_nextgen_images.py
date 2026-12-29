from __future__ import annotations

import os
import re
from pathlib import Path

import pytest
from PIL import Image
from PIL.PngImagePlugin import PngInfo

from janeconverter import binaries, image_format


def _noise_image(size=(96, 96)) -> Image.Image:
    width, height = size
    image = Image.new("RGB", size)
    pixels = []
    seed = 123456789
    for _ in range(width * height):
        seed = (1103515245 * seed + 12345) & 0x7FFFFFFF
        red = (seed >> 16) & 0xFF
        seed = (1103515245 * seed + 12345) & 0x7FFFFFFF
        green = (seed >> 16) & 0xFF
        seed = (1103515245 * seed + 12345) & 0x7FFFFFFF
        blue = (seed >> 16) & 0xFF
        pixels.append((red, green, blue))
    image.putdata(pixels)
    return image


def _animated_gif(path: Path, frames: int = 4, size=(24, 24)) -> None:
    images = [Image.new("RGB", size, (index * 50, 20, 40)) for index in range(frames)]
    try:
        images[0].save(
            path,
            format="GIF",
            save_all=True,
            append_images=images[1:],
            duration=80,
            loop=0,
        )
    finally:
        for image in images:
            image.close()


def test_format_table_registers_nextgen_outputs():
    assert image_format._FORMATS["avif"] == ("AVIF", ".avif")
    assert image_format._FORMATS["heic"] == ("HEIF", ".heic")
    assert image_format._FORMATS["heif"] == ("HEIF", ".heif")
    assert image_format._FORMATS["jxl"] == ("JXL", ".jxl")
    assert image_format._FORMATS["pdf"] == ("PDF", ".pdf")


def test_quality_resolution_accepts_presets_and_numbers():
    assert image_format._resolve_quality("best") == (95, False)
    assert image_format._resolve_quality("high") == (90, False)
    assert image_format._resolve_quality("balanced") == (80, False)
    assert image_format._resolve_quality("small") == (65, False)
    assert image_format._resolve_quality(42) == (42, True)
    assert image_format._resolve_quality("77") == (77, True)
    assert image_format._resolve_quality(0) == (1, True)
    assert image_format._resolve_quality(500) == (100, True)
    assert image_format._resolve_quality("unknown") == (95, False)


def test_named_quality_presets_and_numeric_quality_produce_valid_outputs(tmp_path):
    source = tmp_path / "noise.png"
    _noise_image((96, 96)).save(source)
    sizes = {}
    cases = [
        ("small", "small"),
        ("balanced", "balanced"),
        ("high", "high"),
        ("best", "best"),
        ("q10", 10),
        ("q40", "40"),
        ("q90", 90),
        ("q100", 100),
    ]
    for label, quality in cases:
        output = tmp_path / f"{label}.jpg"
        image_format.convert_image_format(
            str(source),
            "jpg",
            quality,
            output_path=str(output),
            remove_source=False,
        )
        assert output.exists()
        assert output.read_bytes()[:2] == b"\xff\xd8"
        sizes[label] = output.stat().st_size

    assert sizes["small"] < sizes["balanced"] < sizes["high"] <= sizes["best"]
    assert sizes["q10"] < sizes["q40"] < sizes["q90"] < sizes["q100"]
    assert sizes["small"] > sizes["q40"]


def test_explicit_numeric_quality_reencodes_same_format_instead_of_copying(tmp_path):
    source = tmp_path / "photo.jpg"
    _noise_image((128, 128)).save(source, format="JPEG", quality=95)
    original_bytes = source.read_bytes()

    low_quality = tmp_path / "low.jpg"
    image_format.convert_image_format(
        str(source),
        "jpg",
        10,
        output_path=str(low_quality),
        remove_source=False,
    )
    assert low_quality.read_bytes() != original_bytes
    assert low_quality.stat().st_size < source.stat().st_size

    copied = tmp_path / "copied.jpg"
    image_format.convert_image_format(
        str(source),
        "jpg",
        "best",
        output_path=str(copied),
        remove_source=False,
    )
    assert copied.read_bytes() == original_bytes


def test_webp_lossless_roundtrip_and_same_format_reencode(tmp_path):
    original = _noise_image((64, 64))
    source = tmp_path / "noise.png"
    original.save(source)

    lossless_out = tmp_path / "lossless.webp"
    image_format.convert_image_format(
        str(source),
        "webp",
        "balanced",
        output_path=str(lossless_out),
        remove_source=False,
        lossless=True,
    )
    assert b"VP8L" in lossless_out.read_bytes()
    with Image.open(lossless_out) as result:
        assert result.format == "WEBP"
        assert result.tobytes() == original.tobytes()

    lossy_source = tmp_path / "lossy.webp"
    original.save(lossy_source, format="WEBP", quality=50)
    reencoded = tmp_path / "reencoded.webp"
    image_format.convert_image_format(
        str(lossy_source),
        "webp",
        "best",
        output_path=str(reencoded),
        remove_source=False,
        lossless=True,
    )
    assert reencoded.read_bytes() != lossy_source.read_bytes()
    assert b"VP8L" in reencoded.read_bytes()


def test_resize_modes_produce_expected_dimensions(tmp_path):
    source = tmp_path / "source.png"
    Image.new("RGB", (200, 100), (120, 40, 200)).save(source)
    cases = [
        ("fit_box", "100x100:fit", (100, 50)),
        ("fit_matching_aspect", "100x50:fit", (100, 50)),
        ("fill", "100x100:fill", (100, 100)),
        ("exact", "80x60:exact", (80, 60)),
        ("bare", "150x75", (150, 75)),
    ]
    for label, resize, expected in cases:
        output = tmp_path / f"{label}.png"
        image_format.convert_image_format(
            str(source),
            "png",
            "best",
            output_path=str(output),
            remove_source=False,
            resize=resize,
        )
        with Image.open(output) as result:
            assert result.size == expected, label

    same_format = tmp_path / "same_format.png"
    image_format.convert_image_format(
        str(source),
        "png",
        "best",
        output_path=str(same_format),
        remove_source=False,
        resize="50x25:exact",
    )
    with Image.open(same_format) as result:
        assert result.size == (50, 25)
    assert same_format.read_bytes() != source.read_bytes()


def test_resize_rejects_invalid_specs(tmp_path):
    source = tmp_path / "source.png"
    Image.new("RGB", (20, 20), (1, 2, 3)).save(source)
    with pytest.raises(ValueError, match="Invalid resize"):
        image_format.convert_image_format(
            str(source),
            "png",
            output_path=str(tmp_path / "bad.png"),
            remove_source=False,
            resize="wide",
        )
    with pytest.raises(ValueError, match="Resize dimensions must be positive"):
        image_format.convert_image_format(
            str(source),
            "png",
            output_path=str(tmp_path / "zero.png"),
            remove_source=False,
            resize="0x10",
        )


def test_strip_metadata_removes_exif_and_xmp_but_preserves_icc(tmp_path):
    source = tmp_path / "tagged.jpg"
    image = _noise_image((48, 48))
    exif = Image.Exif()
    exif[271] = "SecretCam"
    exif[272] = "SecretModel"
    icc = b"FAKE_ICC_PROFILE_PAYLOAD_123456"
    image.save(
        source,
        format="JPEG",
        exif=exif.tobytes(),
        icc_profile=icc,
        xmp=b"<x:xmpmeta>secret</x:xmpmeta>",
    )

    stripped = tmp_path / "stripped.jpg"
    image_format.convert_image_format(
        str(source),
        "jpg",
        "high",
        output_path=str(stripped),
        remove_source=False,
        strip_metadata=True,
    )
    with Image.open(stripped) as result:
        assert result.info.get("icc_profile") == icc
        assert "exif" not in result.info
        assert "xmp" not in result.info
        assert dict(result.getexif()) == {}
    assert b"SecretCam" not in stripped.read_bytes()

    kept = tmp_path / "kept.jpg"
    image_format.convert_image_format(
        str(source),
        "jpg",
        "high",
        output_path=str(kept),
        remove_source=False,
    )
    with Image.open(kept) as result:
        assert result.getexif().get(271) == "SecretCam"


def test_strip_metadata_removes_png_text_metadata_and_keeps_icc(tmp_path):
    source = tmp_path / "tagged.png"
    pnginfo = PngInfo()
    pnginfo.add_text("Author", "Jane")
    pnginfo.add_text("XML:com.adobe.xmp", "<x:xmpmeta>secret</x:xmpmeta>")
    icc = b"FAKE_ICC_PROFILE_PAYLOAD_PNG"
    Image.new("RGB", (32, 32), (10, 200, 30)).save(
        source,
        format="PNG",
        pnginfo=pnginfo,
        icc_profile=icc,
    )

    output = tmp_path / "clean.png"
    image_format.convert_image_format(
        str(source),
        "png",
        "best",
        output_path=str(output),
        remove_source=False,
        strip_metadata=True,
    )
    with Image.open(output) as result:
        assert result.info.get("icc_profile") == icc
        assert "Author" not in result.info
        assert "XML:com.adobe.xmp" not in result.info


def test_max_image_mp_override_rejects_and_accepts(tmp_path):
    source = tmp_path / "large.png"
    Image.new("RGB", (100, 100), (1, 2, 3)).save(source)

    rejected = tmp_path / "rejected.png"
    with pytest.raises(ValueError, match="MP safety limit"):
        image_format.convert_image_format(
            str(source),
            "png",
            output_path=str(rejected),
            remove_source=False,
            max_image_mp=0.001,
        )
    assert not rejected.exists()

    accepted = tmp_path / "accepted.png"
    image_format.convert_image_format(
        str(source),
        "png",
        output_path=str(accepted),
        remove_source=False,
        max_image_mp=0.02,
    )
    assert accepted.exists()

    with pytest.raises(ValueError, match="max_image_mp"):
        image_format.convert_image_format(
            str(source),
            "png",
            output_path=str(tmp_path / "zero.png"),
            remove_source=False,
            max_image_mp=0,
        )


def test_max_frames_caps_animated_gif_output(tmp_path):
    source = tmp_path / "anim.gif"
    _animated_gif(source, frames=5)
    with Image.open(source) as original:
        assert getattr(original, "n_frames", 1) == 5

    capped_webp = tmp_path / "capped.webp"
    image_format.convert_image_format(
        str(source),
        "webp",
        output_path=str(capped_webp),
        remove_source=False,
        max_frames=2,
    )
    with Image.open(capped_webp) as result:
        assert getattr(result, "n_frames", 1) == 2

    capped_gif = tmp_path / "capped.gif"
    image_format.convert_image_format(
        str(source),
        "gif",
        output_path=str(capped_gif),
        remove_source=False,
        max_frames=2,
    )
    with Image.open(capped_gif) as result:
        assert getattr(result, "n_frames", 1) == 2

    full_webp = tmp_path / "full.webp"
    image_format.convert_image_format(
        str(source),
        "webp",
        output_path=str(full_webp),
        remove_source=False,
    )
    with Image.open(full_webp) as result:
        assert getattr(result, "n_frames", 1) == 5


def test_convert_image_to_single_page_pdf(tmp_path):
    source = tmp_path / "alpha.png"
    Image.new("RGBA", (40, 30), (255, 0, 0, 128)).save(source)
    output = tmp_path / "single.pdf"
    result = image_format.convert_image_format(
        str(source),
        "pdf",
        "balanced",
        output_path=str(output),
        remove_source=False,
    )
    assert result == str(output)
    data = output.read_bytes()
    assert data.startswith(b"%PDF-")
    assert len(re.findall(rb"/Type\s*/Page\b", data)) == 1

    default_output = image_format.convert_image_format(
        str(source),
        "pdf",
        remove_source=False,
    )
    assert default_output == str(tmp_path / "alpha.pdf")
    assert Path(default_output).read_bytes().startswith(b"%PDF-")


def test_images_to_pdf_combines_multiple_images(tmp_path):
    paths = []
    for index, size in enumerate([(40, 30), (60, 20), (25, 50)]):
        path = tmp_path / f"page_{index}.png"
        Image.new("RGB", size, (index * 60, 90, 150)).save(path)
        paths.append(str(path))
    alpha_path = tmp_path / "alpha.png"
    Image.new("RGBA", (30, 30), (0, 255, 0, 120)).save(alpha_path)
    paths.append(str(alpha_path))

    output = tmp_path / "album.pdf"
    returned = image_format.images_to_pdf(paths, str(output), max_image_mp=10.0)
    assert returned == str(output)
    data = output.read_bytes()
    assert data.startswith(b"%PDF-")
    assert len(re.findall(rb"/Type\s*/Page\b", data)) == len(paths)

    with pytest.raises(ValueError, match="At least one image"):
        image_format.images_to_pdf([], str(tmp_path / "empty.pdf"))
    with pytest.raises(ValueError, match="MP safety limit"):
        image_format.images_to_pdf([paths[0]], str(tmp_path / "tiny.pdf"), max_image_mp=0.0001)


def test_animated_gif_to_pdf_keeps_pages_up_to_max_frames(tmp_path):
    source = tmp_path / "anim.gif"
    _animated_gif(source, frames=4)
    output = tmp_path / "anim.pdf"
    image_format.convert_image_format(
        str(source),
        "pdf",
        output_path=str(output),
        remove_source=False,
        max_frames=3,
    )
    data = output.read_bytes()
    assert data.startswith(b"%PDF-")
    assert len(re.findall(rb"/Type\s*/Page\b", data)) == 3


def test_detect_image_capabilities_structure_and_cache(monkeypatch):
    image_format.detect_image_capabilities.cache_clear()
    monkeypatch.setattr(
        image_format,
        "_ensure_optional_pillow_plugins",
        lambda: {"pillow_avif": False, "pillow_heif": False, "pillow_jxl": False},
    )
    monkeypatch.setattr(
        image_format,
        "_pillow_save_formats",
        lambda: {"JPEG", "PNG", "WEBP", "PDF"},
    )
    monkeypatch.setattr(
        image_format,
        "_probe_ffmpeg_capabilities",
        lambda: {
            "available": True,
            "avif": False,
            "avif_encoder": "",
            "jxl": False,
            "svg": False,
        },
    )
    monkeypatch.setattr(image_format, "_probe_optional_module", lambda name: False)
    monkeypatch.setattr(image_format, "_find_resvg", lambda: "")

    caps = image_format.detect_image_capabilities()
    assert set(caps) >= {"avif", "heic", "jxl", "pdf", "svg", "raw", "backends"}
    assert caps["pdf"] is True
    assert caps["avif"] is False
    assert caps["heic"] is False
    assert caps["jxl"] is False
    assert caps["svg"] is False
    assert caps["raw"] is True
    assert isinstance(caps["backends"], dict)
    assert caps["backends"]["ffmpeg"] is True
    assert caps["backends"]["ffmpeg_avif"] is False

    caps["avif"] = True
    assert image_format.detect_image_capabilities()["avif"] is False

    monkeypatch.setattr(
        image_format,
        "_probe_ffmpeg_capabilities",
        lambda: {
            "available": False,
            "avif": False,
            "avif_encoder": "",
            "jxl": False,
            "svg": False,
        },
    )
    assert image_format.detect_image_capabilities()["raw"] is True
    image_format.detect_image_capabilities.cache_clear()
    assert image_format.detect_image_capabilities()["raw"] is False
    image_format.detect_image_capabilities.cache_clear()


def test_detect_image_capabilities_reports_ffmpeg_avif_and_optional_plugins(monkeypatch):
    image_format.detect_image_capabilities.cache_clear()
    monkeypatch.setattr(
        image_format,
        "_ensure_optional_pillow_plugins",
        lambda: {"pillow_avif": False, "pillow_heif": True, "pillow_jxl": True},
    )
    monkeypatch.setattr(
        image_format,
        "_pillow_save_formats",
        lambda: {"JPEG", "HEIF", "JXL", "PDF"},
    )
    monkeypatch.setattr(
        image_format,
        "_probe_ffmpeg_capabilities",
        lambda: {
            "available": True,
            "avif": True,
            "avif_encoder": "libaom-av1",
            "jxl": True,
            "svg": True,
        },
    )
    monkeypatch.setattr(
        image_format,
        "_probe_optional_module",
        lambda name: name == "cairosvg",
    )
    monkeypatch.setattr(image_format, "_find_resvg", lambda: "")

    caps = image_format.detect_image_capabilities()
    assert caps["avif"] is True
    assert caps["heic"] is True
    assert caps["jxl"] is True
    assert caps["svg"] is True
    assert caps["raw"] is True
    assert caps["backends"]["ffmpeg_avif"] is True
    assert caps["backends"]["ffmpeg_avif_encoder"] == "libaom-av1"
    assert caps["backends"]["pillow_heif"] is True
    assert caps["backends"]["pillow_jxl"] is True
    assert caps["backends"]["cairosvg"] is True
    image_format.detect_image_capabilities.cache_clear()


def test_probe_ffmpeg_capabilities_parses_encoder_and_decoder_lists(monkeypatch):
    monkeypatch.setattr(binaries, "get_ffmpeg_binary", lambda: "ffmpeg")

    def fake_run(cmd, timeout=None):
        if "-encoders" in cmd:
            return (
                0,
                " V....D libsvtav1            SVT-AV1\n"
                " V....D libjxl               JPEG XL\n",
                "",
            )
        return (0, " V....D svg                  SVG vector graphics\n", "")

    monkeypatch.setattr(binaries, "run_subprocess_binary", fake_run)
    caps = image_format._probe_ffmpeg_capabilities()
    assert caps == {
        "available": True,
        "avif": True,
        "avif_encoder": "libsvtav1",
        "jxl": True,
        "svg": True,
    }

    def fake_libaom_run(cmd, timeout=None):
        if "-encoders" in cmd:
            return (0, " V....D libaom-av1            AV1\n", "")
        return (0, "", "")

    monkeypatch.setattr(binaries, "run_subprocess_binary", fake_libaom_run)
    caps = image_format._probe_ffmpeg_capabilities()
    assert caps["avif"] is True
    assert caps["avif_encoder"] == "libaom-av1"
    assert caps["jxl"] is False
    assert caps["svg"] is False


def test_avif_ffmpeg_fallback_encodes_when_pillow_lacks_avif(tmp_path, monkeypatch):
    source = tmp_path / "photo.png"
    Image.new("RGB", (32, 24), (10, 120, 220)).save(source)
    monkeypatch.setattr(
        image_format,
        "_can_save_with_pillow",
        lambda fmt: False if fmt == "AVIF" else True,
    )
    monkeypatch.setattr(
        image_format,
        "_probe_ffmpeg_capabilities",
        lambda: {
            "available": True,
            "avif": True,
            "avif_encoder": "libaom-av1",
            "jxl": False,
            "svg": False,
        },
    )
    recorded = {}

    def fake_run(cmd, timeout=None):
        recorded["cmd"] = cmd
        Path(cmd[-1]).write_bytes(b"\x00\x00\x00\x1cftypavif" + b"\x00" * 16)
        return 0, "", ""

    monkeypatch.setattr(binaries, "run_subprocess_binary", fake_run)

    output = tmp_path / "out.avif"
    result = image_format.convert_image_format(
        str(source),
        "avif",
        60,
        output_path=str(output),
        remove_source=False,
    )
    assert result == str(output)
    assert output.read_bytes().startswith(b"\x00\x00\x00\x1cftypavif")
    cmd = recorded["cmd"]
    assert cmd[cmd.index("-frames:v") + 1] == "1"
    assert cmd[cmd.index("-c:v") + 1] == "libaom-av1"
    assert cmd[cmd.index("-f") + 1] == "avif"
    assert "-crf" in cmd
    assert cmd[-1].endswith(".avif")

    recorded.clear()
    lossless_output = tmp_path / "lossless.avif"
    image_format.convert_image_format(
        str(source),
        "avif",
        "best",
        output_path=str(lossless_output),
        remove_source=False,
        lossless=True,
    )
    cmd = recorded["cmd"]
    assert cmd[cmd.index("-lossless") + 1] == "1"
    assert lossless_output.exists()


def test_avif_reports_actionable_error_without_any_backend(tmp_path, monkeypatch):
    source = tmp_path / "photo.png"
    Image.new("RGB", (16, 16), (1, 2, 3)).save(source)
    monkeypatch.setattr(image_format, "_can_save_with_pillow", lambda fmt: False)
    monkeypatch.setattr(
        image_format,
        "_probe_ffmpeg_capabilities",
        lambda: {
            "available": False,
            "avif": False,
            "avif_encoder": "",
            "jxl": False,
            "svg": False,
        },
    )
    with pytest.raises(ValueError, match="AVIF output requires"):
        image_format.convert_image_format(
            str(source),
            "avif",
            output_path=str(tmp_path / "out.avif"),
            remove_source=False,
        )


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        ("heic", "pillow-heif"),
        ("heif", "pillow-heif"),
        ("jxl", "pillow-jxl-plugin"),
    ],
)
def test_heic_and_jxl_report_actionable_errors_when_plugins_absent(
    tmp_path,
    monkeypatch,
    target,
    expected,
):
    source = tmp_path / "photo.png"
    Image.new("RGB", (16, 16), (1, 2, 3)).save(source)
    monkeypatch.setattr(image_format, "_can_save_with_pillow", lambda fmt: False)
    monkeypatch.setattr(image_format, "_ensure_optional_pillow_plugins", lambda: {})
    with pytest.raises(ValueError, match=expected):
        image_format.convert_image_format(
            str(source),
            target,
            output_path=str(tmp_path / f"out.{target}"),
            remove_source=False,
        )


def test_raw_input_without_backends_raises_actionable_error(tmp_path, monkeypatch):
    raw = tmp_path / "sample.dng"
    raw.write_bytes(b"fake raw data")
    monkeypatch.setattr(image_format, "_probe_optional_module", lambda name: False)
    monkeypatch.setattr(image_format, "_run_ffmpeg_frame_decode", lambda *a, **k: False)
    with pytest.raises(ValueError, match="rawpy"):
        image_format.convert_image_format(
            str(raw),
            "png",
            output_path=str(tmp_path / "out.png"),
            remove_source=False,
        )


def test_raw_input_falls_back_to_ffmpeg_frame_decode(tmp_path, monkeypatch):
    raw = tmp_path / "sample.dng"
    raw.write_bytes(b"fake raw data")
    monkeypatch.setattr(image_format, "_probe_optional_module", lambda name: False)

    def fake_decode(image_path, dest_png):
        Image.new("RGB", (20, 10), (7, 8, 9)).save(dest_png, format="PNG")
        return True

    monkeypatch.setattr(image_format, "_run_ffmpeg_frame_decode", fake_decode)
    output = tmp_path / "decoded.png"
    result = image_format.convert_image_format(
        str(raw),
        "png",
        output_path=str(output),
        remove_source=False,
    )
    assert result == str(output)
    with Image.open(output) as result_image:
        assert result_image.format == "PNG"
        assert result_image.size == (20, 10)


def test_svg_input_without_backends_raises_actionable_error(tmp_path, monkeypatch):
    svg = tmp_path / "icon.svg"
    svg.write_text(
        "<svg xmlns='http://www.w3.org/2000/svg' width='10' height='10'></svg>",
        encoding="utf-8",
    )
    monkeypatch.setattr(image_format, "_probe_optional_module", lambda name: False)
    monkeypatch.setattr(image_format, "_find_resvg", lambda: "")
    monkeypatch.setattr(image_format, "_run_ffmpeg_frame_decode", lambda *a, **k: False)
    with pytest.raises(ValueError, match="SVG input requires"):
        image_format.convert_image_format(
            str(svg),
            "png",
            output_path=str(tmp_path / "out.png"),
            remove_source=False,
        )


def test_svg_input_uses_resvg_cli_when_available(tmp_path, monkeypatch):
    svg = tmp_path / "icon.svg"
    svg.write_text(
        "<svg xmlns='http://www.w3.org/2000/svg' width='10' height='10'></svg>",
        encoding="utf-8",
    )
    monkeypatch.setattr(image_format, "_probe_optional_module", lambda name: False)
    monkeypatch.setattr(image_format, "_find_resvg", lambda: "resvg")
    recorded = {}

    def fake_run(cmd, timeout=None):
        recorded["cmd"] = cmd
        Image.new("RGB", (16, 16), (200, 10, 10)).save(cmd[2], format="PNG")
        return 0, "", ""

    monkeypatch.setattr(binaries, "run_subprocess_binary", fake_run)
    output = tmp_path / "raster.png"
    result = image_format.convert_image_format(
        str(svg),
        "png",
        output_path=str(output),
        remove_source=False,
    )
    assert result == str(output)
    assert recorded["cmd"][0] == "resvg"
    with Image.open(output) as result_image:
        assert result_image.size == (16, 16)


def test_backward_compatible_positional_call_keeps_in_place_behavior(tmp_path):
    source = tmp_path / "capture.webp"
    Image.new("RGB", (12, 12), (30, 60, 90)).save(source, format="WEBP")
    result = image_format.convert_image_format(str(source), "png", "best")
    assert result == str(tmp_path / "capture.png")
    assert not source.exists()
    assert os.path.exists(result)


def test_detect_image_capabilities_reports_all_nextgen_formats_live():
    image_format.detect_image_capabilities.cache_clear()
    try:
        caps = image_format.detect_image_capabilities()
    finally:
        image_format.detect_image_capabilities.cache_clear()
    for capability in ("avif", "heic", "jxl", "pdf", "svg", "raw"):
        assert caps[capability] is True, caps
    assert caps["backends"]["pillow_heif_plugin"] is True
    assert caps["backends"]["pillow_jxl_plugin"] is True
    assert caps["backends"]["rawpy"] is True
    assert caps["backends"]["resvg_py"] is True


def test_png_heic_png_roundtrip_on_disk(tmp_path):
    source = tmp_path / "source.png"
    _noise_image((64, 48)).save(source)
    heic = tmp_path / "converted.heic"
    image_format.convert_image_format(
        str(source),
        "heic",
        "high",
        output_path=str(heic),
        remove_source=False,
    )
    assert heic.exists() and heic.stat().st_size > 0
    assert heic.read_bytes()[4:8] == b"ftyp"

    restored = tmp_path / "restored.png"
    image_format.convert_image_format(
        str(heic),
        "png",
        "best",
        output_path=str(restored),
        remove_source=False,
    )
    with Image.open(restored) as result:
        assert result.format == "PNG"
        assert result.size == (64, 48)


def test_png_jxl_png_roundtrip_on_disk(tmp_path):
    source = tmp_path / "source.png"
    _noise_image((64, 48)).save(source)
    jxl = tmp_path / "converted.jxl"
    image_format.convert_image_format(
        str(source),
        "jxl",
        "high",
        output_path=str(jxl),
        remove_source=False,
    )
    assert jxl.exists() and jxl.stat().st_size > 0

    restored = tmp_path / "restored.png"
    image_format.convert_image_format(
        str(jxl),
        "png",
        "best",
        output_path=str(restored),
        remove_source=False,
    )
    with Image.open(restored) as result:
        assert result.format == "PNG"
        assert result.size == (64, 48)


def test_png_avif_png_roundtrip_on_disk(tmp_path):
    source = tmp_path / "source.png"
    _noise_image((64, 48)).save(source)
    avif = tmp_path / "converted.avif"
    image_format.convert_image_format(
        str(source),
        "avif",
        "high",
        output_path=str(avif),
        remove_source=False,
    )
    assert avif.exists() and avif.stat().st_size > 0
    assert avif.read_bytes()[4:8] == b"ftyp"

    restored = tmp_path / "restored.png"
    image_format.convert_image_format(
        str(avif),
        "png",
        "best",
        output_path=str(restored),
        remove_source=False,
    )
    with Image.open(restored) as result:
        assert result.format == "PNG"
        assert result.size == (64, 48)


def test_svg_to_png_rasterizes_through_resvg_py(tmp_path, monkeypatch):
    svg = tmp_path / "vector.svg"
    svg.write_text(
        "<svg xmlns='http://www.w3.org/2000/svg' width='32' height='24'>"
        "<rect width='32' height='24' fill='#2a7ad4'/></svg>",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        image_format,
        "_probe_optional_module",
        lambda name: name == "resvg_py",
    )
    monkeypatch.setattr(image_format, "_find_resvg", lambda: "")
    output = tmp_path / "raster.png"
    result = image_format.convert_image_format(
        str(svg),
        "png",
        "best",
        output_path=str(output),
        remove_source=False,
    )
    assert result == str(output)
    assert output.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    with Image.open(output) as raster:
        assert raster.format == "PNG"
        assert raster.size == (32, 24)


def test_svg_input_is_pillow_openable_for_converter_sniffing(tmp_path):
    svg = tmp_path / "vector.svg"
    svg.write_text(
        "<svg xmlns='http://www.w3.org/2000/svg' width='32' height='24'>"
        "<rect width='32' height='24' fill='#2a7ad4'/></svg>",
        encoding="utf-8",
    )
    with Image.open(svg) as opened:
        opened.verify()
        assert opened.format == "SVG"
        assert opened.size == (32, 24)


def test_frozen_build_errors_avoid_pip_install_hints(tmp_path, monkeypatch):
    source = tmp_path / "photo.png"
    Image.new("RGB", (16, 16), (1, 2, 3)).save(source)
    monkeypatch.setattr(image_format.sys, "frozen", True, raising=False)
    monkeypatch.setattr(image_format, "_can_save_with_pillow", lambda fmt: False)
    for target, label in (("heic", "HEIC/HEIF"), ("jxl", "JXL")):
        with pytest.raises(ValueError, match=f"{label} encoding is unavailable in this build"):
            image_format.convert_image_format(
                str(source),
                target,
                output_path=str(tmp_path / f"out.{target}"),
                remove_source=False,
            )
    svg = tmp_path / "icon.svg"
    svg.write_text(
        "<svg xmlns='http://www.w3.org/2000/svg' width='10' height='10'></svg>",
        encoding="utf-8",
    )
    monkeypatch.setattr(image_format, "_probe_optional_module", lambda name: False)
    monkeypatch.setattr(image_format, "_find_resvg", lambda: "")
    monkeypatch.setattr(image_format, "_run_ffmpeg_frame_decode", lambda *a, **k: False)
    with pytest.raises(ValueError, match="SVG decoding is unavailable in this build"):
        image_format.convert_image_format(
            str(svg),
            "png",
            output_path=str(tmp_path / "out.png"),
            remove_source=False,
        )
