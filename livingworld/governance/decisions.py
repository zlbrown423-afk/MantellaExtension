"""Decisions and what they cause. Rules only.

``authorise`` says whether someone may take an option: the player as an active clerk within their spending limit
(category A), anything over the limit or paying the player's own company only by the Jarl (C). ``decide`` writes one
``gov_decision`` row (append-only, one per petition per timeline), closes the petition, moves the money, and
schedules every effect as a ``consequence`` row; effects due now are applied at once, the rest by the daily tick.
``apply_due`` applies each consequence exactly once (its state is a consequence_change row).
"""
from __future__ import annotations

import json
import random
from dataclasses import dataclass
from typing import Any

from livingworld.governance import core
from livingworld.governance import data as D
from livingworld.governance import petitions as P
from livingworld.governance import post as POST
from livingworld.governance import treasury as T

OWN_COMPANY_PURSES = ("inst:plains_wardens",)   # money the player's own company would receive: the Jarl decides
ASSIGN_SUCCESS = 0.8                             # base chance an assignment gets done (more when they like the player)


@dataclass(frozen=True)
class Authority:
    allowed: bool
    category: str          # A: the player may decide; C: only the Jarl
    reason: str


def authorise(db, p: P.Petition, option_key: str, player: int | None) -> Authority:
    o = p.option(option_key)
    if o is None:
        return Authority(False, "-", f"petition {p.petition_id} has no option {option_key!r}")
    if p.state not in P.WAITING:
        return Authority(False, "-", f"petition {p.petition_id} is already {p.state}")
    post = POST.post(db, player)
    if post.status == "suspended":
        return Authority(False, "-", "the clerk is suspended from office; the steward decides petitions alone")
    if not post.active:
        return Authority(False, "-", "only the Clerk of the Court decides petitions; the player holds no post")
    if o.get("to_purse") in OWN_COMPANY_PURSES:
        return Authority(False, "C", "the money would go to the player's own company: only the Jarl may grant it")
    if o["cost"] > post.limit:
        return Authority(False, "C", f"{o['cost']} gold is over the clerk's limit of {post.limit}: only the Jarl may grant it")
    return Authority(True, "A", f"clerk within a limit of {post.limit} gold")


def decision_of(db, petition_id: int):
    return db.execute("SELECT * FROM v_gov_decision WHERE petition_id = ? ORDER BY game_time DESC, decision_id DESC LIMIT 1",
                      (petition_id,)).fetchone()


def decide(db, p: P.Petition, option_key: str, gt: float, *, role: str, by_id: int | None, authority: str,
           conv_id: int | None = None, confirmed: bool = False) -> int | None:
    """Record the decision and schedule its effects. Returns the decision id (None: already decided)."""
    o = p.option(option_key)
    if o is None:
        raise ValueError(f"petition {p.petition_id} has no option {option_key!r}")
    gt = max(gt, p.state_gt if p.state_gt is not None else p.created_gt)   # never before the petition's last change
    key = f"petition:{p.petition_id}"
    if decision_of(db, p.petition_id) is not None:
        return None
    player = core.player_id(db)
    steward = core.official_id(db, "steward")
    actors = [a for a in (by_id, p.petitioner_id) if a]
    witnesses = [w for w in (steward, core.official_id(db, "jarl")) if w]
    summary = f"{o['label']} (petition from {p.petitioner_name})"
    eid = core.event(db, "gov.decision", gt, actors, {"petition_id": p.petition_id, "kind": p.kind, "option": option_key,
                                                     "cost": o["cost"], "role": role, "summary": summary},
                     witnesses=witnesses)
    cur = db.execute("INSERT INTO gov_decision (timeline_id, hold, petition_id, option_key, decided_by, role, authority, cost,"
                     " conv_id, confirmed, summary, event_id, dedupe_key, game_time) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (core.timeline(db), D.hold(), p.petition_id, option_key, by_id, role, authority, int(o["cost"]),
                      conv_id, int(confirmed), summary, eid, key, gt))
    did = cur.lastrowid
    P.change(db, p.petition_id, "decided", gt, by_id, f"{role}: {o['label']}", option_key)
    category = {"farm_relief": "relief", "unrest": "relief", "more_guards": "garrison", "merchant_complaint": "compensation",
                "works": "works", "wage_dispute": "tax", "wardens_expense": "charter"}.get(p.kind, "other")
    T.spend(db, int(o["cost"]), gt, summary, category, f"petition:{p.kind}", did, o.get("to_purse"))
    who_decided = "the Clerk of the Court" if role == "player" else core.official_name(role if role != "rule" else "steward")
    told = f"{who_decided} decided to {o['label']}"
    for holder in sorted({a for a in (p.petitioner_id, steward, by_id) if a and a != player}):
        core.know(db, holder, player if role == "player" else None, told, gt, eid)
    kind = D.kind(p.kind) or {}
    spec = next((x for x in kind.get("options", []) if x["key"] == option_key), {})
    for i, effect in enumerate(spec.get("effects", [])):
        schedule(db, effect, p, did, gt, f"d{did}:e{i}", deciding_role=role)
    apply_due(db, gt)
    return did


