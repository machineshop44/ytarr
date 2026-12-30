"""Skip automatically monitored uploads by words in their title."""
from __future__ import annotations

import re
import unicodedata
from functools import lru_cache

from ..config import get_config

MAX_RULES = 50
MAX_LENGTH = 100


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in text if not unicodedata.combining(c)).casefold()


def parse(raw: str | None) -> list[str]:
    """Comma- or newline-separated words and phrases, deduplicated."""
    out: list[str] = []
    seen: set[str] = set()
    for part in re.split(r"[,\n]", raw or ""):
        word = " ".join(part.split())[:MAX_LENGTH]
        key = _fold(word)
        if word and key not in seen:
            seen.add(key)
            out.append(word)
        if len(out) >= MAX_RULES:
            break
    return out


def normalize(raw: str | None) -> str:
    return ", ".join(parse(raw))


@lru_cache(maxsize=512)
def _pattern(word: str) -> re.Pattern[str]:
    body = r"\s+".join(re.escape(p) for p in _fold(word).split())
    return re.compile(rf"(?<!\w){body}(?!\w)")


def _first_hit(title: str, words: list[str]) -> str | None:
    folded = _fold(title)
    for word in words:
        if _pattern(word).search(folded):
            return word
    return None


def rules_for(db, source, cfg=None) -> tuple[list[str], list[str]]:
    """(skip, require) words for a source. Nested playlists also use their channel's rules."""
    cfg = cfg or get_config()
    skip: list[str] = []
    if (getattr(source, "media_type", "video") or "video").strip().lower() != "audio":
        skip += parse(getattr(cfg, "skip_title_keywords", ""))
    skip += parse(getattr(source, "skip_title_keywords", ""))
    require = parse(getattr(source, "require_title_keywords", ""))
    parent_id = getattr(source, "parent_source_id", None)
    if parent_id:
        from ..models import MonitoredSource

        parent = db.get(MonitoredSource, parent_id)
        if parent is not None:
            skip += parse(getattr(parent, "skip_title_keywords", ""))
            if not require:
                require = parse(getattr(parent, "require_title_keywords", ""))
    return list(dict.fromkeys(skip)), require


def reject_reason(title: str, skip: list[str], require: list[str]) -> str | None:
    hit = _first_hit(title, skip) if skip else None
    if hit:
        return f"Skipped — title contains “{hit}”"
    if require and not _first_hit(title, require):
        shown = ", ".join(require[:5]) + ("…" if len(require) > 5 else "")
        return f"Skipped — title has none of: {shown}"
    return None
