"""Social scenes in the world database (migration 042). Every function takes an open connection (inside the
caller's transaction) and touches only the two scene tables, ``world_event`` and ``decision_trace``."""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone

OPEN = ("active", "suspended")


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def seconds_since(iso: str | None) -> float:
    if not iso:
        return 0.0
    try:
        then = datetime.strptime(iso, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return 0.0
    return (datetime.now(timezone.utc) - then).total_seconds()


@dataclass
class Scene:
    scene_id: int
    timeline_id: int
    conv_id: int | None
    origin: str
    location: str
    status: str
    end_reason: str | None
    subject: str | None
    lines: int
    silent_ticks: int
    started_gt: float
    ended_gt: float | None
    started_at: str


_COLUMNS = ("scene_id, timeline_id, conv_id, origin, location, status, end_reason, subject, lines, silent_ticks,"
            " started_gt, ended_gt, started_at")


def get(db, scene_id: int) -> Scene | None:
    row = db.execute(f"SELECT {_COLUMNS} FROM social_scene WHERE scene_id = ?", (scene_id,)).fetchone()
    return Scene(*row) if row else None


def open_scene(db) -> Scene | None:
    """The open scene on the active timeline, if any."""
    row = db.execute(f"SELECT {_COLUMNS} FROM social_scene WHERE status <> 'ended' AND timeline_id ="
                     " (SELECT timeline_id FROM timeline WHERE is_active = 1) ORDER BY scene_id DESC LIMIT 1").fetchone()
    return Scene(*row) if row else None


def create(db, conv_id: int | None, origin: str, location: str, members: list[int], gt: float) -> Scene:
    timeline = db.execute("SELECT timeline_id FROM timeline WHERE is_active = 1").fetchone()[0]
    scene_id = db.execute(
        "INSERT INTO social_scene (timeline_id, conv_id, origin, location, started_gt, last_turn_at) VALUES (?,?,?,?,?,?)",
        (timeline, conv_id, origin, location or "Skyrim", gt, now_iso())).lastrowid
    for npc_id in members:
        db.execute("INSERT INTO social_scene_member (scene_id, npc_id, joined_gt) VALUES (?,?,?)", (scene_id, npc_id, gt))
    event(db, timeline, "social.scene_start", location, members, {"scene_id": scene_id, "origin": origin,
                                                                 "conv_id": conv_id}, gt)
    return get(db, scene_id)


def members(db, scene_id: int, present_only: bool = True) -> list[dict]:
    rows = db.execute(
        "SELECT m.npc_id, n.display_name, m.engagement, m.lines, m.left_gt, m.left_reason FROM social_scene_member m"
        " JOIN npc n ON n.npc_id = m.npc_id WHERE m.scene_id = ?" + (" AND m.left_gt IS NULL" if present_only else "")
        + " ORDER BY m.npc_id", (scene_id,)).fetchall()
    return [{"npc_id": r[0], "name": r[1], "engagement": r[2], "lines": r[3], "left_gt": r[4], "left_reason": r[5]}
            for r in rows]


def set_status(db, scene_id: int, status: str, gt: float) -> None:
    scene = get(db, scene_id)
    if scene is None or scene.status == status or scene.status == "ended":
        return
    db.execute("UPDATE social_scene SET status = ?, last_turn_at = ? WHERE scene_id = ?", (status, now_iso(), scene_id))
    kind = "social.scene_suspend" if status == "suspended" else "social.scene_resume"
    event(db, scene.timeline_id, kind, scene.location, [m["npc_id"] for m in members(db, scene_id)],
          {"scene_id": scene_id}, gt)


def line_spoken(db, scene_id: int, speaker_id: int, seq: int | None, engagement: dict[int, float],
                subject: str | None) -> None:
    db.execute("UPDATE social_scene SET lines = lines + 1, silent_ticks = 0, last_turn_at = ?,"
               " subject = COALESCE(?, subject) WHERE scene_id = ?", (now_iso(), subject, scene_id))
    db.execute("UPDATE social_scene_member SET lines = lines + 1, last_line_seq = ? WHERE scene_id = ? AND npc_id = ?",
               (seq, scene_id, speaker_id))
    set_engagement(db, scene_id, engagement)


def set_engagement(db, scene_id: int, engagement: dict[int, float]) -> None:
    for npc_id, value in engagement.items():
        db.execute("UPDATE social_scene_member SET engagement = ? WHERE scene_id = ? AND npc_id = ?",
                   (max(0.0, min(1.0, value)), scene_id, npc_id))


def silent_tick(db, scene_id: int) -> int:
    db.execute("UPDATE social_scene SET silent_ticks = silent_ticks + 1 WHERE scene_id = ?", (scene_id,))
    return db.execute("SELECT silent_ticks FROM social_scene WHERE scene_id = ?", (scene_id,)).fetchone()[0]


def member_left(db, scene_id: int, npc_id: int, reason: str, gt: float) -> None:
    cur = db.execute("UPDATE social_scene_member SET left_gt = ?, left_reason = ? WHERE scene_id = ? AND npc_id = ?"
                     " AND left_gt IS NULL", (gt, reason, scene_id, npc_id))
    if cur.rowcount:
        scene = get(db, scene_id)
        event(db, scene.timeline_id, "social.scene_leave", scene.location, [npc_id],
              {"scene_id": scene_id, "reason": reason}, gt)


def end(db, scene_id: int, reason: str, gt: float | None) -> bool:
    scene = get(db, scene_id)
    if scene is None or scene.status == "ended":
        return False
    gt = scene.started_gt if gt is None else max(gt, scene.started_gt)
    db.execute("UPDATE social_scene SET status = 'ended', end_reason = ?, ended_gt = ? WHERE scene_id = ?",
               (reason, gt, scene_id))
    event(db, scene.timeline_id, "social.scene_end", scene.location, [m["npc_id"] for m in members(db, scene_id, False)],
          {"scene_id": scene_id, "reason": reason, "lines": scene.lines}, gt)
    return True


def end_all_open(db, reason: str) -> list[int]:
    """Ends every open scene on any timeline (a save load: none of them can go on)."""
    ids = [r[0] for r in db.execute("SELECT scene_id FROM social_scene WHERE status <> 'ended'").fetchall()]
    for scene_id in ids:
        end(db, scene_id, reason, None)
    return ids


def scene_for_conversation(db, conv_id: int) -> Scene | None:
    row = db.execute(f"SELECT {_COLUMNS} FROM social_scene WHERE conv_id = ? ORDER BY scene_id DESC LIMIT 1",
                     (conv_id,)).fetchone()
    return Scene(*row) if row else None


def pair_last_gt(db, a: int, b: int) -> float | None:
    row = db.execute("SELECT last_gt FROM v_social_pair_last WHERE npc_a = ? AND npc_b = ?",
                     (min(a, b), max(a, b))).fetchone()
    return row[0] if row else None


def event(db, timeline: int, etype: str, location: str | None, actors: list[int], payload: dict, gt: float) -> int:
    return db.execute("INSERT INTO world_event (timeline_id, type, location, actors_json, payload_json, source, game_time)"
                      " VALUES (?,?,?,?,?,'sim',?)", (timeline, etype, location, json.dumps(actors), json.dumps(payload),
                                                       gt)).lastrowid


def trace(db, npc_id: int, summary: str, inputs: dict, gt: float) -> None:
    """A debug decision record (MANTELLA_LW_SOCIAL_DEBUG=1): why this NPC did or did not speak."""
    timeline = db.execute("SELECT timeline_id FROM timeline WHERE is_active = 1").fetchone()[0]
    db.execute("INSERT INTO decision_trace (timeline_id, npc_id, summary, inputs_json, game_time) VALUES (?,?,?,?,?)",
               (timeline, npc_id, summary, json.dumps(inputs), gt))