def schedule(db, effect: dict[str, Any], p: P.Petition, decision_id: int | None, gt: float, key: str,
             deciding_role: str = "player", due_gt: float | None = None) -> int | None:
    t = effect["type"]
    when = gt
    if t == "followup":
        when = gt + float(effect.get("after_days", 3))
    if due_gt is not None:
        when = max(gt, due_gt)
    kind = {"regard": "regard", "public": "public", "news": "news", "followup": "petition", "assign": "assignment"}[t]
    params = {"effect": effect, "petition_id": p.petition_id, "facts": p.facts, "role": deciding_role}
    cur = db.execute("INSERT OR IGNORE INTO consequence (timeline_id, hold, decision_id, kind, params_json, due_gt,"
                     " dedupe_key, created_gt) VALUES (?,?,?,?,?,?,?,?)",
                     (core.timeline(db), D.hold(), decision_id, kind, json.dumps(params), when, key, gt))
    return cur.lastrowid if cur.rowcount else None


def _state(db, cid: int, state: str, detail: str, gt: float) -> None:
    db.execute("INSERT INTO consequence_change (timeline_id, consequence_id, state, detail, game_time) VALUES (?,?,?,?,?)",
               (core.timeline(db), cid, state, detail, gt))


def pending(db, until_gt: float) -> list:
    return db.execute("SELECT * FROM v_consequence WHERE hold = ? AND state IS NULL AND due_gt <= ?"
                      " ORDER BY due_gt, consequence_id", (D.hold(), until_gt)).fetchall()


def apply_due(db, until_gt: float) -> int:
    """Apply every consequence due by ``until_gt`` that has not been applied (each stamped at its own due time)."""
    n = 0
    for row in pending(db, until_gt):
        params = json.loads(row["params_json"])
        at = max(row["due_gt"], row["created_gt"])
        try:
            detail = _apply(db, row, params, at)
            _state(db, row["consequence_id"], "applied" if detail is not None else "skipped", detail or "nothing to do", at)
        except Exception as exc:   # one bad effect never blocks the rest
            _state(db, row["consequence_id"], "failed", str(exc)[:200], at)
        n += 1
    return n


def _who(db, role: str, p: P.Petition | None) -> int | None:
    if role == "petitioner":
        return p.petitioner_id if p else None
    return core.official_id(db, role)


def _fill(text: str, facts: dict) -> str:
    try:
        return text.format(**facts)
    except (KeyError, IndexError, ValueError):
        return text


