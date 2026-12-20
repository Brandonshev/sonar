"""v1.3: confidence floor, junk filter, topic queue (Covered) and the honest "nothing solid" digest."""
import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from sonar import db, run, topics
from sonar.outputs import digest, ntfy_alert
from sonar.scoring import confidence
from sonar.scoring.heat import DAY, score_all

NOW = 100 * DAY
NODE = {"id": "heat", "type": "scorer.heat", "enabled": True,
        "params": {"metrics": {"github": {"stars": 5}, "hackernews": {"points": 10}}}}


@pytest.fixture
def conn():
    return db.connect(":memory:")


def add(conn, source, ext, series, title=None, url=None):
    metric = {"github": "stars", "hackernews": "points"}[source]
    item_id = db.upsert_item(conn, source, {"kind": "x", "external_id": ext, "title": title or ext, "url": url},
                             now=NOW - max(series) * 3600)
    for h, v in series.items():
        db.add_snapshots(conn, item_id, {metric: v}, now=NOW - h * 3600)
    return item_id


def daily(start, per_day, jump, days=9):
    s = {d * 24: start + per_day * (days - d) for d in range(days, 0, -1)}
    s[0] = start + per_day * days + jump
    return s


def flags(conn):
    return {r["title"]: dict(r) for r in conn.execute(
        """SELECT i.title, c.confident, c.junk, s.reasons_json FROM confidence c
           JOIN items i ON i.id = c.item_id JOIN scores s ON s.item_id = c.item_id AND s.ts = c.ts""")}


def trends(conn):
    return [json.loads(r[0])["item"]["title"] for r in conn.execute(
        "SELECT payload_json FROM events WHERE type = 'trend.found'")]


# --- junk shape ---------------------------------------------------------------------------------

@pytest.mark.parametrize("title,source,junk", [
    ("Ask HN: How do I learn Rust?", "hackernews", True),
    ("What's the best laptop for uni?", "reddit", True),
    ("Need help with my resume", "reddit", True),
    ("I finally finished my first marathon", "reddit", True),
    ("Use code SAVE20 for a discount, link in bio", "reddit", True),
    ("OpenAI releases a new open-weights model", "hackernews", False),
    ("Show HN: A trend radar in 3,000 lines of Python", "hackernews", False),
    ("How do I learn Rust?", "github", False),           # not a post-title source
    ("Why is everyone saying 'six seven'?", "youtube", False),
])
def test_junk_shape(title, source, junk):
    assert confidence.junk_shape(title, source) is junk


# --- confidence floor in the scorer ------------------------------------------------------------

def test_big_single_source_spike_is_solid(conn):
    add(conn, "github", "small/fast", daily(40, 2, jump=570))          # ~285x usual, +570 stars
    score_all(conn, NODE, now=NOW)
    f = flags(conn)["small/fast"]
    assert f["confident"] == 1 and "big spike on github alone" in f["reasons_json"]
    assert trends(conn) == ["small/fast"]


def test_modest_single_source_climb_is_watched_not_called(conn):
    add(conn, "github", "steady/up", daily(1000, 10, jump=100))       # 10x usual, one source
    score_all(conn, NODE, now=NOW)
    f = flags(conn)["steady/up"]
    assert f["confident"] == 0 and "watching, not calling it yet" in f["reasons_json"]
    assert trends(conn) == []


def test_tiny_gain_fails_engagement_gate(conn):
    add(conn, "github", "tiny/blip", daily(0, 0.1, jump=20))          # 20x usual, but only 21 stars
    score_all(conn, NODE, now=NOW)
    assert flags(conn)["tiny/blip"]["confident"] == 0
    assert "below the confidence floor" in flags(conn)["tiny/blip"]["reasons_json"]


def test_junk_needs_a_second_source(conn):
    add(conn, "hackernews", "q1", daily(100, 5, jump=600), title="Ask HN: What should I build next?")
    score_all(conn, NODE, now=NOW)
    f = flags(conn)["Ask HN: What should I build next?"]
    assert f["junk"] == 1 and f["confident"] == 0
    assert "needs a second source" in f["reasons_json"]


def test_cross_source_corroboration_is_solid(conn):
    url = "https://github.com/acme/rocket"
    add(conn, "github", "acme/rocket", daily(1000, 10, jump=100), url=url)
    add(conn, "hackernews", "h1", daily(50, 5, jump=60), title="Rocket", url=url)
    score_all(conn, NODE, now=NOW)
    assert flags(conn)["acme/rocket"]["confident"] == 1
    assert "confirmed on hackernews" in flags(conn)["acme/rocket"]["reasons_json"]


def test_floor_can_be_switched_off(conn):
    add(conn, "github", "steady/up", daily(1000, 10, jump=100))
    node = {**NODE, "params": {**NODE["params"], "confidence": {"enabled": False}}}
    score_all(conn, node, now=NOW)
    assert flags(conn)["steady/up"]["confident"] == 1 and trends(conn) == ["steady/up"]


# --- topic queue ---------------------------------------------------------------------------------

def test_similar_names():
    assert topics.similar("Gemma 4 chat templates", "gemma 4 chat-templates")
    assert topics.similar("OpenAI Sora 3 launch event", "Sora 3 launch event OpenAI")
    assert not topics.similar("Sora 3", "Gemma 4")
    assert not topics.similar("AI", "AI agents")                    # too short to fuzzy-match


