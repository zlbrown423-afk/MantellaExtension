"""Arrest encounters: opening, steps in order, the yield reset, rulings, added charges, outcomes and witnesses.

Order inside every step (the design's order of operations):

1. a yield (surrender, paying, sheathing and standing still, incapacity) resets resistance to R0 FIRST, before any
   ruling or memory; from then on only F1 for the escort is allowed, and a blow BEGUN after it is excessive;
2. the step is stored with the suspect's resistance after it and any gap filled by a provisional policy;
3. rulings: an enforcing-side blow is judged for proportion at the moment it began; a suspect's attack is self-defence
   if the force it answered was unlawful or excessive, otherwise its own charge is added;
4. outcomes: escape issues an escape warrant (original offence plus evading_arrest) when the arrest was lawful;
   custody serves the warrant, or is ruled unlawful detention when there were no grounds or authority.

E1 has no game records: encounters come from the dev command and the tests. The game sending them is E2/E4.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field

from livingworld.enforce import config as C, force as F, legitimacy as L, warrants as WR
from livingworld.store.minors import is_child

logger = logging.getLogger(__name__)

OPEN, CUSTODY, ESCAPED, INCAPACITATED, RELEASED, DEAD = "open", "custody", "escaped", "incapacitated", "released", "dead"
ENDS = {"custody": CUSTODY, "escaped": ESCAPED, "released": RELEASED, "dead": DEAD}


@dataclass
class State:
    encounter_id: int
    enforcer_id: int
    suspect_id: int
    hold: str | None
    location: str | None
    warrant_id: int | None
    seen_offense: str | None
    basis_severity: str
    authority: str | None
    demand: L.Ruling
    grounds: L.Grounds
    resistance: str = "R0"
    armed: bool = False
    warnings: int = 0
    demanded: bool = False
    yield_gt: float | None = None
    outcome: str = OPEN
    seq: int = 0
    steps: list[dict] = field(default_factory=list)


@dataclass
class StepResult:
    step_id: int
    seq: int
    resistance: str
    allowed: str
    rulings: list[tuple[int, L.Ruling]] = field(default_factory=list)
    added_charges: list[str] = field(default_factory=list)
    warrant_id: int | None = None
    provisional: list[dict] = field(default_factory=list)


def _timeline(db) -> int:
    return db.execute("SELECT timeline_id FROM timeline WHERE is_active = 1").fetchone()[0]


def _event(db, kind: str, actors: list[int | None], payload: dict, gt: float, location: str | None,
           witnesses: list[int]) -> int:
    actors = [a for a in actors if a is not None]
    eid = db.execute("INSERT INTO world_event (timeline_id, type, location, actors_json, payload_json, source, game_time)"
                     " VALUES (?,?,?,?,?,?,?)", (_timeline(db), f"enforce.{kind}", location, json.dumps(actors),
                                                 json.dumps(payload), "sim", gt)).lastrowid
    for n in dict.fromkeys(list(actors) + list(witnesses or [])):
        if n is not None and not is_child(db, n):
            db.execute("INSERT OR IGNORE INTO event_witness (event_id, npc_id, how) VALUES (?,?,?)",
                       (eid, n, "participated" if n in actors else "saw"))
    return eid


def record_crime(db, culprit_id: int, offense_key: str, gt: float, *, location: str | None = None,
                 witnesses: list[int] = (), victim_id: int | None = None, actually_by: int | None = None) -> int:
    """A crime the game (or a test) says happened, seen by ``witnesses``. ``actually_by``: the true culprit when the
    witnesses saw it wrongly attributed (they hold contradicting evidence about ``culprit_id``)."""
    from livingworld.law import code as LC
    off = LC.offense(offense_key)
    if off is None:
        raise ValueError(f"unknown offence {offense_key!r}")
    return _event(db, "crime", [culprit_id, victim_id], {"offense": offense_key, "severity": off.severity,
                                                         "actually_by": actually_by}, gt, location, list(witnesses))


def open_encounter(db, enforcer_id: int, suspect_id: int, gt: float, *, hold: str | None = None,
                   location: str | None = None, warrant_id: int | None = None, seen_offense: str | None = None,
                   seen_recent: bool = True, witnesses: list[int] = ()) -> State:
    """Open an arrest attempt and rule on the demand itself (authority, grounds). Nothing hostile follows from an
    unlawful demand: it is recorded and its ruling stands."""
    if is_child(db, enforcer_id) or is_child(db, suspect_id):
        raise ValueError("children are never party to an arrest")
    if hold is None and location:
        from livingworld.law import code as LC
        hold = LC.hold_of(location)
    auth = L.authority(db, enforcer_id, hold, gt)
    g = L.grounds(db, enforcer_id, suspect_id, hold, gt, seen_offense=seen_offense, seen_recent=seen_recent)
    if warrant_id is None and g.warrant_id is not None:
        warrant_id = g.warrant_id
    sev = g.severity
    if sev is None and warrant_id is not None:
        w = WR.get(db, warrant_id)
        sev = w.basis_severity if w else None
    basis_sev = sev if sev in C.SEVERITY else "unknown"
    eid = db.execute(
        "INSERT INTO arrest (timeline_id, enforcer_id, suspect_id, warrant_id, seen_offense, hold, location,"
        " basis_severity, authority, opened_gt) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (_timeline(db), enforcer_id, suspect_id, warrant_id, seen_offense, hold, location, basis_sev, auth, gt)).lastrowid
    demand = L.rule_demand(auth, g)
    L.record(db, eid, None, enforcer_id, demand, gt)
    st = load(db, eid)
    return st


def load(db, encounter_id: int) -> State:
    e = db.execute("SELECT * FROM v_arrest WHERE encounter_id = ?", (encounter_id,)).fetchone()
    if e is None:
        raise ValueError(f"no encounter {encounter_id} on this timeline")
    d = db.execute("SELECT * FROM v_force_ruling WHERE encounter_id = ? AND step_id IS NULL ORDER BY ruling_id LIMIT 1",
                   (encounter_id,)).fetchone()
    demand = L.Ruling(d["ruling"], d["failed_test"], reasons=json.loads(d["reasons_json"])) if d else L.Ruling(L.UNLAWFUL, "grounds")
    g = L.grounds(db, e["enforcer_id"], e["suspect_id"], e["hold"], e["opened_gt"], seen_offense=e["seen_offense"],
                  seen_recent=True)
    st = State(e["encounter_id"], e["enforcer_id"], e["suspect_id"], e["hold"], e["location"], e["warrant_id"],
               e["seen_offense"], e["basis_severity"], e["authority"], demand, g)
    for s in db.execute("SELECT * FROM v_arrest_step WHERE encounter_id = ? ORDER BY seq", (encounter_id,)):
        s = dict(s)
        st.steps.append(s)
        st.seq = s["seq"]
        st.resistance, st.armed, st.warnings = s["resistance"], bool(s["armed"]), s["warnings"]
        if s["kind"] == "demand":
            st.demanded = True
        if s["kind"] in F.YIELDS:
            st.yield_gt = s["game_time"]
        elif F.STEP_RESISTANCE.get(s["kind"]) not in (None, "R0"):
            st.yield_gt = None     # resistance resumed after a yield
        if s["kind"] in ENDS:
            st.outcome = ENDS[s["kind"]]
        elif s["kind"] in ("incapacitated", "bleedout", "paralysed"):
            st.outcome = INCAPACITATED if st.outcome == OPEN else st.outcome
    return st


def _resistance_at(st: State, t: float | None) -> tuple[str, bool, int]:
    """The suspect's resistance, armed state and warnings as they stood at game time ``t``."""
    res, armed, warn = "R0", False, 0
    for s in st.steps:
        if t is not None and s["game_time"] > t:
            break
        res, armed, warn = s["resistance"], bool(s["armed"]), s["warnings"]
    return res, armed, warn


