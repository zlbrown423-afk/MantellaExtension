"""The player's answer, the meeting, and what the sender makes of it.

Each outcome writes the sender a first-person memory and a small relationship change shaped by their character, at
most 0.05 on any dimension per letter. A proud sender takes silence harder and asks less (``decide.py`` reads the
record); a patient or warm one shrugs; a dutiful commander keeps sending dispatches. Disagreeing in writing is not
punished: an honourable or bold sender respects candour, and the next letter may argue the point.

Answers to a diplomatic invitation are also the player's own written words, so they answer the existing
``dip_invitation`` (diplomacy meetings), as a spoken answer would.
"""
from __future__ import annotations

import json

from livingworld.courier import model as M
from livingworld.store.minors import is_child
from src import utils

logger = utils.get_logger()

RESPONSES = ("accept", "later", "decline", "reply", "aside")
STANCES = {"agree": "agreeing with me", "caution": "urging caution", "disagree": "disagreeing with me",
           "facts": "asking for more facts before they judge"}
PROMPT_STANCES = {"agree": "agreeing with you", "caution": "urging caution", "disagree": "disagreeing with you",
                  "facts": "asking for more facts before judging"}
CAP = 0.05


def feel(db, sender: int, player: int, deltas: dict, reason: str, gt: float) -> dict:
    deltas = {k: max(-CAP, min(CAP, round(float(v), 4))) for k, v in deltas.items()
              if k in ("trust", "affinity", "respect", "familiarity") and abs(v) >= 0.001}
    if not deltas or is_child(db, sender):
        return {}
    db.execute("INSERT OR IGNORE INTO relationship (from_id, to_id, status, updated_gt) VALUES (?,?,?,?)",
               (sender, player, "acquaintance", gt))
    db.execute("INSERT INTO relationship_change (timeline_id, from_id, to_id, deltas_json, reason, game_time)"
               " VALUES (?,?,?,?,?,?)", (M.timeline(db), sender, player, json.dumps(deltas, sort_keys=True),
                                         reason[:200], gt))
    return deltas


def remember(db, owner: int, player: int, content: str, gt: float, importance: float, valence: float,
             place: str | None = None) -> None:
    if is_child(db, owner):
        return
    db.execute("INSERT INTO memory (timeline_id, owner_id, kind, content, about_ids_json, location, occurred_gt,"
               " importance, valence, intensity, created_by, source_kind, confidence)"
               " VALUES (?, ?, 'episodic', ?, ?, ?, ?, ?, ?, ?, 'consolidation', 'experienced', 1.0)",
               (M.timeline(db), owner, content, json.dumps([player]), place, gt, importance,
                max(-1.0, min(1.0, valence)), min(1.0, abs(valence))))


def _log(db, msg, what: str, deltas: dict) -> None:
    logger.log(23, f"Living World courier [player] letter {msg['msg_id']} from {M.name_of(db, msg['sender_id'])}: {what};"
                   f" relationship {json.dumps(deltas, sort_keys=True) if deltas else 'unchanged'}")


def deadline(msg) -> float:
    d = msg["state_detail"] or ""
    if d.startswith("until:"):
        try:
            return float(d.split(":", 1)[1].split()[0])
        except ValueError:
            pass
    return msg["expires_gt"]


def _invitation(db, msg, status: str, gt: float) -> None:
    if msg["link_kind"] != "dip_invitation" or not M.table_exists(db, "v_dip_invitation"):
        return
    try:
        from livingworld.diplomacy import meetings
        inv = db.execute("SELECT * FROM v_dip_invitation WHERE inv_id = ?", (msg["link_id"],)).fetchone()
        if inv is None or inv["status"] in ("accepted", "declined", "withdrawn"):
            return
        meetings._inv_change(db, M.timeline(db), inv["inv_id"], status, gt)
        meetings.reassess(db, M.timeline(db), inv["meeting_id"], gt)
    except Exception:
        logger.exception("Living World courier: could not answer the diplomatic invitation; carrying on")


