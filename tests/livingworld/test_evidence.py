"""Evidence layer (livingworld/evidence/, migration 033; design doc TNTkKs9uLTTpaSHB4Dm3JQ, section 7 tests T1-T15).

Rules decide support per element of an offence, from independent roots; nothing here asks a model.
"""
import json
import random

import pytest

from livingworld.evidence import records as R, review as RV, roots, standards as ST, support as SU
from livingworld.store.world_store import WorldStore

GT = 86.0


@pytest.fixture
def store(tmp_path):
    s = WorldStore(str(tmp_path / "World.sqlite"))
    yield s
    s.close()


def npc(db, name, player=0, child=0):
    nid = db.execute("INSERT INTO npc (plugin, base_form_id, display_name, is_player, created_gt) VALUES (?,?,?,?,0)",
                     ("Skyrim.esm", f"0x{abs(hash(name)) % 0xFFFFFF:06X}", name, player)).lastrowid
    if child:
        db.execute("UPDATE npc SET is_child = 1 WHERE npc_id = ?", (nid,))
    return nid


def told(db, holder, teller, claim_id, parent, gt=GT, origin="told"):
    subject = db.execute("SELECT subject_id FROM claim WHERE claim_id = ?", (claim_id,)).fetchone()[0]
    return db.execute(
        "INSERT INTO knowledge (holder_id, subject_id, predicate, value, origin, told_by_id, parent_know_id, learned_gt,"
        " claim_id, believed, will_share) VALUES (?,?,?,?,?,?,?,?,?,0.7,'yes')",
        (holder, subject, f"claim:{claim_id}", "", origin, teller, parent, gt, claim_id)).lastrowid


def witnessed(db, holder, claim_id, gt=GT):
    subject = db.execute("SELECT subject_id FROM claim WHERE claim_id = ?", (claim_id,)).fetchone()[0]
    return db.execute("INSERT INTO knowledge (holder_id, subject_id, predicate, value, origin, learned_gt, claim_id,"
                      " believed, will_share) VALUES (?,?,?,?, 'witnessed', ?, ?, 0.9, 'yes')",
                      (holder, subject, f"claim:{claim_id}", "", gt, claim_id)).lastrowid


def claim(db, subject, detail="met two people at the docks"):
    return db.execute("INSERT INTO claim (subject_id, act, detail, valence, magnitude, game_time) VALUES (?,?,?,?,?,?)",
                      (subject, "reported", detail, -0.4, 0.5, GT)).lastrowid


@pytest.fixture
def riften(store):
    with store.transaction() as db:
        ids = {n: npc(db, n) for n in ("Maven Black-Briar", "Grelka", "Snilf", "Talen-Jei", "Keerava",
                                       "Mjoll the Lioness", "Riften Guard", "Thalia", "Aerin", "Ingun Black-Briar")}
        ids["player"] = npc(db, "Zachary Lex", player=1)
    return ids


def murder_matter(db, ids, gt=GT):
    m = R.open_matter(db, "murder", "Deaths of Kolbeinn and Lilith", gt, opened_from="complaint",
                      jurisdiction="The Rift", location="Riften", suspects=["the stranger in dark clothing"],
                      opened_by_id=ids["Mjoll the Lioness"])
    R.add_party(db, m.matter_id, "investigator", gt, npc_id=ids["Mjoll the Lioness"])
    RV.investigate(db, m.matter_id, ids["Mjoll the Lioness"], gt, check_authority=False)
    return m.matter_id


def firsthand(db, mid, source, element, bearing="supports", gt=GT, text="I saw it", weight=None):
    return R.add_exhibit(db, mid, text, gt, provenance="witnessed", acquisition="interview", source_id=source,
                         bearings=[(element, bearing)], weight=weight)


# ---- schema and basics ----

def test_migration_33_tables_and_append_only(store):
    with store.transaction() as db:
        assert db.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] >= 33
        g = npc(db, "Grelka")
        m = R.open_matter(db, "theft", "A purse", GT, opened_from="complaint")
        ex = firsthand(db, m.matter_id, g, "taking")
        with pytest.raises(Exception):
            db.execute("UPDATE exhibit SET statement = 'changed' WHERE exhibit_id = ?", (ex,))
        with pytest.raises(Exception):
            db.execute("DELETE FROM exhibit WHERE exhibit_id = ?", (ex,))