def step(db, encounter_id: int, kind: str, gt: float, *, actor_id: int | None = None, target_id: int | None = None,
         force: str | None = None, initiated_gt: float | None = None, landed_gt: float | None = None,
         witnesses: list[int] = (), note: str = "") -> StepResult:
    if kind not in F.STEP_RESISTANCE:
        raise ValueError(f"unknown step kind {kind!r}")
    st = load(db, encounter_id)
    if st.outcome in (CUSTODY, ESCAPED, RELEASED, DEAD) and kind not in ("blow",):
        raise ValueError(f"encounter {encounter_id} has ended ({st.outcome})")
    prov = C.Provisional()
    seq = st.seq + 1
    res, armed, warnings = st.resistance, st.armed, st.warnings
    # 1. the yield reset comes first
    if kind in F.YIELDS:
        res, armed = "R0", False
    else:
        new = F.STEP_RESISTANCE[kind]
        if new is not None:
            res = new
        if kind == "weapon_drawn":
            armed = True
        elif kind == "weapon_sheathed":
            armed = False
        elif kind == "warning":
            warnings += 1
    if kind in ("strike", "deadly") and initiated_gt is None:
        initiated_gt = landed_gt if landed_gt is not None else gt
        prov.add("when the attack began", "taken as when it was recorded", initiated_gt)
    basis = st.basis_severity
    allowed = F.allowed(res, basis, armed=armed, warnings=warnings, prov=prov)
    actor = actor_id if actor_id is not None else (st.suspect_id if kind not in ("demand", "warning", "blow", "custody",
                                                                               "released") else st.enforcer_id)
    target = target_id if target_id is not None else (st.enforcer_id if actor == st.suspect_id else st.suspect_id)
    event_id = _event(db, kind, [actor, target], {"encounter_id": encounter_id, "seq": seq, "resistance": res,
                                                   "force": force}, gt, st.location, list(witnesses))
    step_force = force if kind == "blow" else (allowed if kind in ("flee", "struggle", "strike", "deadly") else None)
    step_id = db.execute(
        "INSERT INTO arrest_step (timeline_id, encounter_id, seq, kind, actor_id, target_id, resistance, armed, warnings,"
        " force, initiated_gt, landed_gt, event_id, note, provisional_json, game_time) VALUES"
        " (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (_timeline(db), encounter_id, seq, kind, actor, target, res, int(armed), warnings, step_force, initiated_gt,
         landed_gt, event_id, note, prov.json(), gt)).lastrowid
    out = StepResult(step_id, seq, res, allowed, warrant_id=st.warrant_id)
    lawful_arrest = st.demand.ruling == L.LAWFUL
    # 3. rulings
    if kind == "blow":
        if force not in C.FORCE:
            raise ValueError("a blow needs its force level F0..F3")
        if actor == st.suspect_id:
            raise ValueError("a suspect's attack is a 'strike' or 'deadly' step, not a 'blow'")
        start = initiated_gt if initiated_gt is not None else landed_gt
        r_at, a_at, w_at = _resistance_at(st, start if start is not None else gt)
        verdict = F.judge_blow(force, resistance_at_start=r_at, basis_severity=basis, armed=a_at, warnings=w_at,
                               initiated_gt=initiated_gt, landed_gt=landed_gt if landed_gt is not None else gt,
                               yield_gt=st.yield_gt, prov=prov)
        ruling = L.rule_force(st.demand, demanded_before=st.demanded, resistance_at_start=r_at, verdict=verdict,
                              stopping_crime=st.grounds.stop and kind == "blow")
        ruling.provisional = ruling.provisional or bool(prov)
        matter_id = _matter_for(db, st, step_id, event_id, actor, ruling, gt, witnesses)
        rid = L.record(db, encounter_id, step_id, actor, ruling, gt, matter_id)
        out.rulings.append((rid, ruling))
    elif kind in ("strike", "deadly"):
        answered = [r for r in db.execute(
            "SELECT ruling FROM v_force_ruling WHERE encounter_id = ? AND subject_id <> ? AND step_id IS NOT NULL",
            (encounter_id, st.suspect_id)) if r[0] in (L.EXCESSIVE, L.UNLAWFUL)]
        if actor == st.suspect_id and (answered or (not lawful_arrest and _any_blow(db, encounter_id))):
            ruling = L.Ruling(L.SELF_DEFENCE, reasons=["answered force that was unlawful or excessive"])
        elif actor == st.suspect_id:
            ruling = L.Ruling(L.UNLAWFUL, reasons=["attacked the one arresting them" if lawful_arrest else
                                                    "attacked during an arrest attempt"])
            if lawful_arrest:
                key = C.rules()["offences"]["strike_deadly" if kind == "deadly" else "strike_unarmed"]
                out.added_charges.append(key)
        else:
            ruling = L.Ruling(L.UNLAWFUL, reasons=["an attack by someone else during the arrest"])
        rid = L.record(db, encounter_id, step_id, actor, ruling, gt)
        out.rulings.append((rid, ruling))
    elif kind == "flee" and lawful_arrest:
        out.added_charges.append(C.rules()["offences"]["flight"])
    elif kind == "struggle" and lawful_arrest:
        out.added_charges.append(C.rules()["offences"]["physical_resistance"])
    if out.added_charges and st.warrant_id is not None:
        have = {c["offense_key"] for c in WR.charges(db, st.warrant_id) if c["encounter_id"] == encounter_id}
        for key in out.added_charges:
            if key not in have:
                WR.add_charge(db, st.warrant_id, key, gt, reason=f"{kind} during arrest {encounter_id}",
                              encounter_id=encounter_id)
    # 4. outcomes
    if kind == "escaped" and lawful_arrest:
        original = None
        if st.warrant_id is not None:
            w = WR.get(db, st.warrant_id)
            original = w.basis_offense if w else None
            WR.set_status(db, st.warrant_id, "superseded", gt, reason="escaped; escape warrant issued",
                          encounter_id=encounter_id)
        original = original or st.seen_offense
        if original and st.hold:
            extra = [(C.rules()["offences"]["flight"], "escaped from a lawful arrest")]
            if st.warrant_id is not None:
                extra += [(c["offense_key"], c["reason"]) for c in WR.charges(db, st.warrant_id)
                          if c["role"] == "added" and c["offense_key"] != C.rules()["offences"]["flight"]]
            w2 = WR.issue(db, st.suspect_id, st.hold, original, gt, basis="escape", reason=f"escaped arrest {encounter_id}",
                          issued_by_id=st.enforcer_id, encounter_id=encounter_id, extra_charges=extra)
            out.warrant_id = w2.warrant_id
    elif kind == "custody":
        if lawful_arrest:
            if st.warrant_id is not None:
                WR.set_status(db, st.warrant_id, "served", gt, reason="taken into custody", by_id=st.enforcer_id,
                              encounter_id=encounter_id)
        else:
            ruling = L.Ruling(L.UNLAWFUL, st.demand.failed_test, reasons=["custody without " + (
                "authority" if st.demand.failed_test == "authority" else "grounds")])
            matter_id = _matter_for(db, st, step_id, event_id, st.enforcer_id, ruling, gt, witnesses, detention=True)
            rid = L.record(db, encounter_id, step_id, st.enforcer_id, ruling, gt, matter_id)
            out.rulings.append((rid, ruling))
    out.provisional = prov.items
    if prov:
        db.execute("UPDATE arrest_step SET provisional_json = ? WHERE step_id = ?", (prov.json(), step_id))
    return out


