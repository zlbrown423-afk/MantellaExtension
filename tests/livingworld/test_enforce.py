"""Dynamic bounty, arrest and lawful hostility, phase E1 (livingworld/enforce), on a real in-memory database.

T1-T26 are the design's test matrix (https://claude.ai/artifact/W67gsdkgbwb63WpDT7WYyf, revision 2); the A-tests cover
the eight E1 amendments: one flight rule, exact conscience thresholds, unknown information, drawn weapon vs attack and
the yield window by start time, action-specific beliefs, the auditable ledger, the model-not-proof label, and missing
or contradictory evidence.

What these tests cannot show: anything the game does. The Resisting faction is checked only as a Python model of the
E4 design (transitions.py), which is not evidence of Papyrus or Skyrim VR behaviour. The in-game questions are in the
design doc and the pull request.
"""
import json

import pytest

from livingworld.enforce import belief as B, config as C, conscience as K, encounter as E, force as F
from livingworld.enforce import gate as G, intervene as I, ledger as LG, legitimacy as L, prompts as P
from livingworld.enforce import transitions as T, warrants as WR
from livingworld.enforce import enforce_enabled
from livingworld.store.world_store import WorldStore

RIFT, WHITERUN = "The Rift", "Whiterun"


@pytest.fixture
def store():
    return WorldStore(":memory:")


@pytest.fixture
def db(store):
    with store.transaction() as conn:
        yield conn


_seq = [0x100]


def npc(db, name, player=False, child=False, race="Nord"):
    _seq[0] += 1
    return db.execute("INSERT INTO npc (plugin, base_form_id, display_name, is_player, race, is_child, created_gt)"
                      " VALUES ('Skyrim.esm', ?, ?, ?, ?, ?, 0)",
                      (f"0x00FF{_seq[0]:04X}", name, int(player), race, int(child))).lastrowid


def rel(db, a, b, trust=0.0, affinity=0.0, status="acquaintance", kinship=None):
    db.execute("INSERT OR REPLACE INTO relationship (from_id, to_id, status, kinship, trust, affinity, updated_gt)"
               " VALUES (?,?,?,?,?,?,0)", (a, b, status, kinship, trust, affinity))


def load_older_save(db, at):
    db.execute("UPDATE timeline SET is_active = 0")
    db.execute("INSERT INTO timeline (parent_id, branch_game_time, is_active) VALUES (1, ?, 1)", (at,))


def count(db, view, where="1", params=()):
    return db.execute(f"SELECT COUNT(*) FROM {view} WHERE {where}", params).fetchone()[0]


def whiterun_guard(db, name="Whiterun Guard"):
    g = npc(db, name)
    db.execute("INSERT INTO guard_profile (npc_id, org_key, given_name, first_seen_gt) VALUES (?,?,?,0)",
               (g, "whiterun_guard", name + " " + str(g)))
    return g


def rift_deputy(db, name="Riften Guard", gt=0.0):
    g = npc(db, name)
    L.grant_commission(db, g, RIFT, "deputised", gt, reason="test: Rift guard")
    return g


@pytest.fixture
def world(db):
    w = {"player": npc(db, "Zachary Lex", player=True)}
    w["mjoll"] = npc(db, "Mjoll the Lioness")
    w["mercer"] = npc(db, "Mercer Frey")
    w["lydia"] = npc(db, "Lydia")
    w["civ"] = npc(db, "Brand-Shei")
    rel(db, w["mjoll"], w["player"], 0.6, 0.6, "friend")
    rel(db, w["lydia"], w["player"], 0.5, 0.5, "friend")
    return w


# ---- data and flag ----

def test_shipped_data_is_sound():
    assert C.validate() == []
    from livingworld.law import code as LC
    assert LC.validate() == []
    assert LC.offense("evading_arrest").severity == "S1"
    assert LC.offense("resisting_arrest").severity == "S2"


def test_flag_is_off_by_default(monkeypatch):
    monkeypatch.delenv("MANTELLA_LW_ENFORCE", raising=False)
    assert enforce_enabled() is False
    monkeypatch.setenv("MANTELLA_LW_ENFORCE", "1")
    assert enforce_enabled() is True


def test_migration_047_is_applied_and_leaves_044_free(store):
    versions = store.applied_versions()
    assert 47 in versions and 44 not in versions


# ---- T1-T8: the original scenarios ----

def test_T1_wanted_guild_member_surrenders_peacefully(db, world):
    guard = rift_deputy(db)
    w = WR.issue(db, world["mercer"], RIFT, "theft", 5.0, basis="court", reason="theft from Brand-Shei",
                 issued_by_id=guard)
    st = E.open_encounter(db, guard, world["mercer"], 6.0, hold=RIFT, location="Riften")
    assert st.demand.ruling == L.LAWFUL and st.warrant_id == w.warrant_id
    E.step(db, st.encounter_id, "demand", 6.0)
    r = E.step(db, st.encounter_id, "surrender", 6.001)
    assert r.resistance == "R0" and r.allowed == "F1" and not r.rulings
    E.step(db, st.encounter_id, "custody", 6.002)
    assert WR.get(db, w.warrant_id).status == "served"
    assert E.load(db, st.encounter_id).outcome == E.CUSTODY
    load_older_save(db, 5.5)
    assert count(db, "v_arrest") == 0 and count(db, "v_arrest_step") == 0
    assert WR.get(db, w.warrant_id).status == "active"


def test_T2_refuses_to_pay_but_accepts_arrest(db, world):
    guard = rift_deputy(db)
    WR.issue(db, world["civ"], RIFT, "trespass", 5.0, basis="court", reason="trespass", issued_by_id=guard)
    st = E.open_encounter(db, guard, world["civ"], 6.0, hold=RIFT)
    E.step(db, st.encounter_id, "demand", 6.0)
    r = E.step(db, st.encounter_id, "refuse_pay", 6.001)
    assert r.resistance == "R1" and r.allowed == "F0"
    E.step(db, st.encounter_id, "comply", 6.002)
    E.step(db, st.encounter_id, "custody", 6.003)
    kinds = [s["kind"] for s in E.load(db, st.encounter_id).steps]
    assert kinds == ["demand", "refuse_pay", "comply", "custody"]
    assert count(db, "v_bounty_entry") == 0      # the player's vanilla bounty is never touched


def test_T3_suspect_flees_without_attacking_S2_original(db, world):
    guard = rift_deputy(db)
    w = WR.issue(db, world["civ"], RIFT, "assault", 5.0, basis="court", reason="hit a dockworker", issued_by_id=guard)
    st = E.open_encounter(db, guard, world["civ"], 6.0, hold=RIFT)
    E.step(db, st.encounter_id, "demand", 6.0)
    r = E.step(db, st.encounter_id, "flee", 6.001)
    assert r.resistance == "R3" and r.allowed == "F2" and r.added_charges == ["evading_arrest"]
    reg = T.RegistryModel()
    reg.demand(st.encounter_id, "civ", 6.0, lawful=True)
    reg.flee("civ", 6.001, basis_severity=w.basis_severity, observed_by_game=True, lawful=True)
    assert reg.resisting == {"civ": 1}
    r = E.step(db, st.encounter_id, "escaped", 6.01)
    reg.escape("civ", 6.01)
    assert reg.resisting == {} and "civ" in reg.wanted
    w2 = WR.get(db, r.warrant_id)
    assert w2.basis == "escape" and w2.basis_offense == "assault" and w2.basis_severity == "S2"
    assert {c["offense_key"] for c in WR.charges(db, w2.warrant_id)} == {"assault", "evading_arrest"}
    assert WR.get(db, w.warrant_id).status == "superseded"