def test_classes_come_from_provenance_not_from_the_caller():
    assert R.classify("witnessed", True, True) == "FIRSTHAND_TESTIMONY"
    assert R.classify("reported", True, True) == "SECONDHAND_TESTIMONY"
    assert R.classify("reported", False, False) == "RUMOR"
    assert R.classify("inferred", False, False) == "UNVERIFIED_ALLEGATION"
    assert R.classify("document", True, False, ledger=True) == "FINANCIAL_RECORD"
    assert R.classify("record", True, False) == "OFFICIAL_RECORD"
    assert set(ST.standards()["class_max"]) == set(ST.CLASSES)


def test_offences_have_one_facet_per_element():
    for key in ("theft", "bribery", "intimidation", "abuse_of_authority", "murder", "complicity"):
        o = ST.offense(key)
        assert o is not None and len(o.elements) == 4
        assert {e.facet for e in o.elements} == set(ST.FACETS)


# ---- T1-T15 ----

def test_t1_one_witness_without_corroboration(store, riften):
    with store.transaction() as db:
        mid = murder_matter(db, riften)
        firsthand(db, mid, riften["Grelka"], "death")
        s = SU.element_support(db, mid, "death")
        assert s.support == pytest.approx(0.6) and s.status == SU.SUPPORTED and not s.corroborated
        assert SU.element_support(db, mid, "killer").status == SU.UNSUPPORTED
        assert RV.review(db, mid, GT + 1) == "UNDER_INVESTIGATION"


def test_t2_independent_witnesses_corroborate(store, riften):
    with store.transaction() as db:
        mid = murder_matter(db, riften)
        a = firsthand(db, mid, riften["Grelka"], "death")
        b = firsthand(db, mid, riften["Snilf"], "death")
        s = SU.element_support(db, mid, "death")
        assert s.support == pytest.approx(0.84) and len(s.roots) == 2 and s.corroborated
        assert {a, b} <= SU.corroborated_exhibits(db, mid)


def test_t3_many_repeating_one_source_is_one_source(store, riften):
    with store.transaction() as db:
        mid = murder_matter(db, riften)
        c = claim(db, riften["Maven Black-Briar"])
        k0 = witnessed(db, riften["Grelka"], c)
        k1 = told(db, riften["Talen-Jei"], riften["Grelka"], c, k0)
        k2 = told(db, riften["Keerava"], riften["Talen-Jei"], c, k1)
        k3 = told(db, riften["Mjoll the Lioness"], riften["Keerava"], c, k2)
        firsthand(db, mid, riften["Grelka"], "death")
        alone = SU.element_support(db, mid, "death").support
        for holder, teller, know in ((riften["Talen-Jei"], riften["Grelka"], k1),
                                     (riften["Keerava"], riften["Talen-Jei"], k2),
                                     (riften["Mjoll the Lioness"], riften["Keerava"], k3)):
            ex = R.add_exhibit(db, mid, "I heard they died", GT, provenance="reported", acquisition="interview",
                               source_id=holder, told_by_id=teller, know_id=know, bearings=[("death", "supports")])
            assert tuple(db.execute("SELECT root_key, class FROM exhibit WHERE exhibit_id = ?", (ex,)).fetchone()) == \
                (f"npc:{riften['Grelka']}", "SECONDHAND_TESTIMONY")
        s = SU.element_support(db, mid, "death")
        assert s.support == pytest.approx(alone) and s.roots == [f"npc:{riften['Grelka']}"]


def test_t3_a_broken_chain_is_a_rumour_rooted_at_the_last_teller(store, riften):
    with store.transaction() as db:
        mid = murder_matter(db, riften)
        c = claim(db, riften["Maven Black-Briar"])
        k1 = told(db, riften["Keerava"], riften["Talen-Jei"], c, None)
        ex = R.add_exhibit(db, mid, "they say Maven had them killed", GT, provenance="reported",
                           acquisition="interview", source_id=riften["Keerava"], know_id=k1,
                           bearings=[("killer", "supports")])
        row = db.execute("SELECT class, root_key, root_known FROM exhibit WHERE exhibit_id = ?", (ex,)).fetchone()
        assert tuple(row) == ("RUMOR", f"npc:{riften['Talen-Jei']}", 0)
        assert SU.element_support(db, mid, "killer").support <= 0.1