def _any_blow(db, encounter_id: int) -> bool:
    return db.execute("SELECT 1 FROM v_arrest_step WHERE encounter_id = ? AND kind = 'blow'", (encounter_id,)).fetchone() is not None


def _matter_for(db, st: State, step_id: int, event_id: int, actor_id: int, ruling: L.Ruling, gt: float,
                witnesses, *, detention: bool = False) -> int | None:
    """Excessive or unlawful force (or detention) opens a matter with the witnesses who saw it; lawful never does,
    and contradicts the 'unjustified' element of any assault matter already naming the actor for this act."""
    from livingworld.evidence import enabled as ev_enabled, records as R
    if not ev_enabled():
        return None
    if ruling.ruling in (L.LAWFUL, L.NOTED, L.SELF_DEFENCE):
        events = {r[0] for r in db.execute("SELECT event_id FROM v_arrest_step WHERE encounter_id = ?", (st.encounter_id,))}
        for m in R.matters(db, party_id=actor_id):
            if m.offense_key in ("assault", "aggravated_assault") and m.incident_event_id in events \
                    and actor_id in R.suspects(db, m.matter_id):
                R.add_exhibit(db, m.matter_id, "The arrest was ruled lawful and the force within what was allowed.", gt,
                              provenance="record", acquisition="official_request", source_desc="enforcement ruling",
                              event_id=event_id, bearings=[("unjustified", "contradicts")], reopen=False)
        return None
    if detention:
        key, ev_el, id_el = "unlawful_detention", "detention", "detainer"
    elif st.authority is not None and actor_id == st.enforcer_id:
        key, ev_el, id_el = "abuse_of_authority", "unlawful_act", "official"
    else:
        key, ev_el, id_el = "assault", "harm", "assailant"
    who = db.execute("SELECT display_name FROM npc WHERE npc_id = ?", (actor_id,)).fetchone()
    m = R.open_matter(db, key, f"{ruling.ruling.capitalize()} force by {who[0] if who else 'someone'} in arrest {st.encounter_id}",
                      gt, opened_from="incident", jurisdiction=st.hold, location=st.location, incident_event_id=event_id,
                      suspects=[actor_id], reason="; ".join(ruling.reasons)[:300])
    for w in witnesses:
        if w in (actor_id,) or is_child(db, w):
            continue
        R.add_exhibit(db, m.matter_id, f"Saw the blow in arrest {st.encounter_id}.", gt, provenance="witnessed",
                      acquisition="interview", source_id=w, event_id=event_id, occurred_gt=gt,
                      bearings=[(ev_el, "supports"), (id_el, "supports")], reopen=False)
    if key in ("assault", "unlawful_detention"):
        el = "unjustified" if key == "assault" else "no_lawful_ground"
        R.add_exhibit(db, m.matter_id, f"The enforcement ruling found it {ruling.ruling} ({ruling.failed_test}).", gt,
                      provenance="record", acquisition="official_request", source_desc=f"enforcement ruling {st.encounter_id}",
                      event_id=event_id, bearings=[(el, "supports")], reopen=False)
    return m.matter_id


