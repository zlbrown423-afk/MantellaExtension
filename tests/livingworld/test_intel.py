"""Autonomous information exchange (livingworld/intel): the Riften prototype and the validation list of the plan doc
(https://claude.ai/artifact/P1t7ZCkBS1H3Row14MVtZ1).

Rule tests on a real in-memory database. They cannot show the voice side (how a holder words a report in game):
that needs the in-game test in the plan doc."""
import json
import time

import pytest

from livingworld.intel import config as C, debug as ID, dev, directives as D, prompts as P, records as R
from livingworld.intel import reports as RP, routing as RT, seats as S, tick as T, words as W
from livingworld.intel import intel_debug_enabled, intel_enabled
from livingworld.law import offices
from livingworld.store.world_store import WorldStore


@pytest.fixture
def store():
    return WorldStore(":memory:")


@pytest.fixture
def db(store):
    with store.transaction() as conn:
        yield conn


def npc(db, name, base, ref=None, player=0, plugin="Skyrim.esm"):
    return db.execute("INSERT INTO npc (plugin, base_form_id, ref_form_id, display_name, is_player, created_gt)"
                      " VALUES (?,?,?,?,?,0)", (plugin, base, f"{plugin}|{ref}" if ref else None, name,
                                                player)).lastrowid


@pytest.fixture
def world(db):
    w = {
        "player": npc(db, "Zachary Lex", "0x00000007", player=1),
        "maul": npc(db, "Maul", "0x0001336E", "0x0003BE26"),
        "laila": npc(db, "Laila Law-Giver", "0x00013366", "0x00019DEA"),
        "indaryn": npc(db, "Indaryn", "0x00013360", "0x00019DCE"),
        "drifa": npc(db, "Drifa", "0x00013361", "0x00019DCF"),
        "melaran": npc(db, "Melaran", "0x00013362", "0x0001A638"),
        "grelka": npc(db, "Grelka", "0x000136C5", "0x0004E0B3"),
        "ulfric": npc(db, "Ulfric Stormcloak", "0x0001414D", "0x0001B131"),
        "maven": npc(db, "Maven Black-Briar", "0x0001336A", "0x00019DD1"),
        "hemming": npc(db, "Hemming Black-Briar", "0x00013365", "0x00019DD2"),
        "guard1": npc(db, "Riften Guard", "0x0002BF9F", "0x00045822"),
        "guard2": npc(db, "Riften Guard", "0x0002BF9F", "0x0004582A"),
        "brand": npc(db, "Brand-Shei", "0x0001336C", "0x00019DD5"),
        "keerava": npc(db, "Keerava", "0x0001336D", "0x00019DD6"),
    }
    return w


@pytest.fixture
def riften():
    return C.by_key("riften")


def claim(db, subject, act, gt, *, obj=None, detail="", location=None, truth=None, sensitivity="public"):
    return db.execute("INSERT INTO claim (subject_id, act, object_id, detail, valence, magnitude, location, game_time,"
                      " truth_event_id, sensitivity) VALUES (?,?,?,?, -0.5, 0.6, ?,?,?,?)",
                      (subject, act, obj, detail, location, gt, truth, sensitivity)).lastrowid


def know(db, holder, claim_id, gt, origin="witnessed", told_by=None, parent=None, believed=0.9):
    return db.execute("INSERT INTO knowledge (holder_id, subject_id, predicate, value, origin, told_by_id,"
                      " parent_know_id, confidence, learned_gt, claim_id, believed)"
                      " SELECT ?, subject_id, 'claim:' || act, detail, ?, ?, ?, 0.9, ?, claim_id, ? FROM claim"
                      " WHERE claim_id = ?", (holder, origin, told_by, parent, gt, believed, claim_id)).lastrowid


def game_event(db, etype, gt, location="Riften", payload=None):
    return db.execute("INSERT INTO world_event (type, location, payload_json, source, game_time) VALUES (?,?,?, 'game', ?)",
                      (etype, location, json.dumps(payload or {}), gt)).lastrowid