def test_t4_document_contradicts_testimony(store, riften):
    with store.transaction() as db:
        m = R.open_matter(db, "theft", "Kolbeinn's alleged theft", GT, opened_from="official", jurisdiction="The Rift")
        RV.investigate(db, m.matter_id, riften["Mjoll the Lioness"], GT, check_authority=False)
        firsthand(db, m.matter_id, riften["Riften Guard"], "taking", text="He stole from the docks")
        R.add_exhibit(db, m.matter_id, "Harbour ledger: nothing missing that day", GT, provenance="record",
                      acquisition="official_request", source_desc="Riften harbour ledger", game_verified=True,
                      bearings=[("taking", "contradicts")])
        s = SU.element_support(db, m.matter_id, "taking")
        assert s.contradiction == pytest.approx(0.8) and s.status == SU.DISPUTED
        assert "taking" in SU.missing_elements(db, m.matter_id)


def test_t5_a_retraction_takes_the_statement_out_and_reopens_the_finding(store, riften):
    with store.transaction() as db:
        m = R.open_matter(db, "intimidation", "Threat to Indaryn", GT, opened_from="complaint",
                          suspects=[riften["Maven Black-Briar"]])
        RV.investigate(db, m.matter_id, riften["Mjoll the Lioness"], GT, check_authority=False)
        g = R.add_exhibit(db, m.matter_id, "She told me she'd burn the stall", GT, provenance="witnessed",
                          acquisition="interview", source_id=riften["Grelka"],
                          bearings=[("threat", "supports"), ("threatener", "supports"), ("coercive_aim", "supports"),
                                    ("victim", "supports")])
        R.add_exhibit(db, m.matter_id, "I think I heard her say it too", GT, provenance="witnessed",
                      acquisition="interview", source_id=riften["Snilf"], weight=0.4,
                      bearings=[("threat", "supports"), ("threatener", "supports"), ("coercive_aim", "supports"),
                                ("victim", "supports")])
        assert RV.review(db, m.matter_id, GT + 1) == "SUBSTANTIATED"
        with pytest.raises(ValueError):   # only the person who said it may take it back
            R.change_exhibit(db, g, "retracted", GT + 2, by_id=riften["Snilf"])
        R.change_exhibit(db, g, "retracted", GT + 2, by_id=riften["Grelka"], reason="I was not sure")
        assert R.get(db, m.matter_id).status == "UNDER_INVESTIGATION"
        assert SU.element_support(db, m.matter_id, "threat").support == pytest.approx(0.4)
        assert db.execute("SELECT COUNT(*) FROM exhibit WHERE exhibit_id = ?", (g,)).fetchone()[0] == 1   # kept


def test_t6_an_event_without_its_perpetrator(store, riften):
    with store.transaction() as db:
        mid = murder_matter(db, riften)
        R.add_exhibit(db, mid, "Guard house record: two dead at the docks", GT, provenance="record",
                      acquisition="official_request", source_desc="Riften guard house record", game_verified=True,
                      bearings=[("death", "supports")])
        assert SU.element_support(db, mid, "death").status == SU.ESTABLISHED
        assert SU.missing_elements(db, mid) == ["killer", "intent_to_kill", "unlawful"]


def test_t7_involvement_without_intent(store, riften):
    with store.transaction() as db:
        from livingworld.civic import ledger
        key = ledger.transfer(db, "npc:%d" % riften["Maven Black-Briar"], "npc:%d" % riften["Riften Guard"], 500,
                              "gift", GT)
        entry = db.execute("SELECT entry_id FROM ledger_entry WHERE transfer_key = ? AND amount > 0", (key,)).fetchone()[0]
        m = R.open_matter(db, "bribery", "Payment to a Riften guard", GT, opened_from="official",
                          suspects=[riften["Maven Black-Briar"]])
        RV.investigate(db, m.matter_id, riften["Mjoll the Lioness"], GT, check_authority=False)
        R.add_exhibit(db, m.matter_id, "500 gold from Maven to the guard", GT, provenance="document",
                      acquisition="seized", ledger_entry_id=entry,
                      bearings=[("payment", "supports"), ("payer_and_official", "supports"),
                                ("improper_purpose", "supports")])
        assert SU.element_support(db, m.matter_id, "payment").status == SU.SUPPORTED
        assert SU.element_support(db, m.matter_id, "payer_and_official").status == SU.SUPPORTED
        intent = SU.element_support(db, m.matter_id, "improper_purpose")
        assert intent.status == SU.UNSUPPORTED and intent.support < 0.5
        assert RV.review(db, m.matter_id, GT + 30) == "INSUFFICIENT_EVIDENCE"


