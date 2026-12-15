"""The Whiterun Crisis (livingworld/crisis), Milestone 1: embassy seed, faction stances, phases, Thalmor moves,
captives and the recovery guarantee, prompt isolation, save reloads, test commands, the recovery scan.

Rule tests on a real in-memory database. They cannot show the game side (envoys, camp, wagons, prisoners in the
world): that is Milestone 2 onward, with its own in-game checklist."""
import sqlite3

import pytest

from livingworld.crisis import crisis_debug_enabled, crisis_enabled, config
from livingworld.crisis import debug as CD
from livingworld.crisis import detention as D
from livingworld.crisis import director as DIR
from livingworld.crisis import prompts as P
from livingworld.crisis import recover as REC
from livingworld.crisis import seed as SEED
from livingworld.crisis import store as S
from livingworld.store.world_store import WorldStore

BASES = {"ulfric": "0x0001414D", "galmar": "0x00014128", "elenwen": "0x00013269", "tullius": "0x0001327E",
         "balgruuf": "0x00013BBD", "irileth": "0x00013BB8"}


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
                      (base, None if player else "0x0" + base[-6:], name, int(player), home)).lastrowid


def kin(db, a, b, kinship="spouse"):
    db.execute("INSERT OR REPLACE INTO relationship (from_id, to_id, kinship, status, updated_gt) VALUES (?,?,?,?,0)",
               (a, b, kinship, "spouse" if kinship == "spouse" else "acquaintance"))


def load_older_save(db, at):
    db.execute("UPDATE timeline SET is_active = 0")
    db.execute("INSERT INTO timeline (parent_id, branch_game_time, is_active) VALUES (1, ?, 1)", (at,))


@pytest.fixture
def w(db):
    out = {"player": npc(db, "Zachary Lex", "0x00000007", player=True)}
    for key in ("ulfric", "elenwen", "balgruuf", "irileth", "tullius"):
        out[key] = npc(db, {"ulfric": "Ulfric Stormcloak", "elenwen": "Elenwen", "balgruuf": "Balgruuf the Greater",
                            "irileth": "Irileth", "tullius": "General Tullius"}[key], BASES[key])
    out["ysolda"] = npc(db, "Ysolda", "0x00013BAB", home="Whiterun")
    out["mikael"] = npc(db, "Mikael", "0x00013BAC", home="Whiterun")
    out["lydia"] = npc(db, "Lydia", "0x000A2C8E", home="Whiterun")
    kin(db, out["mikael"], out["ysolda"], "spouse")
    return out


def seeded(db, at=10.0):
    return SEED.apply(db, config.load_seed(), at)


def memories(db, npc_id):
    return [r[0] for r in db.execute("SELECT content FROM memory WHERE owner_id = ? ORDER BY mem_id", (npc_id,))]


# ---- switches, config, migration ----

def test_off_by_default(monkeypatch):
    monkeypatch.delenv("MANTELLA_LW_CRISIS", raising=False)
    assert not crisis_enabled() and not crisis_debug_enabled()
    monkeypatch.setenv("MANTELLA_LW_CRISIS", "1")
    assert crisis_enabled() and crisis_debug_enabled()
    monkeypatch.setenv("MANTELLA_LW_CRISIS_DEBUG", "0")
    assert not crisis_debug_enabled()


def test_migration_045_and_config(db):
    assert 45 in {r[0] for r in db.execute("SELECT version FROM schema_version")}
    for t in ("faction_stance_change", "crisis_change", "crisis_move", "detainee", "detainee_change"):
        assert db.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (t,)).fetchone()
    cfg = config.cfg()
    assert set(cfg["effects"]) >= {"embassy_ceasefire", "negotiate", "refuse", "detain_elenwen", "agreement"}


def test_dormant_until_seeded(db, w):
    assert S.state(db).phase == "dormant"
    assert DIR.catch_up(db, 30.0) == []
    assert S.moves(db) == []


# ---- the embassy ----

