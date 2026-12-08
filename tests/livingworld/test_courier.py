"""The courier and autonomous summons network (livingworld/courier), on a real in-memory database.

Rule tests: occasions, the senders' decisions, flood control, delivery, the player's answers, the meeting, save
reloads and the reuse of diplomacy invitations and intel reports. They cannot show the vanilla courier walking up
to the player, the Sealed Letter's message boxes, or how the sender voices the meeting: that is the in-game test
named in the design doc (https://claude.ai/artifact/2DCCBcZnpLRFFJEfFZXg5t).
"""
import json

import pytest

import livingworld.courier as K
from livingworld.courier import compose as CO, debug as DBG, decide as DC, delivery as D, model as M
from livingworld.courier import occasions as O, outcomes as OC, report as RP, service as S
from livingworld.courier import courier_debug_enabled, courier_enabled
from livingworld.diplomacy import figures as F
from livingworld.store.world_store import WorldStore

ULFRIC, GALMAR, JORLEIF, TULLIUS, BALGRUUF = "0x0001414D", "0x00014128", "0x00014135", "0x0001327E", "0x00013BBD"


@pytest.fixture
def store():
    return WorldStore(":memory:")


@pytest.fixture
def db(store):
    with store.transaction() as conn:
        yield conn


def npc(db, name, base, player=False, home=None):
    return db.execute("INSERT INTO npc (plugin, base_form_id, ref_form_id, display_name, is_player, home_location,"
                      " created_gt) VALUES ('Skyrim.esm', ?, ?, ?, ?, ?, 0)",
                      (base, "0x0" + base[-6:] if not player else None, name, int(player), home)).lastrowid


def rel(db, a, b, trust=0.0, affinity=0.0, respect=0.0, familiarity=0.0):
    db.execute("INSERT OR REPLACE INTO relationship (from_id, to_id, status, trust, affinity, respect, familiarity,"
               " updated_gt) VALUES (?,?,'acquaintance',?,?,?,?,0)", (a, b, trust, affinity, respect, familiarity))


def talk(db, a, b, gt, location="Windhelm"):
    conv = db.execute("INSERT INTO conversation (timeline_id, location, kind, started_gt) VALUES"
                      " ((SELECT timeline_id FROM timeline WHERE is_active = 1), ?, 'player', ?)", (location, gt)).lastrowid
    for n in (a, b):
        db.execute("INSERT INTO participant (conv_id, npc_id, joined_seq) VALUES (?,?,0)", (conv, n))
    return conv


def statement(db, speaker, kind, issue, summary, gt, audience="public", target=None, stance=None):
    if target and target != speaker:
        conv = talk(db, speaker, target, gt, "Solitude")
    else:
        conv = db.execute("INSERT INTO conversation (timeline_id, location, kind, started_gt) VALUES"
                          " ((SELECT timeline_id FROM timeline WHERE is_active = 1), 'Solitude', 'npc_npc', ?)",
                          (gt,)).lastrowid
        db.execute("INSERT INTO participant (conv_id, npc_id, joined_seq) VALUES (?,?,0)", (conv, speaker))
    utt = db.execute("INSERT INTO utterance (timeline_id, conv_id, seq, speaker_id, text, game_time) VALUES"
                     " ((SELECT timeline_id FROM timeline WHERE is_active = 1), ?, 1, ?, ?, ?)",
                     (conv, speaker, summary, gt)).lastrowid
    return db.execute("INSERT INTO dip_statement (timeline_id, conv_id, utt_id, speaker_id, subject_id, target_id, kind,"
                      " issue, stance, modality, audience, summary, game_time) VALUES"
                      " ((SELECT timeline_id FROM timeline WHERE is_active = 1),?,?,?,?,?,?,?,?, 'asserted', ?,?,?)",
                      (conv, utt, speaker, speaker, target, kind, issue, stance, audience, summary, gt)).lastrowid


@pytest.fixture
def w(db):
    ids = {"player": npc(db, "Zachary", "0x00000007", player=True),
           "ulfric": npc(db, "Ulfric Stormcloak", ULFRIC), "galmar": npc(db, "Galmar Stone-Fist", GALMAR),
           "jorleif": npc(db, "Jorleif", JORLEIF), "tullius": npc(db, "General Tullius", TULLIUS),
           "balgruuf": npc(db, "Balgruuf the Greater", BALGRUUF),
           "camilla": npc(db, "Camilla Valerius", "0x00013BAB", home="Riverwood")}
    for k in ("ulfric", "galmar", "jorleif", "tullius", "balgruuf"):
        F.seed(db, ids[k], 1)
    return ids


def trusted(db, w, who="ulfric", t=0.35, r=0.45, f=0.45):
    rel(db, w[who], w["player"], trust=t, affinity=0.2, respect=r, familiarity=f)
    talk(db, w[who], w["player"], 2.0)


