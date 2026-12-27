"""Conservative identity matching for catalog links that provide no media bytes."""
import math
import re
import unicodedata

VERSION_WORDS = {"live", "remix", "cover", "instrumental", "karaoke", "slowed", "sped", "acoustic", "remaster", "remastered", "demo", "extended", "edit"}
NOISE_WORDS = {
    "official", "audio", "video", "music", "lyrics", "lyric", "hd", "hq", "visualizer",
    "topic", "provided", "youtube", "feat", "ft", "featuring",
    "mv", "m/v", "clip", "full", "stream", "track", "prod", "produced", "ost", "soundtrack", "color", "coded"
}


_TOKEN_RE = re.compile(r"\w+")
_FEAT_PAREN_RE = re.compile(r'\s*[\(\[]\s*(?:feat|ft|featuring)\.?\s+.*?[\)\]]', re.IGNORECASE)
_ARTIST_SPLIT_RE = re.compile(r'[,&]|\bfeat\b|\bft\b', re.IGNORECASE)


def tokens(value):
    normalized = unicodedata.normalize("NFKD", str(value or "")).casefold()
    normalized = "".join(char for char in normalized if not unicodedata.combining(char))
    return set(_TOKEN_RE.findall(normalized))


def _prepare_requested(requested):
    raw_req_title = _FEAT_PAREN_RE.sub('', str(requested.get("title") or ""))
    title = tokens(raw_req_title)
    raw_artist = str(requested.get("artist") or "")
    artist = tokens(raw_artist)
    parts = [a.strip() for a in _ARTIST_SPLIT_RE.split(raw_artist)]
    primary_artist = tokens(parts[0]) if parts else set()
    req_artist_parts = [tokens(a) for a in parts if a]
    return {
        "title": title,
        "wanted_title": title - NOISE_WORDS,
        "title_versions": title & VERSION_WORDS,
        "artist": artist,
        "unknown_artist": requested.get("artist") == "Unknown Artist",
        "primary_artist": primary_artist,
        "req_artist_parts": req_artist_parts,
        "expected_duration": requested.get("duration"),
    }


def _match_score_prepared(req, candidate, relaxed: bool = False):
    title = req["title"]
    artist = req["artist"]
    if not title or not artist or req["unknown_artist"]:
        return None
    actual = tokens(candidate.get("title"))
    if req["title_versions"] != (actual & VERSION_WORDS):
        return None
    wanted_title = req["wanted_title"]
    if not wanted_title or not wanted_title <= actual:
        return None
    credit_str = candidate.get("artist") or candidate.get("creator") or candidate.get("uploader") or candidate.get("channel") or ""
    credit = tokens(credit_str)
    if relaxed and not (artist <= (actual | credit)):
        desc_str = str(candidate.get("description") or "")[:600]
        credit |= tokens(desc_str)

    primary_artist = req["primary_artist"]
    all_artists_credited = artist <= (actual | credit)
    primary_credited = bool(primary_artist and primary_artist <= (actual | credit))
    if not (all_artists_credited or primary_credited):
        return None
    extra = actual - title - artist - NOISE_WORDS
    if not relaxed:
        if extra:
            return None
    else:
        if extra & VERSION_WORDS:
            return None
        if len(extra) > 6:
            return None
    duration_score = 0
    expected, found = req["expected_duration"], candidate.get("duration")
    if expected:
        try:
            expected, found = float(expected), float(found)
        except (ValueError, TypeError):
            return None
        if not math.isfinite(expected) or not math.isfinite(found) or expected <= 0 or found <= 0:
            return None
        difference = abs(found - expected)
        max_diff = max(5, expected * 0.05) if not relaxed else max(15, expected * 0.12)
        if difference > max_diff:
            return None
        scale = 0.1 if not relaxed else 0.08
        duration_score = scale * (1 - difference / max_diff)
    any_part_credited = any(p and p <= credit for p in req["req_artist_parts"])
    artist_bonus = 0.1 if (artist <= credit) else (0.08 if (primary_artist and primary_artist <= credit) or any_part_credited else 0)

    # Official release / topic channel preference bonus
    chan_str = str(candidate.get("channel") or candidate.get("uploader") or "").lower()
    is_topic_channel = chan_str.endswith(" - topic") or chan_str.endswith("- topic")
    cand_title_str = str(candidate.get("title") or "").lower()
    is_official_title = "official audio" in cand_title_str or "official music video" in cand_title_str or "original audio" in cand_title_str or "official track" in cand_title_str
    official_bonus = 0.08 if (is_topic_channel or is_official_title) else (0.04 if "official" in cand_title_str or "audio" in cand_title_str else 0)

    view_bonus = 0.02 if (candidate.get("view_count") or 0) > 10000 else 0
    ver_bonus = 0.02 if candidate.get("channel_is_verified") else 0

    if not relaxed:
        return 0.8 + duration_score + artist_bonus + official_bonus + view_bonus + ver_bonus
    extra_penalty = min(0.15, len(extra) * 0.02)
    return 0.7 - extra_penalty + duration_score + artist_bonus + official_bonus + view_bonus + ver_bonus