def test_t7_intent_needs_words(store, riften):
    with store.transaction() as db:
        m = R.open_matter(db, "intimidation", "Price letter", GT, opened_from="complaint")
        # a firsthand account of what she was heard to say carries intent
        firsthand(db, m.matter_id, riften["Grelka"], "coercive_aim", text="She said raise the price or else")
        assert SU.element_support(db, m.matter_id, "coercive_aim").support == pytest.approx(0.6)
        # a physical object never does, however many
        m2 = R.open_matter(db, "intimidation", "A burnt stall", GT, opened_from="complaint")
        R.add_exhibit(db, m2.matter_id, "the charred stall", GT, provenance="object", acquisition="found",
                      source_desc="charred stall", game_verified=True, bearings=[("coercive_aim", "supports")])
        assert SU.element_support(db, m2.matter_id, "coercive_aim").support <= 0.1


def test_t8_private_knowledge_stays_private_until_said(store, riften):
    with store.transaction() as db:
        mid = murder_matter(db, riften)
        c = claim(db, riften["Maven Black-Briar"], "wrote a threatening note to Indaryn")
        witnessed(db, riften["Aerin"], c)
        assert R.exhibits(db, mid) == []      # what Aerin holds is not evidence anywhere
        from livingworld.evidence import prompts
        for who in ("Mjoll the Lioness", "Keerava"):
            text = " ".join(prompts.lines_for(db, riften[who], who, [riften[who]], GT))
            assert "note" not in text


def test_t9_closed_for_insufficient_evidence_and_stays_closed(store, riften):
    with store.transaction() as db:
        mid = murder_matter(db, riften)
        firsthand(db, mid, riften["Grelka"], "death")
        assert RV.review(db, mid, GT + 5) == "UNDER_INVESTIGATION"     # before the deadline, nothing concludes
        assert RV.review(db, mid, GT + 14) == "INSUFFICIENT_EVIDENCE"
        last = R.changes(db, mid)[-1]
        assert set(json.loads(last["review_json"])["missing"]) == {"killer", "intent_to_kill", "unlawful"}
        n = len(R.changes(db, mid))
        assert RV.review(db, mid, GT + 30) == "INSUFFICIENT_EVIDENCE" and len(R.changes(db, mid)) == n
        assert RV.catch_up(db, GT + 60) == []


def test_t10_new_evidence_reopens_but_repeats_do_not_and_only_twice(store, riften):
    with store.transaction() as db:
        mid = murder_matter(db, riften)
        firsthand(db, mid, riften["Grelka"], "death")
        firsthand(db, mid, riften["Grelka"], "killer", text="a man in dark clothes", weight=0.3)  # no name
        RV.review(db, mid, GT + 14)
        # Grelka again (same root): no reopening
        firsthand(db, mid, riften["Grelka"], "killer", gt=GT + 15, text="I told you, dark clothes", weight=0.3)
        assert R.get(db, mid).status == "INSUFFICIENT_EVIDENCE"
        # Thalia, a guard who was there, names the killer: a new root on a missing element
        firsthand(db, mid, riften["Thalia"], "killer", gt=GT + 16, text="It was one of ours, with a greatsword")
        assert R.get(db, mid).status == "UNDER_INVESTIGATION"
        RV.review(db, mid, GT + 40)
        firsthand(db, mid, riften["Snilf"], "unlawful", gt=GT + 41)
        assert R.get(db, mid).status == "UNDER_INVESTIGATION" and RV.reopen_count(db, mid) == 2
        RV.review(db, mid, GT + 80)
        firsthand(db, mid, riften["Talen-Jei"], "intent_to_kill", gt=GT + 81)
        assert R.get(db, mid).status == "INSUFFICIENT_EVIDENCE"   # a third reopening is refused


