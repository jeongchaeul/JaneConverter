"""
Unit tests for the extractor module.
"""

import pytest
from janeconverter.extractor import (
    is_url,
    identify_source_type,
    sanitize_filename,
    resolve_spotify_metadata,
    resolve_apple_music_metadata,
    build_search_candidates,
    build_tiktok_candidates,
)

def test_is_url():
    assert is_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ") is True
    assert is_url("http://open.spotify.com/track/123") is True
    assert is_url("https://soundcloud.com/artist/track") is True
    assert is_url("C:\\Videos\\my_video.mp4") is False
    assert is_url("random text") is False
    assert is_url("") is False
    assert is_url(None) is False

def test_identify_source_type():
    assert identify_source_type("https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT") == "spotify"
    assert identify_source_type("https://www.youtube.com/watch?v=123") == "youtube"
    assert identify_source_type("https://youtu.be/123") == "youtube"
    assert identify_source_type("https://soundcloud.com/user/track") == "soundcloud"
    assert identify_source_type("https://www.tiktok.com/@user/video/123") == "tiktok"
    assert identify_source_type("https://x.com/user/status/123") == "twitter"
    assert identify_source_type("https://twitter.com/user/status/123") == "twitter"
    assert identify_source_type("https://facebook.com/watch/?v=123") == "facebook"
    assert identify_source_type("https://reddit.com/r/videos/comments/123") == "reddit"
    assert identify_source_type("https://twitch.tv/videos/123") == "twitch"
    assert identify_source_type("https://example.com/stream.mp4") == "generic_url"
    assert identify_source_type("D:\\JaneConverter\\sample.wav") == "local_file"

def test_sanitize_filename():
    unsafe = 'Video: "Best / Worst" * 2026? <test> | name'
    clean = sanitize_filename(unsafe)
    for bad in ['\\', '/', '*', '?', ':', '"', '<', '>', '|']:
        assert bad not in clean
    assert len(clean) > 0

@pytest.mark.online
def test_resolve_spotify_metadata_online():
    # Public Spotify track (Rick Astley - Never Gonna Give You Up)
    url = "https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT"
    data = resolve_spotify_metadata(url)
    assert isinstance(data, dict)
    assert "title" in data
    assert "artist" in data
    assert "search_query" in data
    assert len(data["search_query"]) > 0

@pytest.mark.online
def test_resolve_apple_music_metadata_online():
    # Public Apple Music catalog entry. This verifies the real lookup path only
    # when the opt-in online suite is requested.
    url = "https://music.apple.com/us/album/heart-on-my-sleeve/1616728060?i=1616728075"
    data = resolve_apple_music_metadata(url)
    assert data["title"]
    assert data["artist"]
    assert data["search_candidates"]

def test_build_search_candidates():
    candidates = build_search_candidates("project:aspyr, kvnokishi", "permafall?")
    assert len(candidates) > 0
    assert any("project aspyr kvnokishi permafall" in c for c in candidates)
    for c in candidates:
        clean_part = c.replace("ytsearch1:", "").replace("scsearch1:", "")
        assert ":" not in clean_part
        assert "?" not in clean_part


def test_build_tiktok_candidates():
    url_with_params = "https://www.tiktok.com/@user/video/7693187265878674709?is_from_webapp=1&sender_device=pc"
    candidates = build_tiktok_candidates(url_with_params)
    assert len(candidates) == 3
    assert candidates[0] == url_with_params
    assert candidates[1] == "https://www.tiktok.com/@user/video/7693187265878674709"
    assert candidates[2] == "https://m.tiktok.com/v/7693187265878674709.html"

    clean_url = "https://www.tiktok.com/@user/video/7693187265878674709"
    clean_candidates = build_tiktok_candidates(clean_url)
    assert len(clean_candidates) == 2
    assert clean_candidates[0] == clean_url
    assert clean_candidates[1] == "https://m.tiktok.com/v/7693187265878674709.html"

    short_url = "https://vt.tiktok.com/ZS123456/"
    short_candidates = build_tiktok_candidates(short_url)
    assert short_candidates == [short_url]