def answer(db, msg_id: int, response: str, stance: str | None, gt: float) -> str:
    """The player's answer to one letter. Returns a notification line ('' when nothing changed)."""
    msg = M.message(db, msg_id)
    if msg is None or response not in RESPONSES:
        return ""
    if msg["state"] not in ("delivered", "read"):
        return "That letter has already been answered." if msg["state"] in M.FINAL + M.SUMMONS_OPEN else ""
    sender, player = msg["sender_id"], msg["recipient_id"]
    prof = M.profile(db, sender)
    name, pname = prof.name, M.name_of(db, player)
    subj, place = msg["subject"], msg["meeting_place"]
    travel = M.travel_days(msg["urgency"], prof.hold, M.hold_of(M.player_place(db)))
    if response == "aside":
        if msg["state"] == "delivered":
            M.change(db, msg_id, "read", gt, "set aside")
        _log(db, msg, "set aside", {})
        return "You set the letter aside."
    if response == "accept":
        until = max(msg["expires_gt"], gt + 2.0 * travel + 1.0)
        M.change(db, msg_id, "accepted", gt, f"until:{until:.4f}")
        deltas = feel(db, sender, player, {"trust": 0.02, "familiarity": 0.01}, "answered my letter and will come", gt)
        remember(db, sender, player, f"{pname} answered my letter about {subj}: they will come"
                 + (f" to {place}." if place else "."), gt, 0.45, 0.25, place)
        _invitation(db, msg, "accepted", gt)
        _log(db, msg, f"accepted (until day {until:.1f})", deltas)
        return f"You send word to {name} that you will come" + (f" to {place}." if place else ".")
    if response == "later":
        until = max(msg["expires_gt"], gt) + M.urgency_rule(msg["urgency"])["valid_days"] * (0.5 + prof.patience)
        M.change(db, msg_id, "deferred", gt, f"until:{until:.4f}")
        d = {} if prof.patience >= 0.5 else {"respect": -0.01 * (1.0 + prof.pride)}
        if msg["urgency"] >= 3:
            d["trust"] = -0.01 * (1.0 - prof.patience)
        deltas = feel(db, sender, player, d, "asked to meet later", gt)
        remember(db, sender, player, f"{pname} wrote back about {subj}: they will come, but not yet.", gt, 0.35,
                 0.0 if prof.patience >= 0.5 else -0.15, place)
        _log(db, msg, f"deferred (until day {until:.1f})", deltas)
        return f"You ask {name} for a later meeting."
    if response == "decline":
        M.change(db, msg_id, "declined", gt)
        d: dict = {}
        if prof.pride >= 0.6:
            d["respect"] = -0.015 * prof.pride
        if msg["category"] in ("personal", "private_meeting"):
            d["affinity"] = -0.01 * (1.0 - prof.patience)
        if prof.warmth >= 0.65 and msg["category"] == "personal":
            d = {}
        deltas = feel(db, sender, player, d, "declined my letter", gt)
        remember(db, sender, player, f"{pname} declined my request about {subj}.", gt, 0.4,
                 -0.1 - 0.2 * prof.pride, place)
        _invitation(db, msg, "declined", gt)
        _log(db, msg, "declined", deltas)
        return f"You decline {name}'s request."
    # a written reply
    stance = stance if stance in STANCES else "facts"
    M.change(db, msg_id, "replied", gt, stance)
    d = {"familiarity": 0.01}
    if stance == "agree":
        d["trust"] = 0.02
    elif stance == "caution":
        d["respect"] = 0.01
    elif stance == "disagree":
        if prof.honor >= 0.6 or prof.bold >= 0.6 or prof.figure is not None:
            d["respect"] = 0.02
        else:
            d["affinity"] = -0.01
    if msg["category"] in ("counsel", "private_meeting"):
        d["trust"] = d.get("trust", 0.0) + 0.01
    deltas = feel(db, sender, player, d, f"wrote back, {STANCES[stance]}", gt)
    remember(db, sender, player, f"{pname} wrote back about {subj}, {STANCES[stance]}.", gt, 0.45,
             {"agree": 0.25, "caution": 0.1, "disagree": -0.05, "facts": 0.05}[stance], place)
    _log(db, msg, f"replied ({stance})", deltas)
    return f"You write back to {name}."