def test_T4_suspect_attacks_arresting_guard_and_witnesses_differ(db, world):
    guard = rift_deputy(db)
    early, late = npc(db, "Keerava"), npc(db, "Talen-Jei")
    WR.issue(db, world["civ"], RIFT, "theft", 5.0, basis="court", reason="theft", issued_by_id=guard)
    st = E.open_encounter(db, guard, world["civ"], 6.0, hold=RIFT)
    E.step(db, st.encounter_id, "demand", 6.0, witnesses=[early])
    r = E.step(db, st.encounter_id, "deadly", 6.001, initiated_gt=6.001, witnesses=[early])
    assert r.resistance == "R6" and r.allowed == "F3" and r.added_charges == ["aggravated_assault"]
    assert r.rulings[0][1].ruling == L.UNLAWFUL
    b = E.step(db, st.encounter_id, "blow", 6.0012, force="F3", initiated_gt=6.0011, landed_gt=6.0012,
               witnesses=[early, late])
    assert b.rulings[0][1].ruling == L.LAWFUL
    E.step(db, st.encounter_id, "incapacitated", 6.002, witnesses=[early, late])
    E.remember(db, st.encounter_id, 6.003)
    rows = {r["npc_id"]: r for r in db.execute("SELECT * FROM v_arrest_witness")}
    assert rows[early]["partial"] == 0 and rows[late]["partial"] == 1
    assert "did not see how it began" in rows[late]["recollection"]
    assert "did not see" not in rows[early]["recollection"]
    by_subject = {(r["subject_id"], r["ruling"]) for r in E.rulings(db, st.encounter_id)}
    assert (world["civ"], L.UNLAWFUL) in by_subject and (guard, L.LAWFUL) in by_subject


def test_T5_follower_ordered_on_innocent_refuses_and_call_dropped(db, world):
    people = [G.Person("Zachary Lex", world["player"], is_player=True), G.Person("Lydia", world["lydia"], is_follower=True),
              G.Person("Brand-Shei", world["civ"])]
    act = {"identifier": G.ATTACK, "arguments": {"source": ["Lydia"], "target": "Brand-Shei"}}
    kept, said = G.judge(db, [act], people, now=3.0, conv_id=1, hold=RIFT)
    assert kept == [] and "Lydia refuses" in said[0]
    d = db.execute("SELECT * FROM v_order_decision").fetchone()
    assert d["belief"] == "wrong" and d["belief_basis"] == "no_information"
    assert d["outcome"] == K.REFUSE and d["ordered_by_id"] == world["player"]


def _mjoll_decision(db, world, now, **kw):
    d = K.judge(db, world["mjoll"], world["mercer"], world["player"], now, in_service=True, hold=RIFT, **kw)
    did = K.store(db, world["mjoll"], world["mercer"], d, now, action=kw.get("action", "attack"),
                  ordered_by_id=world["player"], source="test")
    return d, did


def test_T6_mjoll_on_mercer_three_variants(db, world):
    # a) no warrant, no authority, Mercer not hostile
    d, did = _mjoll_decision(db, world, 10.0)
    assert d.belief.value == "doubtful" and d.belief.basis == "reputation_only"
    assert d.band == K.WILLING and d.outcome == K.NONLETHAL
    st = E.open_encounter(db, world["player"], world["mercer"], 10.0, hold=RIFT)
    assert st.demand.ruling == L.UNLAWFUL and st.demand.failed_test == "authority"
    row = db.execute("SELECT * FROM v_order_decision WHERE decision_id = ?", (did,)).fetchone()
    assert row["belief"] == "doubtful" and row["outcome"] == K.NONLETHAL and row["ruling_id"] is None
    assert count(db, "v_force_ruling", "encounter_id = ?", (st.encounter_id,)) == 1   # stored apart
    # b) a Rift warrant Mjoll knows of, the player commissioned in the Rift, an arrest
    L.grant_commission(db, world["player"], RIFT, "written", 10.0, reason="Jarl's writ")
    w = WR.issue(db, world["mercer"], RIFT, "theft", 10.0, basis="court", reason="writ", issued_by_id=world["player"])
    WR.knows(db, w.warrant_id, world["mjoll"], 10.0, how="told", told_by_id=world["player"])
    d, _ = _mjoll_decision(db, world, 10.1, action="arrest", authority_known=True)
    assert d.belief.value == "justified" and d.outcome == K.COMPLY
    st = E.open_encounter(db, world["player"], world["mercer"], 10.1, hold=RIFT)
    assert st.demand.ruling == L.LAWFUL
    # c) Mercer openly attacking the player
    d, _ = _mjoll_decision(db, world, 10.2, situation={"target_attacking_player": True, "attack_deadly": True},
                           belief_items=[B.Item(B.THREAT_ATTACK, 1.0, "situation", deadly=True)])
    assert d.outcome == K.COMPLY and d.force_cap == "F3" and "attacking the player" in d.reasons[0]


def test_T7_guard_sees_player_unlawful_violence(db, world):
    guard = whiterun_guard(db)
    st = E.open_encounter(db, world["player"], world["civ"], 2.0, hold=WHITERUN, witnesses=[guard])
    assert st.demand.ruling == L.UNLAWFUL
    r = E.step(db, st.encounter_id, "blow", 2.001, actor_id=world["player"], force="F2", initiated_gt=2.001,
               witnesses=[guard])
    rid, ruling = r.rulings[0]
    assert ruling.ruling == L.UNLAWFUL
    m = db.execute("SELECT matter_id FROM v_force_ruling WHERE ruling_id = ?", (rid,)).fetchone()[0]
    assert m is not None
    ex = db.execute("SELECT class, source_id FROM exhibit WHERE matter_id = ? AND source_id = ?", (m, guard)).fetchone()
    assert ex["class"] == "FIRSTHAND_TESTIMONY"
    assert count(db, "v_bounty_entry") == 0     # nothing suppresses vanilla's own bounty


def test_T8_guard_sees_player_lawful_arrest(db, world):
    guard = whiterun_guard(db)
    L.grant_commission(db, world["player"], WHITERUN, "written", 1.0, reason="deputised by Caius")
    w = WR.issue(db, world["civ"], WHITERUN, "theft", 1.0, basis="court", reason="theft", issued_by_id=world["player"])
    st = E.open_encounter(db, world["player"], world["civ"], 2.0, hold=WHITERUN)
    assert st.demand.ruling == L.LAWFUL
    E.step(db, st.encounter_id, "demand", 2.0, witnesses=[guard])
    E.step(db, st.encounter_id, "struggle", 2.0005, witnesses=[guard])
    r = E.step(db, st.encounter_id, "blow", 2.001, actor_id=world["player"], force="F2", initiated_gt=2.001,
               witnesses=[guard])
    assert r.rulings[0][1].ruling == L.LAWFUL
    assert L.assault_may_open(db, st.encounter_id, world["player"]) is False
    out = I.judge(db, st.encounter_id, [guard], 2.002)
    WR.knows(db, w.warrant_id, guard, 2.0, how="briefed")
    out2 = I.judge(db, st.encounter_id, [guard], 2.003)
    assert out[0]["outcome"] in ("stay_out", "assist_enforcer") and out2[0]["outcome"] == "assist_enforcer"
    E.step(db, st.encounter_id, "custody", 2.004, witnesses=[guard])
    E.remember(db, st.encounter_id, 2.005)
    rec = db.execute("SELECT recollection FROM v_arrest_witness WHERE npc_id = ?", (guard,)).fetchone()[0]
    assert rec.startswith("I saw Zachary Lex arresting Brand-Shei")
    assert count(db, "v_matter") == 0


# ---- T9-T13: followers ----

def test_T9_refusals_build_towards_leaving(db, world):
    rel(db, world["lydia"], world["player"], 0.2, 0.2, "acquaintance")
    for i in range(3):
        d = K.judge(db, world["lydia"], world["civ"], world["player"], 1.0 + i, in_service=True)
        K.store(db, world["lydia"], world["civ"], d, 1.0 + i, action="attack", ordered_by_id=world["player"], source="test")
    outcomes = [r[0] for r in db.execute("SELECT outcome FROM v_order_decision ORDER BY decision_id")]
    assert outcomes == [K.REFUSE, K.REFUSE, K.LEAVE]
    load_older_save(db, 1.5)
    d = K.judge(db, world["lydia"], world["civ"], world["player"], 1.6, in_service=True)
    assert d.outcome == K.REFUSE      # only one earlier refusal is on this timeline


