"""Cheap, deterministic pre-filter: which collected items might concern which promise.

Each promise has ``keywords``: a list of groups; a group matches when ALL of its
strings appear in the item (title + text). Any matching group makes the item a
candidate for that promise. Only candidates are sent to the LLM, which keeps
free-tier usage tiny.
"""
from __future__ import annotations

from .collect import Item
from .common import normalize_text


def keyword_hits(promise: dict, norm_text: str) -> list[list[str]]:
    hits = []
    for group in promise.get("keywords", []):
        if group and all(normalize_text(k) in norm_text for k in group):
            hits.append(group)
    return hits


def candidates_for_county(items: list[Item], mayor: dict) -> list[tuple[Item, list[dict]]]:
    """Return [(item, [promise, ...])] for items that match at least one promise."""
    out = []
    for item in items:
        norm = normalize_text(f"{item.title}\n{item.text}")
        matched = [p for p in mayor.get("promises", []) if keyword_hits(p, norm)]
        if matched:
            out.append((item, matched))
    return out