def _apply(db, row, params: dict, gt: float) -> str | None:
    effect = params["effect"]
    p = P.get(db, params["petition_id"]) if params.get("petition_id") else None
    facts = params.get("facts") or {}
    player = core.player_id(db)
    t = effect["type"]
    reason = f"court decision on petition {params.get('petition_id')}"
    if t == "regard":
        # the petitioner feels it whoever decided; officials only judge the player's own choices
        if effect["who"] != "petitioner" and params.get("role") != "player":
            return None
        who = _who(db, effect["who"], p)
        if who is None or player is None:
            return None
        return f"{core.name_of(db, who)}: {effect['deltas']}" if core.feel(db, who, player, effect["deltas"], reason, gt) else None
    if t == "public":
        if player is None or params.get("role") != "player":
            return None
        members = db.execute("SELECT m.npc_id FROM membership m JOIN community c ON c.community_id = m.community_id"
                             " JOIN npc n ON n.npc_id = m.npc_id WHERE c.key = ? AND n.is_child = 0 AND n.is_player = 0"
                             " ORDER BY m.influence DESC, m.npc_id LIMIT 12", (D.community_key(),)).fetchall()
        done = sum(1 for (m,) in members if core.feel(db, m, player, effect["deltas"], reason, gt))
        return f"{done} townsfolk" if done else None
    if t == "news":
        text = _fill(effect["text"], facts)
        core.event(db, "gov.news", gt, [], {"text": text, "petition_id": params.get("petition_id")})
        return text
    if t == "followup":
        chance = float(effect.get("chance", 1.0))
        if random.Random(f"followup:{row['dedupe_key']}").random() >= chance:
            return None
        f = dict(facts) if effect.get("same_work") else {k: v for k, v in facts.items() if k in ("place", "holder", "site", "owner")}
        np = P.raise_petition(db, effect["kind"], gt, f, f"followup:{row['dedupe_key']}", parent_id=params.get("petition_id"))
        return f"petition {np.petition_id}" if np else None
    if t == "assign":
        return _assign(db, row, effect, p, facts, gt)
    if t == "assign_result":
        return _finish(db, row, effect, p, facts, gt)
    return None


def _assign(db, row, effect: dict, p: P.Petition | None, facts: dict, gt: float) -> str:
    role = effect["agent"]
    npc_id = core.official_id(db, role)
    name = core.official_name(role)
    summary = _fill(effect.get("summary", effect["duty"]), facts)
    due = gt + float(effect.get("days", 3))
    cur = db.execute("INSERT INTO assignment (timeline_id, hold, decision_id, npc_id, npc_name, duty_key, summary, assigned_by,"
                     " due_gt, start_gt) VALUES (?,?,?,?,?,?,?,?,?,?)",
                     (core.timeline(db), D.hold(), row["decision_id"], npc_id, name, effect["duty"], summary,
                      core.player_id(db), due, gt))
    aid = cur.lastrowid
    result = {"type": "assign_result", "assignment_id": aid, "on_done": effect.get("on_done", []),
              "on_failed": effect.get("on_failed", [])}
    db.execute("INSERT INTO consequence (timeline_id, hold, decision_id, kind, params_json, due_gt, dedupe_key, created_gt)"
               " VALUES (?,?,?,?,?,?,?,?)",
               (core.timeline(db), D.hold(), row["decision_id"], "assignment",
                json.dumps({"effect": result, "petition_id": p.petition_id if p else None, "facts": facts, "role": "player"}),
                due, f"{row['dedupe_key']}:result", gt))
    if npc_id:
        core.know(db, npc_id, None, f"the court sent me to {summary}", gt, None, predicate="court_assignment", importance=0.6)
    return f"{name}: {summary}"


def assignment(db, assignment_id: int):
    return db.execute("SELECT * FROM v_assignment WHERE assignment_id = ?", (assignment_id,)).fetchone()


def _finish(db, row, effect: dict, p: P.Petition | None, facts: dict, gt: float) -> str:
    a = assignment(db, effect["assignment_id"])
    if a is None or a["state"] is not None:
        return None
    player = core.player_id(db)
    chance = ASSIGN_SUCCESS
    fond = core.regard(db, a["npc_id"], player)
    if fond is not None:
        chance = max(0.4, min(0.97, chance + fond * 0.3))
    ok = random.Random(f"assignment:{a['assignment_id']}:{a['duty_key']}").random() < chance
    db.execute("INSERT INTO assignment_change (timeline_id, assignment_id, state, detail, game_time) VALUES (?,?,?,?,?)",
               (core.timeline(db), a["assignment_id"], "done" if ok else "failed",
                "carried out" if ok else "not carried out", gt))
    for i, e in enumerate(effect.get("on_done" if ok else "on_failed", [])):
        if p is not None:
            schedule(db, e, p, row["decision_id"], gt, f"{row['dedupe_key']}:{'ok' if ok else 'no'}{i}")
    return f"{a['npc_name']} {'did' if ok else 'did not'} {a['summary']}"