def ignored(db, msg, gt: float) -> None:
    """A letter that asked for an answer got none by its deadline."""
    sender, player = msg["sender_id"], msg["recipient_id"]
    prof = M.profile(db, sender)
    M.change(db, msg["msg_id"], "ignored", gt)
    scale = 0.5 if msg["category"] in ("military_dispatch", "warning", "emergency") else 1.0
    d = {"trust": -0.02 * (1.0 - prof.patience) * scale - 0.005,
         "respect": -0.015 * prof.pride * scale}
    if prof.warmth >= 0.65 and msg["category"] == "personal":
        d = {"affinity": -0.005}
    deltas = feel(db, sender, player, d, "left my letter unanswered", gt)
    remember(db, sender, player, f"I wrote to {M.name_of(db, player)} about {msg['subject']}; no answer ever came.",
             gt, 0.35, -0.1 - 0.25 * prof.pride)
    _log(db, msg, "ignored (no answer by the deadline)", deltas)


def missed(db, msg, gt: float) -> None:
    """The player said they would come, and never did."""
    sender, player = msg["sender_id"], msg["recipient_id"]
    prof = M.profile(db, sender)
    M.change(db, msg["msg_id"], "missed", gt)
    deltas = feel(db, sender, player, {"trust": -0.03 * (0.5 + prof.pride / 2.0), "respect": -0.01 * prof.pride},
                  "promised to come and never did", gt)
    remember(db, sender, player, f"{M.name_of(db, player)} said they would come about {msg['subject']}, and never did.",
             gt, 0.45, -0.2 - 0.2 * prof.pride, msg["meeting_place"])
    _log(db, msg, "missed (never came)", deltas)


def meet(db, sender: int, player: int, gt: float) -> list:
    """The player is talking to someone whose summons is open (or who wrote asking them to come): the meeting
    happened. Returns the letters it settled."""
    rows = db.execute("SELECT * FROM v_courier_message WHERE sender_id = ? AND recipient_id = ? AND (state IN"
                      " ('accepted','deferred') OR (state IN ('delivered','read') AND response_required = 1"
                      " AND meeting_place IS NOT NULL))", (sender, player)).fetchall()
    out = []
    for msg in rows:
        if msg["state"] in ("delivered", "read") and gt > msg["expires_gt"]:
            continue
        M.change(db, msg["msg_id"], "met", gt)
        came = msg["state"] in ("accepted", "deferred")
        d = {"trust": 0.02, "familiarity": 0.02}
        if msg["category"] in ("counsel", "private_meeting", "royal_summons"):
            d["respect"] = 0.01
        deltas = feel(db, sender, player, d, "came when I sent for them", gt)
        remember(db, sender, player, f"{M.name_of(db, player)} came " + ("as they said they would" if came else
                 "without writing back first") + f", about my letter on {msg['subject']}.", gt, 0.5, 0.3,
                 msg["meeting_place"])
        _log(db, msg, "met in person", deltas)
        out.append(M.message(db, msg["msg_id"]))
    return out


def prompt_lines(db, sender: int, player: int, now: float, met_now: list | None = None) -> list[str]:
    """For the sender's prompt: why they wrote (only now, in person) and how their recent letters went."""
    pname = M.name_of(db, player)
    out = []
    for msg in met_now or []:
        days = max(0.0, now - msg["created_gt"])
        when = "today" if days < 0.6 else "yesterday" if days < 1.6 else f"{int(round(days))} days ago"
        out.append(f"You sent {pname} a letter by courier {when} about {msg['subject']}, asking them to come. They have"
                   f" come. Your own reason, which you did not put in the letter: {msg['private_note']} Raise it now, in"
                   f" your own words and in your own way. You still decide what you think, and you may disagree with them.")
    recent = db.execute("SELECT * FROM v_courier_message WHERE sender_id = ? AND recipient_id = ? AND state IN"
                        " ('declined','ignored','missed','replied','deferred') AND state_gt > ? ORDER BY state_gt DESC"
                        " LIMIT 2", (sender, player, now - 14.0)).fetchall()
    for msg in recent:
        st = msg["state"]
        if st == "declined":
            out.append(f"{pname} declined your letter about {msg['subject']}.")
        elif st == "ignored":
            out.append(f"{pname} never answered your letter about {msg['subject']}.")
        elif st == "missed":
            out.append(f"{pname} said they would come about {msg['subject']} and did not.")
        elif st == "deferred":
            out.append(f"{pname} answered your letter about {msg['subject']}: they will come, but later.")
        elif st == "replied":
            out.append(f"{pname} wrote back about {msg['subject']}, {PROMPT_STANCES.get(msg['state_detail'], 'briefly')}.")
    if recent:
        out.append("How you take that is your own affair; it need not decide anything.")
    return out