def load_older_save(db, at):
    db.execute("UPDATE timeline SET is_active = 0")
    db.execute("INSERT INTO timeline (parent_id, branch_game_time, is_active) VALUES (1, ?, 1)", (at,))


def letters(db, sender=None):
    sql = "SELECT * FROM v_courier_message" + (" WHERE sender_id = ?" if sender else "") + " ORDER BY msg_id"
    return db.execute(sql, (sender,) if sender else ()).fetchall()


def ulfric_counsel(db, w, gt=10.0):
    """General Tullius proposes a ceasefire in public; Ulfric hears of it 1.5 days later."""
    trusted(db, w)
    statement(db, w["tullius"], "proposal", "ceasefire", "proposed a ceasefire until the Thalmor are dealt with", gt)
    DC.catch_up(db, gt)          # the first period looks back from here
    return DC.catch_up(db, gt + 2.0)


# ---- flags, data, schema ----

def test_flags(monkeypatch):
    monkeypatch.delenv(K.ENV, raising=False)
    monkeypatch.delenv(K.DEBUG_ENV, raising=False)
    assert not courier_enabled() and not courier_debug_enabled()
    monkeypatch.setenv(K.ENV, "1")
    assert courier_enabled() and courier_debug_enabled()
    monkeypatch.setenv(K.DEBUG_ENV, "0")
    assert not courier_debug_enabled()


def test_rules_validate():
    assert M.validate() == []
    assert set(M.rules()["categories"]) == set(M.CATEGORIES)


def test_migration_043(db):
    assert db.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] >= 43
    for t in ("courier_message", "courier_message_change", "courier_decision", "courier_tick"):
        assert M.table_exists(db, t)


def test_message_rows_are_append_only(db, w):
    DBG.run(db, "debug courier write counsel", w["ulfric"], 10.0)
    with pytest.raises(Exception):
        db.execute("UPDATE courier_message SET body = 'x'")
    with pytest.raises(Exception):
        db.execute("UPDATE courier_message_change SET state = 'met'")


def test_holds_and_travel():
    assert M.hold_of("Dragonsreach") == "Whiterun" and M.hold_of("Palace of the Kings") == "Eastmarch"
    assert M.hops("Whiterun", "Eastmarch") == 1 and M.hops("Haafingar", "The Rift") == 3
    assert M.hops(None, "Whiterun") == 1
    assert M.travel_days(4, "Eastmarch", "Eastmarch") < M.travel_days(1, "Eastmarch", "Eastmarch")
    assert M.travel_days(1, "Eastmarch", "The Reach") > M.travel_days(1, "Eastmarch", "Whiterun")


def test_profiles(db, w):
    u = M.profile(db, w["ulfric"])
    assert (u.figure, u.authority, u.seat, u.hold, u.counsel_style) == ("ulfric", "ruler", "the Palace of the Kings",
                                                                        "Eastmarch", "private")
    c = M.profile(db, w["camilla"])
    assert c.figure is None and c.hold == "Whiterun" and c.authority == "commoner"


def test_stages(db, w):
    p, u = w["player"], w["ulfric"]
    assert M.stage(db, u, p) == "subordinate"
    rel(db, u, p, trust=0.3, respect=0.3, familiarity=0.3)
    assert M.stage(db, u, p) == "associate"
    rel(db, u, p, trust=0.5, respect=0.45, familiarity=0.5)
    assert M.stage(db, u, p) == "confidant"
    rel(db, u, p, trust=0.7, respect=0.7, familiarity=0.7)
    assert M.stage(db, u, p) == "peer"


# ---- autonomous summons ----

def test_ulfric_seeks_counsel_on_tullius_ceasefire(db, w):
    ulfric_counsel(db, w)
    got = letters(db, w["ulfric"])
    assert len(got) == 1
    m = got[0]
    assert m["category"] in ("counsel", "private_meeting") and m["reason_kind"] == "political_move"
    assert m["meeting_place"] == "the Palace of the Kings" and m["response_required"] == 1
    assert "judgement" in m["private_note"] and m["private_note"] not in m["body"]
    assert "ceasefire" in m["subject"]
    assert m["ready_gt"] > m["created_gt"] and m["state"] == "queued"
    d = db.execute("SELECT * FROM v_courier_decision WHERE sender_id = ? AND outcome = 'sent'", (w["ulfric"],)).fetchone()
    f = json.loads(d["factors_json"])
    assert {"reason", "relationship_fit", "personality", "history", "jitter", "relationship"} <= set(f)


def test_confidant_ulfric_asks_in_private(db, w):
    trusted(db, w, t=0.55, r=0.5, f=0.55)
    statement(db, w["tullius"], "proposal", "ceasefire", "proposed a ceasefire", 10.0)
    DC.catch_up(db, 10.0)
    DC.catch_up(db, 12.0)
    m = letters(db, w["ulfric"])[0]
    assert m["category"] == "private_meeting"
    assert "will not put before my court" in m["body"]


