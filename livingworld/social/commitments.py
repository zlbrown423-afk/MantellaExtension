"""Mission commitments: what an NPC agreed to do with the player, and every change to it said out loud.

Dec 1 Ratway operation (audit doc WL1rkD93uEF247qCmeozeb, issue 5): Mjoll agreed to reconnoitre the Ratway and
work against the Thieves Guild, took the lead in talking, and then, inside the Ragged Flagon, the talk drifted to
Maven, civilian testimony and avoiding a fight without anyone saying the plan had changed. Nothing anywhere held
what she had agreed to.

Here one row (``commitment``, migration 032) holds the agreement and ``commitment_change`` every step after it:

* ``agreed``    the NPC agrees to an operation (mission, objective, tasks), in their own words;
* ``objection`` they disagree with one decision; the operation stands;
* ``proposal``  they propose another objective or method; the operation is being renegotiated;
* ``accepted`` / ``rejected``  the player's answer to the open proposal (an accepted one becomes the objective);
* ``withdrawn`` they pull out; ``done`` it is finished.

Written from the per-NPC extraction call that already runs after each conversation (no extra AI call), and only
from lines that exist and were said by the right person: the NPC for their own steps, the player for an answer.
The NPC's prompt shows what they agreed to and what is open, with one rule: they may argue, object, propose or
withdraw, but changing the objective means saying so and asking; until the player agrees, it stands. Nothing
makes them obedient. On the save timeline like everything else. Off with ``MANTELLA_LW_COMMITMENTS=0``.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field

ENV = "MANTELLA_LW_COMMITMENTS"
NPC_KINDS = ("agreed", "objection", "proposal", "withdrawn", "done")
PLAYER_KINDS = ("accepted", "rejected")
MAX_SHOWN = 2

EXTRACTION_SECTION = """
Commitments (only when {owner} and the player agree on a shared undertaking, or change one):
add "commitments": [{{"kind": "agreed|objection|proposal|withdrawn|done|accepted|rejected", "mission": "<short name>",
 "objective": "<what it is for, one sentence>", "tasks": ["<task>", ...], "text": "<what was said, short>", "line": <line number>}}]
- "agreed": {owner} clearly agrees to take part in an operation with the player (not small talk, not a passing
  errand like following, waiting, or carrying something). Give mission, objective and the tasks {owner} took on.
- "objection": {owner} disagrees with one decision but stays in. "proposal": {owner} proposes changing the objective
  or the approach. "withdrawn": {owner} pulls out. "done": it is finished.
- "accepted" / "rejected": the player's answer to {owner}'s proposal; "line" is the player's line.
- Use the same "mission" name as the agreement it belongs to. At most 3. Leave the list empty when none apply.
"""


def enabled() -> bool:
    return os.environ.get(ENV, "").strip().lower() not in {"0", "false", "no", "off"}


@dataclass
class Commitment:
    commit_id: int
    npc_id: int
    leader_id: int
    mission: str
    objective: str
    tasks: list[str]
    status: str                       # active | renegotiating | withdrawn | done
    objections: list[str] = field(default_factory=list)
    proposal: str | None = None


def _visible(db, sql: str, params: tuple) -> list:
    return db.execute(sql, params).fetchall()


def current(db, npc_id: int, leader_id: int | None = None) -> list[Commitment]:
    """The NPC's commitments the active save can see, newest first, with status worked out from their changes."""
    rows = _visible(db,
        "SELECT c.commit_id, c.npc_id, c.leader_id, c.mission, c.objective, c.tasks_json FROM commitment c"
        " JOIN v_timeline_scope s ON s.timeline_id = c.timeline_id AND c.created_gt <= s.cutoff_gt"
        " WHERE c.npc_id = ? AND (? IS NULL OR c.leader_id = ?) ORDER BY c.created_gt DESC, c.commit_id DESC",
        (npc_id, leader_id, leader_id))
    out = []
    for commit_id, npc, leader, mission, objective, tasks_json in rows:
        c = Commitment(commit_id, npc, leader, mission, objective, json.loads(tasks_json or "[]"), "active")
        for kind, text in _visible(db,
                "SELECT ch.kind, ch.text FROM commitment_change ch"
                " JOIN v_timeline_scope s ON s.timeline_id = ch.timeline_id AND ch.game_time <= s.cutoff_gt"
                " WHERE ch.commit_id = ? ORDER BY ch.game_time, ch.change_id", (commit_id,)):
            if kind == "objection":
                c.objections.append(text)
            elif kind == "proposal":
                c.status, c.proposal = "renegotiating", text
            elif kind == "accepted" and c.proposal:
                c.objective, c.status, c.proposal = c.proposal, "active", None
            elif kind == "rejected":
                c.status, c.proposal = "active", None
            elif kind == "withdrawn":
                c.status = "withdrawn"
            elif kind == "done":
                c.status = "done"
            elif kind == "agreed" and c.status == "withdrawn":
                c.status = "active"
        out.append(c)
    return out