def load_older_save(db, at):
    db.execute("UPDATE timeline SET is_active = 0")
    db.execute("INSERT INTO timeline (parent_id, branch_game_time, is_active) VALUES (1, ?, 1)", (at,))


# ---- data, flags, schema ----

def test_flags(monkeypatch):
    monkeypatch.delenv("MANTELLA_LW_INTEL", raising=False)
    assert not intel_enabled() and not intel_debug_enabled()
    monkeypatch.setenv("MANTELLA_LW_INTEL", "1")
    assert intel_enabled() and intel_debug_enabled()
    monkeypatch.setenv("MANTELLA_LW_INTEL_DEBUG", "0")
    assert not intel_debug_enabled()


def test_riften_network_matches_the_confirmed_seed(riften):
    seats = {s.key: s for s in riften.seats}
    assert seats["central"].holder == "player" and seats["central"].clearance == "secret"
    assert seats["captain"].holder == {"office": "guard_captain"} and seats["jarl"].holder == {"office": "jarl"}
    assert seats["merchant"].holder["name"] == "Indaryn" and seats["civilian"].holder["name"] == "Drifa"
    assert seats["handler"].holder["name"] == "Melaran" and seats["political"].holder["name"] == "Ulfric Stormcloak"
    assert seats["political"].remote and seats["handler"].compartments == ("covert",)
    assert riften.is_political(person="Maven Black-Briar") and riften.is_political(place="the Black-Briar warehouse")
    assert not riften.is_political(person="Brand-Shei")


def test_authority_categories_are_configured():
    a = C.actions()
    assert a["observe"].category == "A" and a["detain"].category == "B" and a["detain"].needs == "verified"
    assert a["arrest_political"].category == "C" and a["martial_law"].category == "C"


def test_tables_are_append_only(db, world, riften):
    iid, _ = R.log_item(db, riften, kind="rumor", topic="crime", summary="x", root_key="npc:1", root_known=False,
                        gt=1.0, created_by=world["drifa"])
    with pytest.raises(Exception, match="append-only"):
        db.execute("UPDATE intel_item SET summary = 'y' WHERE intel_id = ?", (iid,))


def test_network_copies_stay_out_of_plain_recall(db, world, riften):
    iid, _ = R.log_item(db, riften, kind="rumor", topic="crime", summary="smuggling at the docks", root_key="npc:1",
                        root_known=False, gt=1.0, created_by=world["drifa"])
    R.give_copy(db, R.item(db, iid), world["drifa"], 1.0, origin="inferred")
    assert not db.execute("SELECT 1 FROM v_known_facts WHERE holder_id = ? AND predicate = 'intel'",
                          (world["drifa"],)).fetchone()


# ---- seats and the Riften seed ----

def test_seats_resolve_by_reference_then_name_and_never_guess(db, world, riften):
    ch = S.chart(db, riften)
    assert ch["central"] == [world["player"]]
    assert ch["merchant"] == [world["indaryn"]] and ch["civilian"] == [world["drifa"]]
    assert ch["handler"] == [world["melaran"]] and ch["political"] == [world["ulfric"]]
    assert ch["guard"] == [world["guard1"], world["guard2"]]
    assert ch["jarl"] == [world["laila"]]
    assert ch["captain"] == []          # the data captain is off-screen until Maul is appointed
    n = db.execute("SELECT COUNT(*) FROM npc").fetchone()[0]
    db.execute("DELETE FROM npc WHERE npc_id = ?", (world["ulfric"],))
    assert S.chart(db, riften)["political"] == []
    assert db.execute("SELECT COUNT(*) FROM npc").fetchone()[0] == n - 1      # no row made from a guess


