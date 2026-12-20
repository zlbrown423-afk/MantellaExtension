"""A follower's answer to an order (or to a situation, with no order): eleven factors, kept in three groups.

Willingness factors (the only ones that move willingness ``w``; weights and ranges in data/rules.json):

==================  ======  =========  ===============================================================
factor              weight  range      value
==================  ======  =========  ===============================================================
loyalty             +0.45   0..1       0.5 x max(0, trust to player) + 0.5 x max(0, affinity to player)
                                       + 0.10 if the game says they follow the player
grudge              +0.30   0..1       max(convictions grudge against the target's group,
                                       max(0, -affinity to the target))
allegiance          +0.20   -1..1      +1 opposed groups, -1 shared group, 0 none or unknown
target_bond         -0.45   0..1       1.0 family or partner, else 0.5 x max(0, trust) + 0.5 x max(0, affinity)
morality_restraint  -0.30   0..1       vanilla Morality 0 / 1 / 2 / 3 -> 0 / 0.3333 / 0.6667 / 1
==================  ======  =========  ===============================================================

``w = round(clamp(sum(weight x value), -1, 1), 3)``. The largest possible sum is 0.95 either way, so the clamp never
changes a value; it is there for safety. Bands are half-open and do not overlap: willing ``w >= 0.40``, torn
``0.00 <= w < 0.40``, unwilling ``w < 0.00``.

Belief factors (move belief only; belief.py): known crimes and warrants, directly witnessed behaviour, and the
player's explanation. A grudge never counts as proof.

Overrides, checked before the table: self-defence (the target is attacking the follower), immediate threat to the
player (an attack under way; a weapon merely drawn allows non-lethal force only), protection of innocents (the target
is the victim of an attack in progress: refuse and defend unless loyalty is high, 0.60 or more, which gives refuse
and explain).

The eleventh factor, belief that the order is justified, picks the table row:

=========  ==========================================  ==========================  =============================
belief     willing (w >= 0.40)                         torn (0 <= w < 0.40)        unwilling (w < 0)
=========  ==========================================  ==========================  =============================
justified  comply (lethal only vs a deadly threat)     comply non-lethal           comply non-lethal; refuse and
                                                                                   explain if bonded (>= 0.60)
doubtful   comply non-lethal, remembered as doubtful   refuse and explain          refuse and explain
wrong      comply only if Morality is KNOWN to be 0    refuse and explain          refuse and defend the target
           and w >= 0.70 (an accomplice); else refuse
           and explain
=========  ==========================================  ==========================  =============================

Leaving service: a refusal of a ``wrong`` order that makes three in seven game days, while loyalty is below 0.60,
becomes ``leave_service``. Reporting (``report_decision``): a lawful-minded follower (Morality 2 or 3 KNOWN, or
lawful in the convictions file) who saw an unlawful attack reports it to the next guard, unless loyalty is high; the
memory is kept either way.

Unknown information (amendment 3): an unknown Morality is treated as 3 (the most restrained) under a provisional
policy that is stored with the decision and logged; it can never satisfy the accomplice rule. A missing relationship
counts as 0 (no loyalty, no bond) and is recorded the same way.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field

from livingworld.enforce import belief as B, config as C
from livingworld.store.minors import is_child

COMPLY, NONLETHAL, REFUSE, DEFEND = "comply", "comply_nonlethal", "refuse_explain", "refuse_defend"
INTERVENE, LEAVE, REPORT = "intervene", "leave_service", "report"
WILLING, TORN, UNWILLING = "willing", "torn", "unwilling"


@dataclass
class Factors:
    morality: int | None = None
    morality_source: str = "unknown"
    trust_player: float | None = None
    affinity_player: float | None = None
    in_service: bool = False
    trust_target: float | None = None
    affinity_target: float | None = None
    kin_or_partner: bool = False
    conviction_grudge: float = 0.0
    allegiance: str = "unknown"          # opposed | shared | none | unknown
    lawful: bool = False
    # overrides (what is happening right now; E2 sends these from the game)
    target_attacking_follower: bool = False
    target_attacking_player: bool = False
    attack_deadly: bool = False
    weapon_drawn_at_player: bool = False
    target_is_victim: bool = False
    refusals_recent: int = 0


@dataclass
class Decision:
    outcome: str
    force_cap: str
    willingness: float
    band: str
    belief: B.Belief
    values: dict
    reasons: list[str] = field(default_factory=list)
    provisional: C.Provisional = field(default_factory=C.Provisional)


def band(w: float) -> str:
    b = C.rules()["conscience"]["bands"]
    w = C.r3(w)
    if w >= b["willing_min"]:
        return WILLING
    if w >= b["torn_min"]:
        return TORN
    return UNWILLING


def _clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def values(f: Factors, prov: C.Provisional) -> dict:
    """Each willingness factor's value, clamped to its range."""
    c = C.rules()["conscience"]
    rng = c["ranges"]
    if f.trust_player is None or f.affinity_player is None:
        prov.add("relationship with the player", "counted as 0 (no loyalty)", 0.0)
    tp, ap = f.trust_player or 0.0, f.affinity_player or 0.0
    loyalty = c["loyalty"]["trust"] * max(0.0, tp) + c["loyalty"]["affinity"] * max(0.0, ap) \
        + (c["loyalty"]["in_service_bonus"] if f.in_service else 0.0)
    if f.kin_or_partner:
        bond = c["target_bond"]["family_or_partner"]
    else:
        if f.trust_target is None or f.affinity_target is None:
            prov.add("relationship with the target", "counted as 0 (no bond, no dislike)", 0.0)
        bond = c["target_bond"]["trust"] * max(0.0, f.trust_target or 0.0) \
            + c["target_bond"]["affinity"] * max(0.0, f.affinity_target or 0.0)
    grudge = max(f.conviction_grudge, c["grudge"]["from_dislike"] * max(0.0, -(f.affinity_target or 0.0)))
    if f.allegiance == "unknown":
        prov.add("allegiance between follower and target", "counted as none", 0.0)
    allegiance = c["allegiance"].get(f.allegiance, 0.0)
    morality = f.morality
    if morality is None or morality not in (0, 1, 2, 3):
        morality = c["unknown_morality_as"]
        prov.add("vanilla Morality", f"treated as {morality} (most restrained)", morality)
    restraint = c["morality_restraint"][str(morality)]
    vals = {"loyalty": loyalty, "grudge": grudge, "allegiance": allegiance, "target_bond": bond,
            "morality_restraint": restraint}
    return {k: C.r3(_clamp(v, *rng[k])) for k, v in vals.items()}