def test_relationship_alone_is_no_reason(db, w):
    rel(db, w["ulfric"], w["player"], trust=0.9, affinity=0.3, respect=0.9, familiarity=0.9)
    talk(db, w["ulfric"], w["player"], 9.5)
    DC.catch_up(db, 10.0)
    DC.catch_up(db, 20.0)
    assert letters(db, w["ulfric"]) == []


def test_stranger_is_not_asked_for_counsel(db, w):
    rel(db, w["ulfric"], w["player"], trust=0.0, respect=0.12, familiarity=0.2)
    talk(db, w["ulfric"], w["player"], 2.0)
    statement(db, w["tullius"], "proposal", "ceasefire", "proposed a ceasefire", 10.0)
    DC.catch_up(db, 10.0)
    DC.catch_up(db, 12.0)
    for m in letters(db, w["ulfric"]):
        assert m["category"] not in ("counsel", "private_meeting")
    dec = db.execute("SELECT * FROM v_courier_decision WHERE sender_id = ?", (w["ulfric"],)).fetchone()
    assert dec is not None and "counsel" in json.dumps(json.loads(dec["factors_json"]))


def test_unmet_figure_does_not_write(db, w):
    statement(db, w["tullius"], "proposal", "ceasefire", "proposed a ceasefire", 10.0)
    DC.catch_up(db, 10.0)
    DC.catch_up(db, 13.0)
    assert letters(db, w["ulfric"]) == [] and letters(db, w["galmar"]) == []


def test_news_takes_time_to_travel(db, w):
    trusted(db, w)
    statement(db, w["tullius"], "proposal", "ceasefire", "proposed a ceasefire", 10.0)
    DC.catch_up(db, 10.0)
    DC.catch_up(db, 11.0)
    assert letters(db, w["ulfric"]) == []      # Solitude's news reaches Windhelm after 1.5 days
    DC.catch_up(db, 11.75)
    assert len(letters(db, w["ulfric"])) == 1


def _ignored_history(db, sender, player, n, gt=1.0):
    for i in range(n):
        occ = O.Occasion(sender, "scenario", f"old:{i}", ("counsel",), "an old matter", "old", gt + i * 0.01,
                         topic_key=f"old:{i}")
        msg = DC.write(db, occ, "counsel", 2, player, gt + i * 0.01, ready_now=True)
        M.change(db, msg, "dispatched", gt + 0.1)
        M.change(db, msg, "delivered", gt + 0.2)
        M.change(db, msg, "ignored", gt + 0.3)


def test_proud_sender_stops_asking_after_silence_patient_one_does_not(db, w):
    p = w["player"]
    trusted(db, w, "ulfric")
    trusted(db, w, "jorleif")
    _ignored_history(db, w["ulfric"], p, 2)
    _ignored_history(db, w["jorleif"], p, 2)
    statement(db, w["tullius"], "proposal", "ceasefire", "proposed a ceasefire", 10.0)
    DC.catch_up(db, 10.0)
    DC.catch_up(db, 12.0)
    u = db.execute("SELECT * FROM v_courier_decision WHERE sender_id = ? AND reason_kind = 'political_move'",
                   (w["ulfric"],)).fetchone()
    assert u["outcome"] == "held" and "unanswered" in json.loads(u["factors_json"])["why"]
    j = db.execute("SELECT * FROM v_courier_decision WHERE sender_id = ? AND reason_kind = 'political_move'",
                   (w["jorleif"],)).fetchone()
    assert j["outcome"] == "sent"


def test_answered_counsel_builds_reliance(db, w):
    p, u = w["player"], w["ulfric"]
    for i in range(3):
        occ = O.Occasion(u, "scenario", f"r:{i}", ("counsel",), "a matter", "x", 1.0 + i, topic_key=f"r:{i}")
        msg = DC.write(db, occ, "counsel", 2, p, 1.0 + i, ready_now=True)
        M.change(db, msg, "delivered", 1.1 + i)
        M.change(db, msg, "replied", 1.2 + i, "agree")
    rec = M.record(db, u, p)
    assert rec.counsel_answered == 3 and rec.reliance > 0.15
    occ = O.Occasion(u, "political_move", "x", ("counsel",), "s", "n", 9.0)
    rel_ = {"trust": 0.3, "respect": 0.4, "familiarity": 0.4, "affinity": 0.1}
    with_record, _ = DC.score(occ, "counsel", rel_, "associate", M.profile(db, u), rec)
    without, _ = DC.score(occ, "counsel", rel_, "associate", M.profile(db, u), M.Record())
    assert with_record > without