def test_seed_pardons_and_appoints_maul_once(db, world, riften):
    done = S.seed(db, riften, 95.0)
    assert done == ["Maul's pardon recorded", "Maul appointed Captain of the Guard of the Rift"]
    cap = offices.holder(db, "The Rift", "guard_captain")
    assert cap.npc_id == world["maul"] and cap.exercising
    assert S.chart(db, riften)["captain"] == [world["maul"]]
    assert S.seed(db, riften, 96.0) == []
    assert db.execute("SELECT COUNT(*) FROM world_event WHERE type = 'intel.pardon'").fetchone()[0] == 1


def test_a_seat_can_be_reassigned_in_play(db, world, riften):
    S.appoint(db, riften, "civilian", world["keerava"], 10.0, reason="Drifa moved away")
    assert S.chart(db, riften)["civilian"] == [world["keerava"]]
    S.appoint(db, riften, "civilian", None, 11.0, reason="nobody")
    assert S.chart(db, riften)["civilian"] == []


# ---- provenance and verification ----

def test_repeated_rumours_never_become_verified(db, world, riften):
    c = claim(db, world["hemming"], "smuggled", 10.0, detail=" skooma through the docks", location="Riften")
    source = know(db, world["keerava"], c, 10.0, origin="rumor", told_by=world["brand"])
    roots = set()
    for i, g in enumerate([world["guard1"], world["guard2"], world["drifa"], world["indaryn"]]):
        k = know(db, g, c, 10.1 + i * 0.01, origin="rumor", told_by=world["keerava"], parent=source)
        from livingworld.evidence.roots import root_of
        roots.add(root_of(db, provenance="reported", know_id=k, source_id=g).key)
    assert len(roots) == 1            # everyone traces back to the same teller
    T.catch_up(db, 11.0)
    items = R.items(db, "riften")
    assert len(items) == 1 and R.status(db, items[0].intel_id) == "unverified"
    with pytest.raises(ValueError):
        R.verify(db, items[0].intel_id, 11.0, basis="many people say so", by_id=world["maul"], reason="x")


def test_independent_witnesses_corroborate_and_only_an_accepted_basis_verifies(db, world, riften):
    c = claim(db, world["hemming"], "threatened", 10.0, obj=world["brand"], location="the Bee and Barb")
    know(db, world["drifa"], c, 10.0)
    T.catch_up(db, 10.6)
    it = R.items(db, "riften")[0]
    assert it.kind == "observation" and R.status(db, it.intel_id) == "supported"
    know(db, world["indaryn"], c, 10.7)            # a second eyewitness, their own root
    T.catch_up(db, 11.1)
    assert R.status(db, it.intel_id) == "corroborated"
    with pytest.raises(ValueError):
        R.verify(db, it.intel_id, 11.1, basis="game_record", by_id=None, reason="sim", simulated=True)
    R.verify(db, it.intel_id, 11.2, basis="firsthand_report", by_id=world["player"], reason="Zachary saw it")
    assert R.status(db, it.intel_id) == "verified"


def test_provenance_levels(db, world, riften):
    c = claim(db, world["hemming"], "threatened", 10.0, obj=world["brand"])
    seen = know(db, world["drifa"], c, 10.0)
    told = know(db, world["indaryn"], c, 10.1, origin="told", told_by=world["drifa"], parent=seen)
    second = know(db, world["guard1"], c, 10.2, origin="told", told_by=world["indaryn"], parent=told)
    rumour = know(db, world["guard2"], c, 10.3, origin="rumor", told_by=world["guard1"], parent=second)
    assert [R.level_of(db, k) for k in (seen, told, second, rumour)] == ["firsthand", "testimony", "secondhand", "rumour"]


def test_duplicates_are_one_item(db, world, riften):
    a, made = R.log_item(db, riften, kind="rumor", topic="crime", summary="x", root_key="npc:5", root_known=False,
                         gt=1.0, created_by=None, key="k1")
    b, made2 = R.log_item(db, riften, kind="rumor", topic="crime", summary="x", root_key="npc:5", root_known=False,
                          gt=2.0, created_by=None, key="k1")
    assert a == b and made and not made2
    assert db.execute("SELECT COUNT(*) FROM intel_change WHERE intel_id = ?", (a,)).fetchone()[0] == 0


