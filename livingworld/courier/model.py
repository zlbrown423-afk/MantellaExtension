"""The courier network's shared vocabulary: rules data, holds and travel, a sender's profile, the relationship and
its stage, the correspondence record, and the letter's life (state changes).

A sender's profile: traits from their bio (``social/traits.py``) unless ``data/courier.json`` names them (rulers and
commanders whose character a bio rule would miss). Stage is conceptual, read fresh each time and never stored:
acquaintance or subordinate -> trusted associate -> confidant -> political peer.
"""
from __future__ import annotations

import json
import os
from collections import deque
from dataclasses import dataclass
from functools import lru_cache

from livingworld.store.minors import is_child

DATA = os.path.join(os.path.dirname(__file__), "data", "courier.json")

CATEGORIES = ("personal", "political", "royal_summons", "military_dispatch", "diplomatic_invitation", "counsel",
              "warning", "emergency", "private_meeting")
STATES = ("queued", "dispatched", "delivered", "read", "accepted", "deferred", "declined", "replied", "met", "missed",
          "ignored", "expired", "failed", "lost", "withdrawn")
WAITING = ("queued", "failed")                 # not yet with a courier
IN_FLIGHT = ("dispatched",)
OPEN_FOR_PLAYER = ("delivered", "read", "deferred")     # the player holds it and has not settled it
SUMMONS_OPEN = ("accepted", "deferred")                  # the player said they would come
FINAL = ("met", "missed", "ignored", "expired", "lost", "withdrawn", "declined", "replied")
STAGES = ("acquaintance", "subordinate", "associate", "confidant", "peer")
STAGE_RANK = {"acquaintance": 0, "subordinate": 0, "associate": 1, "confidant": 2, "peer": 3}
DIMS = ("trust", "affinity", "respect", "familiarity", "admiration", "fear", "suspicion")
URGENCY_WORDS = {1: "routine", 2: "important", 3: "urgent", 4: "critical"}


@lru_cache(maxsize=1)
def rules() -> dict:
    with open(DATA, encoding="utf-8") as f:
        return json.load(f)


def urgency_rule(level: int) -> dict:
    return rules()["urgency"][str(max(1, min(4, int(level))))]


def category_rule(cat: str) -> dict:
    return rules()["categories"][cat]


def validate() -> list[str]:
    """Problems in the rules data (an empty list when it is sound)."""
    out = []
    r = rules()
    for cat in CATEGORIES:
        if cat not in r["categories"]:
            out.append(f"category {cat} has no rule")
    for cat, c in r["categories"].items():
        if cat not in CATEGORIES:
            out.append(f"unknown category {cat}")
        if c["stage"] not in STAGES:
            out.append(f"{cat}: unknown stage {c['stage']}")
        for dim in c["needs"]:
            if dim not in DIMS:
                out.append(f"{cat}: unknown dimension {dim}")
    holds = r["holds"]
    for name, h in holds.items():
        for b in h["borders"]:
            if b not in holds or name not in holds[b]["borders"]:
                out.append(f"hold border {name}-{b} is not two-way")
    for key, p in r["correspondents"].items():
        if p.get("hold") and p["hold"] not in holds:
            out.append(f"{key}: unknown hold {p['hold']}")
    return out


# ---- people ----

def timeline(db) -> int:
    return db.execute("SELECT timeline_id FROM timeline WHERE is_active = 1").fetchone()[0]


def player_id(db) -> int | None:
    row = db.execute("SELECT npc_id FROM npc WHERE is_player = 1").fetchone()
    return row[0] if row else None


def name_of(db, npc_id: int | None, default: str = "someone") -> str:
    if npc_id is None:
        return default
    row = db.execute("SELECT display_name FROM npc WHERE npc_id = ?", (npc_id,)).fetchone()
    return row[0] if row else default


def table_exists(db, name: str) -> bool:
    return db.execute("SELECT 1 FROM sqlite_master WHERE name = ? AND type IN ('table','view')", (name,)).fetchone() is not None


def may_write(db, npc_id: int | None) -> bool:
    """Only adult non-player people write letters."""
    if npc_id is None:
        return False
    row = db.execute("SELECT is_player FROM npc WHERE npc_id = ?", (npc_id,)).fetchone()
    return bool(row) and not row[0] and not is_child(db, npc_id)


def figure_key(db, npc_id: int) -> str | None:
    try:
        from livingworld.diplomacy import figures as F
    except Exception:   # the diplomacy package is not on every install
        return None
    f = F.figure_of(db, npc_id)
    return f.key if f else None