def test_seed_writes_one_event_private_memories_and_spreadable_claim(db, w):
    report = seeded(db)
    ev = SEED.embassy_event(db)
    assert ev is not None and ev["source"] == "admin" and "Thalmor Embassy" in ev["location"]
    assert any("ceasefire" in m for m in memories(db, w["ulfric"]))
    assert any("insult and the restraint" in m for m in memories(db, w["elenwen"]))
    assert memories(db, w["ysolda"]) == [] and memories(db, w["balgruuf"]) == []      # not there, not known
    holders = {r[0] for r in db.execute("SELECT holder_id FROM knowledge WHERE claim_id IS NOT NULL")}
    assert holders == {w["ulfric"], w["elenwen"]}                                      # only the people who were there
    st = S.state(db)
    assert st.phase == "diplomatic" and st.pressure == pytest.approx(0.3)
    th = S.stance(db, "thalmor", "player")
    assert th["respect"] > 0.25 and th["grievance"] >= 0.3
    assert any("galmar: not met yet" in line for line in report)


def test_seed_is_idempotent_and_dated(db, w):
    seed = config.load_seed()
    seed["at"] = 4.5
    SEED.apply(db, seed, 20.0)
    again = SEED.apply(db, seed, 20.0)
    assert "already recorded" in again[0]
    assert len(S.events(db, "embassy")) == 1 and SEED.embassy_event(db)["game_time"] == 4.5


def test_private_intent_only_for_those_told(db, w):
    seeded(db)
    ulfric = P.lines(db, w["ulfric"], "Ulfric Stormcloak", "Zachary Lex", 11.0)
    tullius = P.lines(db, w["tullius"], "General Tullius", "Zachary Lex", 11.0)
    assert any("Dragonsreach" in l and "private" in l for l in ulfric)
    assert not any("Dragonsreach" in l for l in tullius)


def test_pending_witness_gets_memory_when_first_met(db, w):
    seeded(db)
    galmar = npc(db, "Galmar Stone-Fist", "0x00014128")
    assert SEED.attach_pending(db, galmar, 12.0)
    assert any("finished the job" in m for m in memories(db, galmar))
    assert not SEED.attach_pending(db, galmar, 12.0)            # once
    assert not SEED.attach_pending(db, w["ysolda"], 12.0)        # never someone who was not there


# ---- escalation: never hostile by time alone, diplomacy always open ----

def test_time_alone_never_brings_soldiers_or_war(db, w):
    seeded(db)
    for day in range(11, 120, 7):
        DIR.catch_up(db, float(day))
    assert S.state(db).phase == "diplomatic"
    kinds = {m["kind"] for m in S.moves(db)}
    assert "envoy" in kinds and "offer_talks" in kinds
    assert not kinds & {"encampment", "assault", "capture"}


def test_refusals_bring_a_camp_then_threats_and_detention_bring_hostilities(db, w):
    seeded(db, at=10.0)
    DIR.catch_up(db, 13.0)
    DIR.record(db, "refuse", 13.0)
    DIR.record(db, "threaten", 13.5)
    DIR.record(db, "refuse", 14.0)               # the second demand refused too
    DIR.catch_up(db, 16.0)
    assert S.state(db).phase == "presence"
    assert any(m["kind"] == "encampment" for m in S.moves(db))
    CD.run(db, "debug crisis detain elenwen", None, 16.5)
    assert D.of_npc(db, w["elenwen"]).captor == "whiterun"
    DIR.catch_up(db, 21.0)
    st = S.state(db)
    assert st.phase == "hostilities"
    kinds = [m["kind"] for m in S.moves(db)]
    assert "offer_talks" in kinds[kinds.index("encampment"):]    # talks still offered after the camp


def test_reported_fighting_is_hostilities_and_agreement_settles_from_any_phase(db, w):
    seeded(db)
    DIR.record(db, "thalmor_killed", 11.0)
    assert S.state(db).phase == "hostilities"
    DIR.record(db, "agreement", 12.0)
    assert S.state(db).phase == "settled"
    DIR.catch_up(db, 14.0)
    assert any(m["kind"] == "withdraw" for m in S.moves(db))


def test_low_pressure_steps_back(db, w):
    seeded(db)
    S.set_state(db, "presence", 0.5, "admin", "test", 11.0)
    DIR.record(db, "agreement", 11.0)            # settles
    assert S.state(db).phase == "settled"
    S.set_state(db, "presence", 0.32, "admin", "test", 12.0)
    DIR.catch_up(db, 20.0)
    assert S.state(db).phase == "diplomatic"