# ---- routing ----

def test_items_flow_up_the_reporting_lines_and_reach_the_player_by_report(db, world, riften):
    S.seed(db, riften, 9.0)
    c = claim(db, world["brand"], "stole", 10.0, detail=" a sweetroll", location="Riften")
    know(db, world["drifa"], c, 10.0)
    T.catch_up(db, 10.3)       # period 10.0: intake, Drifa routes to Indaryn (reports_to) and Maul (briefs, crime)
    it = R.items(db, "riften")[0]
    assert it.classification == "internal"
    routes = {(r["to_seat"], r["why"], r["channel"]) for r in db.execute("SELECT * FROM intel_route")}
    assert routes == {("merchant", "reports_to", "in_person"), ("captain", "briefs", "in_person")}
    T.catch_up(db, 10.55)      # delivered next period, then passed on
    assert set(R.holders_of(db, it.intel_id)) >= {world["drifa"], world["indaryn"], world["maul"]}
    to_player = db.execute("SELECT from_seat, channel FROM intel_route WHERE to_id = ?", (world["player"],)).fetchall()
    assert len(to_player) == 1 and to_player[0]["channel"] == "report"    # one passing per recipient per item
    assert to_player[0]["from_seat"] in ("merchant", "captain")
    assert R.copy_of(db, world["player"], it.intel_id) is None      # not until someone says it to him
    # the copy chain is real: Indaryn was told by Drifa, parent = Drifa's copy
    k = db.execute("SELECT told_by_id, parent_know_id FROM knowledge WHERE holder_id = ? AND intel_id = ?",
                   (world["indaryn"], it.intel_id)).fetchone()
    assert k[0] == world["drifa"] and k[1] == R.copy_of(db, world["drifa"], it.intel_id)


def test_nobody_hears_what_they_are_not_cleared_for(db, world, riften):
    S.seed(db, riften, 9.0)
    c = claim(db, world["maven"], "bribed", 10.0, obj=world["laila"], location="Mistveil Keep")
    know(db, world["drifa"], c, 10.0)
    T.catch_up(db, 12.0)
    it = R.items(db, "riften")[0]
    assert it.classification == "restricted"         # a protected person
    holders = set(R.holders_of(db, it.intel_id))
    assert world["guard1"] not in holders and world["guard2"] not in holders   # internal clearance
    assert world["drifa"] in holders
    # Drifa (internal clearance) took it in herself, but it never travels to anyone else who is not cleared
    for r in db.execute("SELECT to_seat FROM intel_route WHERE intel_id = ?", (it.intel_id,)):
        assert riften.seat(r[0]).cleared("restricted", None)


def test_not_everyone_talks_to_everyone(db, world, riften):
    S.seed(db, riften, 9.0)
    for i in range(6):
        c = claim(db, world["brand"], "stole", 10.0 + i * 0.01, detail=f" item {i}", location="Riften")
        know(db, world["drifa"], c, 10.0 + i * 0.01)
    T.catch_up(db, 10.3)
    sent = db.execute("SELECT COUNT(*) FROM intel_route WHERE from_id = ? AND sent_gt = 10.25",
                      (world["drifa"],)).fetchone()[0]
    assert sent == RT.MAX_ROUTES
    T.catch_up(db, 20.0)
    assert not db.execute("SELECT 1 FROM intel_route WHERE to_id IN (?,?,?)",
                          (world["brand"], world["keerava"], world["hemming"])).fetchone()
    pairs = {(r[0], r[1]) for r in db.execute("SELECT from_seat, to_seat FROM intel_route")}
    allowed = {(s.key, t) for s in riften.seats for t in list(s.reports_to) + [b.seat for b in s.briefs]}
    assert pairs <= allowed


