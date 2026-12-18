"""The store side of companion initiative: who a companion is, what they took part in, what they said before.

Every read goes through the timeline views, so a loaded older save sees only what happened before it. A companion's
memories and the lines they heard are read for that companion alone (holder = speaker), and a line is only ever
quoted with the speaker the record gives it (``utterance.speaker_id``), never by guess.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from livingworld.initiative.observe import Actor
from livingworld.store.minors import is_child

WORD = re.compile(r"[A-Za-z']+")


def _has(db, name: str) -> bool:
    return db.execute("SELECT 1 FROM sqlite_master WHERE name = ? AND type IN ('table','view')", (name,)).fetchone() is not None


def timeline(db) -> int:
    row = db.execute("SELECT timeline_id FROM timeline WHERE is_active = 1").fetchone()
    return int(row[0]) if row else 1


def player_id(db) -> int | None:
    row = db.execute("SELECT npc_id FROM npc WHERE is_player = 1").fetchone()
    return int(row[0]) if row else None


def player_name(db, default: str = "the player") -> str:
    row = db.execute("SELECT display_name FROM npc WHERE is_player = 1").fetchone()
    return str(row[0]) if row and row[0] else default


def npc_for(db, actor: Actor) -> int | None:
    """The store's id for an actor from the poll (read only: an actor never met in talk has none)."""
    row = db.execute("SELECT npc_id FROM npc WHERE plugin = ? AND base_form_id = ? AND ref_form_id = ?",
                     (actor.base_plugin, actor.base_local, actor.ref_key)).fetchone()
    if row:
        return int(row[0])
    if _has(db, "npc_ref_alias"):
        row = db.execute("SELECT npc_id FROM npc_ref_alias WHERE plugin = ? AND base_form_id = ? AND ref_form_id = ?",
                         (actor.base_plugin, actor.base_local, actor.ref_key)).fetchone()
        if row:
            return int(row[0])
    row = db.execute("SELECT npc_id FROM npc WHERE ref_form_id = ? AND is_player = 0", (actor.ref_key,)).fetchone()
    return int(row[0]) if row else None


def adult(db, npc_id: int | None) -> bool:
    return npc_id is None or not is_child(db, npc_id)


def bio_and_traits(db, npc_id: int | None) -> tuple[str, dict[str, float]]:
    if npc_id is None:
        return "", {}
    row = db.execute("SELECT bio, traits_json FROM persona_version WHERE npc_id = ? ORDER BY version DESC LIMIT 1",
                     (npc_id,)).fetchone()
    if not row:
        return "", {}
    try:
        traits = {k: float(v) for k, v in json.loads(row[1] or "{}").items() if isinstance(v, (int, float))}
    except (ValueError, TypeError, AttributeError):
        traits = {}
    return str(row[0] or ""), traits


def home_of(db, npc_id: int | None) -> str:
    if npc_id is None:
        return ""
    row = db.execute("SELECT home_location FROM npc WHERE npc_id = ?", (npc_id,)).fetchone()
    return str(row[0] or "") if row else ""


# ---- what was said before -------------------------------------------------------------------------------------

@dataclass(frozen=True)
class PastRemark:
    remark_id: int
    npc_id: int | None
    speaker_name: str
    category: str
    topic_key: str
    kind: str
    state: str | None
    said: str | None
    game_time: float


def _remark(row) -> PastRemark:
    return PastRemark(int(row["remark_id"]), row["npc_id"], str(row["speaker_name"]), str(row["category"]),
                      str(row["topic_key"]), str(row["kind"]), row["state"], row["said"], float(row["game_time"]))


def recent_remarks(db, since_gt: float, npc_id: int | None = None, limit: int = 30) -> list[PastRemark]:
    if not _has(db, "v_initiative_remark"):
        return []
    if npc_id is None:
        rows = db.execute("SELECT * FROM v_initiative_remark WHERE game_time >= ? ORDER BY game_time DESC LIMIT ?",
                          (since_gt, limit)).fetchall()
    else:
        rows = db.execute("SELECT * FROM v_initiative_remark WHERE npc_id = ? AND game_time >= ?"
                          " ORDER BY game_time DESC LIMIT ?", (npc_id, since_gt, limit)).fetchall()
    return [_remark(r) for r in rows]


def topic_used(db, topic_key: str, since_gt: float, npc_id: int | None = None) -> bool:
    """Was this topic raised since then (by anyone, or by this speaker)? Dropped offers do not count."""
    if not _has(db, "v_initiative_remark"):
        return False
    sql = "SELECT 1 FROM v_initiative_remark WHERE topic_key = ? AND game_time >= ? AND COALESCE(state,'') <> 'dropped'"
    args: list[Any] = [topic_key, since_gt]
    if npc_id is not None:
        sql += " AND npc_id = ?"
        args.append(npc_id)
    return db.execute(sql + " LIMIT 1", args).fetchone() is not None