def test_negotiation_cools_and_records_who_did_what(db, w):
    seeded(db)
    p0 = S.state(db).pressure
    DIR.record(db, "negotiate", 11.0, witnesses=[w["balgruuf"]], location="Dragonsreach")
    assert S.state(db).pressure < p0
    assert S.stance(db, "thalmor", "player")["trust"] > config.cfg()["stances"]["thalmor>player"]["trust"]
    assert db.execute("SELECT 1 FROM knowledge WHERE holder_id = ? AND claim_id IS NOT NULL", (w["balgruuf"],)).fetchone()
    assert DIR.record(db, "negotiate", 11.0, game_key="k1") is not None
    assert DIR.record(db, "negotiate", 11.0, game_key="k1") is None          # a repeated game record counts once


def test_assault_needs_the_commander_to_like_the_odds(db, w):
    seeded(db)
    choice = DIR.assault_choice(db)
    assert choice.action not in ("engage", "ambush", "detain")    # six Thalmor against Whiterun's walls: no
    S.set_state(db, "hostilities", 0.95, "admin", "test", 11.0)
    DIR.catch_up(db, 13.0)
    kinds = {m["kind"] for m in S.moves(db)}
    assert "assault" not in kinds and "reconnaissance" in kinds


# ---- captives and the guarantee ----

def test_civilian_capture_original_identity_family_notices(db, w):
    seeded(db)
    did = D.capture(db, w["ysolda"], "civilian", "thalmor", 12.0, location_key="thalmor_camp_whiterun",
                    taken_at="the Whiterun plains", occupation="merchant", home="Whiterun")
    d = D.get(db, did)
    assert d.npc_id == w["ysolda"] and d.status == "held" and "rescue" in d.routes and "negotiate" in d.routes
    assert db.execute("SELECT COUNT(*) FROM npc WHERE display_name = 'Ysolda'").fetchone()[0] == 1
    mikael = P.lines(db, w["mikael"], "Mikael", "Zachary Lex", 13.0)
    assert any("Ysolda has gone missing" in l for l in mikael)
    assert any("prisoner of the Thalmor" in l for l in P.lines(db, w["ysolda"], "Ysolda", "Zachary Lex", 13.0))
    assert not P.lines(db, w["lydia"], "Lydia", "Zachary Lex", 13.0)        # nothing for people not involved
    assert D.capture(db, w["ysolda"], "civilian", "thalmor", 12.5) is None   # never held twice


def test_nobody_is_ever_held_without_a_way_back(db, w):
    seeded(db)
    for who in ("ysolda", "lydia"):
        did = D.capture(db, w[who], "companion" if who == "lydia" else "civilian", "thalmor", 12.0)
        assert D.get(db, did).status == "missing" and D.get(db, did).routes
    for _ in range(4):
        for d in D.all_(db, held_only=True):
            D.rescue_failed(db, d.detainee_id, 13.0)
    for d in D.all_(db, held_only=True):
        assert d.routes and d.location_key is not None
    with pytest.raises(D.NoRoute):
        S.set_state(db, "ended", 0.0, "admin", "test", 14.0)
        db.execute("UPDATE detainee SET kind = 'civilian'")
        orig = D.routes_for
        try:
            D.routes_for = lambda *a, **k: []
            D.transfer(db, D.all_(db, held_only=True)[0].detainee_id, "northwatch_keep", 14.0)
        finally:
            D.routes_for = orig


def test_failed_rescue_moves_prisoner_and_keeps_the_way_open(db, w):
    seeded(db)
    did = D.capture(db, w["ysolda"], "civilian", "thalmor", 12.0, location_key="thalmor_camp_whiterun")
    assert D.rescue_failed(db, did, 13.0) == "northwatch_keep"
    d = D.get(db, did)
    assert d.status == "in_transit" and d.failed_rescues == 1 and d.guards == 4 and "rescue" in d.routes
    assert D.rescue_failed(db, did, 14.0) == "northwatch_keep"   # last stop: kept, better guarded
    assert D.get(db, did).guards == 5
    assert D.free(db, did, "rescued", 15.0)                       # a later attempt still works


def test_companion_capture_is_never_permanent(db, w, monkeypatch):
    seeded(db)
    monkeypatch.setenv("MANTELLA_LW_CRISIS_COMPANION_CAPTURE", "0")
    assert D.capture(db, w["lydia"], "companion", "thalmor", 12.0) is None    # switched off
    monkeypatch.delenv("MANTELLA_LW_CRISIS_COMPANION_CAPTURE")
    did = D.capture(db, w["lydia"], "companion", "thalmor", 12.0, location_key="thalmor_camp_whiterun",
                    follower={"following": True, "nff": False})
    d = D.get(db, did)
    assert "wait_release" in d.routes and d.release_by_gt == pytest.approx(22.0) and d.follower["following"]
    D.rescue_failed(db, did, 13.0)
    assert D.get(db, did).release_by_gt == pytest.approx(18.0)               # sooner after a failed rescue
    DIR.catch_up(db, 18.5)
    assert D.get(db, did).status == "released"
    assert D.of_npc(db, w["lydia"]) is None