def test_duty_keeps_dispatches_coming(db, w):
    prof = M.profile(db, w["galmar"])
    occ = O.Occasion(w["galmar"], "territory", "t", ("military_dispatch",), "s", "n", 9.0)
    bad = M.Record(sent=3, ignored=3)
    s_dispatch, _ = DC.score(occ, "military_dispatch", {"familiarity": 0.3}, "subordinate", prof, bad)
    s_counsel, _ = DC.score(occ, "counsel", {"trust": 0.3, "respect": 0.3, "familiarity": 0.3}, "associate", prof, bad)
    assert s_dispatch > s_counsel


def test_old_friend_writes_without_the_player_doing_anything(db, w):
    p, c = w["player"], w["camilla"]
    rel(db, c, p, trust=0.4, affinity=0.5, respect=0.3, familiarity=0.5)
    talk(db, c, p, 1.0, "Riverwood")
    DC.catch_up(db, 20.0)
    DC.catch_up(db, 23.0)
    got = letters(db, c)
    assert len(got) == 1 and got[0]["category"] == "personal" and got[0]["reason_kind"] == "absence"
    assert "too long" in got[0]["body"]


def test_quiet_commitment(db, w):
    p, g = w["player"], w["galmar"]
    rel(db, g, p, trust=0.3, respect=0.3, familiarity=0.3, affinity=0.1)
    talk(db, g, p, 2.0)
    db.execute("INSERT INTO commitment (timeline_id, npc_id, leader_id, mission, objective, created_gt) VALUES"
               " (1, ?, ?, 'the Dunstad Grove scouting', 'find the Legion camp', 2.0)", (g, p))
    DC.catch_up(db, 5.0)
    DC.catch_up(db, 8.0)
    got = letters(db, g)
    assert len(got) == 1 and got[0]["category"] == "military_dispatch" and "Dunstad" in got[0]["subject"]


def test_thalmor_take_a_camp(db, w):
    trusted(db, w)
    db.execute("INSERT INTO world_event (timeline_id, type, location, payload_json, source, game_time) VALUES"
               " (1, 'territory.occupied', 'Whiterun', ?, 'game', 10.0)",
               (json.dumps({"location_key": "halted_stream", "location_name": "Halted Stream Camp",
                            "owner_before": "bandit", "owner_after": "thalmor"}),))
    DC.catch_up(db, 10.0)
    DC.catch_up(db, 12.0)
    got = letters(db, w["ulfric"])
    assert len(got) == 1 and got[0]["category"] == "military_dispatch" and got[0]["urgency"] == 3
    assert "Halted Stream" in got[0]["subject"]


def test_wardens_camp_falls_critical(db, w):
    p, c = w["player"], w["camilla"]
    rel(db, c, p, trust=0.3, affinity=0.3, familiarity=0.3)
    eid = db.execute("INSERT INTO world_event (timeline_id, type, location, payload_json, source, game_time) VALUES"
                     " (1, 'territory.occupied', 'Whiterun', ?, 'game', 10.1)",
                     (json.dumps({"location_key": "valtheim", "location_name": "Valtheim Towers",
                                  "owner_before": "wardens", "owner_after": "thalmor"}),)).lastrowid
    db.execute("INSERT INTO event_witness (event_id, npc_id, how) VALUES (?,?,'saw')", (eid, c))
    DC.catch_up(db, 10.0)
    DC.catch_up(db, 10.5)
    got = letters(db, c)
    assert len(got) == 1 and got[0]["urgency"] == 4 and got[0]["category"] == "emergency"


def test_court_warning_summons(db, w):
    p, b = w["player"], w["balgruuf"]
    rel(db, b, p, trust=0.2, respect=0.2, familiarity=0.3)
    db.execute("INSERT INTO world_event (timeline_id, type, location, payload_json, source, game_time) VALUES"
               " (1, 'gov.warning', 'Dragonsreach', '{}', 'sim', 10.1)")
    DC.catch_up(db, 10.0)
    DC.catch_up(db, 10.5)
    got = letters(db, b)
    assert len(got) == 1 and got[0]["category"] == "royal_summons" and got[0]["meeting_place"] == "Dragonsreach"


# ---- disagreement ----

def test_ulfric_challenges_advice_he_never_accepted(db, w):
    p, u = w["player"], w["ulfric"]
    trusted(db, w)
    statement(db, p, "proposal", "ceasefire", "urged a ceasefire with the Empire", 5.0, audience="private",
              target=u, stance=0.8)
    statement(db, w["tullius"], "position", "ceasefire", "said the Legion will not stand down", 10.0)
    DC.catch_up(db, 10.0)
    DC.catch_up(db, 12.0)
    got = [m for m in letters(db, u) if m["reason_kind"].startswith("advice")]
    assert len(got) == 1 and got[0]["reason_kind"] == "advice_challenge"
    assert "not persuaded" in got[0]["body"] and "Challenge" in got[0]["private_note"]


