"""Dragonsreach governance (livingworld/governance): the Steward's Desk, milestone G1 of the audit doc
(https://claude.ai/artifact/YNSq5kUpAXTqjBHXD2NsLo).

Rule tests on a real in-memory database. They cannot show the voice side (how Proventus words a petition in game) or
the Court Ledger book: those need the in-game test named in the doc."""
import json

import pytest

from livingworld.governance import core, data as D, debug as GD, decisions as DC, invariants as INV
from livingworld.governance import ledger_book as LB, petitions as P, post as POST, prompts as PR
from livingworld.governance import reports as RP, review as RV, scenarios as S, tick as TK, treasury as T
from livingworld.governance import words as W
from livingworld.governance import governance_debug_enabled, governance_enabled
from livingworld.law import offices
from livingworld.store.world_store import WorldStore

START = 10.0


@pytest.fixture
def store():
    return WorldStore(":memory:")


@pytest.fixture
def db(store):
    with store.transaction() as conn:
        yield conn


@pytest.fixture
def ids(db):
    w = S.world(db)
    TK.catch_up(db, START + 0.5)
    return w


@pytest.fixture
def clerk(db, ids):
    POST.appoint(db, ids["player"], START + 0.5)
    return ids


def raise_kind(db, kind, gt=START + 0.6, key=None):
    return P.raise_petition(db, kind, gt, dict(GD._FAKE.get(kind, {})), key or f"test:{kind}:{gt}")


def load_older_save(db, at):
    db.execute("UPDATE timeline SET is_active = 0")
    db.execute("INSERT INTO timeline (parent_id, branch_game_time, is_active) VALUES (1, ?, 1)", (at,))


# ---- flags, data, schema ----

def test_flags(monkeypatch):
    monkeypatch.delenv("MANTELLA_LW_GOVERNANCE", raising=False)
    monkeypatch.delenv("MANTELLA_LW_GOVERNANCE_DEBUG", raising=False)
    assert not governance_enabled() and not governance_debug_enabled()
    monkeypatch.setenv("MANTELLA_LW_GOVERNANCE", "1")
    assert governance_enabled()


def test_data_validates():
    assert D.validate() == []
    assert D.hold() == "Whiterun"
    assert set(D.officials()) >= {"steward", "jarl", "commander"}
    for kind in D.petition_kinds():
        assert D.kind(kind)["options"], kind


def test_offices_validate_with_clerk():
    assert offices.validate() == []
    data = json.load(open(offices.__file__.replace("offices.py", "data/offices.json"), encoding="utf-8"))
    assert "court_clerk" in json.dumps(data)


def test_migration_040(db):
    assert db.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] >= 40
    for t in ("petition", "petition_change", "gov_decision", "consequence", "consequence_change", "gov_ledger_tag",
              "assignment", "assignment_change", "gov_tick", "admin_standing", "gov_notice", "gov_notice_shown"):
        assert db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (t,)).fetchone(), t


def test_decisions_are_append_only(db, clerk):
    p = raise_kind(db, "works")
    ok, _ = DC.player_decides(db, p, "delay", START + 0.7)
    assert ok
    with pytest.raises(Exception):
        db.execute("UPDATE gov_decision SET option_key = 'fund'")
    with pytest.raises(Exception):
        db.execute("DELETE FROM gov_decision")


# ---- the treasury ----

def test_treasury_opens_once(db, ids):
    opening = int(D.treasury()["opening"])
    assert T.balance(db) == opening
    assert not T.ensure_open(db, START + 3)
    assert T.balance(db) == opening


def test_weekly_lines_once(db, ids):
    before = T.balance(db)
    TK.catch_up(db, START + 15.5)
    after = T.balance(db)
    assert after != before
    TK.catch_up(db, START + 15.5)
    assert T.balance(db) == after
    assert INV.check(db) == []


# ---- the post ----

def test_appointment(db, ids):
    assert POST.post(db, ids["player"]).status == "none"
    assert POST.eligible_for_offer(db, ids["player"])
    p = POST.appoint(db, ids["player"], START + 0.5)
    assert p.active and p.limit == int(D.authority()["base_limit"])
    assert offices.holder(db, "Whiterun", "court_clerk") is not None
    assert POST.appoint(db, ids["player"], START + 0.6).active   # twice is harmless


def test_not_eligible_when_jarl_cold(store):
    with store.transaction() as db:
        w = S.world(db, jarl_regard=0.0)
        assert not POST.eligible_for_offer(db, w["player"])


# ---- petitions ----

