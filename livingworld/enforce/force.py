"""Resistance, the force it allows, the yield reset, and the judgement of one blow.

Level names never mix: law severity is S1..S5, resistance R0..R6, force F0..F3.

* R0 complies, pays, surrenders, yields or is incapacitated; R1 refuses to pay but will go; R2 refuses to surrender
  or negotiates; R3 flees without striking anyone; R4 physical resistance short of an attack; R5 an attack begun on
  someone without a deadly weapon; R6 an attack begun with a weapon or destructive spell.
* F0 words and presence; F1 restraint; F2 non-lethal force; F3 lethal force.

One flight rule (amendment 1): fleeing without attacking is R3, always. The force it allows follows the ORIGINAL
offence's severity (``basis_severity``): S1 gives F0 (no force; the answer is an escape warrant), S2 and above give F2;
lethal force never. Charges added for evading or resisting arrest have their own severities for sentencing only and
never change ``basis_severity``.

A drawn weapon is not an attack (amendment 4). It sets ``armed``, which raises the allowed force by one step but never
above F2. Only an attack actually begun (``initiated_gt``), hit or miss, reaches R5 or R6.

The yield reset is judged by when a blow BEGAN, not when it landed (amendment 4): begun after the yield is excessive
however soon it lands; begun before it and landing within ``max_swing_days`` is noted, not excessive. A blow whose
begin time is unknown is judged by its landing time (provisional).
"""
from __future__ import annotations

from dataclasses import dataclass

from livingworld.enforce import config as C

YIELDS = ("surrender", "pay", "yield", "sheathe_and_stand", "incapacitated", "paralysed", "bleedout")
ATTACKS = {"strike": "R5", "deadly": "R6"}
# what each step kind sets the suspect's resistance to (None = unchanged)
STEP_RESISTANCE = {
    "demand": None, "warning": None, "weapon_drawn": None, "weapon_sheathed": None,
    "comply": "R0", "custody": "R0", "released": "R0",
    "refuse_pay": "R1", "refuse": "R2", "negotiate": "R2",
    "flee": "R3", "struggle": "R4", "strike": "R5", "deadly": "R6",
    "escaped": None, "blow": None,
    **{y: "R0" for y in YIELDS},
}


def allowed(resistance: str, basis_severity: str, *, armed: bool = False, warnings: int = 0,
            prov: C.Provisional | None = None) -> str:
    """The most force allowed against a suspect at ``resistance``."""
    table = C.rules()["force"]
    by = table["by_resistance"]
    if resistance == "R3":
        sev = basis_severity
        if sev not in C.SEVERITY:
            sev = table["unknown_basis_severity_as"]
            if prov is not None:
                prov.add("original offence severity", f"treated as {sev} (least force)", sev)
        f = by["R3"][sev]
    elif resistance == "R2" and warnings >= table["warnings_before_restraint"]:
        f = by["R2_after_final_warning"]
    else:
        f = by[resistance]
    if armed and resistance not in ("R0", "R6"):
        cap = C.force_index(table["armed_cap"])
        f = C.FORCE[max(C.force_index(f), min(cap, C.force_index(f) + table["armed_raises_by"]))]
    return f


@dataclass(frozen=True)
class BlowJudgement:
    verdict: str              # within | excessive | noted
    allowed: str
    used: str
    reasons: tuple[str, ...]
    provisional: bool


def judge_blow(used: str, *, resistance_at_start: str, basis_severity: str, armed: bool, warnings: int,
               initiated_gt: float | None, landed_gt: float | None, yield_gt: float | None,
               prov: C.Provisional) -> BlowJudgement:
    """Proportion for one blow by the enforcing side. ``resistance_at_start`` is the suspect's level when the blow
    BEGAN; ``yield_gt`` the moment the suspect last yielded (None if they have not)."""
    reasons: list[str] = []
    provisional = False
    n0 = len(prov.items)
    max_swing = C.rules()["force"]["max_swing_days"]
    start = initiated_gt
    if start is None:
        start = landed_gt
        provisional = True
        prov.add("when the blow began", "judged by when it landed", landed_gt)
        reasons.append("the start of the blow was not recorded; judged by when it landed (provisional)")
    elif landed_gt is not None and landed_gt - initiated_gt > max_swing:
        provisional = True
        prov.add("a believable start of the blow", "judged by when it landed (the recorded start is too early)",
                 landed_gt)
        reasons.append("the recorded start is longer before the hit than any swing takes; judged by the hit")
        start = landed_gt
    if yield_gt is not None and start is not None and start > yield_gt:
        return BlowJudgement("excessive", "F1", used,
                             tuple(reasons + ["the blow was begun after the suspect yielded"]), provisional)
    if yield_gt is not None and start is not None and start <= yield_gt:
        if landed_gt is None or landed_gt - yield_gt <= max_swing:
            return BlowJudgement("noted", allowed(resistance_at_start, basis_severity, armed=armed, warnings=warnings),
                                 used, tuple(reasons + ["the blow was already under way when the suspect yielded"]),
                                 provisional)
        return BlowJudgement("excessive", "F1", used,
                             tuple(reasons + ["the blow landed too long after the yield to have been under way"]),
                             True)
    cap = allowed(resistance_at_start, basis_severity, armed=armed, warnings=warnings, prov=prov)
    if C.force_index(used) > C.force_index(cap):
        return BlowJudgement("excessive", cap, used,
                             tuple(reasons + [f"{used} used where {cap} was the most allowed at {resistance_at_start}"]),
                             provisional or len(prov.items) > n0)
    return BlowJudgement("within", cap, used, tuple(reasons), provisional or len(prov.items) > n0)