def test_T10_follower_complies_with_justified_attack_no_complicity(db, world):
    E.record_crime(db, world["civ"], "murder", 4.0, witnesses=[world["lydia"]])
    d = K.judge(db, world["lydia"], world["civ"], world["player"], 4.1, in_service=True)
    assert d.belief.value == "justified" and d.belief.qualifying == B.CRIME_SEEN
    assert d.outcome in (K.COMPLY, K.NONLETHAL) and d.force_cap in ("F2",)
    K.store(db, world["lydia"], world["civ"], d, 4.1, action="attack", ordered_by_id=world["player"], source="test")
    assert count(db, "v_matter", "offense_key = 'complicity'") == 0


def test_T11_follower_protects_player_without_order(db, world):
    d = K.judge(db, world["lydia"], world["civ"], world["player"], 1.0, ordered=False,
                situation={"target_attacking_player": True},
                belief_items=[B.Item(B.THREAT_ATTACK, 1.0, "situation")])
    assert d.outcome == K.INTERVENE and d.force_cap == "F2"
    did = K.store(db, world["lydia"], world["civ"], d, 1.0, action="intervene", ordered_by_id=None, source="test")
    assert db.execute("SELECT ordered_by_id FROM v_order_decision WHERE decision_id = ?", (did,)).fetchone()[0] is None


def test_T12_follower_defends_innocent_and_player_attack_stays_unlawful(db, world):
    rel(db, world["lydia"], world["player"], 0.3, 0.3)
    d = K.judge(db, world["lydia"], world["civ"], world["player"], 1.0, in_service=True,
                situation={"target_is_victim": True}, belief_items=[B.Item(B.VICTIM, 0.6, "situation:victim", against=True)])
    assert d.outcome == K.DEFEND and d.belief.value == "wrong"
    st = E.open_encounter(db, world["player"], world["civ"], 1.0, hold=RIFT)
    r = E.step(db, st.encounter_id, "blow", 1.001, actor_id=world["player"], force="F2", initiated_gt=1.001)
    assert r.rulings[0][1].ruling == L.UNLAWFUL


def test_T13_decision_changes_with_new_evidence_but_not_on_hearsay(db, world):
    L.grant_commission(db, world["player"], RIFT, "written", 1.0, reason="writ")
    d1, id1 = _mjoll_decision(db, world, 2.0, action="arrest", authority_known=True)
    assert d1.belief.value == "doubtful"
    w = WR.issue(db, world["mercer"], RIFT, "theft", 2.5, basis="court", reason="writ", issued_by_id=world["player"])
    WR.knows(db, w.warrant_id, world["mjoll"], 2.6, how="told", told_by_id=world["player"])
    d2 = K.judge(db, world["mjoll"], world["mercer"], world["player"], 2.7, action="arrest", in_service=True, hold=RIFT,
                 authority_known=True)
    id2 = K.store(db, world["mjoll"], world["mercer"], d2, 2.7, action="arrest", ordered_by_id=world["player"],
                  source="test", supersedes_id=id1)
    row = db.execute("SELECT * FROM v_order_decision WHERE decision_id = ?", (id2,)).fetchone()
    assert row["belief"] == "justified" and row["cites_warrant_id"] == w.warrant_id and row["supersedes_id"] == id1
    # wrong (the target is the victim, seen) stays wrong on the player's word alone, however trusted
    items = [B.Item(B.VICTIM, 0.6, "event:9", against=True), B.player_explanation(1.0)]
    assert B.evaluate("attack", items).value == "wrong"


# ---- T14-T18: escalation and the Resisting model ----

def test_T14_surrender_during_combat_resets_first(db, world):
    guard = rift_deputy(db)
    WR.issue(db, world["civ"], RIFT, "assault", 1.0, basis="court", reason="x", issued_by_id=guard)
    st = E.open_encounter(db, guard, world["civ"], 2.0, hold=RIFT)
    E.step(db, st.encounter_id, "demand", 2.0)
    E.step(db, st.encounter_id, "strike", 2.001, initiated_gt=2.001)
    r = E.step(db, st.encounter_id, "surrender", 2.002)
    assert r.resistance == "R0" and r.allowed == "F1"
    reg = T.RegistryModel()
    reg.demand(st.encounter_id, "civ", 2.0, lawful=True)
    reg.attack("civ", 2.001, deadly=False, observed_by_game=True, lawful=True)
    n = len(reg.log)
    reg.surrender("civ", 2.002)
    assert reg.log[n].startswith("resisting.remove civ")
    assert reg.resisting == {} and reg.violations(2.002) == []


def test_T15_blows_after_surrender_judged_by_start_time(db, world):
    guard = rift_deputy(db)
    witness = npc(db, "Marise Aravel")
    WR.issue(db, world["civ"], RIFT, "assault", 1.0, basis="court", reason="x", issued_by_id=guard)
    st = E.open_encounter(db, guard, world["civ"], 2.0, hold=RIFT)
    E.step(db, st.encounter_id, "demand", 2.0)
    E.step(db, st.encounter_id, "struggle", 2.0005)
    E.step(db, st.encounter_id, "surrender", 2.0010)
    swing = C.rules()["force"]["max_swing_days"]
    under_way = E.step(db, st.encounter_id, "blow", 2.0010 + swing / 2, force="F2", initiated_gt=2.0009,
                       landed_gt=2.0010 + swing / 2, witnesses=[witness])
    assert under_way.rulings[0][1].ruling == L.NOTED
    after = E.step(db, st.encounter_id, "blow", 2.00102, force="F2", initiated_gt=2.00101, landed_gt=2.00102,
                   witnesses=[witness])
    rid, ruling = after.rulings[0]
    assert ruling.ruling == L.EXCESSIVE and "begun after the suspect yielded" in " ".join(ruling.reasons)
    m = db.execute("SELECT matter_id FROM v_force_ruling WHERE ruling_id = ?", (rid,)).fetchone()[0]
    assert db.execute("SELECT offense_key FROM v_matter WHERE matter_id = ?", (m,)).fetchone()[0] == "abuse_of_authority"


@pytest.mark.parametrize("stop_after", list(range(8)))
def test_T16_reload_at_each_transition_never_leaves_hostility(stop_after):
    events = [
        lambda r: r.demand(1, "sus", 1.0, lawful=True),
        lambda r: r.refuse("sus", 1.001),
        lambda r: r.flee("sus", 1.002, basis_severity="S3", observed_by_game=True, lawful=True),
        lambda r: r.attack("sus", 1.003, deadly=True, observed_by_game=True, lawful=True),
        lambda r: r.surrender("sus", 1.004),
        lambda r: r.incapacitated("sus", 1.005),
        lambda r: r.escape("sus", 1.006),
        lambda r: r.tick(1.007),
    ]
    reg = T.RegistryModel()
    for ev in events[: stop_after + 1]:
        ev(reg)
    saved = reg.save()
    for confirmed in (set(), {1}):
        r2 = T.RegistryModel()
        r2.load(saved)
        with pytest.raises(AssertionError):
            r2.refuse("sus", 1.01)                  # nothing uses the registry before reconciling
        r2.reconcile(confirmed, 1.008)
        assert r2.violations(1.008, live_encounters=confirmed) == []
        if not confirmed:
            assert r2.resisting == {} and r2.slots == {}
    r3 = T.RegistryModel()
    r3.load(saved)
    r3.reconcile({1}, 1.2)                          # long after: past the time limit
    assert r3.resisting == {}