def figure_npc(db, key: str) -> int | None:
    try:
        from livingworld.diplomacy import figures as F
    except Exception:
        return None
    f = F.figure(key)
    return F.npc_for(db, f) if f else None


@dataclass(frozen=True)
class Profile:
    npc_id: int
    name: str
    figure: str | None
    pride: float
    patience: float
    duty: float
    reserve: float
    warmth: float
    honor: float
    bold: float
    authority: str            # ruler | commander | official | commoner
    seat: str | None
    hold: str | None
    voice: str                # royal | military | courtly | plain | warm
    counsel_style: str        # open | private


def profile(db, npc_id: int) -> Profile:
    from livingworld.social.traits import traits_of
    t = traits_of(db, npc_id)
    key = figure_key(db, npc_id)
    over = rules()["correspondents"].get(key or "", {})
    pride = over.get("pride", round((t["dominance"] + t["bold"] + t["honor"]) / 3.0, 3))
    patience = over.get("patience", round(1.0 - 0.7 * t["temper"] - 0.15 * t["anxiety"], 3))
    duty = over.get("duty", round((t["loyal"] + t["law"]) / 2.0, 3))
    home = db.execute("SELECT home_location FROM npc WHERE npc_id = ?", (npc_id,)).fetchone()
    hold = over.get("hold") or hold_of((home[0] if home else None) or "")
    authority = over.get("authority") or ("commander" if t["law"] >= 0.7 and t["bold"] >= 0.6 else "commoner")
    voice = over.get("voice") or ("warm" if t["warmth"] >= 0.6 else "military" if authority == "commander" else "plain")
    return Profile(npc_id, name_of(db, npc_id), key, float(pride), float(max(0.0, min(1.0, patience))), float(duty),
                   float(t["reserve"]), float(t["warmth"]), float(t["honor"]), float(t["bold"]), authority,
                   over.get("seat") or (home[0] if home and home[0] else None), hold, voice,
                   over.get("counsel_style", "private" if pride >= 0.7 else "open"))


# ---- holds and travel ----

def hold_of(place: str | None) -> str | None:
    p = (place or "").lower()
    if not p:
        return None
    for hold, h in rules()["holds"].items():
        if p == hold.lower() or any(town in p for town in h["places"]):
            return hold
    return None


def hops(a: str | None, b: str | None) -> int:
    """Holds crossed between two holds (1 when either is unknown: a courier still has a road to ride)."""
    if not a or not b:
        return 1
    if a == b:
        return 0
    holds = rules()["holds"]
    seen, todo = {a}, deque([(a, 0)])
    while todo:
        h, d = todo.popleft()
        for nxt in holds.get(h, {}).get("borders", []):
            if nxt == b:
                return d + 1
            if nxt not in seen:
                seen.add(nxt)
                todo.append((nxt, d + 1))
    return 3


def travel_days(urgency: int, from_hold: str | None, to_hold: str | None) -> float:
    u = urgency_rule(urgency)
    return round(u["travel_base"] + u["travel_hop"] * hops(from_hold, to_hold), 4)


def player_place(db) -> str | None:
    """Where the player was last known to be (the last conversation's location)."""
    row = db.execute("SELECT c.location FROM conversation c JOIN v_timeline_scope s ON s.timeline_id = c.timeline_id"
                     " AND c.started_gt <= s.cutoff_gt ORDER BY c.started_gt DESC, c.conv_id DESC LIMIT 1").fetchone()
    return row[0] if row else None


# ---- relationship, record, stage ----

def relation(db, sender: int, player: int) -> dict[str, float]:
    row = db.execute("SELECT trust, affinity, respect, familiarity, admiration, fear, suspicion FROM v_relationship"
                     " WHERE from_id = ? AND to_id = ?", (sender, player)).fetchone()
    if not row:
        return {d: 0.0 for d in DIMS}
    return {d: round(float(row[i] or 0.0), 4) for i, d in enumerate(DIMS)}


def last_talk(db, sender: int, player: int) -> float | None:
    row = db.execute(
        "SELECT MAX(c.started_gt) FROM conversation c JOIN v_timeline_scope s ON s.timeline_id = c.timeline_id"
        " AND c.started_gt <= s.cutoff_gt JOIN participant a ON a.conv_id = c.conv_id AND a.npc_id = ?"
        " JOIN participant b ON b.conv_id = c.conv_id AND b.npc_id = ?", (sender, player)).fetchone()
    return row[0] if row and row[0] is not None else None