def remember(db, encounter_id: int, gt: float) -> list[int]:
    """Each witness's recollection of the encounter from what THEY saw. Someone who saw only the end is marked
    partial and may draw the wrong conclusion about who struck first; that is stored as their belief, and only the
    firsthand exhibits of what they actually saw ever reach a matter."""
    st = load(db, encounter_id)
    if not st.steps:
        return []
    names = {r[0]: r[1] for r in db.execute("SELECT npc_id, display_name FROM npc WHERE npc_id IN (%s)" % ",".join(
        "?" * len({st.enforcer_id, st.suspect_id})), tuple({st.enforcer_id, st.suspect_id}))}
    first_seq = st.steps[0]["seq"]
    seen: dict[int, list[dict]] = {}
    for s in st.steps:
        for (n,) in db.execute("SELECT npc_id FROM event_witness WHERE event_id = ? AND how = 'saw'", (s["event_id"],)):
            seen.setdefault(n, []).append(s)
    out = []
    for n, steps in seen.items():
        if n in (st.enforcer_id, st.suspect_id) or is_child(db, n):
            continue
        if db.execute("SELECT 1 FROM v_arrest_witness WHERE encounter_id = ? AND npc_id = ?", (encounter_id, n)).fetchone():
            continue
        from_seq = steps[0]["seq"]
        partial = from_seq > first_seq
        blows = [s for s in steps if s["kind"] in ("blow", "strike", "deadly")]
        struck_first = blows[0]["actor_id"] if blows else None
        enf, sus = names.get(st.enforcer_id, "the guard"), names.get(st.suspect_id, "someone")
        parts = []
        for s in steps:
            parts.append(_words(s, enf, sus, st))
        text = (f"I saw {enf} arresting {sus}: " if not partial else f"I came upon {enf} and {sus} part way through: ")
        text += "; ".join(p for p in parts if p)
        if partial:
            text += ". I did not see how it began."
            if struck_first is not None:
                text += f" It looked to me as if {names.get(struck_first, 'one of them')} struck first."
        valence = -0.3 if any(s["kind"] in ("blow", "strike", "deadly") for s in steps) else 0.0
        mem_id = db.execute(
            "INSERT INTO memory (timeline_id, owner_id, kind, content, about_ids_json, location, occurred_gt, importance,"
            " valence, intensity, created_by, source_kind, confidence, event_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (_timeline(db), n, "episodic", text[:600], json.dumps([st.enforcer_id, st.suspect_id]), st.location, gt,
             0.5, valence, abs(valence), "perception", "experienced", 0.6 if partial else 0.9, steps[-1]["event_id"])).lastrowid
        db.execute("INSERT INTO memory_source (mem_id, event_id) VALUES (?,?)", (mem_id, steps[-1]["event_id"]))
        db.execute("INSERT INTO arrest_witness (timeline_id, encounter_id, npc_id, from_seq, partial, thinks_struck_first,"
                   " recollection, mem_id, game_time) VALUES (?,?,?,?,?,?,?,?,?)",
                   (_timeline(db), encounter_id, n, from_seq, int(partial), struck_first if partial else
                    (blows[0]["actor_id"] if blows else None), text[:600], mem_id, gt))
        out.append(mem_id)
    return out