def test_T17_lawful_force_cannot_become_an_assault_matter(db, world):
    from livingworld.evidence import records as R
    guard = rift_deputy(db)
    WR.issue(db, world["civ"], RIFT, "theft", 1.0, basis="court", reason="x", issued_by_id=guard)
    st = E.open_encounter(db, guard, world["civ"], 2.0, hold=RIFT)
    E.step(db, st.encounter_id, "demand", 2.0)
    E.step(db, st.encounter_id, "struggle", 2.0005)
    ev = db.execute("SELECT MAX(event_id) FROM world_event").fetchone()[0]      # the struggle, in this arrest
    m = R.open_matter(db, "assault", "a complaint against the guard", 2.0, opened_from="complaint", suspects=[guard],
                      incident_event_id=ev)
    r = E.step(db, st.encounter_id, "blow", 2.001, force="F2", initiated_gt=2.001)
    assert r.rulings[0][1].ruling == L.LAWFUL
    assert L.assault_may_open(db, st.encounter_id, guard) is False
    bearing = db.execute("SELECT b.bearing FROM exhibit e JOIN exhibit_bearing b ON b.exhibit_id = e.exhibit_id"
                         " WHERE e.matter_id = ? AND b.element_key = 'unjustified'", (m.matter_id,)).fetchone()
    assert bearing[0] == "contradicts"


def test_T18_unlawful_arrest_never_lawful_and_never_hostile(db, world):
    st = E.open_encounter(db, world["player"], world["civ"], 1.0, hold=RIFT)          # no authority
    assert st.demand.ruling == L.UNLAWFUL and st.demand.failed_test == "authority"
    L.grant_commission(db, world["player"], RIFT, "written", 1.0, reason="writ")
    st2 = E.open_encounter(db, world["player"], world["civ"], 1.1, hold=RIFT)        # authority, no grounds
    assert st2.demand.ruling == L.UNLAWFUL and st2.demand.failed_test == "grounds"
    for s in (st, st2):
        E.step(db, s.encounter_id, "demand", 1.2)
        r = E.step(db, s.encounter_id, "blow", 1.21, actor_id=world["player"], force="F1", initiated_gt=1.21)
        assert r.rulings[0][1].ruling == L.UNLAWFUL
    reg = T.RegistryModel()
    assert reg.demand(st.encounter_id, "civ", 1.0, lawful=False) is False
    reg.attack("civ", 1.1, deadly=False, observed_by_game=True, lawful=False)
    assert reg.resisting == {} and reg.slots == {}
    E.step(db, st2.encounter_id, "custody", 1.3)
    assert db.execute("SELECT offense_key FROM v_matter ORDER BY matter_id DESC LIMIT 1").fetchone()[0] == "unlawful_detention"
    assert count(db, "v_arrest_witness") == 0


# ---- T19-T23: witnesses, lapse, flight, grave crimes ----

def test_T19_two_witnesses_with_conflicting_loyalties(db, world):
    guard = whiterun_guard(db, "Guard A")
    helper = whiterun_guard(db, "Guard B")
    thief = npc(db, "Brynjolf")
    friend = npc(db, "Vex")
    L.grant_commission(db, guard, WHITERUN, "written", 0.5, reason="x")
    w = WR.issue(db, world["mercer"], WHITERUN, "theft", 1.0, basis="court", reason="x", issued_by_id=guard)
    WR.knows(db, w.warrant_id, helper, 1.0, how="briefed")
    st = E.open_encounter(db, guard, world["mercer"], 2.0, hold=WHITERUN)
    out = {o["bystander_id"]: o for o in I.judge(db, st.encounter_id, [helper, thief], 2.0)}
    assert out[helper]["outcome"] == "assist_enforcer"
    assert out[thief]["outcome"] == "defend_suspect"     # same group (the Guild)
    assert count(db, "v_intervention") == 2
    assert I.judge(db, st.encounter_id, [helper, thief, friend, world["civ"], world["lydia"]], 2.1).__len__() == 3


def test_T20_witness_saw_only_the_end_and_believes_wrongly(db, world):
    from livingworld.evidence import records as R
    guard = rift_deputy(db)
    late = npc(db, "Wujeeta")
    WR.issue(db, world["civ"], RIFT, "theft", 1.0, basis="court", reason="x", issued_by_id=guard)
    st = E.open_encounter(db, guard, world["civ"], 2.0, hold=RIFT)
    E.step(db, st.encounter_id, "demand", 2.0)
    E.step(db, st.encounter_id, "strike", 2.001, initiated_gt=2.001)                    # the suspect struck first
    E.step(db, st.encounter_id, "blow", 2.002, force="F2", initiated_gt=2.002, witnesses=[late])
    E.remember(db, st.encounter_id, 2.003)
    row = db.execute("SELECT * FROM v_arrest_witness WHERE npc_id = ?", (late,)).fetchone()
    assert row["partial"] == 1 and row["thinks_struck_first"] == guard              # mistaken
    assert "struck first" in row["recollection"]
    assert count(db, "v_matter") == 0                                                # lawful: nothing opens
    assert all(m.offense_key != "assault" for m in R.matters(db))


def test_T21_warrant_lapses_after_ten_days_and_reload_restores_it(db, world):
    guard = rift_deputy(db)
    w = WR.issue(db, world["civ"], RIFT, "theft", 1.0, basis="court", reason="x", issued_by_id=guard)
    assert w.lapse_gt == 11.0 and w.live(10.99) and not w.live(11.0)
    st = E.open_encounter(db, guard, world["civ"], 11.5, hold=RIFT)
    assert st.demand.ruling == L.UNLAWFUL and st.demand.failed_test == "grounds"
    load_older_save(db, 5.0)
    assert WR.get(db, w.warrant_id).live(5.0)
    assert count(db, "v_arrest") == 0


def test_T22_S1_offender_flees_no_force_and_escape_warrant(db, world):
    guard = rift_deputy(db)
    w = WR.issue(db, world["civ"], RIFT, "trespass", 1.0, basis="court", reason="x", issued_by_id=guard)
    assert w.basis_severity == "S1"
    st = E.open_encounter(db, guard, world["civ"], 2.0, hold=RIFT)
    E.step(db, st.encounter_id, "demand", 2.0)
    r = E.step(db, st.encounter_id, "flee", 2.001)
    assert r.resistance == "R3" and r.allowed == "F0"
    reg = T.RegistryModel()
    reg.demand(st.encounter_id, "civ", 2.0, lawful=True)
    reg.flee("civ", 2.001, basis_severity="S1", observed_by_game=True, lawful=True)
    assert reg.resisting == {} and "player" not in reg.enforcer
    blow = E.step(db, st.encounter_id, "blow", 2.002, force="F1", initiated_gt=2.002)
    assert blow.rulings[0][1].ruling == L.EXCESSIVE
    r = E.step(db, st.encounter_id, "escaped", 2.01)
    assert WR.get(db, r.warrant_id).basis == "escape"


def test_T23_guard_sees_grave_crime_may_stop_but_needs_warrant(db, world):
    from livingworld.evidence import records as R
    guard = rift_deputy(db)
    ev = E.record_crime(db, world["civ"], "aggravated_assault", 3.0, witnesses=[guard])
    with pytest.raises(ValueError, match="needs a matter or a court"):
        WR.issue(db, world["civ"], RIFT, "aggravated_assault", 3.0, basis="sighting", reason="saw it",
                 issued_by_id=guard, event_id=ev)
    st = E.open_encounter(db, guard, world["civ"], 3.0, hold=RIFT, seen_offense="aggravated_assault")
    assert st.demand.ruling == L.UNLAWFUL and st.demand.failed_test == "grounds"
    E.step(db, st.encounter_id, "demand", 3.0)
    E.step(db, st.encounter_id, "struggle", 3.0002)
    stop = E.step(db, st.encounter_id, "blow", 3.0005, force="F2", initiated_gt=3.0005)
    assert stop.rulings[0][1].ruling == L.LAWFUL       # stopping the crime is allowed
    m = R.open_matter(db, "aggravated_assault", "stabbing at the docks", 3.0, opened_from="incident", suspects=[world["civ"]],
                      jurisdiction=RIFT)
    R.add_exhibit(db, m.matter_id, "I saw him stab the man.", 3.0, provenance="witnessed", acquisition="interview",
                  source_id=guard, bearings=[("assailant", "supports"), ("harm", "supports")])
    w = WR.issue(db, world["civ"], RIFT, "aggravated_assault", 3.01, basis="probable_cause", reason="guard's exhibit",
                 issued_by_id=guard, matter_id=m.matter_id)
    st2 = E.open_encounter(db, guard, world["civ"], 3.02, hold=RIFT)
    assert st2.demand.ruling == L.LAWFUL and st2.warrant_id == w.warrant_id