def test_rescue_is_remembered_and_the_rescued_recognise_the_player(db, w):
    seeded(db)
    did = D.capture(db, w["ysolda"], "civilian", "thalmor", 12.0, location_key="thalmor_camp_whiterun")
    D.free(db, did, "rescued", 14.0)
    assert any("Zachary Lex got me out" in m for m in memories(db, w["ysolda"]))
    r = db.execute("SELECT trust, affinity, familiarity FROM v_relationship WHERE from_id = ? AND to_id = ?",
                   (w["ysolda"], w["player"])).fetchone()
    assert r["trust"] > 0.1 and r["familiarity"] > 0.2
    assert any("free again" in l for l in P.lines(db, w["mikael"], "Mikael", "Zachary Lex", 14.5))
    assert D.home(db, did, 15.0) and D.get(db, did).status == "home"
    assert S.stance(db, "whiterun", "player")["regard"] > config.cfg()["stances"]["whiterun>player"]["regard"]


def test_a_lead_reaches_a_believable_source(db, w):
    seeded(db)
    did = D.capture(db, w["ysolda"], "civilian", "thalmor", 12.0, location_key="thalmor_camp_whiterun")
    assert D.leads(db, did) == []
    DIR.catch_up(db, 13.0)
    assert D.leads(db, did) == []                       # not straight away
    DIR.catch_up(db, 15.0)
    assert D.leads(db, did) == [w["irileth"]]
    assert any("held at the Thalmor camp" in l for l in P.lines(db, w["irileth"], "Irileth", "Zachary Lex", 15.0))


def test_children_and_player_are_never_taken(db, w):
    child = npc(db, "Lars Battle-Born", "0x00013BB3")
    db.execute("UPDATE npc SET is_child = 1 WHERE npc_id = ?", (child,))
    seeded(db)
    assert D.capture(db, child, "civilian", "thalmor", 12.0) is None
    assert D.capture(db, w["player"], "civilian", "thalmor", 12.0) is None


def test_exchange_route_when_both_sides_hold_someone(db, w):
    seeded(db)
    D.capture(db, w["elenwen"], "envoy", "whiterun", 12.0, location_key="dragonsreach_dungeon")
    did = D.capture(db, w["ysolda"], "civilian", "thalmor", 12.5, location_key="thalmor_camp_whiterun")
    assert "exchange" in D.get(db, did).routes
    S.set_state(db, "presence", 0.6, "admin", "test", 13.0)
    DIR.catch_up(db, 15.0)
    assert any(m["kind"] == "exchange_offer" for m in S.moves(db))


# ---- who knows what ----

def test_faction_lines_only_for_their_own_side(db, w):
    seeded(db)
    el = P.lines(db, w["elenwen"], "Elenwen", "Zachary Lex", 11.0)
    bal = P.lines(db, w["balgruuf"], "Balgruuf the Greater", "Zachary Lex", 11.0)
    assert any("The Thalmor's line on Zachary Lex" in l for l in el)
    assert any("Where things stand" in l for l in el)
    assert any("Whiterun's line on Zachary Lex" in l for l in bal)
    assert not any("Where things stand" in l for l in bal)          # Whiterun has not seen the Thalmor yet
    assert not any("Thalmor towards" in l for l in bal)
    S.set_state(db, "presence", 0.5, "admin", "camp", 12.0)
    assert any("camped outside Whiterun" in l for l in P.lines(db, w["balgruuf"], "Balgruuf", "Zachary Lex", 12.0))


def test_lines_are_capped(db, w):
    seeded(db)
    D.capture(db, w["elenwen"], "envoy", "whiterun", 12.0, location_key="dragonsreach_dungeon")
    out = P.lines(db, w["elenwen"], "Elenwen", "Zachary Lex", 13.0)
    assert len(out) <= P.MAX_LINES and sum(map(len, out)) <= P.MAX_CHARS + 200