def test_a_distrusted_colleague_is_not_briefed(db, world, riften):
    S.seed(db, riften, 9.0)
    db.execute("INSERT INTO relationship (from_id, to_id, trust, updated_gt) VALUES (?,?, -0.6, 1)",
               (world["drifa"], world["maul"]))
    c = claim(db, world["brand"], "stole", 10.0, location="Riften")
    know(db, world["drifa"], c, 10.0)
    T.catch_up(db, 10.3)
    assert {r[0] for r in db.execute("SELECT to_seat FROM intel_route")} == {"merchant"}


def test_courier_to_a_remote_seat_takes_days(db, world, riften):
    S.seed(db, riften, 9.0)
    iid, _ = R.log_item(db, riften, kind="observation", topic="politics", summary="the Jarl met a Thalmor agent",
                        root_key="npc:3", root_known=True, gt=10.0, created_by=world["maul"])
    R.give_copy(db, R.item(db, iid), world["maul"], 10.0, origin="witnessed")
    R.verify(db, iid, 10.0, basis="firsthand_report", by_id=world["maul"], reason="seen")
    T.catch_up(db, 10.3)
    r = db.execute("SELECT channel, due_gt FROM intel_route WHERE to_seat = 'political'").fetchone()
    assert r["channel"] == "courier" and r["due_gt"] == pytest.approx(12.25)
    T.catch_up(db, 11.9)
    assert R.copy_of(db, world["ulfric"], iid) is None
    T.catch_up(db, 12.6)
    assert R.copy_of(db, world["ulfric"], iid) is not None


# ---- authority ----

def test_category_a_acts_c_waits_for_the_player(db, world, riften):
    S.seed(db, riften, 9.0)
    ch = S.chart(db, riften)
    iid, _ = R.log_item(db, riften, kind="observation", topic="crime", summary="fence at the docks", root_key="npc:9",
                        root_known=True, gt=10.0, created_by=world["maul"], place="the Riften docks")
    a = D.propose(db, riften, ch, "observe", 10.0, proposer=world["maul"], seat=riften.seat("captain"), intel_id=iid,
                  place="the Riften docks")
    assert a.category == "A" and D.state(db, a.directive_id) == "assigned"
    assert D.assignee_of(db, a.directive_id) in (world["guard1"], world["guard2"])   # the captain tasks the guard
    c = D.propose(db, riften, ch, "arrest_political", 10.0, proposer=world["maul"], seat=riften.seat("captain"),
                  intel_id=iid, target_id=world["maven"])
    assert c.category == "C" and D.state(db, c.directive_id) == "pending_player"
    T.catch_up(db, 30.0)
    assert D.state(db, c.directive_id) in ("pending_player",)       # never by itself


def test_b_waits_until_its_condition_holds(db, world, riften):
    S.seed(db, riften, 9.0)
    ch = S.chart(db, riften)
    iid, _ = R.log_item(db, riften, kind="statement", topic="crime", summary="Brand-Shei stole from the market",
                        root_key="npc:9", root_known=False, gt=10.0, created_by=world["maul"], about_id=world["brand"])
    d = D.propose(db, riften, ch, "detain", 10.0, proposer=world["maul"], seat=riften.seat("captain"), intel_id=iid,
                  target_id=world["brand"])
    assert d.category == "B" and D.state(db, d.directive_id) == "pending_player"
    R.verify(db, iid, 10.5, basis="game_record", by_id=None, reason="the theft is on record")
    D.recheck(db, riften, ch, 10.6)
    assert D.state(db, d.directive_id) == "assigned"


def test_political_targets_always_need_the_player(db, world, riften):
    assert D.category(riften, "observe", place="the Black-Briar warehouse") == "C"
    assert D.category(riften, "observe", place="the Riften docks") == "A"
    assert D.category(riften, "interview", target="Hemming Black-Briar") == "C"