def test_written_disagreement_keeps_respect(db, w):
    p, u = w["player"], w["ulfric"]
    occ = O.Occasion(u, "scenario", "k", ("counsel",), "the ceasefire", "n", 10.0)
    msg = DC.write(db, occ, "counsel", 2, p, 10.0, ready_now=True)
    M.change(db, msg, "delivered", 10.1)
    before = M.relation(db, u, p)["respect"]
    OC.answer(db, msg, "reply", "disagree", 10.2)
    assert M.relation(db, u, p)["respect"] > before
    assert M.message(db, msg)["state"] == "replied"
    assert any("disagreeing" in r[0] for r in db.execute("SELECT content FROM memory WHERE owner_id = ?", (u,)))


# ---- flood control and duplicates ----

def test_reworking_periods_never_duplicates(db, w):
    ulfric_counsel(db, w)
    n = len(letters(db))
    DC.catch_up(db, 12.0)
    DC.catch_up(db, 12.0)
    assert len(letters(db)) == n
    assert db.execute("SELECT COUNT(*) FROM courier_tick").fetchone()[0] == len(
        {r[0] for r in db.execute("SELECT period_gt FROM courier_tick")})


def test_same_topic_suppressed(db, w):
    ulfric_counsel(db, w)
    statement(db, w["tullius"], "position", "ceasefire", "repeated the ceasefire offer", 12.5)
    DC.catch_up(db, 15.0)
    assert len(letters(db, w["ulfric"])) == 1
    d = db.execute("SELECT * FROM v_courier_decision WHERE sender_id = ? AND outcome IN ('cooldown','suppressed')",
                   (w["ulfric"],)).fetchone()
    assert d is not None


def test_overall_gap_between_routine_letters(db, w):
    p = w["player"]
    for who in ("camilla", "jorleif"):
        rel(db, w[who], p, trust=0.4, affinity=0.5, respect=0.3, familiarity=0.5)
        talk(db, w[who], p, 1.0)
    DC.catch_up(db, 20.0)
    DC.catch_up(db, 23.0)
    sent = letters(db)
    assert len(sent) == 1
    held = db.execute("SELECT * FROM v_courier_decision WHERE outcome = 'cooldown'").fetchall()
    assert len(held) == 1


def test_critical_skips_the_overall_limits(db, w):
    p = w["player"]
    for i in range(3):
        occ = O.Occasion(w["jorleif"], "scenario", f"w{i}", ("political",), "s", "n", 9.0 + i * 0.01, topic_key=f"t{i}")
        DC.write(db, occ, "political", 2, p, 9.0 + i * 0.01)
    test_wardens_camp_falls_critical(db, w)


# ---- delivery ----

def test_full_delivery_cycle_through_the_service(db, w):
    p = w["player"]
    ulfric_counsel(db, w)
    m = letters(db, w["ulfric"])[0]
    r = S.handle(db, {K.KEY_OP: "poll"}, m["ready_gt"] - 0.01)
    assert r[K.KEY_IDS] == []                                     # still on the road
    r = S.handle(db, {K.KEY_OP: "poll", K.KEY_LOCATION: "Whiterun"}, m["ready_gt"] + 0.01)
    assert r[K.KEY_IDS] == [m["msg_id"]] and r[K.KEY_READY_SENDERS] == ["Ulfric Stormcloak"]
    S.handle(db, {K.KEY_OP: "dispatched", K.KEY_IDS: r[K.KEY_IDS]}, m["ready_gt"] + 0.01)
    assert S.handle(db, {K.KEY_OP: "poll"}, m["ready_gt"] + 0.02)[K.KEY_IDS] == []   # not offered twice
    r = S.handle(db, {K.KEY_OP: "received"}, m["ready_gt"] + 0.3)
    assert "Ulfric Stormcloak" in r[K.KEY_NOTICE] and r[K.KEY_UNREAD] == 1 and r[K.KEY_POPUP] == ""
    r = S.handle(db, {K.KEY_OP: "read"}, m["ready_gt"] + 0.4)
    assert r[K.KEY_IDS] == [m["msg_id"]] and r[K.KEY_NEEDS] == [1] and "Ulfric" in r[K.KEY_TEXTS][0]
    assert m["private_note"] not in r[K.KEY_TEXTS][0]
    r = S.handle(db, {K.KEY_OP: "answer", K.KEY_ID: m["msg_id"], K.KEY_RESPONSE: "accept"}, m["ready_gt"] + 0.5)
    assert "you will come" in r[K.KEY_NOTICE]
    assert r[K.KEY_SUMMONS_NAMES] == ["Ulfric Stormcloak"] and r[K.KEY_SUMMONS_PLACES] == ["the Palace of the Kings"]
    assert r[K.KEY_SUMMONS_FORMS][0] == int(ULFRIC, 16)
    lines = S.conversation_start(db, [w["ulfric"], p], m["ready_gt"] + 1.5)
    assert M.message(db, m["msg_id"])["state"] == "met"
    assert any(m["private_note"] in line for line in lines[w["ulfric"]])
    assert S.handle(db, {K.KEY_OP: "poll"}, m["ready_gt"] + 1.6)[K.KEY_SUMMONS_NAMES] == []