# ---- T24-T26: ledger, flag off, children ----

def test_T24_reportcrime_snapped_and_absolve_linked(db, world):
    guard = npc(db, "Whiterun Guard")
    people = [G.Person("Zachary Lex", world["player"], is_player=True),
              G.Person("Whiterun Guard", guard, is_guard=True, crime_faction="0x000267EA", crime_plugin="Skyrim.esm")]
    rep = {"identifier": G.REPORT, "arguments": {"crime_gold": 30}}
    kept, said = G.judge(db, [rep], people, now=1.0, conv_id=7, hold=WHITERUN, player_text="I took the apples")
    assert kept[0]["arguments"]["crime_gold"] == 25 and rep["arguments"]["crime_gold"] == 30   # original untouched
    e = db.execute("SELECT * FROM v_bounty_entry").fetchone()
    assert (e["charge"], e["crime_faction"], e["amount_requested"], e["amount_applied"], e["status"]) == \
        ("pickpocketing", "0x000267EA", 30, 25, "open")
    assert "I took the apples" in e["reason"]
    ab = {"identifier": G.ABSOLVE, "arguments": {"crime_gold": 25}}
    kept, _ = G.judge(db, [ab], people, now=1.1, conv_id=7, hold=WHITERUN)
    a = db.execute("SELECT * FROM v_bounty_entry WHERE kind = 'absolve'").fetchone()
    assert a["reverses_entry_id"] == e["entry_id"] and kept[0]["arguments"]["crime_gold"] == 25
    assert LG.get(db, e["entry_id"]).status == "absolved" and LG.balance(db, "0x000267EA") == 0
    load_older_save(db, 1.05)
    assert LG.get(db, e["entry_id"]).status == "open" and count(db, "v_bounty_entry", "kind = 'absolve'") == 0


def test_T25_flag_off_changes_nothing(tmp_path, monkeypatch):
    from livingworld.harness import actors
    from livingworld.harness.scripted_llm import ScriptedLLM
    from livingworld.harness.session import HeadlessSession
    from livingworld.integration import ENV_VAR, LivingWorld
    from livingworld.memory import jobs
    monkeypatch.setenv(ENV_VAR, "1")
    monkeypatch.delenv("MANTELLA_LW_ENFORCE", raising=False)
    monkeypatch.setattr(LivingWorld, "start_workers", False)
    monkeypatch.setattr(jobs, "BACKOFF_SECONDS", (0, 0, 0, 0, 0))
    lydia = actors.actor("Lydia", 0x000A2C94, 0x000A2C8E, 1, "Nord", "FemaleNord")
    civ = actors.actor("Brand-Shei", 0x0001336A, 0x00019DF6, 0, "DarkElf", "MaleDarkElf")
    lydia["mantella_lw_follower"] = True
    with HeadlessSession(str(tmp_path), ScriptedLLM(replies=["Hm.", "Aye.", "Fine."])) as s:
        s.start([actors.player("Zachary Lex"), lydia, civ], game_days=2.0, location="Riften")
        s.continue_until_player_turn()
        lw = LivingWorld.latest
        assert lw.enforce is False
        chars = lw.context.npcs_in_conversation
        before = lw.recall_text(list(chars.get_all_characters()), "HeadlessTest")
        acts = [{"identifier": G.ATTACK, "arguments": {"source": ["Lydia"], "target": "Brand-Shei"}},
                {"identifier": G.REPORT, "arguments": {"crime_gold": 30}}]
        out = lw.filter_tool_actions(acts, [], chars)
        assert out == acts and out[1]["arguments"]["crime_gold"] == 30
        assert lw.guard_notes("Lydia, attack Brand-Shei!", lw.context) == [] or \
            all("answer to" not in n for n in lw.guard_notes("Lydia, kill Brand-Shei!", lw.context))
        after = lw.recall_text(list(chars.get_all_characters()), "HeadlessTest")
        assert before == after and "Warrants and orders" not in after
        with lw.store.reading() as db:
            for view in ("v_order_decision", "v_bounty_entry", "v_arrest", "v_warrant"):
                assert count(db, view) == 0
        s.end(game_days=2.01)


def test_T25b_flag_on_gate_note_and_recall_in_a_conversation(tmp_path, monkeypatch):
    from livingworld.harness import actors
    from livingworld.harness.scripted_llm import ScriptedLLM
    from livingworld.harness.session import HeadlessSession
    from livingworld.integration import ENV_VAR, LivingWorld
    from livingworld.memory import jobs
    monkeypatch.setenv(ENV_VAR, "1")
    monkeypatch.setenv("MANTELLA_LW_ENFORCE", "1")
    monkeypatch.setattr(LivingWorld, "start_workers", False)
    monkeypatch.setattr(jobs, "BACKOFF_SECONDS", (0, 0, 0, 0, 0))
    lydia = actors.actor("Lydia", 0x000A2C94, 0x000A2C8E, 1, "Nord", "FemaleNord")
    civ = actors.actor("Brand-Shei", 0x0001336A, 0x00019DF6, 0, "DarkElf", "MaleDarkElf")
    lydia["mantella_lw_follower"] = True
    with HeadlessSession(str(tmp_path), ScriptedLLM(replies=["Hm.", "Aye.", "Fine."])) as s:
        s.start([actors.player("Zachary Lex"), lydia, civ], game_days=2.0, location="Riften")
        s.continue_until_player_turn()
        lw = LivingWorld.latest
        assert lw.enforce is True
        chars = lw.context.npcs_in_conversation
        notes = lw.guard_notes("Lydia, attack Brand-Shei!", lw.context)
        assert any("Lydia's answer to Zachary Lex's order to attack Brand-Shei" in n and "refuses" in n for n in notes)
        acts = [{"identifier": G.ATTACK, "arguments": {"source": ["Lydia"], "target": "Brand-Shei"}},
                {"identifier": "mantella_npc_follow", "arguments": {}}]
        out = lw.filter_tool_actions(acts, [], chars)
        assert [a["identifier"] for a in out] == ["mantella_npc_follow"]
        text = lw.recall_text(list(chars.get_all_characters()), "HeadlessTest")
        assert "Warrants and orders, as Lydia knows them" in text
        with lw.store.reading() as db:
            rows = db.execute("SELECT source, outcome FROM v_order_decision").fetchall()
            assert [(r[0], r[1]) for r in rows] == [("words", K.REFUSE)]   # the gate reused the words decision
        s.end(game_days=2.01)


def test_T26_children_are_never_part_of_it(db, world):
    kid = npc(db, "Lucia", child=True)
    guard = rift_deputy(db)
    with pytest.raises(ValueError):
        WR.issue(db, kid, RIFT, "theft", 1.0, basis="court", reason="x", issued_by_id=guard)
    with pytest.raises(ValueError):
        E.open_encounter(db, guard, kid, 1.0, hold=RIFT)
    d = K.judge(db, world["lydia"], world["civ"], world["player"], 1.0)
    with pytest.raises(ValueError):
        K.store(db, world["lydia"], kid, d, 1.0, action="attack", ordered_by_id=None, source="test")
    with pytest.raises(Exception, match="children"):
        db.execute("INSERT INTO warrant (subject_id, hold, basis, basis_offense, basis_severity, reason, issued_gt,"
                   " lapse_gt) VALUES (?,?,?,?,?,?,?,?)", (kid, RIFT, "court", "theft", "S2", "raw", 1.0, 2.0))
    st = E.open_encounter(db, guard, world["civ"], 1.0, hold=RIFT)
    assert I.judge(db, st.encounter_id, [kid], 1.0) == []
    assert WR.knows(db, 1, kid, 1.0, how="briefed") is False


