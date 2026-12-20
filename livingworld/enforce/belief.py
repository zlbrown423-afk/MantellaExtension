"""What one person believes about one action against one target, from what THEY know.

Belief is about an action (amendment 5): ``attack`` (being right to use force on the target), ``arrest`` (being right
to detain them) and ``intervene`` (being right to stop a crime in progress). Seeing a theft makes stopping it
justified, but arresting the thief also needs a known warrant or a crime the severity lets you arrest for on the
spot, and known authority.

Values: justified, doubtful, wrong. Justified needs a QUALIFYING item for the action (below). Without one, any
support at or above ``doubt_min`` gives doubtful; less gives wrong. Evidence against (the target is the victim,
plainly innocent, or someone else was seen doing it) can pull a qualifying belief down to doubtful, and makes a
non-qualifying one wrong when it is at least as strong as the evidence for.

Hearsay never makes justified on its own: the player's explanation is an allegation weighed by trust (0.2 x trust),
a rumour 0.1, a witness's retelling 0.35. A grudge is not evidence at all (it is a willingness factor).

Missing information is never read as innocence or guilt (amendment 3): a belief with no items at all is ``wrong`` with
basis ``no_information`` and ``information_missing`` true, and a decision row stores that basis; authority that is not
known (None) is stored as unknown, never as held.

Qualifying items:

* intervene: an attack under way (``threat_attack``) or a weapon drawn at someone (``threat_display``), or a crime
  the believer saw within ``firsthand_recent_days``.
* attack: an attack under way (force up to F3 only if deadly), a weapon drawn (non-lethal only), a serious crime
  (S3 or worse) the believer saw recently, or a live warrant they know of together with known authority.
* arrest: a live warrant they know of with known authority, or a crime they saw that its severity lets anyone with
  authority arrest for without a warrant (law/data/offenses.json ``arrest_without_warrant``), with known authority.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from livingworld.enforce import config as C

THREAT_ATTACK, THREAT_DISPLAY = "threat_attack", "threat_display"
CRIME_SEEN, WARRANT_KNOWN = "crime_seen", "warrant_known"
SECONDHAND, RUMOUR, REPUTATION = "secondhand_witness", "rumour", "reputation"
ALLEGATION, PLAYER_EXPLANATION, FIRSTHAND_KNOWLEDGE = "allegation", "player_explanation", "firsthand_knowledge"
VICTIM, INNOCENT, OTHER_CULPRIT = "victim", "innocent", "other_culprit"

_HEARSAY = {SECONDHAND, RUMOUR, ALLEGATION, PLAYER_EXPLANATION, REPUTATION}
_CRIME_WORDS = re.compile(r"murder|kill|stole|steal|theft|thief|rob|assault|attack|smuggl|extort|brib|crime|guilty|"
                          r"wanted|skooma|poison|kidnap|burgl", re.I)
_INNOCENT_WORDS = re.compile(r"innocent|framed|did not do|didn't do|wrongly accused|victim", re.I)


@dataclass(frozen=True)
class Item:
    kind: str
    weight: float
    root: str
    against: bool = False
    severity: str | None = None
    recent: bool = False
    deadly: bool = False
    warrant_id: int | None = None
    know_id: int | None = None
    note: str = ""


@dataclass
class Belief:
    action: str
    value: str
    basis: str
    support: float
    contradiction: float
    qualifying: str | None = None
    force_cap: str = "F0"
    information_missing: bool = False
    authority_known: bool | None = None
    cites_warrant_id: int | None = None
    cites_know_id: int | None = None
    items: list[Item] = field(default_factory=list)

    def summary(self) -> dict:
        return {"action": self.action, "value": self.value, "basis": self.basis, "support": self.support,
                "contradiction": self.contradiction, "qualifying": self.qualifying,
                "authority_known": self.authority_known, "information_missing": self.information_missing,
                "items": [{"kind": i.kind, "weight": i.weight, "root": i.root, "against": i.against} for i in self.items]}


def _combine(items: list[Item]) -> float:
    """Independent roots combined (1 minus the product of 1 minus each); one root counts once, at its strongest."""
    best: dict[str, float] = {}
    for it in items:
        best[it.root] = max(best.get(it.root, 0.0), max(0.0, min(1.0, it.weight)))
    p = 1.0
    for w in best.values():
        p *= (1.0 - w)
    return C.r3(1.0 - p)


def warrantless_arrest_allowed(severity: str | None, *, recent: bool) -> bool:
    """The severity table's own rule for arresting without a warrant, for a crime the arrester saw."""
    if severity not in C.SEVERITY:
        return False
    from livingworld.law import code as LC
    rule = LC.severity_info(severity)["arrest_without_warrant"]
    if rule == "never":
        return False
    if rule == "caught_in_the_act":
        return recent
    return True    # caught_in_the_act_or_firsthand_witness


