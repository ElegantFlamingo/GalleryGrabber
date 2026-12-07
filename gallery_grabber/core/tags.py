"""
Site tag extraction and booru-style tag search utilities for GalleryGrabber.
"""

from __future__ import annotations

import re
import shlex
from typing import Any

from gallery_grabber.core.database import normalize_tags


_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]")


def is_english_or_latin_tag(tag: str) -> bool:
    """Returns True when the tag contains no Japanese/Chinese/Korean characters."""
    return not bool(_CJK_RE.search(str(tag or "")))


_CATEGORIZED_TAG_KEYS: tuple[str, ...] = (
    "tags",
    "tag_string",
    "tags_artist",
    "tags_character",
    "tags_copyright",
    "tags_general",
    "tags_meta",
    "tags_species",
    "tags_studio",
    "tags_lore",
    "tags_idol",
    "tags_circle",
    "tags_faults",
    "hashtags",
)


def _iter_tag_values(raw: Any):
    if raw is None:
        return
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            return
        if "," in stripped:
            for part in stripped.split(","):
                p = part.strip()
                if p:
                    yield p
        else:
            for part in stripped.split():
                p = part.strip()
                if p:
                    yield p
        return
    if isinstance(raw, dict):
        if "translated_name" in raw or "name" in raw or "tag" in raw:
            val = raw.get("translated_name") or raw.get("name") or raw.get("tag")
            if isinstance(val, str) and val.strip():
                yield val.strip()
            return
        for val in raw.values():
            yield from _iter_tag_values(val)
        return
    if isinstance(raw, (list, tuple, set)):
        for elem in raw:
            yield from _iter_tag_values(elem)


def extract_tags_from_metadata(
    metadata: dict | None,
    max_tags: int = 200,
    english_only: bool = True,
) -> list[str]:
    """
    Extracts and normalizes tags from a gallery-dl item metadata dictionary
    (Rule34, Danbooru, Gelbooru, e621, Sankaku, Pixiv, Kemono, X/Twitter hashtags, etc.).
    When `english_only=True`, prefers official English translations and drops CJK-only tags.
    """
    if not isinstance(metadata, dict):
        return []

    seen: set[str] = set()
    collected: list[str] = []

    for key in _CATEGORIZED_TAG_KEYS:
        if key not in metadata:
            continue
        for token in _iter_tag_values(metadata.get(key)):
            clean = str(token or "").strip().lstrip("#").lower().replace(",", "").strip()
            if not clean or clean in seen:
                continue
            if english_only and not is_english_or_latin_tag(clean):
                continue
            seen.add(clean)
            collected.append(clean)
            if len(collected) >= max_tags:
                return collected

    return collected


def parse_search_tokens(query: str) -> list[dict]:
    """
    Parses a booru-style search query supporting multiple terms, #tag / tag: filters,
    quoted phrases, and leading `-` exclusions.
    """
    text = str(query or "").strip()
    if not text:
        return []

    try:
        raw_tokens = shlex.split(text)
    except ValueError:
        raw_tokens = text.split()

    parsed: list[dict] = []
    for raw in raw_tokens:
        tok = raw.strip().strip(",")
        if not tok:
            continue
        negate = False
        if tok.startswith("-") and len(tok) > 1:
            negate = True
            tok = tok[1:].strip()

        low = tok.lower()
        tag_only = False
        if low.startswith("#"):
            tag_only = True
            low = low[1:]
        elif low.startswith("tag:"):
            tag_only = True
            low = low[4:]

        term = low.strip().lstrip("#").strip(",")
        if not term:
            continue
        parsed.append({"negate": negate, "tag_only": tag_only, "term": term})

    return parsed


def item_matches_search_query(item: dict, folder_title: str, query: str) -> bool:
    """
    Returns True if a media item matches every token in `query` (AND semantics).
    """
    tokens = parse_search_tokens(query)
    if not tokens:
        return True

    item_tags = normalize_tags(item.get("tags", ""))
    fname = str(item.get("filename") or "").lower()
    ext = str(item.get("extension") or "").lower()
    ftitle = str(folder_title or "").lower()

    for tok in tokens:
        term = tok["term"]
        tag_hit = any(term in tag for tag in item_tags)
        if tok["tag_only"]:
            hit = tag_hit
        else:
            hit = tag_hit or (term in fname) or (term in ext) or (term in ftitle)

        if tok["negate"]:
            if hit:
                return False
        elif not hit:
            return False

    return True


def _canonical_tag_key(tag: str) -> str:
    clean = str(tag or "").strip().lstrip("#").replace("_", " ").lower()
    return re.sub(r"\s+", " ", clean).strip()


def normalize_excluded_tags(raw: str | list[str] | tuple[str, ...] | set[str] | None) -> list[str]:
    """Normalizes excluded-tag inputs (comma/semicolon/newline separated or iterable) preserving order."""
    if raw is None:
        return []
    parts: list[str] = []
    if isinstance(raw, str):
        for seg in re.split(r"[,;\n\r]+", raw):
            parts.append(seg)
    else:
        for elem in raw:
            for seg in re.split(r"[,;\n\r]+", str(elem or "")):
                parts.append(seg)

    seen: set[str] = set()
    result: list[str] = []
    for part in parts:
        key = _canonical_tag_key(part)
        if not key or key in seen:
            continue
        seen.add(key)
        result.append(key)
    return result


def find_matching_excluded_tags(item_tags, excluded_tags) -> list[str]:
    """Returns sorted normalized excluded tags that match any tag in `item_tags`."""
    excl = set(normalize_excluded_tags(excluded_tags))
    if not excl:
        return []
    matched: set[str] = set()
    for t in (item_tags or ()):
        norm = _canonical_tag_key(str(t or ""))
        if norm in excl:
            matched.add(norm)
    return sorted(matched)