def test_multiple_pending_letters_ride_together(db, w):
    p = w["player"]
    for i, who in enumerate(("ulfric", "jorleif", "camilla")):
        occ = O.Occasion(w[who], "scenario", f"m{i}", ("political",), f"matter {i}", "n", 10.0, topic_key=f"m{i}",
                         urgency=1 + i)
        DC.write(db, occ, "political", 1 + i, p, 10.0, ready_now=True)
    r = S.handle(db, {K.KEY_OP: "poll"}, 10.01)
    assert len(r[K.KEY_IDS]) == 3 and r[K.KEY_READY_URGENCY] == [3, 2, 1]
    S.handle(db, {K.KEY_OP: "dispatched", K.KEY_IDS: r[K.KEY_IDS]}, 10.01)
    r = S.handle(db, {K.KEY_OP: "received"}, 10.2)
    assert "3 letters" in r[K.KEY_NOTICE]
    assert {m["state"] for m in letters(db)} == {"delivered"}


def test_critical_letter_pops_up(db, w):
    occ = O.Occasion(w["camilla"], "scenario", "c", ("emergency",), "the fall of Valtheim Towers", "n", 10.0)
    msg = DC.write(db, occ, "emergency", 4, w["player"], 10.0, ready_now=True)
    D.dispatched(db, [msg], 10.01)
    _got, notice, popup = D.received(db, 10.05)
    assert "urgent dispatch" in notice and "CRITICAL" in popup and "Valtheim" in popup


def test_courier_failure_retries_then_loses(db, w):
    occ = O.Occasion(w["camilla"], "scenario", "f", ("personal",), "s", "n", 10.0)
    msg = DC.write(db, occ, "personal", 1, w["player"], 10.0, ready_now=True)
    D.dispatched(db, [msg], 10.0)
    D.dispatched(db, [], 15.0, retry=True)
    assert M.message(db, msg)["state"] == "dispatched" and "failed" in M.states_of(db, msg)
    D.dispatched(db, [], 20.0, retry=True)
    D.dispatched(db, [], 25.0, retry=True)
    assert M.message(db, msg)["state"] == "lost"


def test_undelivered_letter_expires(db, w):
    occ = O.Occasion(w["camilla"], "scenario", "e", ("personal",), "s", "n", 10.0)
    msg = DC.write(db, occ, "personal", 1, w["player"], 10.0)
    D.sweep(db, M.message(db, msg)["expires_gt"] + 0.01)
    assert M.message(db, msg)["state"] == "expired"
    assert db.execute("SELECT COUNT(*) FROM relationship_change WHERE from_id = ?", (w["camilla"],)).fetchone()[0] == 0


def test_unanswered_letter_is_ignored_and_remembered(db, w):
    p, u = w["player"], w["ulfric"]
    occ = O.Occasion(u, "scenario", "i", ("counsel",), "the ceasefire", "n", 10.0)
    msg = DC.write(db, occ, "counsel", 2, p, 10.0, ready_now=True)
    D.dispatched(db, [msg], 10.0)
    D.received(db, 10.1)
    trust = M.relation(db, u, p)["trust"]
    D.sweep(db, M.message(db, msg)["expires_gt"] + 0.01)
    assert M.message(db, msg)["state"] == "ignored"
    assert M.relation(db, u, p)["trust"] < trust
    assert M.record(db, u, p).ignored == 1
    assert any("no answer" in r[0] for r in db.execute("SELECT content FROM memory WHERE owner_id = ?", (u,)))
    assert any("never answered" in line for line in OC.prompt_lines(db, u, p, M.message(db, msg)["expires_gt"] + 1))


def test_decline_and_later(db, w):
    p, u, c = w["player"], w["ulfric"], w["camilla"]
    m1 = DC.write(db, O.Occasion(u, "scenario", "a", ("counsel",), "s", "n", 10.0), "counsel", 2, p, 10.0, ready_now=True)
    m2 = DC.write(db, O.Occasion(c, "scenario", "b", ("personal",), "s", "n", 10.0), "personal", 1, p, 10.0, ready_now=True)
    D.dispatched(db, [m1, m2], 10.0)
    D.received(db, 10.1)
    respect = M.relation(db, u, p)["respect"]
    OC.answer(db, m1, "decline", None, 10.2)
    assert M.message(db, m1)["state"] == "declined" and M.relation(db, u, p)["respect"] < respect
    OC.answer(db, m2, "later", None, 10.2)
    m = M.message(db, m2)
    assert m["state"] == "deferred" and OC.deadline(m) > m["expires_gt"]
    assert OC.answer(db, m1, "accept", None, 10.3) == "That letter has already been answered."
    D.sweep(db, OC.deadline(m) + 0.01)
    assert M.message(db, m2)["state"] == "missed"