def test_petition_dedupe(db, clerk):
    assert raise_kind(db, "works", key="same") is not None
    assert raise_kind(db, "works", key="same") is None


def test_camp_raises_farm_relief(store):
    with store.transaction() as db:
        S.world(db, camp="halted_stream_camp")
        TK.catch_up(db, START + 3.5)
        kinds = [p.kind for p in P.waiting(db)]
        assert "farm_relief" in kinds


def test_weekly_cap(db, ids):
    for i in range(10):
        db.execute("INSERT INTO world_event (type, location, payload_json, source, game_time) VALUES"
                   " ('theft', 'Whiterun', ?, 'game', ?)", (json.dumps({"owner": f"Merchant {i}"}), START + 1))
    TK.catch_up(db, START + 6.5)
    created = db.execute("SELECT COUNT(*) FROM v_petition").fetchone()[0]
    assert created <= int(D.authority()["petitions_per_week"]) * 2


# ---- authority and decisions ----

def test_authority_within_and_over_limit(db, clerk):
    p = raise_kind(db, "works")
    assert DC.authorise(db, p, "half", clerk["player"]).allowed
    assert DC.authorise(db, p, "fund", clerk["player"]).category == "C"   # 250 > 200
    p2 = raise_kind(db, "unrest")
    a = DC.authorise(db, p2, "hear", clerk["player"])   # 400 > 200
    assert not a.allowed and a.category == "C"


def test_own_company_needs_jarl(db, clerk):
    p = raise_kind(db, "wardens_expense")
    a = DC.authorise(db, p, "grant", clerk["player"])
    assert not a.allowed and a.category == "C"


def test_no_post_no_decision(db, ids):
    p = raise_kind(db, "works")
    ok, why = DC.player_decides(db, p, "fund", START + 0.7)
    assert not ok and "post" in why


def test_decide_spends_and_is_consistent(db, clerk):
    before = T.balance(db)
    p = raise_kind(db, "works")
    ok, _ = DC.player_decides(db, p, "half", START + 0.7)
    assert ok
    assert T.balance(db) == before - 120
    assert P.get(db, p.petition_id).state == "decided"
    ok2, _ = DC.player_decides(db, P.get(db, p.petition_id), "half", START + 0.8)
    assert not ok2
    assert T.balance(db) == before - 120
    assert INV.check(db) == []


def test_levy_brings_money_in(db, clerk):
    before = T.balance(db)
    p = raise_kind(db, "wage_dispute")
    ok, _ = DC.player_decides(db, p, "levy", START + 0.7)
    assert ok and T.balance(db) == before + 500


def test_consequences_apply_once(db, clerk):
    p = raise_kind(db, "merchant_complaint")
    assert DC.player_decides(db, p, "compensate", START + 0.7)[0]
    n = db.execute("SELECT COUNT(*) FROM v_consequence WHERE state = 'applied'").fetchone()[0]
    assert n >= 1
    assert DC.apply_due(db, START + 5) == 0
    assert db.execute("SELECT COUNT(*) FROM v_consequence WHERE state = 'applied'").fetchone()[0] == n
    news = db.execute("SELECT COUNT(*) FROM v_visible_event WHERE type = 'gov.news'").fetchone()[0]
    assert news >= 1


def test_refer_then_jarl_rules(db, clerk):
    p = raise_kind(db, "unrest")
    ok, _ = DC.refer(db, p, "hear", START + 0.7)
    assert ok and P.get(db, p.petition_id).state == "referred"
    TK.catch_up(db, START + 2.5)
    d = DC.decision_of(db, p.petition_id)
    assert d is not None and d["role"] == "jarl"
    assert P.get(db, p.petition_id).state == "decided"
    assert INV.check(db) == []


def test_lapse_steward_default_and_penalty(db, clerk):
    steward = core.official_id(db, "steward")
    before = core.regard(db, steward, clerk["player"])
    p = raise_kind(db, "works")
    TK.catch_up(db, p.expires_gt + 1.5)
    d = DC.decision_of(db, p.petition_id)
    assert d is not None and d["role"] == "steward" and d["option_key"] == p.default
    assert core.regard(db, steward, clerk["player"]) < before


def test_assignment_finishes(db, clerk):
    p = raise_kind(db, "more_guards")
    ok, _ = DC.player_decides(db, p, "grant", START + 0.7)
    assert ok
    assert DC.open_assignments(db)
    TK.catch_up(db, START + 5.5)
    assert not DC.open_assignments(db)
    assert db.execute("SELECT COUNT(*) FROM v_assignment WHERE state IN ('done','failed')").fetchone()[0] == 1