def test_t11_the_model_cannot_convict(store, riften):
    with store.transaction() as db:
        mid = murder_matter(db, riften)
        # a convinced NPC's "Maven is guilty" is at most an allegation, however often
        for _ in range(5):
            R.add_exhibit(db, mid, "Maven is guilty, everyone knows it", GT, provenance="inferred",
                          acquisition="interview", source_id=riften["Mjoll the Lioness"],
                          bearings=[(e, "supports") for e in ("death", "killer", "intent_to_kill", "unlawful")],
                          weight=1.0)
        assert all(s.support <= 0.2 for s in SU.all_support(db, mid))
        assert RV.review(db, mid, GT + 1) == "UNDER_INVESTIGATION"
        with pytest.raises(ValueError):
            RV.set_status(db, mid, "ESTABLISHED_BY_AUTHORITY", GT + 1, cause_ref="case:1")
        with pytest.raises(ValueError):
            RV.set_status(db, mid, "SUBSTANTIATED", GT + 1, cause_ref="x")


def test_t12_forgetting_keeps_the_evidence(store, riften):
    with store.transaction() as db:
        mid = murder_matter(db, riften)
        c = claim(db, riften["Maven Black-Briar"])
        k = witnessed(db, riften["Grelka"], c)
        R.add_exhibit(db, mid, "I saw them with a stranger", GT, provenance="witnessed", acquisition="interview",
                      source_id=riften["Grelka"], know_id=k, bearings=[("death", "supports")])
        before = SU.element_support(db, mid, "death").support
        db.execute("UPDATE knowledge SET superseded_by = know_id WHERE know_id = ?", (k,))
        assert SU.element_support(db, mid, "death").support == before
        assert R.exhibits(db, mid)[0].statement == "I saw them with a stranger"


def test_t13_loading_an_older_save_hides_later_evidence(store, riften):
    with store.transaction() as db:
        mid = murder_matter(db, riften)
        firsthand(db, mid, riften["Grelka"], "death", gt=GT + 2)
    from livingworld.store import timeline as TL
    with store.transaction() as db:
        assert len(R.exhibits(db, mid)) == 1
    assert TL.resolve_load(store, 9001, None, GT + 1, "save-before").branched
    with store.transaction() as db:
        assert R.exhibits(db, mid) == []
        assert R.get(db, mid).status == "UNDER_INVESTIGATION"


def test_t14_jurisdiction(store, riften):
    with store.transaction() as db:
        from livingworld.guard import store as S
        S.enlist(db, "whiterun_guard", riften["player"], "applied", GT - 10, rank_key="guardsman", status="active")
        m = R.open_matter(db, "intimidation", "Threat to Indaryn", GT, opened_from="player", jurisdiction="The Rift")
        assert not RV.has_authority(db, m, riften["player"])
        with pytest.raises(PermissionError):
            RV.investigate(db, m.matter_id, riften["player"], GT)
        R.add_party(db, m.matter_id, "official", GT, npc_id=riften["player"], interest_note="deputised by Jarl Laila")
        assert RV.investigate(db, m.matter_id, riften["player"], GT).status == "UNDER_INVESTIGATION"
        w = R.open_matter(db, "theft", "Market purse", GT, opened_from="incident", jurisdiction="Whiterun")
        assert RV.has_authority(db, w, riften["player"])