def test_set_aside_keeps_the_letter_open(db, w):
    p = w["player"]
    msg = DC.write(db, O.Occasion(w["ulfric"], "scenario", "a", ("counsel",), "s", "n", 10.0), "counsel", 2, p, 10.0,
                   ready_now=True)
    D.dispatched(db, [msg], 10.0)
    D.received(db, 10.1)
    assert OC.answer(db, msg, "aside", None, 10.2) == "You set the letter aside."
    assert M.message(db, msg)["state"] == "read"
    assert [x[0] for x in D.read(db, p, 10.3)] == [msg]    # still waiting for an answer


def test_coming_without_answering_counts(db, w):
    p, u = w["player"], w["ulfric"]
    msg = DC.write(db, O.Occasion(u, "scenario", "a", ("counsel",), "s", "Ulfric's reason", 10.0), "counsel", 2, p,
                   10.0, ready_now=True)
    D.dispatched(db, [msg], 10.0)
    D.received(db, 10.1)
    lines = S.conversation_start(db, [u], 11.0)
    assert M.message(db, msg)["state"] == "met" and "Ulfric's reason" in lines[u][0]


# ---- save reloads ----

def test_save_reload_rolls_back_and_regenerates_once(db, w):
    ulfric_counsel(db, w)
    m = letters(db, w["ulfric"])[0]
    created = m["created_gt"]
    load_older_save(db, created - 0.5)
    assert letters(db, w["ulfric"]) == []
    DC.catch_up(db, created + 0.5)
    again = letters(db, w["ulfric"])
    assert len(again) == 1 and again[0]["reason_key"] == m["reason_key"] and again[0]["category"] == m["category"]
    DC.catch_up(db, created + 1.0)
    assert len(letters(db, w["ulfric"])) == 1


def test_reload_restores_letter_in_flight(db, w):
    occ = O.Occasion(w["camilla"], "scenario", "r", ("personal",), "s", "n", 10.0)
    msg = DC.write(db, occ, "personal", 1, w["player"], 10.0, ready_now=True)
    D.dispatched(db, [msg], 10.1)
    D.received(db, 10.5)
    load_older_save(db, 10.3)
    assert M.message(db, msg)["state"] == "dispatched"      # the save's satchel still holds it


# ---- reuse of existing records ----

def test_invitation_goes_by_courier_and_is_answered(db, w):
    from livingworld.diplomacy import meetings
    p, u = w["player"], w["ulfric"]
    rel(db, u, p, trust=0.1, familiarity=0.2)
    mt = meetings.propose(db, 1, "Dragonsreach", u, 10.0, None, "talks on a ceasefire")
    inv = meetings.invite(db, 1, mt, p, u, None, 10.0, delivered=False)
    assert inv["status"] == "pending"
    DC.catch_up(db, 10.0)
    DC.catch_up(db, 10.5)
    m = letters(db, u)[0]
    assert m["category"] == "diplomatic_invitation" and m["meeting_place"] == "Dragonsreach"
    D.dispatched(db, [m["msg_id"]], m["ready_gt"])
    D.received(db, m["ready_gt"] + 0.1)
    assert meetings.invitation(db, mt["meeting_id"], p)["status"] == "delivered"
    OC.answer(db, m["msg_id"], "accept", None, m["ready_gt"] + 0.2)
    assert meetings.invitation(db, mt["meeting_id"], p)["status"] == "accepted"


def test_report_goes_by_courier_once(db, w):
    p, c = w["player"], w["camilla"]
    rel(db, c, p, trust=0.2, affinity=0.2, familiarity=0.3)
    rid = db.execute("INSERT INTO report (timeline_id, net_key, author_id, author_seat, recipient_id, period_start,"
                     " period_end, text, created_gt) VALUES (1, 'riften', ?, 'civilian', ?, 9.0, 10.0, ?, 10.0)",
                     (c, p, "Maven's men moved crates out of the warehouse at night.")).lastrowid
    DC.catch_up(db, 10.0)
    DC.catch_up(db, 11.5)
    m = letters(db, c)[0]
    assert m["category"] == "warning" and "crates" in m["body"] and m["link_kind"] == "report"
    D.dispatched(db, [m["msg_id"]], m["ready_gt"])
    D.received(db, m["ready_gt"] + 0.1)
    assert db.execute("SELECT 1 FROM v_report_delivery WHERE report_id = ?", (rid,)).fetchone()
    from livingworld.intel import reports
    assert reports.undelivered(db, c, p) == []        # the author will not hand it over again in person