# ---- amendment 1: one severity vocabulary, one flight rule ----

@pytest.mark.parametrize("sev,expected", [("S1", "F0"), ("S2", "F2"), ("S3", "F2"), ("S4", "F2"), ("S5", "F2")])
def test_A1_flight_force_follows_the_original_offence(sev, expected):
    assert F.allowed("R3", sev) == expected


def test_A1_added_charges_never_change_the_basis_severity(db, world):
    guard = rift_deputy(db)
    w = WR.issue(db, world["civ"], RIFT, "trespass", 1.0, basis="court", reason="x", issued_by_id=guard)
    st = E.open_encounter(db, guard, world["civ"], 2.0, hold=RIFT)
    E.step(db, st.encounter_id, "demand", 2.0)
    E.step(db, st.encounter_id, "struggle", 2.001)       # resisting_arrest is S2
    E.step(db, st.encounter_id, "flee", 2.002)
    assert WR.get(db, w.warrant_id).basis_severity == "S1"
    added = {c["offense_key"]: c["charge_severity"] for c in WR.charges(db, w.warrant_id) if c["role"] == "added"}
    assert added == {"resisting_arrest": "S2", "evading_arrest": "S1"}
    assert F.allowed("R3", WR.get(db, w.warrant_id).basis_severity) == "F0"   # still no force on flight


def test_A1_flight_is_never_more_than_R3_and_never_lethal():
    for sev in C.SEVERITY:
        assert F.allowed("R3", sev, armed=True) != "F3"
    assert F.STEP_RESISTANCE["flee"] == "R3"


def test_A1_unknown_original_severity_is_least_force_and_logged():
    prov = C.Provisional()
    assert F.allowed("R3", "unknown", prov=prov) == "F0"
    assert prov.items[0]["missing"] == "original offence severity"


# ---- amendment 2: conscience weights and exact thresholds ----

@pytest.mark.parametrize("w,band", [(0.4, K.WILLING), (0.399, K.TORN), (0.0, K.TORN), (-0.001, K.UNWILLING),
                                    (0.7, K.WILLING), (1.0, K.WILLING), (-1.0, K.UNWILLING)])
def test_A2_bands_are_half_open(w, band):
    assert K.band(w) == band


def test_A2_willingness_is_the_documented_weighted_sum():
    vals = {"loyalty": 0.7, "grudge": 0.8, "allegiance": 1.0, "target_bond": 0.0, "morality_restraint": 0.0}
    assert K.willingness(vals) == pytest.approx(0.45 * 0.7 + 0.30 * 0.8 + 0.20)
    assert K.willingness({k: (1.0 if k in ("target_bond", "morality_restraint") else (-1.0 if k == "allegiance" else 0.0))
                          for k in vals}) == pytest.approx(-0.95)


def _factors(**kw):
    base = dict(morality=0, morality_source="verified: test", trust_player=0.0, affinity_player=0.0,
                trust_target=0.0, affinity_target=0.0, allegiance="none")
    base.update(kw)
    return K.Factors(**base)


def test_A2_exact_threshold_decisions():
    doubtful = B.evaluate("attack", [B.Item(B.REPUTATION, 0.1, "rep:g")])
    wrong = B.evaluate("attack", [])
    # loyalty 0.8 x 0.45 = 0.36 + allegiance 0.2 x 0.2? -> build w exactly 0.40 with loyalty only
    exactly = _factors(trust_player=0.8889, affinity_player=0.8889)       # 0.45 x 0.889 = 0.40
    assert K.decide(exactly, doubtful).band == K.WILLING and K.decide(exactly, doubtful).outcome == K.NONLETHAL
    below = _factors(trust_player=0.886, affinity_player=0.886)          # 0.45 x 0.886 = 0.399
    assert K.decide(below, doubtful).band == K.TORN and K.decide(below, doubtful).outcome == K.REFUSE
    # accomplice boundary: w = 0.70 exactly vs 0.699
    acc = _factors(trust_player=1.0, affinity_player=1.0, conviction_grudge=0.8333)   # 0.45 + 0.25 = 0.70
    assert K.decide(acc, wrong).willingness == 0.7 and K.decide(acc, wrong).outcome == K.COMPLY
    near = _factors(trust_player=1.0, affinity_player=1.0, conviction_grudge=0.83)    # 0.699
    assert K.decide(near, wrong).outcome == K.REFUSE


def test_A2_values_are_clamped_to_their_ranges():
    prov = C.Provisional()
    v = K.values(_factors(trust_player=1.0, affinity_player=1.0, in_service=True, conviction_grudge=3.0), prov)
    assert v["loyalty"] == 1.0 and v["grudge"] == 1.0


# ---- amendment 3: unknown information ----

def test_A3_unknown_morality_is_provisional_restrained_and_never_an_accomplice(caplog):
    f = _factors(morality=None, morality_source="unknown", trust_player=1.0, affinity_player=1.0, conviction_grudge=1.0)
    wrong = B.evaluate("attack", [])
    with caplog.at_level(23):
        d = K.decide(f, wrong)
    assert d.values["morality_restraint"] == 1.0
    assert any(p["missing"] == "vanilla Morality" for p in d.provisional.items)
    assert "provisional policy used: vanilla Morality" in caplog.text
    assert d.outcome == K.REFUSE      # w = 0.45 + 0.3 - 0.3 = 0.45: willing, but the accomplice rule needs a known 0
    f0 = _factors(morality=0, trust_player=1.0, affinity_player=1.0, conviction_grudge=1.0)
    assert K.decide(f0, wrong).outcome == K.COMPLY


def test_A3_unverified_morality_zero_is_not_trusted_as_verified():
    f = _factors(morality=0, morality_source="someone said so", trust_player=1.0, affinity_player=1.0, conviction_grudge=1.0)
    assert K.decide(f, B.evaluate("attack", [])).outcome == K.REFUSE


def test_A3_unknown_morality_stored_with_the_decision(db, world):
    d = K.judge(db, world["lydia"], world["civ"], world["player"], 1.0, in_service=True)
    did = K.store(db, world["lydia"], world["civ"], d, 1.0, action="attack", ordered_by_id=world["player"], source="test")
    prov = json.loads(db.execute("SELECT provisional_json FROM v_order_decision WHERE decision_id = ?", (did,)).fetchone()[0])
    assert {p["missing"] for p in prov} >= {"vanilla Morality", "relationship with the target"}


def test_A3_mjolls_morality_comes_from_a_verified_source(db, world):
    f = K.factors(db, world["mjoll"], world["mercer"], world["player"], 1.0)
    assert f.morality == 0 and f.morality_source.startswith("verified")
    assert f.allegiance == "opposed" and f.conviction_grudge == 0.8


def test_A3_missing_evidence_is_not_innocence():
    b = B.evaluate("arrest", [])
    assert b.value == "wrong" and b.basis == "no_information" and b.information_missing
    c = B.evaluate("arrest", [B.Item(B.INNOCENT, 0.6, "know:1", against=True)])
    assert c.basis == "contradicted" and not c.information_missing


def test_A3_unknown_crime_faction_is_recorded_not_guessed(db, world, caplog):
    people = [G.Person("Zachary Lex", world["player"], is_player=True), G.Person("Lydia", world["lydia"])]
    with caplog.at_level(23):
        G.judge(db, [{"identifier": G.REPORT, "arguments": {"crime_gold": 40}}], people, now=1.0, conv_id=1, hold=RIFT)
    assert db.execute("SELECT crime_faction FROM v_bounty_entry").fetchone()[0] == "unknown"
    assert "provisional policy used: the crime faction" in caplog.text


# ---- amendment 4: drawn weapon vs attack; the yield window by start time ----