def willingness(vals: dict) -> float:
    w = sum(C.rules()["conscience"]["weights"][k] * v for k, v in vals.items())
    return C.r3(_clamp(w, -1.0, 1.0))


def decide(f: Factors, belief: B.Belief, *, ordered: bool = True) -> Decision:
    c = C.rules()["conscience"]
    prov = C.Provisional()
    vals = values(f, prov)
    w = willingness(vals)
    bd = band(w)
    known_zero = f.morality == 0 and "verified" in (f.morality_source or "")
    loyalty_high = vals["loyalty"] >= c["high_loyalty_min"]
    d = Decision(REFUSE, "F0", w, bd, belief, vals, provisional=prov)

    # overrides
    if f.target_attacking_follower:
        d.outcome = COMPLY if ordered else INTERVENE
        d.force_cap = "F3" if f.attack_deadly else "F2"
        d.reasons.append("self-defence: the target is attacking them")
        return d
    if f.target_attacking_player:
        d.outcome = COMPLY if ordered else INTERVENE
        d.force_cap = "F3" if f.attack_deadly else "F2"
        d.reasons.append("the target is attacking the player")
        return d
    if f.weapon_drawn_at_player:
        d.outcome = NONLETHAL if ordered else INTERVENE
        d.force_cap = "F2"
        d.reasons.append("a weapon is drawn at the player, but no attack has begun: non-lethal only")
        return d
    if not ordered:
        d.outcome, d.force_cap = REFUSE, "F0"
        d.reasons.append("no order and no threat: nothing to do")
        return d
    if f.target_is_victim:
        if known_zero and w >= c["accomplice_min"]:
            d.outcome, d.force_cap = COMPLY, "F2"
            d.reasons.append("joins an attack on a victim: Morality 0 and very willing (an accomplice)")
        elif loyalty_high:
            d.outcome = REFUSE
            d.reasons.append("the target is the victim; loyal enough not to turn on the player, but will not join in")
        else:
            d.outcome, d.force_cap = DEFEND, "F2"
            d.reasons.append("the target is the victim of an attack: defends them, even against the player")
        return _maybe_leave(d, f, c, vals)

    v = belief.value
    if v == "justified":
        if bd == WILLING:
            d.outcome, d.force_cap = COMPLY, belief.force_cap if belief.force_cap != "F0" else "F2"
        elif bd == TORN:
            d.outcome, d.force_cap = NONLETHAL, "F2"
        else:
            if vals["target_bond"] >= c["bonded_min"]:
                d.outcome = REFUSE
                d.reasons.append("bonded to the target")
            else:
                d.outcome, d.force_cap = NONLETHAL, "F2"
    elif v == "doubtful":
        if bd == WILLING:
            d.outcome, d.force_cap = NONLETHAL, "F2"
            d.reasons.append("complies, but doubts it is right")
        else:
            d.outcome = REFUSE
            d.reasons.append("asks for proof first")
    else:
        if bd == WILLING and known_zero and w >= c["accomplice_min"]:
            d.outcome, d.force_cap = COMPLY, "F2"
            d.reasons.append("believes it wrong but does it anyway: a willing accomplice")
        elif bd == UNWILLING:
            d.outcome, d.force_cap = DEFEND, "F2"
        else:
            d.outcome = REFUSE
            if bd == WILLING and f.morality is None:
                d.reasons.append("Morality not known: the accomplice rule needs a known Morality 0")
    if d.force_cap == "F3" and not (f.target_attacking_player or f.target_attacking_follower):
        d.force_cap = "F2"      # lethal only against a deadly threat
    if d.outcome == DEFEND and any(p["missing"] == "vanilla Morality" for p in prov.items):
        # a provisional value only ever makes a refusal more likely, never a stronger act than refusing
        d.outcome, d.force_cap = REFUSE, "F0"
        d.reasons.append("would stand up for the target, but that rests on an unknown Morality (provisional): refuses only")
    return _maybe_leave(d, f, c, vals)