@dataclass(frozen=True)
class Record:
    """What has passed between a sender and the player by courier."""
    sent: int = 0
    answered: int = 0           # came, wrote back, or asked for later
    met: int = 0
    declined: int = 0
    ignored: int = 0            # delivered and left unanswered past the deadline, or accepted and never came
    counsel_answered: int = 0   # requests for counsel the player answered
    disagreed: int = 0          # written replies that disagreed
    last_sent_gt: float | None = None

    @property
    def reliance(self) -> float:
        """How much the sender has come to rely on the player's answers (0..0.3)."""
        return max(0.0, min(0.3, 0.06 * self.counsel_answered + 0.03 * self.met - 0.05 * self.ignored))


def record(db, sender: int, player: int, since: float | None = None) -> Record:
    rows = db.execute("SELECT m.msg_id, m.category, m.created_gt FROM v_courier_message m WHERE m.sender_id = ?"
                      " AND m.recipient_id = ? AND (? IS NULL OR m.created_gt >= ?)",
                      (sender, player, since, since)).fetchall()
    if not rows:
        return Record()
    sent = len(rows)
    answered = met = declined = ignored = counsel = disagreed = 0
    for msg_id, cat, _gt in rows:
        states = [(r[0], r[1]) for r in db.execute("SELECT state, detail FROM v_courier_message_change WHERE msg_id = ?",
                                                   (msg_id,))]
        names = {s for s, _ in states}
        if names & {"accepted", "replied", "deferred", "met"}:
            answered += 1
            if cat in ("counsel", "private_meeting") and names & {"replied", "met"}:
                counsel += 1
        met += "met" in names
        declined += "declined" in names
        ignored += bool(names & {"ignored", "missed"})
        disagreed += any(s == "replied" and d.startswith("disagree") for s, d in states)
    return Record(sent, answered, met, declined, ignored, counsel, disagreed, max(r[2] for r in rows))


def holds_office(db, player: int) -> bool:
    """The player holds a post (law office_term) or a charter: the standing a political peer needs."""
    if table_exists(db, "v_office_term") and db.execute(
            "SELECT 1 FROM v_office_term WHERE holder_id = ? AND status = 'active' LIMIT 1", (player,)).fetchone():
        return True
    return table_exists(db, "v_charter") and db.execute("SELECT 1 FROM v_charter LIMIT 1").fetchone() is not None


def stage(db, sender: int, player: int, rel: dict | None = None, rec: Record | None = None,
          prof: Profile | None = None) -> str:
    rel = rel or relation(db, sender, player)
    rec = rec or record(db, sender, player)
    prof = prof or profile(db, sender)
    score = 0.4 * rel["trust"] + 0.35 * rel["respect"] + 0.25 * rel["familiarity"] + rec.reliance
    if score >= 0.6 and (rel["respect"] >= 0.5 or holds_office(db, player)):
        return "peer"
    if score >= 0.42:
        return "confidant"
    if score >= 0.2:
        return "associate"
    return "subordinate" if prof.authority in ("ruler", "commander") else "acquaintance"


# ---- the letter's life ----

def change(db, msg_id: int, state: str, gt: float, detail: str = "") -> None:
    if state not in STATES:
        raise ValueError(f"unknown courier state {state}")
    db.execute("INSERT INTO courier_message_change (timeline_id, msg_id, state, detail, game_time) VALUES (?,?,?,?,?)",
               (timeline(db), msg_id, state, detail[:300], gt))


def message(db, msg_id: int):
    return db.execute("SELECT * FROM v_courier_message WHERE msg_id = ?", (msg_id,)).fetchone()


def states_of(db, msg_id: int) -> list[str]:
    return [r[0] for r in db.execute("SELECT state FROM v_courier_message_change WHERE msg_id = ?"
                                     " ORDER BY game_time, change_id", (msg_id,))]


def messages(db, states: tuple[str, ...], recipient: int | None = None) -> list:
    marks = ",".join("?" * len(states))
    sql = f"SELECT * FROM v_courier_message WHERE state IN ({marks})"
    args: list = list(states)
    if recipient is not None:
        sql += " AND recipient_id = ?"
        args.append(recipient)
    return db.execute(sql + " ORDER BY urgency DESC, created_gt, msg_id", args).fetchall()