def match_score(requested, candidate, relaxed: bool = False):
    return _match_score_prepared(_prepare_requested(requested), candidate, relaxed=relaxed)


def choose_catalog_match(requested, candidates, allow_relaxed: bool = True):
    req = _prepare_requested(requested)
    valid_candidates = [item for item in candidates if item]
    # Tier 1: Conservative strict matching
    ranked = sorted(((_match_score_prepared(req, item, relaxed=False), item) for item in valid_candidates),
                    key=lambda pair: pair[0] if pair[0] is not None else -1, reverse=True)
    ranked = [(score, item) for score, item in ranked if score is not None]

    # Tier 2: Adaptive Catalog Matching (relaxed duration & permissible noise tokens)
    if not ranked and allow_relaxed:
        ranked_relaxed = sorted(((_match_score_prepared(req, item, relaxed=True), item) for item in valid_candidates),
                                key=lambda pair: pair[0] if pair[0] is not None else -1, reverse=True)
        ranked = [(score, item) for score, item in ranked_relaxed if score is not None]

    if not ranked:
        raise ValueError("Catalog match is uncertain. Use a direct link to the intended recording; no guessed recording was downloaded.")
    if len(ranked) > 1 and abs(ranked[0][0] - ranked[1][0]) < 1e-4 and ranked[0][1].get("id") != ranked[1][1].get("id"):
        c0, c1 = ranked[0][1], ranked[1][1]
        wanted_title = req["wanted_title"]
        t0 = tokens(c0.get("title")) - NOISE_WORDS
        t1 = tokens(c1.get("title")) - NOISE_WORDS
        chan0 = c0.get("channel_id") or c0.get("uploader_id")
        chan1 = c1.get("channel_id") or c1.get("uploader_id")
        cred0 = tokens(c0.get("artist") or c0.get("creator") or c0.get("uploader") or c0.get("channel"))
        cred1 = tokens(c1.get("artist") or c1.get("creator") or c1.get("uploader") or c1.get("channel"))
        same_channel = bool(chan0 and chan0 == chan1)
        artist_tok = req["artist"]
        both_official = bool(artist_tok and artist_tok <= cred0 and artist_tok <= cred1 and t0 == t1)

        has_real_metadata = bool((chan0 or chan1) and (c0.get("view_count") is not None or c1.get("view_count") is not None or c0.get("channel_is_verified") or c1.get("channel_is_verified")))

        if wanted_title and wanted_title <= t0 and wanted_title <= t1 and has_real_metadata:
            v0 = c0.get("view_count") or 0
            v1 = c1.get("view_count") or 0
            ver0 = bool(c0.get("channel_is_verified"))
            ver1 = bool(c1.get("channel_is_verified"))
            if (ver0, v0) >= (ver1, v1):
                return c0
            else:
                return c1

        if not (same_channel or (both_official and chan0 and chan1)):
            raise ValueError("Catalog match is uncertain. Use a direct link to the intended recording; no guessed recording was downloaded.")
    return ranked[0][1]
