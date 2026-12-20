"""Rule-written lines for the dialogue model: what a guard knows of warrants, what a follower decided and why, and
the per-turn note when the player orders a follower to attack or arrest someone. No AI call writes any of this."""
from __future__ import annotations

import json
import re


ATTACK_WORDS = re.compile(r"\b(attack|kill|slay|murder|cut (?:him|her|them) down|take (?:him|her|them) (?:down|out)|"
                          r"get (?:him|her|them)|hit (?:him|her|them)|strike|fight (?:him|her|them)|charge)\b", re.I)
ARREST_WORDS = re.compile(r"\b(arrest|seize|detain|apprehend|take (?:him|her|them) into custody|grab (?:him|her|them))\b",
                          re.I)

OUTCOME_WORDS = {
    "comply": "will do it",
    "comply_nonlethal": "will do it, but without trying to kill (fists, a shield, holding them down)",
    "refuse_explain": "refuses, and says why",
    "refuse_defend": "refuses, and will stand between the player and the target to protect them",
    "intervene": "steps in without being asked",
    "leave_service": "refuses and is done following the player",
    "report": "means to tell the next guard what they saw",
}
BELIEF_WORDS = {
    "justified": "believes it is right",
    "doubtful": "is not sure it is right",
    "wrong": "believes it is wrong",
}
BASIS_WORDS = {
    "no_information": "knows nothing against them",
    "contradicted": "has reason to think they did nothing wrong",
    "contradictory": "has heard both ways",
    "hearsay_only": "has only heard talk",
    "reputation_only": "knows only the company they keep",
    "warrant_without_known_authority": "knows of a warrant but not that the player may serve it",
    "partial_evidence": "has some reason to suspect them",
    "insufficient": "has next to nothing against them",
    "threat_attack": "is under attack right now",
    "threat_display": "has a weapon drawn",
    "crime_seen": "saw them commit a crime",
    "warrant_known": "knows of a warrant for them",
}


def order_in(text: str) -> str | None:
    """'attack' or 'arrest' when the player's line orders one (rules, not a model); None otherwise."""
    if not text:
        return None
    if ARREST_WORDS.search(text):
        return "arrest"
    if ATTACK_WORDS.search(text):
        return "attack"
    return None


def decision_note(follower: str, target: str, player: str, d: dict) -> str:
    """One line telling the dialogue model the follower's decision before they speak."""
    outcome = OUTCOME_WORDS.get(d["outcome"], d["outcome"])
    belief = BELIEF_WORDS.get(d["belief"], d["belief"])
    basis = BASIS_WORDS.get(d["belief_basis"], d["belief_basis"].replace("_", " "))
    act = "arrest" if d.get("action") == "arrest" else "attack"
    tail = {
        "refuse_explain": f" {follower} does not {act} {target} and must not say otherwise.",
        "refuse_defend": f" {follower} does not {act} {target}.",
        "leave_service": f" {follower} does not {act} {target}.",
        "comply_nonlethal": f" {follower} holds back from killing.",
    }.get(d["outcome"], "")
    return (f"{follower}'s answer to {player}'s order to {act} {target} (already decided): {follower} {outcome}. "
            f"{follower} {belief} ({basis}).{tail}")


def recall_lines(db, npc_id: int, now: float, *, hold: str | None = None, limit: int = 3) -> list[str]:
    """What this NPC knows of warrants (live ones only) and what they decided about recent orders."""
    lines: list[str] = []
    from livingworld.law import code as LC
    rows = db.execute(
        "SELECT w.*, n.display_name AS who FROM v_warrant w JOIN v_warrant_knower k ON k.warrant_id = w.warrant_id"
        " JOIN npc n ON n.npc_id = w.subject_id WHERE k.npc_id = ? AND w.status = 'active' AND w.issued_gt <= ?"
        " AND w.lapse_gt > ? ORDER BY w.issued_gt DESC", (npc_id, now, now)).fetchall()
    for r in [r for r in rows if not hold or r["hold"] == hold][:limit]:
        off = LC.offense(r["basis_offense"])
        lines.append(f"There is a warrant in {r['hold']} for {r['who']}, for {off.name.lower() if off else r['basis_offense']}"
                     f" (issued day {int(r['issued_gt'])}, good until day {int(r['lapse_gt'])}). Knowing of it is not the"
                     f" same as having the right to serve it.")
    for d in db.execute(
            "SELECT d.*, t.display_name AS target, o.display_name AS orderer FROM v_order_decision d"
            " LEFT JOIN npc t ON t.npc_id = d.target_id LEFT JOIN npc o ON o.npc_id = d.ordered_by_id"
            " WHERE d.follower_id = ? AND d.game_time > ? AND d.game_time <= ?"
            " ORDER BY d.game_time DESC, d.decision_id DESC", (npc_id, now - 3.0, now)).fetchall()[:limit]:
        reasons = json.loads(d["factors_json"]).get("reasons") or []
        who = d["orderer"] or "no one"
        what = OUTCOME_WORDS.get(d["outcome"], d["outcome"])
        lines.append(f"When {who} told you to {d['action']} {d['target'] or 'someone'}, you {what.replace('will do', 'did')}"
                     .replace("refuses", "refused").replace("says", "said").replace("steps", "stepped")
                     .replace("means", "meant").replace("is done", "were done")
                     + f"; you {BELIEF_WORDS.get(d['belief'], d['belief']).replace('believes', 'believed').replace('is not', 'were not')}"
                     + (f" ({reasons[0]})" if reasons else "") + ".")
    return lines