def own_recent_lines(db, npc_id: int | None, since_gt: float, limit: int = 6) -> list[str]:
    """What this companion said lately (initiative remarks and ordinary talk), newest first: never repeat these."""
    if npc_id is None:
        return []
    rows = db.execute(
        "SELECT u.text FROM v_utterance u JOIN conversation c ON c.conv_id = u.conv_id"
        " JOIN v_timeline_scope s ON s.timeline_id = u.timeline_id AND u.game_time <= s.cutoff_gt"
        " WHERE u.speaker_id = ? AND u.game_time >= ? ORDER BY u.game_time DESC, u.seq DESC LIMIT ?",
        (npc_id, since_gt, limit)).fetchall()
    return [str(r[0]) for r in rows if r[0]]


def last_talk_gt(db, npc_id: int | None, player: int | None) -> float | None:
    if npc_id is None or player is None:
        return None
    row = db.execute(
        "SELECT MAX(u.game_time) FROM v_utterance u"
        " JOIN v_timeline_scope s ON s.timeline_id = u.timeline_id AND u.game_time <= s.cutoff_gt"
        " JOIN participant a ON a.conv_id = u.conv_id AND a.npc_id = ?"
        " JOIN participant b ON b.conv_id = u.conv_id AND b.npc_id = ?", (npc_id, player)).fetchone()
    return float(row[0]) if row and row[0] is not None else None


def last_visit_gt(db, npc_id: int | None, location: str, before_gt: float) -> float | None:
    """When this companion was last in a conversation at this place (before the present visit)."""
    if npc_id is None or not location:
        return None
    row = db.execute(
        "SELECT MAX(c.started_gt) FROM conversation c JOIN v_timeline_scope s ON s.timeline_id = c.timeline_id"
        " AND c.started_gt <= s.cutoff_gt JOIN participant p ON p.conv_id = c.conv_id AND p.npc_id = ?"
        " WHERE lower(c.location) = lower(?) AND c.started_gt < ?", (npc_id, location, before_gt)).fetchone()
    return float(row[0]) if row and row[0] is not None else None


# ---- something on their mind ----------------------------------------------------------------------------------

@dataclass(frozen=True)
class HeardLine:
    utt_id: int
    text: str
    game_time: float
    location: str
    to_them: bool          # the player said it to this companion (addressee), not just in their hearing


def player_words(db, npc_id: int | None, player: int | None, now: float, min_age: float = 0.08,
                 max_age: float = 3.0, min_words: int = 6, limit: int = 12) -> list[HeardLine]:
    """Lines the *player* said in conversations this companion took part in, while the companion was there.

    The speaker comes from the record (``speaker_id`` = the player), so a line is never credited to anyone else;
    a conversation the companion was not in, or a line said before they joined or after they left, is never read."""
    if npc_id is None or player is None:
        return []
    rows = db.execute(
        "SELECT u.utt_id, u.text, u.game_time, c.location, u.addressee_id FROM v_utterance u"
        " JOIN v_timeline_scope s ON s.timeline_id = u.timeline_id AND u.game_time <= s.cutoff_gt"
        " JOIN conversation c ON c.conv_id = u.conv_id"
        " JOIN participant p ON p.conv_id = u.conv_id AND p.npc_id = ?"
        " WHERE u.speaker_id = ? AND u.game_time BETWEEN ? AND ?"
        " AND p.joined_seq <= u.seq AND (p.left_seq IS NULL OR p.left_seq > u.seq)"
        " ORDER BY u.game_time DESC LIMIT 80",
        (npc_id, player, now - max_age, now - min_age)).fetchall()
    out = []
    for r in rows:
        text = str(r[1] or "").strip()
        if len(WORD.findall(text)) < min_words or text.lower().startswith("debug"):
            continue
        out.append(HeardLine(int(r[0]), text, float(r[2]), str(r[3] or ""),
                             r[4] is not None and int(r[4]) == int(npc_id)))
        if len(out) >= limit:
            break
    return out


@dataclass(frozen=True)
class OwnMemory:
    mem_id: int
    content: str
    occurred_gt: float
    importance: float
    valence: float


def own_memories(db, npc_id: int | None, about: int | None, now: float, max_age: float = 3.0,
                 min_importance: float = 0.5, limit: int = 5) -> list[OwnMemory]:
    """This companion's own memories about the player, recent and weighty (never another person's)."""
    if npc_id is None or about is None:
        return []
    rows = db.execute(
        "SELECT mem_id, content, occurred_gt, importance, valence, about_ids_json FROM v_visible_memory"
        " WHERE owner_id = ? AND occurred_gt BETWEEN ? AND ? AND importance >= ? AND created_by <> 'seed'"
        " ORDER BY importance DESC, occurred_gt DESC LIMIT 40", (npc_id, now - max_age, now, min_importance)).fetchall()
    out = []
    for r in rows:
        try:
            about_ids = {int(x) for x in json.loads(r[5] or "[]")}
        except (ValueError, TypeError):
            about_ids = set()
        if about not in about_ids:
            continue
        out.append(OwnMemory(int(r[0]), str(r[1]), float(r[2]), float(r[3]), float(r[4] or 0.0)))
        if len(out) >= limit:
            break
    return out