def test_fetch_tiktok_direct_unit(tmp_path, monkeypatch):
    import os
    from unittest.mock import Mock
    from janeconverter.extractor import _fetch_tiktok_direct

    api_resp = Mock()
    api_resp.status_code = 200
    api_resp.json.return_value = {
        "code": 0,
        "data": {
            "id": "7693187265878674709",
            "title": "Synthetic TikTok Video",
            "author": {"unique_id": "creator_one", "nickname": "Creator One"},
            "duration": 42,
            "play": "https://cdn.example.test/video.mp4",
            "hdplay": "https://cdn.example.test/hd_video.mp4",
            "cover": "https://cdn.example.test/cover.jpg",
        }
    }

    stream_resp = Mock()
    stream_resp.status_code = 200
    stream_resp.headers = {"content-length": "100"}
    stream_resp.iter_content.return_value = [b"synthetic-mp4-data-bytes"]
    stream_resp.__enter__ = Mock(return_value=stream_resp)
    stream_resp.__exit__ = Mock(return_value=False)

    def mock_requests_post(url, **kwargs):
        return api_resp

    def mock_requests_get(url, **kwargs):
        if "tikwm.com" in url:
            return api_resp
        return stream_resp

    monkeypatch.setattr("requests.post", mock_requests_post)
    monkeypatch.setattr("requests.get", mock_requests_get)

    result = _fetch_tiktok_direct(
        "https://www.tiktok.com/@creator_one/video/7693187265878674709",
        str(tmp_path),
    )

    assert result["title"] == "Synthetic TikTok Video"
    assert result["artist"] == "creator_one"
    assert result["duration"] == 42
    assert result["source_type"] == "tiktok"
    assert os.path.exists(result["media_path"])
    with open(result["media_path"], "rb") as f:
        assert f.read() == b"synthetic-mp4-data-bytes"


def test_fetch_media_stream_tiktok_fallback(tmp_path, monkeypatch):
    from unittest.mock import Mock
    import yt_dlp
    from janeconverter.extractor import fetch_media_stream

    def failing_extract(self, query, download):
        raise RuntimeError("ERROR: [TikTok] 7693187265878674709: Unexpected response from webpage request")

    monkeypatch.setattr(yt_dlp.YoutubeDL, "extract_info", failing_extract)

    mock_direct = Mock(return_value={
        "media_path": str(tmp_path / "fallback.mp4"),
        "title": "Direct TikTok Video",
        "artist": "creator_one",
        "duration": 30,
        "source_type": "tiktok",
    })
    monkeypatch.setattr("janeconverter.extractor._fetch_tiktok_direct", mock_direct)

    result = fetch_media_stream(
        "https://www.tiktok.com/@creator_one/video/7693187265878674709",
        str(tmp_path),
    )

    assert result["title"] == "Direct TikTok Video"
    assert mock_direct.call_count == 1


def test_fetch_media_stream_multi_video_post(tmp_path, monkeypatch):
    import os
    import yt_dlp
    from janeconverter.extractor import fetch_media_stream

    url = "https://x.com/example_user/status/2130498781624033412"
    entry1 = {
        "id": "2130498763492143104",
        "title": "Cosplay Post #1",
        "uploader": "example_user",
        "ext": "mp4",
        "duration": 3.6,
        "webpage_url": url,
        "thumbnail": "",
    }
    entry2 = {
        "id": "2130498763471114240",
        "title": "Cosplay Post #2",
        "uploader": "example_user",
        "ext": "mp4",
        "duration": 2.9,
        "webpage_url": url,
        "thumbnail": "",
    }

    def fake_extract(self, query, download=False, **kwargs):
        for entry in (entry1, entry2):
            path = self.prepare_filename(entry)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as f:
                f.write(f"video-{entry['id']}".encode("utf-8"))
        return {
            "_type": "playlist",
            "id": "2130498781624033412",
            "title": "Cosplay Post",
            "entries": [entry1, entry2],
        }

    monkeypatch.setattr(yt_dlp.YoutubeDL, "extract_info", fake_extract)
    monkeypatch.setattr("janeconverter.extractor.pace_request", lambda *a, **kw: None)

    result = fetch_media_stream(url, str(tmp_path), audio_only=False, save_cover_art=False)

    assert result["collection_title"] == "Cosplay Post"
    assert "multi_items" in result
    assert len(result["multi_items"]) == 2
    assert result["multi_items"][0]["title"] == "Cosplay Post #1"
    assert result["multi_items"][1]["title"] == "Cosplay Post #2"
    assert result["multi_items"][0]["media_path"] != result["multi_items"][1]["media_path"]
    assert os.path.exists(result["multi_items"][0]["media_path"])
    assert os.path.exists(result["multi_items"][1]["media_path"])