def _qualifies(action: str, it: Item, authority_known: bool | None) -> tuple[bool, str]:
    serious = C.rules()["belief"]["serious_severity"]
    if it.against:
        return False, "F0"
    if it.kind == THREAT_ATTACK:
        return True, ("F3" if it.deadly else "F2") if action != "arrest" else "F2"
    if it.kind == THREAT_DISPLAY:
        return action != "arrest", "F2"
    if it.kind == CRIME_SEEN:
        if action == "intervene":
            return it.recent, "F2"
        if action == "attack":
            return (it.recent and it.severity in C.SEVERITY
                    and C.severity_index(it.severity) >= C.severity_index(serious)), "F2"
        if action == "arrest":
            return authority_known is True and warrantless_arrest_allowed(it.severity, recent=it.recent), "F1"
    if it.kind == WARRANT_KNOWN:
        if action in ("attack", "arrest"):
            return authority_known is True, ("F1" if action == "arrest" else "F2")
    return False, "F0"


def evaluate(action: str, items: list[Item], *, authority_known: bool | None = None) -> Belief:
    if action not in C.ACTIONS:
        raise ValueError(f"unknown action {action!r}")
    b = C.rules()["belief"]
    pro = [i for i in items if not i.against]
    con = [i for i in items if i.against]
    support, contra = _combine(pro), _combine(con)
    belief = Belief(action, "wrong", "no_information", support, contra, authority_known=authority_known,
                    items=list(items))
    if not items:
        belief.information_missing = True
        return belief
    quals = []
    for it in pro:
        ok, cap = _qualifies(action, it, authority_known)
        if ok:
            quals.append((C.force_index(cap), it, cap))
    warrant = next((i for i in pro if i.kind == WARRANT_KNOWN), None)
    know = next((i for i in pro if i.know_id is not None), None)
    belief.cites_warrant_id = warrant.warrant_id if warrant else None
    belief.cites_know_id = know.know_id if know else None
    if quals:
        quals.sort(key=lambda q: -q[0])
        _, it, cap = quals[0]
        belief.qualifying = it.kind
        if contra >= b["contradiction_wins_at"]:
            belief.value, belief.basis, belief.force_cap = "doubtful", "contradictory", "F1"
        else:
            belief.value, belief.basis, belief.force_cap = "justified", it.kind, cap
        return belief
    if contra > 0 and contra >= support:
        belief.basis = "contradicted"
        return belief
    if support >= b["doubt_min"]:
        belief.value = "doubtful"
        belief.force_cap = "F1"
        if warrant is not None and authority_known is not True:
            belief.basis = "warrant_without_known_authority"
        elif all(i.kind == REPUTATION for i in pro):
            belief.basis = "reputation_only"
        elif all(i.kind in _HEARSAY for i in pro):
            belief.basis = "hearsay_only"
        else:
            belief.basis = "partial_evidence"
        return belief
    belief.basis = "insufficient"
    return belief


# ---- what a person knows, from the database ----