def test_npcs_never_claim_an_action_that_did_not_happen(db, world, riften):
    S.seed(db, riften, 9.0)
    ch = S.chart(db, riften)
    iid, _ = R.log_item(db, riften, kind="observation", topic="crime", summary="Brand-Shei stole", root_key="npc:9",
                        root_known=True, gt=10.0, created_by=world["maul"], about_id=world["brand"])
    R.give_copy(db, R.item(db, iid), world["maul"], 10.0, origin="witnessed")
    R.verify(db, iid, 10.0, basis="game_record", by_id=None, reason="on record")
    d = D.propose(db, riften, ch, "detain", 10.0, proposer=world["maul"], seat=riften.seat("captain"), intel_id=iid,
                  target_id=world["brand"])
    T.catch_up(db, 20.0)
    assert D.state(db, d.directive_id) == "assigned"       # a detention needs a body in the world
    lines = P.lines(db, world["maul"], [world["maul"], world["player"]], 20.0)
    assert any("Not done yet" in l or "not been done" in l or "Not done yet, as far as you know" in l for l in lines)
    assert any("Never say an order was carried out" in l for l in lines)
    D.record_done(db, d.directive_id, 20.1, by_id=world["player"], outcome="Zachary saw it done")
    assert D.state(db, d.directive_id) == "executed"


def test_offscreen_work_reveals_never_invents(db, world, riften):
    S.seed(db, riften, 9.0)
    ch = S.chart(db, riften)
    iid, _ = R.log_item(db, riften, kind="rumor", topic="crime", summary="smugglers at the docks", root_key="npc:9",
                        root_known=False, gt=10.0, created_by=world["maul"], place="the Riften docks")
    d = D.propose(db, riften, ch, "observe", 10.0, proposer=world["maul"], seat=riften.seat("captain"), intel_id=iid,
                  place="the Riften docks")
    T.catch_up(db, 25.0)
    assert D.state(db, d.directive_id) == "expired"            # there was nothing to find
    assert not db.execute("SELECT 1 FROM intel_item WHERE kind = 'finding'").fetchone()


# ---- the Riften scenario, end to end ----

def test_riften_warehouse_scenario(db, world, riften):
    """Drifa sees Hemming lean on a dock worker by the Black-Briar warehouse (day 93). The item climbs to Indaryn
    and Maul and Maul reports it to Zachary; watching a Black-Briar place is political, so it waits for him; he
    approves; the watch finds the approved test fact (night delivery, day 94) and the item is corroborated, not
    verified; the report reaches him only when Maul speaks to him."""
    assert ID.scenario(db, 92.0).startswith("scenario recorded")
    S.seed(db, riften, 92.0)
    ev = game_event(db, "crime.threat", 92.4, location="Riften")
    c = claim(db, world["hemming"], "threatened", 92.4, obj=world["brand"], location="the Black-Briar warehouse",
              truth=ev)
    know(db, world["drifa"], c, 92.4)
    T.catch_up(db, 92.8)
    it = R.items(db, "riften")[0]
    assert it.topic == "crime" and it.classification == "restricted"
    orders = D.directives(db, "riften")
    watch = next(d for d in orders if d.action == "observe")
    assert watch.category == "C" and D.state(db, watch.directive_id) == "pending_player"
    assert next(d for d in orders if d.action == "interview").category == "C"    # Hemming is protected
    T.catch_up(db, 93.8)       # the day 93 report hour has passed: Maul's report is written (first to pass it up)
    reps = db.execute("SELECT author_id, text FROM report").fetchall()
    assert [r[0] for r in reps] == [world["maul"]] and "Hemming" in reps[0][1]
    # nothing delivered yet: Zachary holds nothing and was told nothing
    assert R.copy_of(db, world["player"], it.intel_id) is None
    # Zachary talks to Drifa: she proposed the watch and the interview; a bare yes is ambiguous, so she asks which
    notes = W.notes(db, world["drifa"], "You have my permission, go ahead.", 93.85)
    assert any("2 orders waiting" in n for n in notes) and D.state(db, watch.directive_id) == "pending_player"
    notes = W.notes(db, world["drifa"], f"Order {watch.directive_id}: you have my permission.", 93.85)
    assert any("approved order" in n for n in notes)
    assert D.state(db, watch.directive_id) == "assigned"
    T.catch_up(db, 93.95)      # before the delivery (day 94, 23:00 = game day 93.96): nothing to find yet
    assert D.state(db, watch.directive_id) == "assigned"
    T.catch_up(db, 95.5)
    assert D.state(db, watch.directive_id) == "outcome_recorded"
    finding = next(i for i in R.items(db, "riften") if i.kind == "finding")
    assert finding.simulated and "unmarked crates" in finding.summary
    assert R.status(db, it.intel_id) == "corroborated"        # never verified by simulation
    # Maul speaks to Zachary alone: the report is said and Zachary now holds its items, told by Maul
    lines = P.lines(db, world["maul"], [world["maul"], world["player"]], 95.6, deliver_reports=True)
    assert any(l.startswith("You came to give your report") for l in lines)
    k = R.copy_of(db, world["player"], it.intel_id)
    assert k is not None
    assert db.execute("SELECT told_by_id FROM knowledge WHERE know_id = ?", (k,)).fetchone()[0] == world["maul"]
    assert RP.undelivered(db, world["maul"], world["player"]) == []
    assert RP.latest(db, world["player"])
    assert any("new item" in l for l in RP.while_away(db, world["player"], 92.0, 95.6))