# ---- presentation, debug, report ----

def test_letter_voice_and_header(db, w):
    u = M.profile(db, w["ulfric"])
    text = CO.body("royal_summons", "scenario", "the war", "the Palace of the Kings", "subordinate", u, "Zachary")
    assert text.startswith("To Zachary,") and "summoned" in text
    assert CO.header(4, "emergency", "Irileth").startswith("CRITICAL")
    assert CO.header(1, "personal", "Camilla") == "A letter from Camilla."


def test_debug_commands(db, w):
    assert DBG.parse("debug courier write royal") == ("write", "royal")
    assert DBG.parse("Debug courier") == ("status", "")
    assert "waiting for a courier" in DBG.run(db, "debug courier write royal", w["balgruuf"], 10.0)
    assert letters(db, w["balgruuf"])[0]["category"] == "royal_summons"
    assert "royal_summons" in DBG.run(db, "debug courier status", w["balgruuf"], 10.0)
    assert "period" in DBG.run(db, "debug courier tick", w["balgruuf"], 10.5)
    assert DBG.run(db, "hello there", w["balgruuf"], 10.0) is None


def test_report_cli_lines(db, w):
    ulfric_counsel(db, w)
    out = "\n".join(RP.lines(db))
    assert "Ulfric Stormcloak" in out and "private reason" in out and "sent as" in out


def test_service_without_player_or_bad_op(db):
    assert S.handle(db, {K.KEY_OP: "poll"}, 10.0)[K.KEY_IDS] == []
    assert S.handle(db, {K.KEY_OP: "explode"}, 10.0)[K.KEY_NOTICE] == ""


def test_children_never_write(db, w, monkeypatch):
    from livingworld.courier import model
    monkeypatch.setattr(model, "is_child", lambda db_, n: n == w["camilla"])
    assert not M.may_write(db, w["camilla"])
    p = w["player"]
    rel(db, w["camilla"], p, trust=0.4, affinity=0.5, familiarity=0.5)
    talk(db, w["camilla"], p, 1.0)
    DC.catch_up(db, 20.0)
    DC.catch_up(db, 23.0)
    assert letters(db, w["camilla"]) == []


def test_owed_report_goes_even_from_a_cold_author(db, w):
    p, c = w["player"], w["camilla"]
    rel(db, c, p, trust=-0.2, affinity=-0.1, familiarity=0.05)
    db.execute("INSERT INTO report (timeline_id, net_key, author_id, author_seat, recipient_id, period_start,"
               " period_end, text, created_gt) VALUES (1, 'riften', ?, 'civilian', ?, 9.0, 10.0, 'Nothing to report.',"
               " 10.0)", (c, p))
    DC.catch_up(db, 10.0)
    DC.catch_up(db, 11.5)
    assert len(letters(db, c)) == 1


def test_catch_up_is_fast_with_many_people(db, w):
    import time
    p = w["player"]
    for i in range(300):
        n = npc(db, f"Townsperson {i}", f"0x00F1{i:04X}")
        rel(db, n, p, trust=0.1, affinity=0.4 if i % 3 == 0 else 0.1, respect=0.1, familiarity=0.4)
        talk(db, n, p, 1.0 + (i % 20) * 0.5)
    started = time.perf_counter()
    DC.catch_up(db, 0.5)
    r = DC.catch_up(db, 14.5)
    took = time.perf_counter() - started
    assert r.periods == 56 and took < 5.0


# ---- the request from the game (integration) ----

def _lw(tmp_path, monkeypatch, on=True):
    from livingworld.integration import LivingWorld
    monkeypatch.setattr(LivingWorld, "start_workers", False)
    monkeypatch.setenv(K.ENV, "1" if on else "0")
    return LivingWorld(str(tmp_path), enabled=True)


def test_request_off(tmp_path, monkeypatch):
    from src.http.communication_constants import communication_constants as comm_consts
    reply = _lw(tmp_path, monkeypatch, on=False).courier_request({K.KEY_OP: "poll", K.KEY_WORLD_ID: "Zachary1"})
    assert reply[comm_consts.KEY_REPLYTYPE] == K.REPLY and reply[K.KEY_IDS] == []


def test_request_on(tmp_path, monkeypatch):
    from src.http.communication_constants import communication_constants as comm_consts
    lw = _lw(tmp_path, monkeypatch)
    reply = lw.courier_request({K.KEY_OP: "poll", K.KEY_WORLD_ID: "Zachary1", K.KEY_GAME_DAYS: 12.5,
                                K.KEY_LOCATION: "Whiterun"})
    assert reply[comm_consts.KEY_REPLYTYPE] == K.REPLY and reply[K.KEY_OP] == "poll"
    assert reply[K.KEY_SUMMONS_NAMES] == [] and lw.errors == 0