def test_process_conversion_multi_video_post(tmp_path, monkeypatch, capsys):
    import json
    import os
    from janeconverter.cli import process_conversion

    src_dir = tmp_path / "src"
    out_dir = tmp_path / "out"
    src_dir.mkdir()
    out_dir.mkdir()
    vid1 = src_dir / "v1.mp4"
    vid2 = src_dir / "v2.mp4"
    vid1.write_bytes(b"video-one")
    vid2.write_bytes(b"video-two")

    url = "https://x.com/example_user/status/2130498781624033412"

    monkeypatch.setattr("janeconverter.cli.fetch_twitter_manifest", lambda *a, **kw: {"platform": "twitter", "media_kind": "video"})
    monkeypatch.setattr(
        "janeconverter.cli.fetch_media_stream",
        lambda *a, **kw: {
            "media_path": str(vid1),
            "title": "Cosplay Post #1",
            "collection_title": "Cosplay Post",
            "artist": "example_user",
            "source_type": "twitter",
            "multi_items": [
                {
                    "media_path": str(vid1),
                    "title": "Cosplay Post #1",
                    "artist": "example_user",
                    "duration": 3.6,
                    "webpage_url": url,
                    "thumbnail_url": "https://pbs.twimg.com/thumb1.jpg",
                    "thumbnail_path": None,
                    "source_type": "twitter",
                },
                {
                    "media_path": str(vid2),
                    "title": "Cosplay Post #2",
                    "artist": "example_user",
                    "duration": 2.9,
                    "webpage_url": url,
                    "thumbnail_url": "https://pbs.twimg.com/thumb2.jpg",
                    "thumbnail_path": None,
                    "source_type": "twitter",
                },
            ],
        },
    )

    def fake_convert_media(input_path, output_dir, output_filename, target_format, **kwargs):
        dest = os.path.join(output_dir, f"{output_filename}.{target_format}")
        with open(input_path, "rb") as src_f, open(dest, "wb") as dst_f:
            dst_f.write(src_f.read())
        return dest

    monkeypatch.setattr("janeconverter.cli.convert_media", fake_convert_media)

    exported_dir = process_conversion(
        source=url,
        output_dir=str(out_dir),
        target_format="mp4",
        use_gpu=False,
        save_cover_art=False,
        save_metadata=True,
    )

    captured = capsys.readouterr().out
    assert os.path.isdir(exported_dir)
    exported_files = sorted(f for f in os.listdir(exported_dir) if f.endswith(".mp4"))
    assert exported_files == ["1. Cosplay Post #1.mp4", "2. Cosplay Post #2.mp4"]
    assert "[*] Track #1 Manifest: Cosplay Post #1" in captured
    assert "[*] Track #2 Manifest: Cosplay Post #2" in captured
    assert "[+] Converted: 1. Cosplay Post #1.mp4" in captured
    assert "[+] Converted: 2. Cosplay Post #2.mp4" in captured
    assert f"DONE! Exported: {exported_dir}" in captured

    manifest_path = os.path.join(exported_dir, "metadata", "manifest.json")
    assert os.path.exists(manifest_path)
    with open(manifest_path, "r", encoding="utf-8") as mf:
        manifest = json.load(mf)
    assert manifest["total_selected"] == 2
    assert len(manifest["converted_files"]) == 2