# ---- weekly review ----

def test_absent_clerk_warned_then_suspended():
    r = S.play("absent", days=28)
    assert r["warned"] == 1 and r["post"] == "suspended" and r["problems"] == []


def test_careful_clerk_trusted_with_more():
    r = S.play("careful", days=28)
    assert r["post"] == "active" and r["limit"] == int(D.authority()["raised_limit"]) and r["problems"] == []


def test_miser_not_commended_forever():
    r = S.play("miser", days=56)
    assert r["limit"] == int(D.authority()["base_limit"]) and r["problems"] == []


def test_reckless_drains_treasury():
    r = S.play("reckless", days=56)
    assert r["treasury"] < 2000 and r["problems"] == []
    assert r["decided"].get("jarl", 0) > 0


def test_no_clerk_world_runs():
    r = S.play("no_clerk", days=28)
    assert r["post"] == "none" and set(r["decided"]) <= {"steward"} and r["problems"] == []


def test_review_once_per_week(db, clerk):
    TK.catch_up(db, START + 15.5)
    weeks = [r[0] for r in db.execute("SELECT week FROM v_admin_standing")]
    assert weeks and len(weeks) == len(set(weeks))
    assert RV.weekly(db, clerk["player"], weeks[-1], START + 15) is None


def test_restore_after_suspension(db, clerk):
    POST.set_status(db, clerk["player"], "suspended", START + 1, "test")
    jarl = core.official_id(db, "jarl")
    core.feel(db, jarl, clerk["player"], {"trust": 0.3, "affinity": 0.3, "respect": 0.3}, "test", START + 1)
    TK.catch_up(db, START + 30.5)
    assert POST.post(db, clerk["player"]).status == "active"


# ---- save and load, crash ----

def test_older_save_branches(store):
    with store.transaction() as db:
        w = S.world(db)
        TK.catch_up(db, START + 0.5)
        POST.appoint(db, w["player"], START + 0.5)
        p = raise_kind(db, "works", gt=START + 1)
        assert DC.player_decides(db, p, "half", START + 2)[0]
        spent = T.balance(db)
        TK.catch_up(db, START + 9.5)
    with store.transaction() as db:
        load_older_save(db, START + 1.5)
        assert P.get(db, p.petition_id).state == "open"     # the decision came after the save
        assert T.balance(db) == spent + 120
        TK.catch_up(db, START + 9.5)
        assert INV.check(db) == []


def test_crash_resume(store):
    with store.transaction() as db:
        S.world(db)
        TK.catch_up(db, START + 0.5)
    with pytest.raises(RuntimeError):
        with store.transaction() as db:
            TK.catch_up(db, START + 5.5)
            raise RuntimeError("crash mid catch-up")
    with store.transaction() as db:
        assert TK.last_day(db) == pytest.approx(START)
        r = TK.catch_up(db, START + 5.5)
        assert len(r.days) == 5
        assert TK.catch_up(db, START + 5.5).days == []
        assert INV.check(db) == []


def test_long_absence_capped(db, ids):
    r = TK.catch_up(db, START + 200.5)
    assert len(r.days) <= TK.MAX_DAYS and r.skipped > 0


# ---- words at the desk ----

def present(db):
    return {core.official_id(db, "steward"): "steward"}


def test_accept_post_by_words(db, ids):
    desk = W.Desk()
    notes = desk.player_said(db, "I accept the post of clerk", present(db), START + 0.6)
    assert notes and desk.question is not None and desk.question.kind == "accept"
    assert desk.take_notices()
    desk.player_said(db, "Yes.", present(db), START + 0.61)
    assert POST.post(db, ids["player"]).active and desk.appointed


def test_decide_by_words_needs_yes(db, clerk):
    p = raise_kind(db, "works")
    desk = W.Desk()
    desk.player_said(db, f"I decide petition {p.petition_id}, patch it", present(db), START + 0.7)
    assert desk.question is not None and desk.question.kind == "decide"
    assert P.get(db, p.petition_id).state == "open"
    out = desk.player_said(db, "yes", present(db), START + 0.71)
    assert out and out[0].startswith("Recorded")
    assert P.get(db, p.petition_id).state == "decided"


def test_no_cancels(db, clerk):
    p = raise_kind(db, "works")
    desk = W.Desk()
    desk.player_said(db, f"I decide petition {p.petition_id}, patch it", present(db), START + 0.7)
    desk.player_said(db, "no", present(db), START + 0.71)
    assert desk.question is None and P.get(db, p.petition_id).state == "open"