# ---- leakage and isolation ----

def test_group_conversations_do_not_leak(db, world, riften):
    S.seed(db, riften, 9.0)
    iid, _ = R.log_item(db, riften, kind="observation", topic="crime", summary="Maven pays the guard to look away",
                        root_key="npc:9", root_known=True, gt=10.0, created_by=world["maul"], about_id=world["maven"])
    R.give_copy(db, R.item(db, iid), world["maul"], 10.0, origin="witnessed")
    alone = P.lines(db, world["maul"], [world["maul"], world["player"]], 10.1)
    assert any("Maven pays the guard" in l for l in alone)
    crowd = P.lines(db, world["maul"], [world["maul"], world["player"], world["keerava"]], 10.1)
    assert not any("Maven pays the guard" in l for l in crowd)
    assert any("not cleared to hear" in l for l in crowd)
    # a cleared colleague may hear it (Laila's seat is cleared for restricted crime)
    with_jarl = P.lines(db, world["maul"], [world["maul"], world["player"], world["laila"]], 10.1)
    assert any("Maven pays the guard" in l for l in with_jarl)


def test_reports_wait_when_others_are_listening(db, world, riften):
    S.seed(db, riften, 9.0)
    c = claim(db, world["brand"], "stole", 10.0, location="Riften")
    know(db, world["indaryn"], c, 10.0)
    T.catch_up(db, 11.0)
    assert RP.undelivered(db, world["indaryn"], world["player"])
    lines = P.lines(db, world["indaryn"], [world["indaryn"], world["player"], world["keerava"]], 11.0,
                    deliver_reports=True)
    assert any("offer to give it in private" in l for l in lines)
    assert RP.undelivered(db, world["indaryn"], world["player"])


def test_people_outside_the_network_get_nothing(db, world, riften):
    assert P.lines(db, world["keerava"], [world["keerava"], world["player"]], 10.0) == []


def test_covert_items_stay_in_the_handler_chain(db, world, riften):
    S.seed(db, riften, 9.0)
    iid, _ = R.log_item(db, riften, kind="observation", topic="covert", summary="Ragna's cover is holding",
                        root_key="npc:9", root_known=True, gt=10.0, created_by=world["melaran"])
    it = R.item(db, iid)
    assert it.classification == "secret" and it.compartment == "covert"
    R.give_copy(db, it, world["melaran"], 10.0, origin="witnessed")
    T.catch_up(db, 12.0)
    holders = set(R.holders_of(db, iid))
    assert holders <= {world["melaran"], world["grelka"], world["player"]}
    assert world["maul"] not in holders and world["laila"] not in holders


