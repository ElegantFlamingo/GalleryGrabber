"""
Runtime bootstrap and patches for gallery-dl used by GalleryDLDownloader and GalleryDLVerifier.
Provides:
- Parent stdout file inheritance & JSONL error forwarding in gallery_dl.job.DataJob;
- Current X/Twitter GraphQL featureSwitches, retweets/quoted defaults, URT TimelineAddToModule
  and entryId normalization, NSFW/unavailable tweet diagnostics, and multi-source timeline fallback;
- Source URL normalization for unsupported X tab URLs (e.g. /reposts, /replies, /posts, /media?...).
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
import re
import sys
from typing import Iterable
import urllib.parse

_REPO_ROOT = str(Path(__file__).resolve().parents[2])

FILENAME_FORMAT_STRING = (
    "{category}_{manga_id|gallery_id|id|filename}_"
    "{volume:?v/_/>02}{chapter:?c//>03}{chapter_minor:?//}"
    "{chapter_id:?_ch/_/}{episode_no:?ep/_/>03}{page:?p/_/>03}"
    "{num:?_//}{filename}.{extension}"
)

ORGANIZATION_MODES: tuple[tuple[str, str], ...] = (
    ("auto", "Automático (Capítulos em Subpastas)"),
    ("series_chapter", "Obra / Capítulo"),
    ("flat", "Tudo na Raiz"),
)
VALID_ORGANIZATION_MODES: set[str] = {mode for mode, _ in ORGANIZATION_MODES}

_CHAPTER_DIR_SEGMENT = "{_gg_chapter_dir:?//}"
_SERIES_DIR_SEGMENT = "{manga|comic|series:?//}"
_CHAPTER_FMT_TOKENS = ("{chapter", "{volume", "{episode_no", "{manga", "{comic", "{series")
GG_TAGS_PREFIX = "__GG_TAGS__:"
INTERNAL_GDL_FLAG = "--internal-gdl-runner"


def compute_chapter_dir_label(meta: dict) -> str:
    """Computes subfolder label (Cap. 000, Cap. 001, Vol. 01 Cap. 005, Ep. 012) including chapter 0."""
    if not isinstance(meta, dict):
        return ""

    parts: list[str] = []
    vol = meta.get("volume")
    has_vol = bool(vol)
    if has_vol:
        try:
            parts.append(f"Vol. {int(vol):02d}")
        except (TypeError, ValueError):
            parts.append(f"Vol. {vol}")

    has_ch_key = "chapter" in meta and meta.get("chapter") is not None
    ch_val = meta.get("chapter")
    minor = str(meta.get("chapter_minor") or "")
    is_volume_only = False
    if has_ch_key and has_vol and not minor:
        try:
            is_volume_only = int(ch_val) == 0
        except (TypeError, ValueError):
            is_volume_only = False

    if has_ch_key and not is_volume_only:
        try:
            parts.append(f"Cap. {int(ch_val):03d}{minor}")
        except (TypeError, ValueError):
            parts.append(f"Cap. {ch_val}{minor}")
    elif not parts and meta.get("episode_no") is not None:
        ep = meta.get("episode_no")
        if str(ep).strip() != "":
            try:
                parts.append(f"Ep. {int(ep):03d}")
            except (TypeError, ValueError):
                parts.append(f"Ep. {ep}")

    return " ".join(parts)


def get_directory_format_for_mode(mode: str) -> list[str] | None:
    """Returns gallery-dl directory format segments for a folder organization mode, or None for flat root."""
    clean = (mode or "auto").strip().lower()
    if clean == "flat":
        return None
    if clean == "series_chapter":
        return [_SERIES_DIR_SEGMENT, _CHAPTER_DIR_SEGMENT]
    return [_CHAPTER_DIR_SEGMENT]


@lru_cache(maxsize=256)
def url_supports_chapter_organization(url: str) -> bool:
    """Returns True if the URL resolves to a gallery-dl extractor with chapter/volume/episode/manga structure."""
    clean = (url or "").strip()
    if not clean or not (clean.startswith("http://") or clean.startswith("https://")):
        return False
    try:
        from gallery_dl import extractor as gdl_extractor
        from gallery_dl.extractor import common

        extr = gdl_extractor.find(normalize_source_url(clean))
        if extr is None:
            return False
        if isinstance(extr, (common.MangaExtractor, common.ChapterExtractor)):
            return True
        dir_fmt = getattr(extr, "directory_fmt", ()) or ()
        fn_fmt = getattr(extr, "filename_fmt", "") or ""
        combined = " ".join(str(part) for part in dir_fmt) + " " + str(fn_fmt)
        return any(tok in combined for tok in _CHAPTER_FMT_TOKENS)
    except Exception:
        return False


def any_url_supports_chapter_organization(urls: Iterable[str]) -> bool:
    """Returns True if any URL in the iterable belongs to a chapter-organized extractor."""
    return any(url_supports_chapter_organization(u) for u in urls)


TWITTER_CATEGORY_SPECS: tuple[tuple[str, str, str], ...] = (
    ("media", "Mídia", "Mídia"),
    ("tweets", "Posts (Tweets)", "Posts"),
)
VALID_TWITTER_CATEGORIES: tuple[str, ...] = tuple(cid for cid, _, _ in TWITTER_CATEGORY_SPECS)
TWITTER_CATEGORY_FOLDER_MAP: dict[str, str] = {
    cid: folder_name for cid, _, folder_name in TWITTER_CATEGORY_SPECS
}
_TWITTER_ACCOUNT_TABS: set[str] = {
    "media",
    "tweets",
    "posts",
    "with_replies",
    "replies",
    "timeline",
    "reposts",
}
_TWITTER_TAB_TO_CATEGORY: dict[str, str] = {
    "media": "media",
    "tweets": "tweets",
    "posts": "tweets",
    "with_replies": "with_replies",
    "replies": "with_replies",
    "timeline": "timeline",
    "reposts": "timeline",
}


def extract_twitter_account_base(url: str) -> str | None:
    """Returns 'https://<host>/<user>' when url points to a Twitter/X user account or tab."""
    cleaned = (url or "").strip()
    if not cleaned:
        return None
    try:
        parsed = urllib.parse.urlsplit(cleaned)
    except Exception:
        return None
    host = (parsed.hostname or "").lower()
    if host not in _X_HOSTS:
        return None
    segments = [seg for seg in parsed.path.split("/") if seg]
    if not segments:
        return None
    user_seg = segments[0]
    if user_seg.lower() in _X_RESERVED_SEGMENTS:
        return None
    if len(segments) == 1:
        return f"{parsed.scheme}://{parsed.netloc}/{user_seg}"
    if len(segments) == 2 and segments[1].lower() in _TWITTER_ACCOUNT_TABS:
        return f"{parsed.scheme}://{parsed.netloc}/{user_seg}"
    return None


def is_twitter_account_url(url: str) -> bool:
    """Returns True if url is a Twitter/X profile or profile-tab URL."""
    return extract_twitter_account_base(url) is not None


def any_url_is_twitter_account(urls: Iterable[str]) -> bool:
    """Returns True if any URL in the iterable is a Twitter/X profile URL."""
    return any(is_twitter_account_url(u) for u in urls)


def build_twitter_category_url(url: str, category: str) -> str:
    """Builds the Twitter/X tab URL for a specific category id."""
    base = extract_twitter_account_base(url)
    clean_cat = (category or "").strip().lower()
    if not base or clean_cat not in TWITTER_CATEGORY_FOLDER_MAP:
        return (url or "").strip()
    return f"{base}/{clean_cat}"


def get_twitter_category_folder(url: str) -> str:
    """Returns the category subfolder name for a Twitter/X tab URL, or '' if not a specific tab."""
    cleaned = (url or "").strip()
    if not cleaned:
        return ""
    try:
        parsed = urllib.parse.urlsplit(cleaned)
    except Exception:
        return ""
    if (parsed.hostname or "").lower() not in _X_HOSTS:
        return ""
    segments = [seg for seg in parsed.path.split("/") if seg]
    if len(segments) == 2 and segments[0].lower() not in _X_RESERVED_SEGMENTS:
        cat_id = _TWITTER_TAB_TO_CATEGORY.get(segments[1].lower())
        if cat_id:
            return TWITTER_CATEGORY_FOLDER_MAP.get(cat_id, "")
    return ""


def expand_twitter_urls_with_categories(
    urls: Iterable[str],
    mode: str = "all",
    categories: Iterable[str] | None = None,
    organize_by_category: bool = False,
) -> list[tuple[str, str]]:
    """Expands Twitter/X account URLs according to selected download mode and category folder setting."""
    clean_mode = (mode or "all").strip().lower()
    selected = set(c.strip().lower() for c in (categories or []) if c)
    ordered_selected = [cid for cid in VALID_TWITTER_CATEGORIES if cid in selected]

    expanded: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for raw_url in urls:
        u = (raw_url or "").strip()
        if not u:
            continue
        if is_twitter_account_url(u) and (
            (clean_mode == "custom" and ordered_selected)
            or (clean_mode == "all" and organize_by_category and not get_twitter_category_folder(u))
        ):
            cats_to_expand = ordered_selected if clean_mode == "custom" else VALID_TWITTER_CATEGORIES
            for cid in cats_to_expand:
                cat_url = build_twitter_category_url(u, cid)
                sub_dir = TWITTER_CATEGORY_FOLDER_MAP[cid] if organize_by_category else ""
                pair = (cat_url, sub_dir)
                if pair not in seen:
                    seen.add(pair)
                    expanded.append(pair)
        else:
            sub_dir = get_twitter_category_folder(u) if organize_by_category else ""
            pair = (u, sub_dir)
            if pair not in seen:
                seen.add(pair)
                expanded.append(pair)
    return expanded

EXTRA_TWITTER_FEATURES: dict[str, bool] = {
    "rweb_cashtags_enabled": True,
    "responsive_web_profile_redirect_enabled": False,
    "highlights_tweets_tab_ui_enabled": True,
    "responsive_web_twitter_article_notes_tab_enabled": True,
    "subscriptions_feature_can_gift_premium": True,
}

EXTRA_TWITTER_FEATURES_PAGINATION: dict[str, bool] = {
    "rweb_cashtags_enabled": True,
    "responsive_web_profile_redirect_enabled": False,
    "rweb_cashtags_composer_attachment_enabled": False,
    "rweb_sports_post_context_enabled": True,
    "x_elections_post_context_enabled": True,
    "responsive_web_grok_annotations_enabled": False,
    "rweb_conversational_replies_downvote_enabled": False,
    "content_disclosure_indicator_enabled": True,
    "content_disclosure_ai_generated_indicator_enabled": True,
    "post_ctas_fetch_enabled": True,
    "responsive_web_nested_quote_preview_enabled": True,
    "responsive_web_made_on_x_label_enabled": True,
}

_KNOWN_TWEET_ENTRY_PREFIXES = (
    "tweet-",
    "profile-grid-",
    "search-grid-",
    "communities-grid-",
    "homeConversation-",
    "profile-conversation-",
    "conversationthread-",
    "tombstone-",
    "cursor-bottom-",
    "cursor-showmorethreads-",
)

_KNOWN_MODULE_ENTRY_PREFIXES = (
    "profile-grid-",
    "search-grid-",
    "communities-grid-",
    "homeConversation-",
    "profile-conversation-",
    "conversationthread-",
)

_X_HOSTS = {
    "x.com",
    "www.x.com",
    "mobile.x.com",
    "twitter.com",
    "www.twitter.com",
    "mobile.twitter.com",
}

_X_RESERVED_SEGMENTS = {
    "i",
    "home",
    "search",
    "explore",
    "notifications",
    "messages",
    "settings",
    "hashtag",
    "compose",
    "login",
    "signup",
}


def normalize_source_url(url: str) -> str:
    """Normalizes unsupported X/Twitter tab URLs to gallery-dl compatible URLs."""
    cleaned = (url or "").strip()
    if not cleaned:
        return cleaned

    try:
        parsed = urllib.parse.urlsplit(cleaned)
    except Exception:
        return cleaned

    host = (parsed.hostname or "").lower()
    if host not in _X_HOSTS:
        return cleaned

    segments = [seg for seg in parsed.path.split("/") if seg]
    if len(segments) < 2:
        return cleaned

    user_seg = segments[0]
    if user_seg.lower() in _X_RESERVED_SEGMENTS:
        return cleaned

    tab = segments[1].lower()
    base = f"{parsed.scheme}://{parsed.netloc}/{user_seg}"
    if tab == "reposts":
        return base
    if tab == "replies":
        return f"{base}/with_replies"
    if tab == "posts":
        return f"{base}/tweets"
    if tab == "media" and parsed.query:
        return f"{base}/media"

    return cleaned


def _tweet_has_media(extr, tweet: dict) -> bool:
    """Returns True if a tweet object carries extractable media metadata."""
    if not isinstance(tweet, dict):
        return False
    data = tweet.get("legacy") if isinstance(tweet.get("legacy"), dict) else tweet
    ext_entities = data.get("extended_entities")
    if isinstance(ext_entities, dict) and ext_entities.get("media"):
        return True
    entities = data.get("entities")
    if isinstance(entities, dict) and entities.get("media"):
        return True
    if getattr(extr, "cards", False) and "card" in tweet:
        return True
    if getattr(extr, "articles", False) and "article" in tweet:
        return True
    quoted = tweet.get("quoted_status_result")
    if isinstance(quoted, dict) and isinstance(quoted.get("result"), dict):
        qres = quoted["result"]
        if isinstance(qres.get("tweet"), dict):
            qres = qres["tweet"]
        qdata = qres.get("legacy") if isinstance(qres.get("legacy"), dict) else qres
        qext = qdata.get("extended_entities") if isinstance(qdata, dict) else None
        if isinstance(qext, dict) and qext.get("media"):
            return True
    return False


def _inspect_tweet_result(api, res) -> None:
    """Logs diagnostic warnings once per reason for age-gated / unavailable / tombstoned tweets."""
    if not isinstance(res, dict):
        return
    typename = res.get("__typename")
    if typename == "TweetWithVisibilityResults" and isinstance(res.get("tweet"), dict):
        _inspect_tweet_result(api, res["tweet"])
        return

    warned = getattr(api, "_gg_warned_reasons", None)
    if warned is None:
        warned = set()
        api._gg_warned_reasons = warned

    if typename == "TweetUnavailable":
        reason = res.get("reason") or "Unavailable"
        if reason not in warned:
            warned.add(reason)
            if reason in {"NsfwViewerHasNoStatedAge", "NsfwLoggedOut"}:
                api.log.warning(
                    "X/Twitter bloqueou mídia +18 (%s). Verifique se os cookies pertencem a uma conta logada e com exibição de conteúdo sensível ativada.",
                    reason,
                )
            else:
                api.log.warning("X/Twitter retornou tweet indisponível (%s).", reason)
        return

    tomb = res.get("tombstone")
    if isinstance(tomb, dict):
        txt_obj = tomb.get("richText") or tomb.get("text") or {}
        ttext = txt_obj.get("text", "") if isinstance(txt_obj, dict) else ""
        if ttext and not ttext.startswith("Age-restricted"):
            key = f"tombstone:{ttext}"
            if key not in warned:
                warned.add(key)
                api.log.warning('Aviso do X/Twitter: "%s"', ttext)


def _normalize_single_entry(api, entry: dict) -> None:
    """Normalizes flexible entryIds and inspects tweet results in a timeline entry."""
    if not isinstance(entry, dict):
        return
    eid = str(entry.get("entryId") or "")
    content = entry.get("content") if isinstance(entry.get("content"), dict) else None
    item = entry.get("item") if isinstance(entry.get("item"), dict) else None

    if content is not None and isinstance(content.get("items"), list):
        if not eid.startswith(_KNOWN_MODULE_ENTRY_PREFIXES):
            entry["entryId"] = f"profile-grid-{eid}"
        for sub in content["items"]:
            _normalize_single_entry(api, sub)
        return

    holder = content or item
    if isinstance(holder, dict):
        item_content = holder.get("itemContent")
        if isinstance(item_content, dict):
            tweet_results = item_content.get("tweet_results")
            if isinstance(tweet_results, dict):
                _inspect_tweet_result(api, tweet_results.get("result"))
                if not eid.startswith(_KNOWN_TWEET_ENTRY_PREFIXES):
                    entry["entryId"] = f"tweet-{eid}"


def _normalize_instructions_container(api, obj) -> None:
    """Recursively merges TimelineAddToModule into TimelineAddEntries and normalizes entries."""
    if isinstance(obj, list):
        for elem in obj:
            _normalize_instructions_container(api, elem)
        return
    if not isinstance(obj, dict):
        return

    instructions = obj.get("instructions")
    if isinstance(instructions, list):
        add_entries = [
            ins for ins in instructions
            if isinstance(ins, dict) and ins.get("type") == "TimelineAddEntries"
        ]
        add_modules = [
            ins for ins in instructions
            if isinstance(ins, dict) and ins.get("type") == "TimelineAddToModule"
        ]

        if add_modules:
            module_items = []
            for mod in add_modules:
                for m_item in (mod.get("moduleItems") or ()):
                    if isinstance(m_item, dict):
                        module_items.append(m_item)
            if add_entries:
                target = add_entries[-1].get("entries")
                if not isinstance(target, list):
                    target = []
                    add_entries[-1]["entries"] = target
                target.extend(module_items)
                instructions[:] = [
                    ins for ins in instructions
                    if not (isinstance(ins, dict) and ins.get("type") == "TimelineAddToModule")
                ]
            else:
                instructions[:] = [
                    {"type": "TimelineAddEntries", "entries": module_items}
                    if (isinstance(ins, dict) and ins.get("type") == "TimelineAddToModule")
                    else ins
                    for ins in instructions
                ]

        for ins in instructions:
            if isinstance(ins, dict):
                if isinstance(ins.get("entries"), list):
                    for entry in ins["entries"]:
                        _normalize_single_entry(api, entry)
                if isinstance(ins.get("entry"), dict):
                    _normalize_single_entry(api, ins["entry"])

    for key, val in obj.items():
        if key != "instructions" and isinstance(val, (dict, list)):
            _normalize_instructions_container(api, val)


def _normalize_twitter_api_payload(api, data):
    """Normalizes GraphQL instructions and surfaces HTTP-200 API error messages."""
    if not isinstance(data, dict):
        return data

    errors = data.get("errors")
    if isinstance(errors, list) and errors:
        warned = getattr(api, "_gg_warned_reasons", None)
        if warned is None:
            warned = set()
            api._gg_warned_reasons = warned
        msgs = [str(e.get("message") or e.get("name") or "") for e in errors if isinstance(e, dict)]
        joined = "; ".join(m for m in msgs if m)
        if joined and f"api_err:{joined}" not in warned:
            warned.add(f"api_err:{joined}")
            api.log.warning("X/Twitter API retornou erro: %s", joined)

    _normalize_instructions_container(api, data.get("data"))
    return data


def _patch_datajob() -> None:
    """Patches gallery_dl.job.DataJob for child file inheritance and JSONL error reporting."""
    import gallery_dl.job as gdl_job

    if getattr(gdl_job.DataJob, "_gg_patched", False):
        return

    orig_init = gdl_job.DataJob.__init__
    orig_run = gdl_job.DataJob.run

    def patched_init(self, url, parent=None, file=sys.stdout, ensure_ascii=True, resolve=False):
        if file is None:
            file = getattr(parent, "file", None) or sys.stdout
        return orig_init(self, url, parent, file, ensure_ascii, resolve)

    def patched_run(self):
        status = orig_run(self)
        if self.exception is not None and self.jsonl:
            err_payload = (-1, {
                "error": self.exception.__class__.__name__,
                "message": str(self.exception),
            })
            try:
                self.out(err_payload)
            except Exception:
                pass
            print(
                f"[gallery-dl][error] {self.exception.__class__.__name__}: {self.exception}",
                file=sys.stderr,
                flush=True,
            )
        return status

    gdl_job.DataJob.__init__ = patched_init
    gdl_job.DataJob.run = patched_run
    gdl_job.DataJob._gg_patched = True


def _patch_twitter_extractor() -> None:
    """Patches gallery_dl.extractor.twitter for resilient profile media extraction."""
    try:
        from gallery_dl import text, util
        import gallery_dl.extractor.twitter as tw
    except Exception as exc:
        print(f"[gdl_bootstrap][warning] Falha ao carregar extrator twitter: {exc}", file=sys.stderr)
        return

    if getattr(tw, "_gg_patched", False):
        return

    # 1. Patch TwitterAPI.__init__ to include current featureSwitches
    try:
        orig_api_init = tw.TwitterAPI.__init__

        def patched_api_init(self, extractor):
            orig_api_init(self, extractor)
            for k, v in EXTRA_TWITTER_FEATURES.items():
                self.features.setdefault(k, v)
            for k, v in EXTRA_TWITTER_FEATURES_PAGINATION.items():
                self.features_pagination.setdefault(k, v)

        tw.TwitterAPI.__init__ = patched_api_init
    except Exception as exc:
        print(f"[gdl_bootstrap][warning] Patch TwitterAPI.__init__ ignorado: {exc}", file=sys.stderr)

    # 2. Patch TwitterAPI._call & TwitterAPI._pagination_tweets for payload normalization
    try:
        orig_api_call = tw.TwitterAPI._call

        def patched_api_call(self, endpoint, params, method="GET", auth=True, root=None):
            data = orig_api_call(self, endpoint, params, method, auth, root)
            return _normalize_twitter_api_payload(self, data)

        patched_api_call._gg_normalized = True
        tw.TwitterAPI._call = patched_api_call

        orig_pagination = tw.TwitterAPI._pagination_tweets

        def patched_pagination_tweets(self, *args, **kwargs):
            orig_instance_call = self._call
            if getattr(orig_instance_call, "_gg_normalized", False):
                yield from orig_pagination(self, *args, **kwargs)
                return

            def wrapped_instance_call(*c_args, **c_kwargs):
                data = orig_instance_call(*c_args, **c_kwargs)
                return _normalize_twitter_api_payload(self, data)

            wrapped_instance_call._gg_normalized = True
            self._call = wrapped_instance_call
            try:
                yield from orig_pagination(self, *args, **kwargs)
            finally:
                self._call = orig_instance_call

        tw.TwitterAPI._pagination_tweets = patched_pagination_tweets
    except Exception as exc:
        print(f"[gdl_bootstrap][warning] Patch TwitterAPI._call/_pagination_tweets ignorado: {exc}", file=sys.stderr)

    # 3. Patch TwitterExtractor._init to default retweets=True and quoted=True when unset
    try:
        orig_extr_init = tw.TwitterExtractor._init

        def patched_extr_init(self):
            orig_extr_init(self)
            if self.config("retweets", None) is None:
                self.retweets = True
            if self.config("quoted", None) is None:
                self.quoted = True
                self.quoted_expand = bool(self.config("quoted-expand", True))

        tw.TwitterExtractor._init = patched_extr_init
    except Exception as exc:
        print(f"[gdl_bootstrap][warning] Patch TwitterExtractor._init ignorado: {exc}", file=sys.stderr)

    # 4. Patch TwitterTimelineExtractor.tweets for multi-source fallback when 0 media tweets found
    def patched_timeline_tweets(self):
        reset = False

        cursor = self.config("cursor", True)
        if not cursor:
            self._update_cursor = util.identity
        elif cursor.__class__ is str:
            self._cursor = cursor
        else:
            cursor = None

        if cursor:
            state = cursor.partition("/")[0]
            state, _, tweet_id = state.partition("_")
            state = text.parse_int(state, 1)
        else:
            state = 1
            tweet_id = None

        seen_ids: set[str] = set()
        media_tweets_yielded = 0
        last_tweet_id: str | None = None

        def emit_unique(tweet_iter, category_folder: str = "Timeline"):
            nonlocal media_tweets_yielded, last_tweet_id
            for tw_item in tweet_iter:
                if not isinstance(tw_item, dict):
                    continue
                if category_folder and "_gg_twitter_cat_dir" not in tw_item:
                    tw_item["_gg_twitter_cat_dir"] = category_folder
                tid = tw_item.get("rest_id") or (tw_item.get("legacy") or {}).get("id_str")
                if tid is not None:
                    tid_str = str(tid)
                    last_tweet_id = tid_str
                    if tid_str in seen_ids:
                        continue
                    seen_ids.add(tid_str)
                if self.textonly or _tweet_has_media(self, tw_item):
                    media_tweets_yielded += 1
                yield tw_item

        fn_folder_map = {
            "user_media": "Mídia",
            "user_tweets": "Posts",
            "user_tweets_and_replies": "Respostas",
            "user_timeline": "Timeline",
        }

        if state <= 1:
            self._cursor_prefix = "1/"

            primary_fn = self._select_tweet_source()
            primary_name = getattr(primary_fn, "__name__", "")
            yield from emit_unique(
                primary_fn(self.user),
                fn_folder_map.get(primary_name, "Timeline"),
            )

            if media_tweets_yielded == 0 and not cursor:
                fallback_candidates = (
                    ("user_media", self.api.user_media),
                    ("user_tweets_and_replies", self.api.user_tweets_and_replies),
                    ("user_tweets", self.api.user_tweets),
                )
                for fn_name, fn in fallback_candidates:
                    if fn == primary_fn:
                        continue
                    self.log.info(
                        "Fonte primária retornou 0 mídias para %s; tentando fallback (%s)...",
                        self.user,
                        fn_name,
                    )
                    try:
                        yield from emit_unique(fn(self.user), fn_folder_map.get(fn_name, "Timeline"))
                    except (self.exc.AuthorizationError, self.exc.AuthRequired, self.exc.NotFoundError):
                        raise
                    except Exception as exc:
                        self.log.warning("Fallback %s falhou: %s", fn_name, exc)
                    if media_tweets_yielded > 0:
                        break

            if media_tweets_yielded == 0 and not cursor and self._user is None:
                try:
                    self.api._user_id_by_screen_name(self.user)
                except self.exc.GalleryDLException:
                    pass

            tweet_id = last_tweet_id if (media_tweets_yielded > 0 and last_tweet_id) else None
            state = reset = 2
        else:
            self.api._user_id_by_screen_name(self.user)

        name = None
        if isinstance(self._user, dict):
            name = self._user.get("name") or (self._user.get("core") or {}).get("screen_name")
        if not name and not str(self.user).startswith("id:"):
            name = self.user
        if not name:
            return self._update_cursor(None)

        query = f"from:{name}"
        if tweet_id:
            query += f" max_id:{tweet_id}"
        if self.retweets:
            query += " include:retweets include:nativeretweets"

        tid_label = tweet_id or "0"

        if state <= 2:
            self._cursor_prefix = f"2_{tid_label}/"
            if reset:
                self._cursor = self._cursor_prefix

            if not self.textonly:
                found_search_links = False
                try:
                    for tw_item in emit_unique(self.api.search_timeline(query + " filter:links")):
                        found_search_links = True
                        yield tw_item
                except (self.exc.AuthorizationError, self.exc.AuthRequired, self.exc.NotFoundError):
                    raise
                except Exception as exc:
                    self.log.warning("SearchTimeline (filter:links) falhou: %s", exc)
                if found_search_links:
                    return self._update_cursor(None)

            state = reset = 3

        if state <= 3:
            self._cursor_prefix = f"3_{tid_label}/"
            if reset:
                self._cursor = self._cursor_prefix

            try:
                yield from emit_unique(self.api.search_timeline(query))
            except (self.exc.AuthorizationError, self.exc.AuthRequired, self.exc.NotFoundError):
                raise
            except Exception as exc:
                self.log.warning("SearchTimeline falhou: %s", exc)
            return self._update_cursor(None)

    try:
        tw.TwitterTimelineExtractor.tweets = patched_timeline_tweets
    except Exception as exc:
        print(f"[gdl_bootstrap][warning] Patch TwitterTimelineExtractor.tweets ignorado: {exc}", file=sys.stderr)

    # 5. Preserve _gg_twitter_cat_dir through TwitterExtractor._transform_tweet
    try:
        orig_transform_tweet = tw.TwitterExtractor._transform_tweet
        subcat_folder_map = {
            "media": "Mídia",
            "tweets": "Posts",
            "with-replies": "Respostas",
            "timeline": "Timeline",
        }

        def patched_transform_tweet(self, tweet):
            tdata = orig_transform_tweet(self, tweet)
            if isinstance(tdata, dict):
                cat_dir = tweet.get("_gg_twitter_cat_dir") if isinstance(tweet, dict) else None
                if not cat_dir:
                    cat_dir = subcat_folder_map.get(getattr(self, "subcategory", ""), "")
                if cat_dir:
                    tdata["_gg_twitter_cat_dir"] = cat_dir
            return tdata

        tw.TwitterExtractor._transform_tweet = patched_transform_tweet
    except Exception as exc:
        print(f"[gdl_bootstrap][warning] Patch TwitterExtractor._transform_tweet ignorado: {exc}", file=sys.stderr)

    tw._gg_patched = True


def _patch_pathformat() -> None:
    """Patches gallery_dl.path.PathFormat.set_directory so chapter 0 still gets its Cap. 000 folder."""
    try:
        import gallery_dl.path as gdl_path
    except Exception:
        return

    if getattr(gdl_path.PathFormat, "_gg_patched", False):
        return

    orig_set_directory = gdl_path.PathFormat.set_directory

    def patched_set_directory(self, kwdict):
        if isinstance(kwdict, dict):
            kwdict["_gg_chapter_dir"] = compute_chapter_dir_label(kwdict)
        return orig_set_directory(self, kwdict)

    gdl_path.PathFormat.set_directory = patched_set_directory
    gdl_path.PathFormat._gg_patched = True


def _extract_ondemand_s(homepage: str) -> str | None:
    """Extracts the Twitter/X 'ondemand.s.<hash>a.js' chunk hash from homepage HTML."""
    if not homepage:
        return None
    m_key = re.search(r'["\']?([A-Za-z0-9_-]+)["\']?\s*:\s*["\']ondemand\.s["\']', homepage)
    if m_key:
        key = m_key.group(1)
        after = homepage[m_key.end():]
        m_hash = re.search(rf'["\']?{re.escape(key)}["\']?\s*:\s*["\']([A-Za-z0-9_-]+)["\']', after)
        if m_hash:
            return m_hash.group(1)
    m_direct = re.search(r'ondemand\.s\.([A-Za-z0-9_-]+)a\.js', homepage)
    if m_direct:
        return m_direct.group(1)
    return None


def _patch_twitter_transaction_id() -> None:
    """Patches ClientTransaction.initialize to fall back to /i/jf/ when /home lacks ondemand.s."""
    try:
        from gallery_dl import util
        from gallery_dl.extractor.utils import twitter_transaction_id as ttid
    except Exception as exc:
        print(f"[gdl_bootstrap][warning] Falha ao carregar twitter_transaction_id: {exc}", file=sys.stderr)
        return

    ct_cls = getattr(ttid, "ClientTransaction", None)
    if ct_cls is None or getattr(ct_cls, "_gg_patched", False):
        return

    def patched_initialize(self, extractor, homepage=None):
        if homepage is None:
            response = extractor.request(
                extractor.root + "/home", allow_redirects=False
            )
            if 300 <= response.status_code < 400:
                extractor.log.warning(
                    "HTTP redirect to login page (%s)",
                    response.headers.get("Location"),
                )
                extractor.log.warning("Update your login session cookies!")
                response = extractor.request(extractor.root + "/i/jf/")
            homepage = response.text

            if not (
                _extract_ondemand_s(homepage)
                and self._extract_verification_key(homepage)
                and self._extract_frames(homepage)
            ):
                homepage = extractor.request(extractor.root + "/i/jf/").text

        key = self._extract_verification_key(homepage)
        if not key:
            extractor.log.error("Failed to extract 'twitter-site-verification' key")

        ondemand_s = _extract_ondemand_s(homepage)
        if not ondemand_s:
            extractor.log.error("Failed to extract 'ondemand.s.…a.js' key")
            raise RuntimeError("Failed to extract 'ondemand.s' transaction key")

        indices = extractor.cache(
            self._extract_indices, ondemand_s, extractor, _mem=False
        )
        if not indices:
            extractor.log.error("Failed to extract KEY_BYTE indices")

        frames = self._extract_frames(homepage)
        if not frames:
            extractor.log.error("Failed to extract animation frame data")

        self.key_bytes = key_bytes = util.b64rdecode(key)
        self.animation_key = self._calculate_animation_key(
            frames, indices[0], key_bytes, indices[1:]
        )

    ct_cls.initialize = patched_initialize
    ct_cls._gg_patched = True


def _patch_downloadjob() -> None:
    """Patches gallery_dl.job.DownloadJob.handle_url to skip ignored items, filter tags, and emit extracted site tags."""
    import json
    import os
    import re
    import sqlite3
    from pathlib import Path
    import gallery_dl.job as gdl_job
    from gallery_grabber.core.security import sanitize_filename
    from gallery_grabber.core.tags import evaluate_tag_filters, extract_tags_from_metadata

    if getattr(gdl_job.DownloadJob, "_gg_tags_patched", False):
        return

    orig_handle_url = gdl_job.DownloadJob.handle_url
    _ignored_cache: dict[str, object] = {
        "key": None,
        "filenames": set(),
        "urls": set(),
    }

    def _load_tag_env(var_name: str) -> list[str]:
        raw = os.environ.get(var_name, "").strip()
        if not raw:
            return []
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, list) else []
        except Exception:
            return []

    def _load_ignored_lookup() -> tuple[set[str], set[str]]:
        db_raw = os.environ.get("GG_FOLDER_DB_PATH", "").strip()
        if not db_raw:
            return set(), set()
        db_path = Path(db_raw)
        try:
            st = db_path.stat()
        except OSError:
            return set(), set()
        wal_path = Path(f"{db_path}-wal")
        try:
            wal_mtime = wal_path.stat().st_mtime_ns
        except OSError:
            wal_mtime = 0
        cache_key = (str(db_path), st.st_mtime_ns, wal_mtime)
        if _ignored_cache["key"] == cache_key:
            return _ignored_cache["filenames"], _ignored_cache["urls"]  # type: ignore[return-value]

        names: set[str] = set()
        urls: set[str] = set()
        try:
            conn = sqlite3.connect(str(db_path), timeout=5.0)
            try:
                rows = conn.execute(
                    "SELECT filename, source_url FROM media_items WHERE status = 'IGNORED_OR_DELETED'"
                ).fetchall()
            finally:
                conn.close()
            for fn, src_url in rows:
                if fn:
                    fn_str = str(fn).strip()
                    if fn_str:
                        fn_low = fn_str.lower()
                        names.add(fn_low)
                        names.add(re.sub(r"_+", "_", fn_low))
                        names.add(sanitize_filename(fn_str).lower())
                if src_url:
                    u_str = str(src_url).strip()
                    if u_str:
                        urls.add(u_str)
        except Exception:
            return set(), set()

        _ignored_cache["key"] = cache_key
        _ignored_cache["filenames"] = names
        _ignored_cache["urls"] = urls
        return names, urls

    def _candidate_filenames(name: str) -> set[str]:
        clean = str(name or "").strip()
        if not clean:
            return set()
        low = clean.lower()
        cands = {
            low,
            re.sub(r"_+", "_", low),
            sanitize_filename(clean).lower(),
        }
        if low.endswith(".zip"):
            mp4_base = clean[:-4] + ".mp4"
            mp4_low = mp4_base.lower()
            cands.add(mp4_low)
            cands.add(re.sub(r"_+", "_", mp4_low))
            cands.add(sanitize_filename(mp4_base).lower())
        return cands

    def patched_handle_url(self, url, kwdict):
        pathfmt = getattr(self, "pathfmt", None)
        built_name = ""
        if pathfmt is not None and isinstance(kwdict, dict):
            try:
                if callable(getattr(pathfmt, "set_filename", None)):
                    pathfmt.set_filename(kwdict)
                build_fn = getattr(pathfmt, "build_filename", None)
                if callable(build_fn):
                    built_name = str(build_fn(kwdict) or "")
            except Exception:
                built_name = ""

        cand_sources: list[str] = []
        if built_name:
            cand_sources.append(built_name)
        pf_name = getattr(pathfmt, "filename", None)
        if pf_name:
            cand_sources.append(str(pf_name))
        if isinstance(kwdict, dict) and kwdict.get("filename"):
            raw_fn = str(kwdict.get("filename") or "")
            raw_ext = str(kwdict.get("extension") or "").lstrip(".")
            cand_sources.append(raw_fn)
            if raw_ext and not raw_fn.lower().endswith(f".{raw_ext.lower()}"):
                cand_sources.append(f"{raw_fn}.{raw_ext}")

        ignored_filenames, ignored_urls = _load_ignored_lookup()
        if ignored_filenames or ignored_urls:
            clean_url = str(url or "").strip()
            all_cands: set[str] = set()
            for src in cand_sources:
                all_cands.update(_candidate_filenames(src))
            url_hit = bool(clean_url and clean_url in ignored_urls)
            name_hit = bool(all_cands and (all_cands & ignored_filenames))
            if url_hit or name_hit:
                display_name = built_name or (cand_sources[0] if cand_sources else "") or url
                print(f"[Ignorado/Deletado] {display_name}", flush=True)
                if hasattr(self, "handle_skip"):
                    try:
                        self.handle_skip()
                    except Exception:
                        pass
                return None

        excluded = _load_tag_env("GG_EXCLUDED_TAGS")
        required = _load_tag_env("GG_REQUIRED_TAGS")
        if (excluded or required) and isinstance(kwdict, dict):
            item_tags = extract_tags_from_metadata(kwdict, english_only=False)
            allowed, reason = evaluate_tag_filters(
                item_tags,
                excluded_tags=excluded,
                required_tags=required,
            )
            if not allowed:
                fname = (
                    built_name
                    or getattr(getattr(self, "pathfmt", None), "filename", None)
                    or kwdict.get("filename")
                    or kwdict.get("id")
                    or url
                )
                print(f"[Tag filtrada] {fname} ({reason})", flush=True)
                return None

        res = orig_handle_url(self, url, kwdict)
        try:
            out_path = getattr(getattr(self, "pathfmt", None), "path", None)
            if out_path and isinstance(kwdict, dict):
                tags = extract_tags_from_metadata(kwdict)
                if tags:
                    payload = {"path": str(out_path), "tags": tags}
                    print(f"{GG_TAGS_PREFIX}{json.dumps(payload, ensure_ascii=True)}", flush=True)
        except Exception:
            pass
        return res

    gdl_job.DownloadJob.handle_url = patched_handle_url
    gdl_job.DownloadJob._gg_tags_patched = True


def apply_gallery_dl_patches() -> None:
    """Applies runtime patches for gallery-dl jobs and extractors."""
    _patch_pathformat()
    _patch_datajob()
    _patch_downloadjob()
    _patch_twitter_extractor()
    _patch_twitter_transaction_id()


def get_gdl_runner_command() -> str:
    """Returns Python -c runner string that applies patches and invokes gallery_dl.main()."""
    return (
        "import sys; "
        f"p = {_REPO_ROOT!r}; "
        "p in sys.path or sys.path.insert(0, p); "
        "import gallery_dl; "
        "from gallery_grabber.core.gdl_bootstrap import apply_gallery_dl_patches; "
        "apply_gallery_dl_patches(); "
        "sys.exit(gallery_dl.main())"
    )


def get_gdl_subprocess_prefix() -> list[str]:
    """
    Returns argv prefix for spawning gallery-dl via `sys.executable`.
    Frozen PyInstaller builds dispatch through `--internal-gdl-runner` instead of `-c`.
    """
    if getattr(sys, "frozen", False):
        return [INTERNAL_GDL_FLAG]
    return ["-c", GDL_BOOTSTRAP_CODE]


GDL_BOOTSTRAP_CODE = get_gdl_runner_command()