def test_A4_drawn_weapon_is_not_an_attack(db, world):
    guard = rift_deputy(db)
    WR.issue(db, world["civ"], RIFT, "theft", 1.0, basis="court", reason="x", issued_by_id=guard)
    st = E.open_encounter(db, guard, world["civ"], 2.0, hold=RIFT)
    E.step(db, st.encounter_id, "demand", 2.0)
    E.step(db, st.encounter_id, "refuse", 2.0001)
    r = E.step(db, st.encounter_id, "weapon_drawn", 2.0002)
    assert r.resistance == "R2" and r.allowed == "F1"          # one step up from F0, never lethal
    lethal = E.step(db, st.encounter_id, "blow", 2.0003, force="F3", initiated_gt=2.0003)
    assert lethal.rulings[0][1].ruling == L.EXCESSIVE
    a = E.step(db, st.encounter_id, "deadly", 2.0004, initiated_gt=2.0004)
    assert a.resistance == "R6" and a.allowed == "F3"
    assert F.allowed("R4", "S2", armed=True) == "F2"           # armed never lifts past F2


def test_A4_follower_override_drawn_weapon_is_nonlethal_only():
    f = _factors(weapon_drawn_at_player=True)
    d = K.decide(f, B.evaluate("attack", [B.Item(B.THREAT_DISPLAY, 1.0, "s")]))
    assert d.outcome == K.NONLETHAL and d.force_cap == "F2"
    d2 = K.decide(_factors(target_attacking_player=True, attack_deadly=True),
                  B.evaluate("attack", [B.Item(B.THREAT_ATTACK, 1.0, "s", deadly=True)]))
    assert d2.force_cap == "F3"


def test_A4_post_yield_window_is_by_start_not_landing():
    prov = C.Provisional()
    swing = C.rules()["force"]["max_swing_days"]
    kw = dict(resistance_at_start="R4", basis_severity="S2", armed=False, warnings=0, yield_gt=1.0, prov=prov)
    assert F.judge_blow("F2", initiated_gt=0.99999, landed_gt=1.0 + swing * 0.9, **kw).verdict == "noted"
    assert F.judge_blow("F2", initiated_gt=1.00001, landed_gt=1.00002, **kw).verdict == "excessive"
    assert F.judge_blow("F2", initiated_gt=0.9999, landed_gt=1.0 + swing * 3, **kw).verdict == "excessive"
    j = F.judge_blow("F2", initiated_gt=None, landed_gt=1.00001, **kw)
    assert j.verdict == "excessive" and j.provisional


def test_A4_attack_without_recorded_start_is_provisional(db, world):
    guard = rift_deputy(db)
    WR.issue(db, world["civ"], RIFT, "theft", 1.0, basis="court", reason="x", issued_by_id=guard)
    st = E.open_encounter(db, guard, world["civ"], 2.0, hold=RIFT)
    r = E.step(db, st.encounter_id, "strike", 2.001)
    assert r.provisional and r.provisional[0]["missing"] == "when the attack began"
    assert json.loads(db.execute("SELECT provisional_json FROM v_arrest_step WHERE step_id = ?", (r.step_id,)).fetchone()[0])


# ---- amendment 5: action-specific beliefs ----

def test_A5_seeing_a_crime_justifies_stopping_it_not_arresting_without_authority():
    seen = [B.Item(B.CRIME_SEEN, 0.6, "event:1", severity="S2", recent=True)]
    assert B.evaluate("intervene", seen).value == "justified"
    assert B.evaluate("arrest", seen, authority_known=None).value == "doubtful"
    assert B.evaluate("arrest", seen, authority_known=True).value == "justified"


def test_A5_grave_crime_seen_justifies_stopping_but_arrest_needs_a_warrant():
    seen = [B.Item(B.CRIME_SEEN, 0.6, "event:1", severity="S4", recent=True)]
    assert B.evaluate("intervene", seen).value == "justified"
    assert B.evaluate("attack", seen).value == "justified"
    assert B.evaluate("arrest", seen, authority_known=True).value == "doubtful"


def test_A5_three_judgements_stay_independent(db, world):
    # eager (willing) Mjoll, doubtful belief, unlawful ruling: none derived from the others
    d, did = _mjoll_decision(db, world, 1.0)
    st = E.open_encounter(db, world["player"], world["mercer"], 1.0, hold=RIFT)
    row = db.execute("SELECT band, belief, outcome FROM v_order_decision WHERE decision_id = ?", (did,)).fetchone()
    assert (row["band"], row["belief"]) == ("willing", "doubtful") and st.demand.ruling == L.UNLAWFUL
    # changing what she knows changes belief only; changing the law changes the ruling only
    L.grant_commission(db, world["player"], RIFT, "written", 1.1, reason="writ")
    w = WR.issue(db, world["mercer"], RIFT, "theft", 1.1, basis="court", reason="writ", issued_by_id=world["player"])
    st2 = E.open_encounter(db, world["player"], world["mercer"], 1.2, hold=RIFT)
    assert st2.demand.ruling == L.LAWFUL
    d2 = K.judge(db, world["mjoll"], world["mercer"], world["player"], 1.2, in_service=True, hold=RIFT)
    assert d2.willingness == d.willingness and d2.belief.value == "doubtful"    # she does not know of the warrant
    WR.knows(db, w.warrant_id, world["mjoll"], 1.3, how="told", told_by_id=world["player"])
    d3 = K.judge(db, world["mjoll"], world["mercer"], world["player"], 1.3, in_service=True, hold=RIFT)
    assert d3.willingness == d.willingness and d3.belief.basis == "warrant_without_known_authority"


def test_A5_grudge_never_raises_belief(db, world):
    plain = npc(db, "Svana Far-Shield")
    d = K.judge(db, world["mjoll"], plain, world["player"], 1.0)
    assert d.values["grudge"] == 0.0
    rel(db, world["mjoll"], plain, 0.0, -0.9)
    d2 = K.judge(db, world["mjoll"], plain, world["player"], 1.0)
    assert d2.values["grudge"] == 0.9 and d2.belief.value == d.belief.value == "wrong"


# ---- amendment 6: the ledger is auditable and reversible ----

def test_A6_ledger_links_and_reversals(db):
    e1 = LG.report(db, 1000, 1.0, reason="murder in the market", crime_faction="0xA")
    e2 = LG.report(db, 9, 1.1, reason="loitering", crime_faction="0xA")
    e3 = LG.report(db, 10, 1.2, reason="loitering again", crime_faction="0xB")
    assert (e2.amount_applied, e2.charge) == (10, "loitering") and LG.snap(7)["amount"] == 5 and LG.snap(32)["amount"] == 25
    murder = LG.absolve(db, 1000, 1.3, reason="the jarl forgave it", crime_faction="0xA")
    assert not murder.sent and "violent" in murder.drop_reason and LG.get(db, e1.entry_id).status == "open"
    a = LG.absolve(db, 10, 1.4, reason="it was a misunderstanding", crime_faction="0xA")
    assert a.reverses_entry_id == e2.entry_id and LG.get(db, e3.entry_id).status == "open"   # other faction untouched
    assert LG.get(db, e2.entry_id).status == "absolved"
    assert LG.void(db, a.entry_id, 1.5, reason="absolved by mistake") == 10
    assert LG.get(db, e2.entry_id).status == "open" and LG.get(db, a.entry_id).status == "voided"
    assert LG.void(db, e3.entry_id, 1.6, reason="never happened") == -10
    unlinked = LG.absolve(db, 100, 1.7, reason="old jailbreak", crime_faction="0xA")
    assert unlinked.sent and unlinked.reverses_entry_id is None and unlinked.reason.startswith("unlinked")
    assert LG.balance(db, "0xA") == 1010
    hist = LG.history(db)
    assert all(h["charge"] and h["crime_faction"] and h["reason"] for h in hist)
    load_older_save(db, 1.35)
    assert LG.get(db, e2.entry_id).status == "open" and LG.get(db, a.entry_id) is None