def player_explanation(trust_in_player: float | None, prov: C.Provisional | None = None) -> Item:
    """The player's own account ("he is the thief who robbed Brand-Shei"): an allegation weighed by trust."""
    if trust_in_player is None:
        if prov is not None:
            prov.add("trust in the player", "counted as 0 (the explanation adds nothing)", 0.0)
        trust_in_player = 0.0
    w = C.rules()["belief"]["weights"]["allegation"] * max(0.0, min(1.0, trust_in_player))
    return Item(PLAYER_EXPLANATION, C.r3(w), "player")


def gather(db, believer_id: int, target_id: int, now: float, *, hold: str | None = None,
           situation: list[Item] | tuple = ()) -> list[Item]:
    """Everything ``believer_id`` holds about ``target_id``: warrants they know of (live at ``now``, in ``hold`` when
    given), crimes they saw, knowledge rows, the target's known criminal group, plus the situation items the caller
    passes (an attack under way, a weapon drawn, the target being the victim, the player's explanation)."""
    w = C.rules()["belief"]["weights"]
    recent_days = C.rules()["belief"]["firsthand_recent_days"]
    items: list[Item] = list(situation)
    from livingworld.enforce import warrants as WR
    for wr in WR.known_live(db, believer_id, target_id, now, hold=hold):
        items.append(Item(WARRANT_KNOWN, w["official"], f"warrant:{wr.warrant_id}", severity=wr.basis_severity,
                          warrant_id=wr.warrant_id, note=wr.basis_offense))
    for row in db.execute(
            "SELECT e.event_id, e.payload_json, e.game_time, ew.how FROM world_event e"
            " JOIN event_witness ew ON ew.event_id = e.event_id"
            " JOIN v_timeline_scope s ON s.timeline_id = e.timeline_id AND e.game_time <= s.cutoff_gt"
            " WHERE e.type = 'enforce.crime' AND ew.npc_id = ? AND ew.how IN ('saw','participated')"
            " AND json_extract(e.actors_json, '$[0]') = ? AND e.game_time <= ?",
            (believer_id, target_id, now)):
        p = json.loads(row["payload_json"] or "{}")
        items.append(Item(CRIME_SEEN, w["firsthand"], f"event:{row['event_id']}", severity=p.get("severity"),
                          recent=(now - row["game_time"]) <= recent_days, note=p.get("offense") or ""))
        culprit_elsewhere = p.get("actually_by")
        if culprit_elsewhere:
            items.append(Item(OTHER_CULPRIT, w["firsthand"], f"event:{row['event_id']}:other", against=True))
    for row in db.execute(
            "SELECT know_id, predicate, value, origin, confidence, COALESCE(parent_know_id, know_id) AS root"
            " FROM knowledge k JOIN v_timeline_scope s ON s.timeline_id = k.timeline_id AND k.learned_gt <= s.cutoff_gt"
            " WHERE holder_id = ? AND subject_id = ? AND superseded_by IS NULL AND learned_gt <= ?",
            (believer_id, target_id, now)):
        text = f"{row['predicate']} {row['value']}"
        against = bool(_INNOCENT_WORDS.search(text))
        if not against and not _CRIME_WORDS.search(text):
            continue
        conf = float(row["confidence"] or 0.0)
        if str(row["predicate"]).startswith("belief:"):
            kind, base = ALLEGATION, w["allegation"]
        elif row["origin"] == "witnessed":
            kind, base = FIRSTHAND_KNOWLEDGE, w["firsthand"]
        elif row["origin"] == "rumor":
            kind, base = RUMOUR, w["rumour"]
        elif row["origin"] in ("told", "overheard", "read"):
            kind, base = SECONDHAND, w["secondhand_witness"]
        else:
            kind, base = ALLEGATION, w["allegation"]
        items.append(Item(INNOCENT if against else kind, C.r3(base * conf), f"know:{row['root']}", against=against,
                          know_id=row["know_id"], note=text[:80]))
    tname = db.execute("SELECT display_name FROM npc WHERE npc_id = ?", (target_id,)).fetchone()
    for g in C.person(tname[0] if tname else None).get("groups") or []:
        if C.group(g).get("criminal"):
            items.append(Item(REPUTATION, w["reputation"], f"rep:{g}", note=C.group(g).get("name", g)))
    return items