def test_repeat_surfacing_is_annotated(conn):
    item_id = add(conn, "github", "small/fast", daily(40, 2, jump=570))
    score_all(conn, NODE, now=NOW)
    # It cools off, then climbs again two days later.
    conn.execute("INSERT INTO scores VALUES (?, ?, 1, 1, '[]')", (item_id, NOW + 60))
    db.add_snapshots(conn, item_id, {"stars": 1000}, now=NOW + DAY)
    db.add_snapshots(conn, item_id, {"stars": 1010}, now=NOW + 2 * DAY)
    db.add_snapshots(conn, item_id, {"stars": 5000}, now=NOW + 3 * DAY)
    conn.commit()
    score_all(conn, NODE, now=NOW + 3 * DAY)
    events = [json.loads(r[0]) for r in conn.execute("SELECT payload_json FROM events WHERE type='trend.found' ORDER BY ts")]
    assert [e["surfaced"] for e in events] == [1, 2]
    assert any("surfaced 2nd time" in r for r in events[1]["reasons"])


def test_covered_topic_never_raises_a_trend(conn):
    topics.cover(conn, "small/fast")                                   # covered before it ever shows up
    add(conn, "github", "small/fast", daily(40, 2, jump=570))
    score_all(conn, NODE, now=NOW)
    assert trends(conn) == []
    assert "already made content" in flags(conn)["small/fast"]["reasons_json"]
    assert topics.listing(conn)[0]["status"] == "covered"


def test_renamed_story_stays_covered(conn):
    with conn:
        topics.surface(conn, {"title": "Gemma 4 chat templates", "entity_key": None, "alias_key": None}, now=NOW)
    topics.cover(conn, "Gemma 4 chat templates")
    assert topics.is_covered(conn, "gemma 4 chat-templates")
    r = topics.surface(conn, {"title": "Gemma 4 Chat Templates", "entity_key": None, "alias_key": None}, now=NOW + 1)
    assert r["covered"] and r["times"] == 2                           # resurfacing never un-covers
    assert topics.cover(conn, "Gemma 4 chat templates", covered=False) == 1
    assert not topics.is_covered(conn, "Gemma 4 chat templates")


def test_cli_cover_and_list(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SONAR_DB", str(tmp_path / "s.db"))
    assert run.main(["--cover", "Labubu"]) == 0
    assert run.main(["--topics"]) == 0
    out = capsys.readouterr().out
    assert "marked Covered" in out and "covered" in out and "Labubu" in out


# --- alerts and digest ---------------------------------------------------------------------------

def scored(conn, title, heat, confident, ts=NOW):
    item = db.upsert_item(conn, "github", {"kind": "repo", "external_id": title, "title": title, "category": "Rust",
                                           "url": f"https://github.com/{title}"}, now=ts - 3 * DAY)
    conn.execute("INSERT INTO scores VALUES (?, ?, ?, ?, ?)", (item, ts, heat, 90, json.dumps([f"{title} reason"])))
    conn.execute("INSERT INTO confidence VALUES (?, ?, ?, 0)", (item, ts, int(confident)))
    conn.commit()
    return item


def test_alerts_skip_unconfident_and_covered(conn):
    conn.execute("INSERT INTO scores VALUES (?, ?, 0, 0, '[]')", (scored(conn, "a/old", 0, True, ts=NOW - 3 * DAY), NOW - 3 * DAY))
    scored(conn, "a/solid", 50, True)
    scored(conn, "a/noise", 50, False)
    scored(conn, "a/covered", 50, True)
    topics.cover(conn, "a/covered")
    sent = []
    ntfy_alert.run(conn, {"id": "alerts", "params": {}}, now=NOW, send=lambda *a, **k: sent.append(a[0]))
    assert len(sent) == 1 and "a/solid" in sent[0]


def test_digest_says_nothing_solid(conn, tmp_path, monkeypatch):
    monkeypatch.setattr(digest, "ROOT", tmp_path)
    monkeypatch.delenv("SMTP_USER", raising=False)
    scored(conn, "weak/one", 8, False)
    sent = []
    digest.run(conn, {"id": "digest", "tz": "Australia/Sydney", "params": {}}, now=NOW,
               send=lambda *a, **kw: sent.append(a), email=lambda *a: None)
    day = datetime.fromtimestamp(NOW, ZoneInfo("Australia/Sydney")).strftime("%Y-%m-%d")
    html = (tmp_path / "data" / "digests" / f"{day}.html").read_text()
    assert "Nothing solid today" in html and "Closest weak signal" in html and "weak/one" in html
    assert "Nothing solid today (closest: weak/one)" in sent[0][1]


def test_digest_lists_solid_trends(conn, tmp_path, monkeypatch):
    monkeypatch.setattr(digest, "ROOT", tmp_path)
    monkeypatch.delenv("SMTP_USER", raising=False)
    scored(conn, "real/one", 12, True)
    digest.run(conn, {"id": "digest", "tz": "Australia/Sydney", "params": {}}, now=NOW,
               send=lambda *a, **kw: None, email=lambda *a: None)
    day = datetime.fromtimestamp(NOW, ZoneInfo("Australia/Sydney")).strftime("%Y-%m-%d")
    html = (tmp_path / "data" / "digests" / f"{day}.html").read_text()
    assert "Solid trends" in html and "Nothing solid" not in html