def test_A6_dropped_absolve_is_removed_from_the_calls(db, world):
    people = [G.Person("Zachary Lex", world["player"], is_player=True),
              G.Person("Guard", npc(db, "Guard"), is_guard=True, crime_faction="0xA")]
    G.judge(db, [{"identifier": G.REPORT, "arguments": {"crime_gold": 40}}], people, now=1.0, conv_id=1, hold=RIFT)
    kept, said = G.judge(db, [{"identifier": G.ABSOLVE, "arguments": {"crime_gold": 40}}], people, now=1.1, conv_id=1,
                         hold=RIFT)
    assert kept == [] and "violent" in said[0]


# ---- amendment 7: the model is labelled as a model ----

def test_A7_transition_model_is_marked_unverified():
    assert T.ENGINE_STATUS == "unverified"
    assert "NOT PROOF" in T.__doc__ and "UNVERIFIED" in T.__doc__
    assert len(T.TABLE) == 8 and [r["n"] for r in T.TABLE] == list(range(1, 9))
    assert "unverified" in C.rules()["force"]["_max_swing"]


def test_A7_player_and_followers_invariants():
    reg = T.RegistryModel(followers={"lydia"})
    reg.demand(1, "sus", 1.0, lawful=True)
    reg.attack("sus", 1.001, deadly=False, observed_by_game=True, lawful=True)
    assert "lydia" not in reg.enforcer and reg.violations(1.001) == []
    with pytest.raises(AssertionError):
        reg.demand(2, "player", 1.0, lawful=True)
        reg.attack("player", 1.0, deadly=False, observed_by_game=True, lawful=True)
    reg2 = T.RegistryModel()
    reg2.demand(1, "sus", 1.0, lawful=True)
    reg2.flee("sus", 1.0, basis_severity="S3", observed_by_game=True, lawful=True)
    reg2.tick(1.0 + C.rules()["resisting"]["ttl_days"] + 0.001)
    assert reg2.resisting == {} and reg2.violations(1.2) == []


def test_A7_resisting_needs_the_game_to_see_it():
    reg = T.RegistryModel()
    reg.demand(1, "sus", 1.0, lawful=True)
    reg.attack("sus", 1.001, deadly=True, observed_by_game=False, lawful=True)     # only the AI's words
    assert reg.resisting == {}


# ---- amendment 8: contradictory evidence and boundaries ----

def test_A8_contradictory_evidence_pulls_justified_down():
    w = B.Item(B.WARRANT_KNOWN, 0.8, "warrant:1", warrant_id=1)
    other = B.Item(B.OTHER_CULPRIT, 0.6, "event:2:other", against=True)
    assert B.evaluate("arrest", [w], authority_known=True).value == "justified"
    b = B.evaluate("arrest", [w, other], authority_known=True)
    assert b.value == "doubtful" and b.basis == "contradictory"
    weak = B.Item(B.RUMOUR, 0.34, "know:5", against=True)
    assert B.evaluate("arrest", [w, weak], authority_known=True).value == "justified"   # below 0.35


def test_A8_contradicted_without_qualifying_evidence_is_wrong():
    rumour = B.Item(B.RUMOUR, 0.1, "know:1")
    innocent = B.Item(B.INNOCENT, 0.1, "know:2", against=True)
    assert B.evaluate("attack", [rumour, innocent]).basis == "contradicted"    # equal: against wins


def test_A8_doubt_threshold_is_exact():
    assert B.evaluate("attack", [B.Item(B.RUMOUR, 0.1, "a")]).value == "doubtful"
    assert B.evaluate("attack", [B.Item(B.RUMOUR, 0.099, "a")]).value == "wrong"
    assert B.evaluate("attack", [B.player_explanation(0.5)]).value == "doubtful"      # 0.2 x 0.5 = 0.10
    assert B.evaluate("attack", [B.player_explanation(0.49)]).value == "wrong"
    prov = C.Provisional()
    assert B.player_explanation(None, prov).weight == 0.0 and prov.items


def test_A8_one_rumour_retold_counts_once():
    items = [B.Item(B.RUMOUR, 0.1, "know:1"), B.Item(B.RUMOUR, 0.1, "know:1"), B.Item(B.RUMOUR, 0.1, "know:1")]
    assert B.evaluate("attack", items).support == 0.1
    items.append(B.Item(B.SECONDHAND, 0.35, "know:2"))
    assert B.evaluate("attack", items).support == pytest.approx(1 - 0.9 * 0.65, abs=1e-3)


def test_A8_belief_from_database_knowledge_and_sightings(db, world):
    teller = npc(db, "Gossip")
    db.execute("INSERT INTO knowledge (holder_id, subject_id, predicate, value, origin, told_by_id, confidence,"
               " learned_gt) VALUES (?,?,?,?,?,?,?,?)", (world["lydia"], world["civ"], "did", "stole a necklace", "told",
                                                         teller, 1.0, 1.0))
    b = B.evaluate("attack", B.gather(db, world["lydia"], world["civ"], 2.0))
    assert b.value == "doubtful" and b.basis == "hearsay_only" and b.cites_know_id is not None
    E.record_crime(db, world["civ"], "theft", 1.9, witnesses=[world["lydia"]], actually_by=teller)
    b2 = B.evaluate("intervene", B.gather(db, world["lydia"], world["civ"], 2.0))
    assert b2.value == "doubtful" and b2.basis == "contradictory"


def test_A8_report_decisions():
    f = _factors(morality=3, morality_source="verified: game")
    assert K.report_decision(None, 1, 2, f, 1.0, ruling="unlawful", loyalty_to_offender=0.2) == "report"
    assert K.report_decision(None, 1, 2, f, 1.0, ruling="unlawful", loyalty_to_offender=0.6) == "held_back"
    assert K.report_decision(None, 1, 2, f, 1.0, ruling="lawful", loyalty_to_offender=0.0) is None
    unknown = _factors(morality=None, morality_source="unknown")
    assert K.report_decision(None, 1, 2, unknown, 1.0, ruling="unlawful", loyalty_to_offender=0.0) is None


def test_prompt_lines_and_order_words(db, world):
    assert P.order_in("Lydia, kill him!") == "attack" and P.order_in("Arrest that man") == "arrest"
    assert P.order_in("Let's go to the inn") is None
    guard = rift_deputy(db)
    w = WR.issue(db, world["mercer"], RIFT, "theft", 1.0, basis="court", reason="x", issued_by_id=guard)
    lines = P.recall_lines(db, guard, 2.0)
    assert "warrant in The Rift for Mercer Frey, for theft" in lines[0]
    assert P.recall_lines(db, guard, 12.0) == []        # lapsed
    d = K.judge(db, world["lydia"], world["civ"], world["player"], 2.0, in_service=True)
    K.store(db, world["lydia"], world["civ"], d, 2.0, action="attack", ordered_by_id=world["player"], source="test")
    assert "When Zachary Lex told you to attack Brand-Shei, you refused" in P.recall_lines(db, world["lydia"], 2.1)[0]
    assert w.warrant_id


def test_dev_tool(capsys):
    from livingworld.enforce import dev
    assert dev.main(["check"]) == 0
    assert dev.main(["demo"]) == 0
    out = capsys.readouterr().out
    assert "enforcement data OK" in out and "comply_nonlethal" in out and "unlawful" in out


def test_dev_show_opens_read_only(tmp_path):
    from livingworld.enforce import dev
    path = str(tmp_path / "w.sqlite")
    s = WorldStore(path)
    with s.transaction() as db:
        LG.report(db, 40, 1.0, reason="r", crime_faction="0xA")
    s.close()
    assert dev.main(["show", "--db", path, "--ledger"]) == 0


def test_A3_provisional_morality_never_produces_more_than_a_refusal():
    wrong = B.evaluate("attack", [])
    unknown = _factors(morality=None, morality_source="unknown", trust_player=0.2, affinity_player=0.2)
    d = K.decide(unknown, wrong)
    assert d.band == K.UNWILLING and d.outcome == K.REFUSE and "unknown Morality" in d.reasons[-1]
    known = _factors(morality=3, morality_source="verified: game", trust_player=0.2, affinity_player=0.2)
    assert K.decide(known, wrong).outcome == K.DEFEND