def test_over_limit_offers_referral(db, clerk):
    p = raise_kind(db, "unrest")
    desk = W.Desk()
    notes = desk.player_said(db, f"Decide petition {p.petition_id}: hear them", present(db), START + 0.7)
    assert desk.question is not None and desk.question.kind == "refer"
    assert any("cannot decide" in n for n in notes)


def test_treasury_and_list(db, clerk):
    raise_kind(db, "works")
    desk = W.Desk()
    notes = desk.player_said(db, "How is the treasury?", present(db), START + 0.7)
    assert any(str(T.balance(db)) in n for n in notes)
    notes = desk.player_said(db, "What petitions are waiting?", present(db), START + 0.7)
    assert any("Petition" in n for n in notes)


def test_no_official_no_desk(db, clerk):
    raise_kind(db, "works")
    assert W.Desk().player_said(db, "What petitions are waiting?", {}, START + 0.7) == []


# ---- prompts, reports, ledger book, debug ----

def test_prompts_for_steward(db, clerk):
    raise_kind(db, "works")
    steward = core.official_id(db, "steward")
    lines = PR.lines(db, steward, "Proventus Avenicci", clerk["player"], "Zachary", START + 0.8)
    assert lines and len(lines) <= 8


def test_reports_written_and_delivered_once(db, clerk):
    TK.catch_up(db, START + 15.5)
    steward = core.official_id(db, "steward")
    first = RP.deliver(db, steward, clerk["player"], START + 16)
    assert first
    assert RP.deliver(db, steward, clerk["player"], START + 16.1) == []


def test_ledger_pages(db, clerk):
    raise_kind(db, "works")
    TK.catch_up(db, START + 8.5)
    pages = LB.pages(db, START + 8.5)
    assert pages and all(len(x) < 800 for x in pages)
    assert LB.pages(db, START + 8.5, "treasury")
    assert LB.waiting_for_player(db) >= 0


def test_debug_commands(db, ids):
    assert GD.parse("debug court status")[0] == "status"
    assert GD.parse("hello") is None
    assert "post" in GD.run(db, "debug court appoint", ids["player"], START + 0.6)
    assert "Petition" in GD.run(db, "debug court petition works", ids["player"], START + 0.6)
    assert GD.run(db, "debug court check", ids["player"], START + 0.6) == "ledger and records consistent"
    assert "worked" in GD.run(db, "debug court week", ids["player"], START + 0.6)


def test_all_scenarios_clean():
    for name in S.SCENARIOS:
        assert S.play(name, days=21)["problems"] == [], name


# ---- the ledger request (outside a conversation) ----

def _lw(tmp_path, monkeypatch, on=True):
    from livingworld.integration import LivingWorld
    monkeypatch.setattr(LivingWorld, "start_workers", False)
    monkeypatch.setenv("MANTELLA_LW_GOVERNANCE", "1" if on else "0")
    return LivingWorld(str(tmp_path), enabled=True)


def test_ledger_request_off(tmp_path, monkeypatch):
    from livingworld import governance as G
    reply = _lw(tmp_path, monkeypatch, on=False).governance_ledger({G.KEY_WORLD_ID: "Zachary1"})
    assert reply[G.KEY_PAGES] == ["The ledger's pages are blank."]


def test_ledger_request_on(tmp_path, monkeypatch):
    from livingworld import governance as G
    from src.http.communication_constants import communication_constants as comm_consts
    lw = _lw(tmp_path, monkeypatch)
    reply = lw.governance_ledger({G.KEY_WORLD_ID: "Zachary1", G.KEY_GAME_DAYS: 12.5, G.KEY_SECTION: "treasury"})
    assert reply[comm_consts.KEY_REPLYTYPE] == G.REPLY_LEDGER
    assert reply[G.KEY_PAGES] and isinstance(reply[G.KEY_PAGES][0], str)
    assert lw.errors == 0


def test_start_keys(tmp_path, monkeypatch):
    from livingworld import governance as G
    lw = _lw(tmp_path, monkeypatch)
    assert lw._governance_start_keys() == {}          # no world open yet: nothing sent
    off = _lw(tmp_path, monkeypatch, on=False)
    assert off._governance_start_keys() == {}
    lw.store = WorldStore(":memory:")
    with lw.store.transaction() as db:
        w = S.world(db)
        TK.catch_up(db, START + 0.5)
        POST.appoint(db, w["player"], START + 0.5)
        raise_kind(db, "works")
    keys = lw._governance_start_keys()
    assert keys[G.KEY_POST] == "active" and keys[G.KEY_POST_WAITING] >= 1   # ours plus the fortnight's repairs