def test_t15_every_matter_ends(store, riften):
    rng = random.Random(7)
    people = [v for k, v in riften.items() if k != "player"]
    with store.transaction() as db:
        mids = []
        for i in range(500):
            m = R.open_matter(db, rng.choice(ST.offense_keys()), f"random {i}", GT, opened_from="admin")
            RV.investigate(db, m.matter_id, riften["Mjoll the Lioness"], GT, check_authority=False)
            mids.append(m.matter_id)
        gt = GT
        for step in range(200):
            gt += 0.5
            mid = rng.choice(mids)
            m = R.get(db, mid)
            el = rng.choice(m.offense.elements).key
            R.add_exhibit(db, mid, "something", gt, provenance=rng.choice(["witnessed", "reported", "inferred"]),
                          acquisition="interview", source_id=rng.choice(people),
                          bearings=[(el, rng.choice(["supports", "contradicts"]))])
            RV.catch_up(db, gt)
        limit = GT + 100 + 3 * (ST.standards()["budget_days"] + ST.standards()["extension_days"]) * 3
        while gt < limit:
            gt += 7
            RV.catch_up(db, gt)
        statuses = {R.get(db, mid).status for mid in mids}
        assert statuses <= {"SUBSTANTIATED", "INSUFFICIENT_EVIDENCE"}
        assert all(RV.reopen_count(db, mid) <= 2 for mid in mids)


def test_legal_statuses_only_through_set_status(store, riften):
    with store.transaction() as db:
        m = R.open_matter(db, "theft", "x", GT, opened_from="admin")
        RV.investigate(db, m.matter_id, riften["Mjoll the Lioness"], GT, check_authority=False)
        for who in ("Grelka", "Snilf"):
            R.add_exhibit(db, m.matter_id, "saw it all", GT, provenance="witnessed", acquisition="interview",
                          source_id=riften[who], bearings=[(e.key, "supports") for e in m.offense.elements])
        assert RV.review(db, m.matter_id, GT + 1) == "SUBSTANTIATED"
        with pytest.raises(ValueError):
            RV.set_status(db, m.matter_id, "FORMALLY_CHARGED", GT + 2, cause_ref="")
        RV.set_status(db, m.matter_id, "FORMALLY_CHARGED", GT + 2, cause_ref="case_step:1")
        RV.set_status(db, m.matter_id, "ESTABLISHED_BY_AUTHORITY", GT + 3, cause_ref="case_step:2")
        assert R.get(db, m.matter_id).status == "ESTABLISHED_BY_AUTHORITY"


def test_conflict_of_interest_lowers_weight_in_its_direction(store, riften):
    with store.transaction() as db:
        db.execute("INSERT INTO relationship (from_id, to_id, kinship, status, updated_gt) VALUES (?,?,?,?,0)",
                   (riften["Ingun Black-Briar"], riften["Maven Black-Briar"], "daughter", "friend"))
        m = R.open_matter(db, "intimidation", "x", GT, opened_from="complaint", suspects=[riften["Maven Black-Briar"]])
        R.add_exhibit(db, m.matter_id, "Mother never threatened anyone", GT, provenance="witnessed",
                      acquisition="interview", source_id=riften["Ingun Black-Briar"],
                      bearings=[("threat", "contradicts")])
        assert SU.element_support(db, m.matter_id, "threat").contradiction == pytest.approx(0.45)


def test_children_are_never_sources_or_parties(store, riften):
    with store.transaction() as db:
        kid = npc(db, "Runa Fair-Shield", child=1)
        m = R.open_matter(db, "theft", "x", GT, opened_from="admin")
        assert R.add_exhibit(db, m.matter_id, "saw it", GT, provenance="witnessed", acquisition="interview",
                             source_id=kid, bearings=[("taking", "supports")]) is None
        assert R.add_party(db, m.matter_id, "witness", GT, npc_id=kid) is None


def test_unverified_items_count_as_allegations(store, riften):
    with store.transaction() as db:
        m = R.open_matter(db, "complicity", "Black sacrament", GT, opened_from="player")
        R.add_exhibit(db, m.matter_id, "A letter signed by Maven asking for a killing", GT, provenance="document",
                      acquisition="found", source_desc="letter in the Black-Briar Manor basement",
                      acquired_by_id=riften["player"], bearings=[("shared_intent", "supports")])
        assert SU.element_support(db, m.matter_id, "shared_intent").support <= 0.2


def test_roots_documents_are_their_own_source(store, riften):
    with store.transaction() as db:
        r1 = roots.root_of(db, provenance="document", document_key="Maven's letter to Keerava")
        r2 = roots.root_of(db, provenance="document", document_key="maven's  letter to keerava")
        assert r1.key == r2.key and r1.known and not r1.is_witness
        assert roots.root_of(db, provenance="witnessed", source_id=riften["player"]).key == "player"
