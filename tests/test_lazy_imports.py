"""Regression tests that keep heavy imports off utility and local-only startup paths."""

import json
import os
import subprocess
import sys
import tempfile


def _run_json_python(code: str):
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(result.stdout)


def test_cli_import_defers_heavy_modules_and_re_exports_work():
    code = (
        "import json, sys\n"
        "import janeconverter.cli as cli\n"
        "loaded = sorted(m for m in ('yt_dlp', 'requests', 'PIL', 'sqlite3', 'psutil') if m in sys.modules)\n"
        "from janeconverter.cli import (\n"
        "    apply_engine_update, convert_media, download_social_photo_manifest,\n"
        "    fetch_twitter_manifest, format_duration, is_url, media_library_folder,\n"
        ")\n"
        "print(json.dumps({\n"
        "    'loaded': loaded,\n"
        "    'duration': format_duration(65),\n"
        "    'is_url': is_url('https://example.com/track'),\n"
        "    'folder': media_library_folder('/tmp', 'mp3', 'spotify', 'Music'),\n"
        "    'callable': all(callable(x) for x in (\n"
        "        apply_engine_update, convert_media, download_social_photo_manifest,\n"
        "        fetch_twitter_manifest,\n"
        "    )),\n"
        "}))\n"
    )
    payload = _run_json_python(code)
    assert payload["loaded"] == []
    assert payload["duration"] == "1:05"
    assert payload["is_url"] is True
    assert payload["callable"] is True
    assert payload["folder"].replace("\\", "/").endswith("Music/Spotify")


def test_extractor_and_converter_local_imports_do_not_load_heavy_modules():
    for module_name in ("janeconverter.converter", "janeconverter.extractor", "janeconverter.updater"):
        payload = _run_json_python(
            "import json, sys\n"
            f"import {module_name}\n"
            "print(json.dumps(sorted(m for m in ('yt_dlp', 'requests', 'PIL', 'sqlite3', 'psutil') if m in sys.modules)))\n"
        )
        assert payload == [], f"{module_name} eagerly loaded {payload}"


def test_local_file_extraction_does_not_load_yt_dlp_or_requests():
    with tempfile.TemporaryDirectory() as temp_dir:
        source_path = os.path.join(temp_dir, "local_tone.wav")
        with open(source_path, "wb") as handle:
            handle.write(b"RIFF")
        output_dir = os.path.join(temp_dir, "out")
        code = (
            "import json, os, sys\n"
            "from janeconverter.extractor import fetch_media_stream\n"
            f"info = fetch_media_stream({source_path!r}, {output_dir!r})\n"
            "print(json.dumps({\n"
            "    'is_local': info['is_local'],\n"
            "    'loaded': sorted(m for m in ('yt_dlp', 'requests', 'PIL', 'sqlite3', 'psutil') if m in sys.modules),\n"
            "}))\n"
        )
        payload = _run_json_python(code)
    assert payload["is_local"] is True
    assert payload["loaded"] == []
