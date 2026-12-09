"""
Site tag extraction and booru-style tag search utilities for GalleryGrabber.
"""

from __future__ import annotations

import fnmatch
import re
import shlex
from typing import Any

from gallery_grabber.core.database import normalize_tags

COMMON_TAG_FILTER_PRESETS: tuple[str, ...] = (
    "ai generated",
    "sketch",
    "comic",
    "wip",
    "censored",
    "monochrome",
)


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


def normalize_tag_rule(raw: str) -> str:
    """Normalizes a single tag filter rule, supporting compound `+` terms and `*`/`?` wildcards."""
    raw_str = str(raw or "").strip()
    if not raw_str:
        return ""
    parts: list[str] = []
    seen_parts: set[str] = set()
    for part in raw_str.split("+"):
        norm = _canonical_tag_key(part)
        if not norm or norm in seen_parts:
            continue
        seen_parts.add(norm)
        parts.append(norm)
    return " + ".join(parts) if parts else ""


def normalize_tag_rules(raw: str | list[str] | tuple[str, ...] | set[str] | None) -> list[str]:
    """Normalizes tag filter rules (comma/semicolon/newline separated or iterable) preserving order."""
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
        rule = normalize_tag_rule(part)
        if not rule or rule in seen:
            continue
        seen.add(rule)
        result.append(rule)
    return result


def normalize_excluded_tags(raw: str | list[str] | tuple[str, ...] | set[str] | None) -> list[str]:
    """Normalizes excluded-tag inputs (comma/semicolon/newline separated or iterable) preserving order."""
    return normalize_tag_rules(raw)


def _canonical_tag_set(item_tags) -> set[str]:
    result: set[str] = set()
    for t in (item_tags or ()):
        norm = _canonical_tag_key(str(t or ""))
        if norm:
            result.add(norm)
    return result


def _single_pattern_matches(item_norm_tags: set[str], pattern: str) -> bool:
    if "*" in pattern or "?" in pattern:
        return any(fnmatch.fnmatchcase(tag, pattern) for tag in item_norm_tags)
    return pattern in item_norm_tags


def tag_rule_matches(item_norm_tags: set[str], rule: str) -> bool:
    """Evaluates a normalized rule (single term or `a + b` AND combination) against normalized item tags."""
    if not item_norm_tags or not rule:
        return False
    parts = [p.strip() for p in rule.split("+") if p.strip()]
    return bool(parts) and all(_single_pattern_matches(item_norm_tags, p) for p in parts)


def find_matching_excluded_tags(item_tags, excluded_tags) -> list[str]:
    """Returns sorted normalized excluded tag rules that match `item_tags`."""
    rules = normalize_tag_rules(excluded_tags)
    if not rules:
        return []
    item_norm = _canonical_tag_set(item_tags)
    if not item_norm:
        return []
    matched = {rule for rule in rules if tag_rule_matches(item_norm, rule)}
    return sorted(matched)


def matches_required_tags(item_tags, required_tags) -> bool:
    """Returns True when `required_tags` is empty or at least one whitelist rule matches `item_tags`."""
    rules = normalize_tag_rules(required_tags)
    if not rules:
        return True
    item_norm = _canonical_tag_set(item_tags)
    if not item_norm:
        return False
    return any(tag_rule_matches(item_norm, rule) for rule in rules)


def evaluate_tag_filters(
    item_tags,
    excluded_tags=None,
    required_tags=None,
) -> tuple[bool, str]:
    """
    Evaluates blacklist (`excluded_tags`) and whitelist (`required_tags`) against `item_tags`.
    Returns `(allowed, reason)`.
    """
    matched_excl = find_matching_excluded_tags(item_tags, excluded_tags)
    if matched_excl:
        return False, ", ".join(matched_excl)
    req_rules = normalize_tag_rules(required_tags)
    if req_rules and not matches_required_tags(item_tags, req_rules):
        return False, f"sem tag obrigatória: {', '.join(req_rules)}"
    return True, ""