def reassign(db, assignment_id: int, npc_id: int, gt: float) -> bool:
    a = assignment(db, assignment_id)
    if a is None or a["state"] is not None:
        return False
    db.execute("INSERT INTO assignment_change (timeline_id, assignment_id, state, npc_id, npc_name, detail, game_time)"
               " VALUES (?,?,?,?,?,?,?)", (core.timeline(db), assignment_id, "reassigned", npc_id, core.name_of(db, npc_id),
                                          "the clerk gave it to someone else", gt))
    core.know(db, npc_id, None, f"the court sent me to {a['summary']}", gt, None, predicate="court_assignment", importance=0.6)
    return True


def open_assignments(db) -> list:
    return db.execute("SELECT * FROM v_assignment WHERE hold = ? AND state IS NULL ORDER BY due_gt", (D.hold(),)).fetchall()


# ---- the player's choice, a referral, a lapse ----

def player_decides(db, p: P.Petition, option_key: str, gt: float, conv_id: int | None = None) -> tuple[bool, str]:
    player = core.player_id(db)
    auth = authorise(db, p, option_key, player)
    if not auth.allowed:
        return False, auth.reason
    did = decide(db, p, option_key, gt, role="player", by_id=player, authority=auth.reason, conv_id=conv_id, confirmed=True)
    if did is None:
        return False, f"petition {p.petition_id} was already decided"
    return True, f"decided: {p.option(option_key)['label']}"


def refer(db, p: P.Petition, option_key: str, gt: float) -> tuple[bool, str]:
    """The clerk puts the petition to the Jarl, recommending ``option_key``; he rules at the next day's end."""
    player = core.player_id(db)
    post = POST.post(db, player)
    if not post.active:
        return False, "only an active Clerk of the Court can refer a petition to the Jarl"
    if p.state != "open":
        return False, f"petition {p.petition_id} is {p.state}"
    if p.option(option_key) is None:
        return False, f"petition {p.petition_id} has no option {option_key!r}"
    P.change(db, p.petition_id, "referred", gt, player, "the clerk put it to the Jarl", option_key)
    return True, f"referred to the Jarl, recommending: {p.option(option_key)['label']}"


def jarl_rules(db, p: P.Petition, gt: float) -> int | None:
    """The Jarl rules on a referred petition: the clerk's recommendation if the treasury can bear it and he thinks well
    enough of the clerk, otherwise the steward's usual answer."""
    player = core.player_id(db)
    jarl = core.official_id(db, "jarl")
    rec = p.state_option or p.default
    o = p.option(rec)
    regard = core.regard(db, jarl, player) or 0.0
    affordable = T.balance(db, gt) - max(0, o["cost"]) >= D.weekly_expense()
    own = o.get("to_purse") in OWN_COMPANY_PURSES
    yes = affordable and regard >= (0.25 if own else -0.1)
    choice = rec if yes else p.default
    why = ("the Jarl took the clerk's advice" if yes else
           "the Jarl refused: " + ("the treasury cannot bear it" if not affordable else
                                   "he will not pay the clerk's own company" if own else "he does not trust the clerk's judgment"))
    did = decide(db, p, choice, gt, role="jarl", by_id=jarl, authority=why)
    if did is not None and player is not None and jarl:
        core.feel(db, jarl, player, {"respect": 0.01} if yes else {"trust": -0.01}, why, gt)
    return did


def lapse(db, p: P.Petition, gt: float) -> int | None:
    """Nobody decided in time: the steward settles it his way (his default)."""
    P.change(db, p.petition_id, "expired", gt, None, "nobody decided in time")
    steward = core.official_id(db, "steward")
    did = decide(db, p, p.default, gt, role="steward", by_id=steward, authority="the petition lapsed; the steward settled it")
    player = core.player_id(db)
    post = POST.post(db, player)
    if post.active and player:
        core.feel(db, steward, player, {"respect": -0.05, "trust": -0.03}, "a petition lapsed on the clerk's desk", gt)
        core.feel(db, core.official_id(db, "jarl"), player, {"respect": -0.03, "trust": -0.02}, "a petition lapsed on the clerk's desk", gt)
    return did