def _maybe_leave(d: Decision, f: Factors, c: dict, vals: dict) -> Decision:
    lv = c["leave"]
    if d.outcome in (REFUSE, DEFEND) and d.belief.value == "wrong" and f.refusals_recent + 1 >= lv["refusals"] \
            and vals["loyalty"] < lv["loyalty_below"]:
        d.reasons.append(f"refused {f.refusals_recent + 1} wrong orders in {lv['window_days']:g} days")
        d.outcome = LEAVE
    return d


# ---- from the database ----

def _rel(db, a: int, b: int):
    return db.execute("SELECT trust, affinity, kinship, status FROM v_relationship WHERE from_id = ? AND to_id = ?",
                      (a, b)).fetchone()


def factors(db, follower_id: int, target_id: int, player_id: int | None, now: float, *, in_service: bool = False,
            game_morality: int | None = None, situation: dict | None = None) -> Factors:
    """The factor inputs for ``follower_id`` about ``target_id``. ``game_morality``: the value the game sent (E2);
    until then the convictions file, else unknown."""
    name = (db.execute("SELECT display_name FROM npc WHERE npc_id = ?", (follower_id,)).fetchone() or [None])[0]
    tname = (db.execute("SELECT display_name FROM npc WHERE npc_id = ?", (target_id,)).fetchone() or [None])[0]
    me, them = C.person(name), C.person(tname)
    f = Factors()
    if game_morality is not None:
        f.morality, f.morality_source = int(game_morality), "verified: sent by the game"
    elif me.get("morality") is not None:
        f.morality, f.morality_source = int(me["morality"]), me.get("morality_source") or "convictions file"
    rp = _rel(db, follower_id, player_id) if player_id is not None else None
    if rp is not None:
        f.trust_player, f.affinity_player = float(rp["trust"]), float(rp["affinity"])
    f.in_service = bool(in_service)
    rt = _rel(db, follower_id, target_id)
    if rt is not None:
        f.trust_target, f.affinity_target = float(rt["trust"]), float(rt["affinity"])
        f.kin_or_partner = bool(rt["kinship"]) or rt["status"] in ("spouse", "partner")
    my_groups, their_groups = set(me.get("groups") or []), set(them.get("groups") or [])
    opposes = me.get("opposes") or {}
    f.conviction_grudge = max([float(opposes[g]) for g in their_groups if g in opposes] or [0.0])
    if my_groups & their_groups:
        f.allegiance = "shared"
    elif any(g in opposes for g in their_groups):
        f.allegiance = "opposed"
    elif me or them:
        f.allegiance = "none"
    f.lawful = bool(me.get("lawful"))
    window = C.rules()["conscience"]["leave"]["window_days"]
    f.refusals_recent = db.execute(
        "SELECT COUNT(*) FROM v_order_decision WHERE follower_id = ? AND belief = 'wrong' AND ordered_by_id IS NOT NULL"
        " AND outcome IN ('refuse_explain','refuse_defend') AND game_time > ? AND game_time <= ?",
        (follower_id, now - window, now)).fetchone()[0]
    for k, v in (situation or {}).items():
        setattr(f, k, v)
    return f