# ---- save reloads ----

def test_loading_an_older_save_rolls_the_crisis_back(db, w):
    seeded(db, at=10.0)
    DIR.record(db, "refuse", 12.0)
    D.capture(db, w["ysolda"], "civilian", "thalmor", 13.0, location_key="thalmor_camp_whiterun")
    load_older_save(db, 11.0)
    st = S.state(db)
    assert st.phase == "diplomatic" and st.pressure == pytest.approx(0.3)
    assert D.of_npc(db, w["ysolda"]) is None
    assert S.stance(db, "thalmor", "player")["regard"] == pytest.approx(-0.2)
    load_older_save(db, 9.0)
    assert S.state(db).phase == "dormant" and SEED.embassy_event(db) is None
    assert SEED.apply(db, config.load_seed(), 9.5)                  # the branch can be seeded again


# ---- test commands ----

def test_debug_commands(db, w):
    assert CD.run(db, "debug crisis status", None, 10.0).startswith("crisis dormant")
    assert "diplomatic" in CD.run(db, "debug crisis seed day 8", None, 10.0)
    assert "refuse" in CD.run(db, "debug crisis refuse", None, 11.0)
    assert "taken" in CD.run(db, "debug crisis capture Ysolda at camp", None, 12.0)
    assert "moved to northwatch_keep" in CD.run(db, "debug crisis fail ysolda", None, 12.5)
    assert "done" in CD.run(db, "debug crisis rescue Ysolda", None, 13.0)
    assert "cautious_commander" in CD.run(db, "debug crisis odds cautious_commander", None, 13.0)
    assert CD.run(db, "debug guard status", None, 13.0) is None
    assert CD.parse("Debug crisis status.") == "debug crisis status"
    assert CD.parse("debug crisis banana") is None


def test_debug_line_is_recognised_as_a_command():
    from livingworld.dialogue import debug_lines
    assert debug_lines.is_debug("debug crisis status")


# ---- recovering the embassy from the playthrough ----

def test_recover_scan_finds_the_embassy(tmp_path, w, db, store):
    conv = db.execute("INSERT INTO conversation (location, kind, started_gt) VALUES ('Thalmor Embassy', 'player', 61.2)").lastrowid
    db.execute("INSERT INTO participant (conv_id, npc_id) VALUES (?,?)", (conv, w["elenwen"]))
    db.execute("INSERT INTO participant (conv_id, npc_id) VALUES (?,?)", (conv, w["player"]))
    db.execute("INSERT INTO utterance (conv_id, seq, speaker_id, text, game_time) VALUES (?,1,?,?,61.3)",
               (conv, w["player"], "Everyone stand down! Ceasefire! Elenwen, we talk."))
    db.execute("COMMIT")
    path = tmp_path / "World.sqlite"
    out = sqlite3.connect(path)
    store._conn.backup(out)
    out.close()
    db.execute("BEGIN")
    folder = tmp_path / "conv" / "Elenwen - 013269"
    folder.mkdir(parents=True)
    (folder / "Elenwen_summary_1.txt").write_text("[Day 62, evening]\nThe Dragonborn stood in my embassy and called a ceasefire.\n")
    text = REC.report(str(path), str(tmp_path / "conv"))
    assert "Conversations held at the embassy: 1" in text
    assert "elenwen yes" in text and "galmar no" in text
    assert "Suggested --at for the seed: 61.2" in text
    assert "Mantella summaries that mention it: 1" in text


def test_seed_cli_dry_run_leaves_the_world_alone(tmp_path, w, db, store, capsys):
    db.execute("COMMIT")
    path = tmp_path / "World.sqlite"
    out = sqlite3.connect(path)
    store._conn.backup(out)
    out.close()
    db.execute("BEGIN")
    assert SEED.main(["--world", str(path)]) == 0
    assert "dry run" in capsys.readouterr().out
    check = sqlite3.connect(path)
    assert check.execute("SELECT COUNT(*) FROM world_event WHERE type = 'crisis.embassy'").fetchone()[0] == 0
    check.close()
    assert SEED.main(["--world", str(path), "--apply", "--at", "7"]) == 0
    assert (tmp_path / "World.sqlite.before-crisis-seed").exists()
    check = sqlite3.connect(path)
    assert check.execute("SELECT game_time FROM world_event WHERE type = 'crisis.embassy'").fetchone()[0] == 7.0
    check.close()