def _words(s: dict, enf: str, sus: str, st: State) -> str:
    k = s["kind"]
    actor = enf if s["actor_id"] == st.enforcer_id else (sus if s["actor_id"] == st.suspect_id else "someone")
    return {
        "demand": f"{enf} told {sus} to come along", "warning": f"{enf} warned {sus}",
        "refuse": f"{sus} refused", "refuse_pay": f"{sus} would not pay but agreed to go", "negotiate": f"{sus} argued",
        "pay": f"{sus} paid", "surrender": f"{sus} gave up", "yield": f"{sus} yielded", "comply": f"{sus} went quietly",
        "flee": f"{sus} ran", "struggle": f"{sus} struggled", "strike": f"{actor} struck out",
        "deadly": f"{actor} attacked with a weapon", "weapon_drawn": f"{actor} drew a weapon",
        "weapon_sheathed": f"{actor} put the weapon away", "blow": f"{actor} hit {sus if actor != sus else enf}",
        "custody": f"{sus} was taken away", "escaped": f"{sus} got away", "released": f"{sus} was let go",
        "incapacitated": f"{sus} went down", "bleedout": f"{sus} went down", "paralysed": f"{sus} was held fast",
        "sheathe_and_stand": f"{sus} put the weapon away and stood still",
    }.get(k, "")


def rulings(db, encounter_id: int) -> list[dict]:
    return [dict(r) for r in db.execute("SELECT * FROM v_force_ruling WHERE encounter_id = ? ORDER BY ruling_id",
                                        (encounter_id,))]


def active(db, now: float) -> list[int]:
    """Encounters still open on the loaded timeline (no ending step yet): what a reload reconciles against."""
    out = []
    for (eid,) in db.execute("SELECT encounter_id FROM v_arrest WHERE opened_gt <= ? ORDER BY encounter_id", (now,)):
        if load(db, eid).outcome in (OPEN, INCAPACITATED):
            out.append(eid)
    return out