def _match(open_ones: list[Commitment], mission: str) -> Commitment | None:
    key = " ".join((mission or "").lower().split())
    for c in open_ones:
        if " ".join(c.mission.lower().split()) == key:
            return c
    return open_ones[0] if open_ones and not key else None


def apply(db, timeline: int, owner_id: int, player_id: int | None, items: list, by_seq: dict, conv_id: int,
          game_time: float, rejected: list[str]) -> int:
    """Write the commitments the extraction found for ``owner_id``. Returns how many steps were written."""
    if not enabled() or player_id is None or not isinstance(items, list):
        return 0
    written = 0
    for item in items[:3]:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or "").strip().lower()
        try:
            line = by_seq.get(int(item.get("line")))
        except (TypeError, ValueError):
            line = None
        speaker = owner_id if kind in NPC_KINDS else player_id if kind in PLAYER_KINDS else None
        if speaker is None:
            rejected.append(f"commitment of unknown kind: {item}")
            continue
        if line is None or line.speaker_id != speaker:
            rejected.append(f"commitment step not said on that line by the right person: {item}")
            continue
        mission = " ".join(str(item.get("mission") or "").split())[:80]
        text = " ".join(str(item.get("text") or "").split())[:240]
        open_ones = [c for c in current(db, owner_id, player_id) if c.status in ("active", "renegotiating")]
        found = _match(open_ones, mission)
        if kind == "agreed":
            if found is not None:
                continue   # agreeing again to what they already agreed to adds nothing
            objective = " ".join(str(item.get("objective") or text or mission).split())[:240]
            if not mission or not objective:
                rejected.append(f"agreement without a mission or objective: {item}")
                continue
            tasks = [" ".join(str(t).split())[:120] for t in (item.get("tasks") or []) if str(t).strip()][:6]
            cid = db.execute("INSERT INTO commitment (timeline_id, npc_id, leader_id, mission, objective, tasks_json,"
                             " conv_id, utt_id, created_gt) VALUES (?,?,?,?,?,?,?,?,?)",
                             (timeline, owner_id, player_id, mission, objective, json.dumps(tasks), conv_id,
                              line.utt_id, game_time)).lastrowid
            db.execute("INSERT INTO commitment_change (commit_id, timeline_id, kind, text, by_id, utt_id, game_time)"
                       " VALUES (?,?,?,?,?,?,?)", (cid, timeline, "agreed", text or objective, owner_id, line.utt_id,
                                                   game_time))
            written += 1
            continue
        if found is None:
            rejected.append(f"commitment step with no open agreement to belong to: {item}")
            continue
        if kind in PLAYER_KINDS and found.status != "renegotiating":
            continue   # nothing open to answer
        if kind == "proposal" and not text:
            text = " ".join(str(item.get("objective") or "").split())[:240]
        db.execute("INSERT INTO commitment_change (commit_id, timeline_id, kind, text, by_id, utt_id, game_time)"
                   " VALUES (?,?,?,?,?,?,?)", (found.commit_id, timeline, kind, text, speaker, line.utt_id, game_time))
        written += 1
    return written


def prompt_lines(db, npc_id: int, name: str, player_id: int, player: str) -> list[str]:
    """What ``name`` agreed to with the player and what is open, for their prompt."""
    if not enabled():
        return []
    shown = [c for c in current(db, npc_id, player_id) if c.status in ("active", "renegotiating")][:MAX_SHOWN]
    out = []
    for c in shown:
        tasks = f" {name} took on: {'; '.join(c.tasks)}." if c.tasks else ""
        out.append(f"{name} agreed with {player} to the {c.mission}: {c.objective}.{tasks}")
        if c.objections:
            out.append(f"{name} has objected along the way: {'; '.join(c.objections[-3:])}. The objective still stands.")
        if c.status == "renegotiating" and c.proposal:
            out.append(f"{name} has proposed a change ({c.proposal}); {player} has not agreed to it yet, so the "
                       f"original objective stands until they do.")
    if out:
        out.append(f"{name} keeps their own judgement: they may disagree, argue, propose another way or pull out. "
                   f"But {name} does not quietly steer away from what was agreed: changing the objective means "
                   f"saying so plainly and asking {player}.")
    return out