def open_objections(db, npc_id: int | None, player: int | None) -> list[tuple[int, str, str]]:
    """Objections this companion raised to a plan with the player that nobody settled: (commit_id, mission, text)."""
    if npc_id is None or player is None or not _has(db, "commitment_change"):
        return []
    rows = db.execute(
        "SELECT c.commit_id, c.mission, x.text, x.game_time FROM commitment c"
        " JOIN commitment_change x ON x.commit_id = c.commit_id AND x.kind = 'objection' AND x.by_id = ?"
        " JOIN v_timeline_scope s ON s.timeline_id = x.timeline_id AND x.game_time <= s.cutoff_gt"
        " WHERE c.leader_id = ? ORDER BY x.game_time DESC LIMIT 5", (npc_id, player)).fetchall()
    out = []
    for r in rows:
        settled = db.execute(
            "SELECT 1 FROM commitment_change y JOIN v_timeline_scope s ON s.timeline_id = y.timeline_id"
            " AND y.game_time <= s.cutoff_gt WHERE y.commit_id = ? AND y.game_time > ?"
            " AND y.kind IN ('accepted','rejected','withdrawn','done') LIMIT 1", (r[0], r[3])).fetchone()
        if not settled and r[2]:
            out.append((int(r[0]), str(r[1]), str(r[2])))
    return out


def grievance(db, npc_id: int | None, player: int | None, now: float, max_age: float = 2.0) -> tuple[int, str] | None:
    """A recent turn for the worse in how this companion sees the player, with the companion's own memory of why."""
    if npc_id is None or player is None:
        return None
    rows = db.execute(
        "SELECT c.change_id, c.deltas_json, c.cause_mem_id FROM relationship_change c"
        " JOIN v_timeline_scope s ON s.timeline_id = c.timeline_id AND c.game_time <= s.cutoff_gt"
        " WHERE c.from_id = ? AND c.to_id = ? AND c.game_time BETWEEN ? AND ? AND c.cause_mem_id IS NOT NULL"
        " ORDER BY c.game_time DESC LIMIT 10", (npc_id, player, now - max_age, now)).fetchall()
    for r in rows:
        try:
            d = json.loads(r[1] or "{}")
        except ValueError:
            continue
        drop = sum(float(d.get(k) or 0.0) for k in ("affinity", "trust", "respect"))
        if drop > -0.05:
            continue
        mem = db.execute("SELECT content FROM v_visible_memory WHERE mem_id = ? AND owner_id = ?",
                         (r[2], npc_id)).fetchone()
        if mem and mem[0]:
            return int(r[0]), str(mem[0])
    return None


@dataclass(frozen=True)
class Acquaintance:
    status: str
    affinity: float
    trust: float
    memory: str


def acquaintance(db, npc_id: int | None, other: int | None) -> Acquaintance | None:
    """How this companion knows another person: their relationship row and one memory of their own about them."""
    if npc_id is None or other is None or npc_id == other:
        return None
    rel = db.execute("SELECT r.status, v.affinity, v.trust FROM relationship r JOIN v_relationship v"
                     " ON v.from_id = r.from_id AND v.to_id = r.to_id WHERE r.from_id = ? AND r.to_id = ?",
                     (npc_id, other)).fetchone()
    mem = None
    for row in db.execute("SELECT content, about_ids_json FROM v_visible_memory WHERE owner_id = ?"
                          " ORDER BY importance DESC, occurred_gt DESC LIMIT 60", (npc_id,)).fetchall():
        try:
            if other in {int(x) for x in json.loads(row[1] or "[]")}:
                mem = str(row[0])
                break
        except (ValueError, TypeError):
            continue
    if rel is None and mem is None:
        return None
    return Acquaintance(str(rel[0]) if rel else "acquaintance", float(rel[1] or 0.0) if rel else 0.0,
                        float(rel[2] or 0.0) if rel else 0.0, mem or "")


# ---- the log ---------------------------------------------------------------------------------------------------

def log_remark(db, npc_id: int | None, speaker: str, category: str, topic_key: str, kind: str, location: str,
               facts: list[str], score: float, gt: float) -> int | None:
    if not _has(db, "initiative_remark"):
        return None
    cur = db.execute("INSERT INTO initiative_remark (timeline_id, npc_id, speaker_name, category, topic_key, kind,"
                     " location, facts_json, score, game_time) VALUES (?,?,?,?,?,?,?,?,?,?)",
                     (timeline(db), npc_id, speaker, category, topic_key, kind, location or "",
                      json.dumps(facts[:12]), round(float(score), 4), gt))
    change(db, int(cur.lastrowid), "offered", gt)
    return int(cur.lastrowid)


def change(db, remark_id: int | None, state: str, gt: float, text: str = "", conv_id: int | None = None) -> None:
    if remark_id is None or not _has(db, "initiative_remark_change"):
        return
    db.execute("INSERT INTO initiative_remark_change (timeline_id, remark_id, state, text, conv_id, game_time)"
               " VALUES (?,?,?,?,?,?)", (timeline(db), remark_id, state, (text or "")[:600], conv_id, gt))