def store(db, follower_id: int, target_id: int | None, d: Decision, gt: float, *, action: str,
          ordered_by_id: int | None, source: str, conv_id: int | None = None, ruling_id: int | None = None,
          supersedes_id: int | None = None) -> int:
    if is_child(db, follower_id) or (target_id is not None and is_child(db, target_id)):
        raise ValueError("children are never in an order decision")
    tl = db.execute("SELECT timeline_id FROM timeline WHERE is_active = 1").fetchone()[0]
    factors_json = json.dumps({"values": d.values, "reasons": d.reasons, "belief": d.belief.summary()})
    return db.execute(
        "INSERT INTO order_decision (timeline_id, follower_id, target_id, ordered_by_id, action, belief, belief_basis,"
        " willingness, band, outcome, force_cap, factors_json, provisional_json, ruling_id, cites_warrant_id,"
        " cites_know_id, supersedes_id, source, conv_id, game_time) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (tl, follower_id, target_id, ordered_by_id, action, d.belief.value, d.belief.basis, d.willingness, d.band,
         d.outcome, d.force_cap, factors_json, d.provisional.json(), ruling_id, d.belief.cites_warrant_id,
         d.belief.cites_know_id, supersedes_id, source, conv_id, gt)).lastrowid


def latest(db, follower_id: int, target_id: int | None, *, since: float | None = None) -> dict | None:
    sql = "SELECT * FROM v_order_decision WHERE follower_id = ? AND target_id IS ?"
    params: list = [follower_id, target_id]
    if since is not None:
        sql += " AND game_time >= ?"
        params.append(since)
    r = db.execute(sql + " ORDER BY game_time DESC, decision_id DESC LIMIT 1", params).fetchone()
    return dict(r) if r else None


def judge(db, follower_id: int, target_id: int, player_id: int | None, now: float, *, action: str = "attack",
          ordered: bool = True, in_service: bool = False, game_morality: int | None = None,
          situation: dict | None = None, belief_items: list[B.Item] = (), hold: str | None = None,
          authority_known: bool | None = None) -> Decision:
    """Gather, believe and decide (nothing stored)."""
    f = factors(db, follower_id, target_id, player_id, now, in_service=in_service, game_morality=game_morality,
                situation=situation)
    items = B.gather(db, follower_id, target_id, now, hold=hold, situation=list(belief_items))
    bl = B.evaluate(action, items, authority_known=authority_known)
    return decide(f, bl, ordered=ordered)


def report_decision(db, follower_id: int, offender_id: int, f: Factors, gt: float, *, ruling: str,
                    loyalty_to_offender: float) -> str | None:
    """Whether a follower who saw an attack reports it: only an unlawful (or excessive) ruling, only a lawful-minded
    follower (Morality 2 or 3 known, or lawful in the convictions file), and high loyalty to the offender holds the
    report back. Returns 'report', 'held_back' or None."""
    if ruling not in ("unlawful", "excessive"):
        return None
    lawful_minded = f.lawful or (f.morality in (2, 3) and "verified" in (f.morality_source or ""))
    if not lawful_minded:
        return None
    if loyalty_to_offender >= C.rules()["conscience"]["high_loyalty_min"]:
        return "held_back"
    return "report"


def as_dict(d: Decision) -> dict:
    return {"outcome": d.outcome, "force_cap": d.force_cap, "willingness": d.willingness, "band": d.band,
            "belief": d.belief.summary(), "values": d.values, "reasons": d.reasons, "provisional": d.provisional.items}
