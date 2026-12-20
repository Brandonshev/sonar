"""Topic queue: remembers what Sonar has called a trend, so you see repeats and never get re-pitched
something you've already made content about.

Borrowed from last30days' Discovery mode:
  - every trend.found records a topic; a repeat is annotated "surfaced 3rd time"
  - `python -m sonar.run --cover "<name>"` marks a topic Covered: no more alerts, Lookout events or
    "new trend" counts for it
  - matching is annotate-only and careful: same URL/repo/hashtag key, same alias key, or a near-identical
    name. A new name that matches a Covered topic is born Covered, so a renamed story stays covered.
  - resurfacing never un-covers a topic (only --uncover does)
"""
import re
import time

WORD = re.compile(r"[a-z0-9]+")
STOP = {"the", "a", "an", "and", "of", "to", "in", "on", "for", "is", "with", "new", "how", "why", "what"}


def norm(name: str | None) -> str:
    return " ".join(WORD.findall((name or "").lower()))


def tokens(name: str | None) -> set:
    return {w for w in WORD.findall((name or "").lower()) if w not in STOP and len(w) > 1}


def similar(a: str | None, b: str | None, threshold: float = 0.8) -> bool:
    """Near-identical names: exact after normalising, or 80%+ word overlap with at least 2 words."""
    if not a or not b:
        return False
    if norm(a) == norm(b):
        return True
    ta, tb = tokens(a), tokens(b)
    if len(ta) < 2 or len(tb) < 2:
        return False
    return len(ta & tb) / len(ta | tb) >= threshold


def find(conn, name: str | None, entity_key: str | None = None, alias_key: str | None = None):
    """The matching topic row, Covered ones first."""
    rows = conn.execute("SELECT * FROM topics ORDER BY status = 'covered' DESC, last_ts DESC").fetchall()
    for r in rows:
        if entity_key and r["entity_key"] == entity_key:
            return r
        if alias_key and r["alias_key"] == alias_key:
            return r
    for r in rows:
        if similar(r["name"], name):
            return r
    return None


def is_covered(conn, name, entity_key=None, alias_key=None) -> bool:
    r = find(conn, name, entity_key, alias_key)
    return bool(r) and r["status"] == "covered"


def surface(conn, item, now: int | None = None) -> dict:
    """Record that `item` was just called a trend. Returns {"times": n, "first_ts": t, "covered": bool};
    times counts this surfacing (1 = first time)."""
    now = now or int(time.time())
    name, ek, ak = item["title"], item["entity_key"], item["alias_key"]
    r = find(conn, name, ek, ak)
    if r:
        conn.execute("UPDATE topics SET times = times + 1, last_ts = ?, entity_key = COALESCE(entity_key, ?), "
                     "alias_key = COALESCE(alias_key, ?) WHERE id = ?", (now, ek, ak, r["id"]))
        return {"times": r["times"] + 1, "first_ts": r["first_ts"], "covered": r["status"] == "covered"}
    conn.execute("INSERT INTO topics (name, entity_key, alias_key, first_ts, last_ts, times, status) "
                 "VALUES (?, ?, ?, ?, ?, 1, 'surfaced')", (name, ek, ak, now, now))
    return {"times": 1, "first_ts": now, "covered": False}


def cover(conn, name: str, now: int | None = None, covered: bool = True) -> int:
    """Mark topics matching `name` Covered (or back to surfaced). If nothing matches and you're covering,
    a Covered topic is created so it's blocked when it first shows up. Returns rows changed."""
    now = now or int(time.time())
    status = "covered" if covered else "surfaced"
    hits = [r for r in conn.execute("SELECT * FROM topics").fetchall()
            if similar(r["name"], name) or r["entity_key"] == name or r["alias_key"] == name]
    with conn:
        for r in hits:
            conn.execute("UPDATE topics SET status = ? WHERE id = ?", (status, r["id"]))
        if not hits and covered:
            conn.execute("INSERT INTO topics (name, first_ts, last_ts, times, status) VALUES (?, ?, ?, 0, 'covered')",
                         (name, now, now))
            return 1
    return len(hits)


def listing(conn, limit: int = 50) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT * FROM topics ORDER BY last_ts DESC LIMIT ?", (limit,))]


def ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"
