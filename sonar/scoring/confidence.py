"""Confidence floor: the bar a climbing item must clear before Sonar calls it a trend.

Borrowed from last30days' Discovery mode. Heat says "growing faster than usual"; the floor asks
"is it real?". It is absolute, never relative to today's pool, so a quiet day gives an honest
"nothing solid" instead of promoting the best of a weak bunch.

An item is confident when it passes all of:
  1. engagement gate:  current size >= the metric's floor x min_size_floors (a 30-upvote meme fails,
                       however fast it grew)
  2. and either
     a. corroboration: also climbing on another source (counted on the sources Sonar collected
        itself, never on lookups), or
     b. a single-source spike: raw heat >= spike_heat. Junk-shaped items (help-me questions,
        beginner asks, personal musings, pure promo) don't get this bypass: they need (a).
"""
import re

DEFAULTS = {
    "enabled": True,
    "min_size_floors": 5,     # engagement gate: current value must be at least 5x the metric's floor
                              # (GitHub 25 stars, HN 50 points, YouTube 25k views, TikTok 5M views)
    "spike_heat": 20,         # single-source bypass: growing 20x faster than usual on its own
    "junk_sources": ["reddit", "hackernews", "producthunt"],  # where titles are posts people wrote
}

# Post shapes that engagement alone can't tell apart from news.
JUNK_PATTERNS = [
    r"^(ask|tell) hn\b",
    r"^(eli5|psa|rant|vent|question|help|advice|newbie|beginner)\b",
    r"^(how|what|which|where|why|should|can|could|would|is|are|does|do|has|anyone|any)\b.*\?\s*$",
    r"\b(help me|need help|please help|any (tips|advice|recommendations)|what should i|how do i|am i the only)\b",
    r"^(i|my|me|we)\b.*\b(made|built|finally|first|feel|think|just)\b",
    r"\b(giveaway|promo code|discount code|use code|link in bio|limited time|sign up now)\b",
]
_JUNK = [re.compile(p, re.I) for p in JUNK_PATTERNS]


def junk_shape(title: str | None, source: str, p: dict | None = None) -> bool:
    """True for titles that read as a question, personal musing or promo rather than a story."""
    p = {**DEFAULTS, **(p or {})}
    if source not in p["junk_sources"] or not title:
        return False
    t = title.strip()
    return any(rx.search(t) for rx in _JUNK)


def check(r: dict, floor: float, p: dict | None = None) -> tuple[bool, bool, str]:
    """(confident, junk, reason) for one scored row from heat.score_all.
    r needs: item (with title, source), now (current value), raw_heat, others (other climbing sources)."""
    p = {**DEFAULTS, **(p or {})}
    item = r["item"]
    junk = junk_shape(item["title"], item["source"], p)
    if not p["enabled"]:
        return True, junk, ""
    need = floor * p["min_size_floors"]
    if (r.get("now") or 0) < need:
        return False, junk, f"below the confidence floor: {r.get('now') or 0:.0f} {r.get('metric', '')} so far, needs {need:.0f}"
    if r["others"]:
        return True, junk, f"solid: confirmed on {', '.join(r['others'])}"
    if junk:
        return False, junk, "looks like a question or personal post: needs a second source to count"
    if r["raw_heat"] >= p["spike_heat"]:
        return True, junk, f"solid: a big spike on {item['source']} alone ({r['raw_heat']:.0f}x)"
    return False, junk, (f"one source only and {r['raw_heat']:.1f}x is under the "
                         f"{p['spike_heat']}x spike bar: watching, not calling it yet")