# ---- save reload, persistence, performance ----

def test_loading_an_older_save_hides_later_intelligence(db, world, riften):
    S.seed(db, riften, 9.0)
    c = claim(db, world["brand"], "stole", 10.0, location="Riften")
    know(db, world["drifa"], c, 10.0)
    T.catch_up(db, 11.0)
    assert R.items(db, "riften") and T.last_period(db, "riften") == pytest.approx(10.75)
    load_older_save(db, 9.5)
    assert R.items(db, "riften") == []
    assert T.last_period(db, "riften") is None
    assert offices.holder(db, "The Rift", "guard_captain").npc_id == world["maul"]   # the seed was at 9.0
    # the new branch works its own periods
    T.catch_up(db, 10.0)
    assert T.last_period(db, "riften") == pytest.approx(9.75)


def test_each_period_is_worked_once_and_absences_are_capped(db, world, riften):
    T.catch_up(db, 10.0)
    T.catch_up(db, 10.0)
    assert db.execute("SELECT COUNT(*) FROM intel_tick").fetchone()[0] == 1
    T.catch_up(db, 100.0)
    n = db.execute("SELECT COUNT(*) FROM intel_tick").fetchone()[0]
    assert n == 1 + T.MAX_PERIODS


def test_state_persists_across_a_reopened_database(tmp_path):
    path = str(tmp_path / "w.sqlite")
    s1 = WorldStore(path)
    with s1.transaction() as db:
        npc(db, "Zachary Lex", "0x00000007", player=1)
        npc(db, "Maul", "0x0001336E", "0x0003BE26")
        T.catch_up(db, 10.0)
    s1.close()
    s2 = WorldStore(path)
    with s2.transaction() as db:
        assert offices.holder(db, "The Rift", "guard_captain").name == "Maul"
        assert T.last_period(db, "riften") == pytest.approx(9.75)
        assert db.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] >= 38


def test_tick_is_fast(db, world, riften):
    S.seed(db, riften, 9.0)
    for i in range(40):
        c = claim(db, world["brand"], "stole", 10.0 + i * 0.01, detail=f" thing {i}", location="Riften")
        know(db, [world["drifa"], world["indaryn"], world["guard1"]][i % 3], c, 10.0 + i * 0.01)
    t0 = time.perf_counter()
    T.catch_up(db, 11.0)
    per_period = (time.perf_counter() - t0) / 4
    assert per_period < 0.25          # plan target 50 ms on the PC; generous here for slow CI


# ---- debug and the journal ----

def test_debug_commands(db, world, riften):
    assert ID.parse("debug intel status") == ("status", "")
    assert ID.parse("debug intel approve 3.") == ("approve", "3")
    assert ID.parse("debug wardens status") is None
    assert "Maul appointed" in ID.run(db, ("seed", ""), None, 9.0)
    assert ID.run(db, ("tell", "Hemming's men are moving skooma through the docks"), world["indaryn"], 10.0) \
        .startswith("item #")
    out = ID.run(db, ("status", ""), None, 10.0)
    assert "captain=Maul" in out and "skooma" in out
    from livingworld.dialogue import debug_lines
    assert debug_lines.is_debug("debug intel tick")


def test_journal_lists_everything(db, world, riften):
    S.seed(db, riften, 9.0)
    c = claim(db, world["brand"], "stole", 10.0, location="Riften")
    know(db, world["drifa"], c, 10.0)
    T.catch_up(db, 10.3)
    T.catch_up(db, 19.0)
    text = "\n".join(dev.journal(db, riften))
    assert "captain" in text and "Maul" in text and "Brand-Shei stole" in text and "report #" in text
