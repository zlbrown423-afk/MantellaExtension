"""World grounding (livingworld/grounding/): NPCs name real places; an invented one stays someone's claim.

The case behind it, 2026-12-01 in the Riften Ratway: Dirge said "Try the Beanery ... look for a pair of Nords there",
Mjoll answered "The Beanery sounds like a promising place to start", and Mantella's summary kept the Beanery as a
Riften tavern. Tests A-H are the scenarios of the brief; the rest cover the plugin scanner, the migration, the
prompt list and timing. These are rule tests on a real in-memory database and real text; they do not prove what
the dialogue model will say in game (that is the manual check in the report).
"""
import json
import struct
import time
import zlib

import pytest

from livingworld.grounding import claims as C
from livingworld.grounding import detect as D
from livingworld.grounding import extract_places as X
from livingworld.grounding import gazetteer as G
from livingworld.grounding import prompt as P
from livingworld.memory.extraction import Extractor
from livingworld.store.world_store import WorldStore

DIRGE_LINE = ("Taverns are your best bet, no doubt. The regulars see and hear things that slip by others. Try the "
              "Beanery; it's usually packed with talkative folk, though most will only share if you've got something "
              "to offer or if they trust you. Look for a pair of Nords there; they love to gossip when they've had a few.")
MJOLL_LINE = ("Thank you, Dirge. Your guidance is invaluable. The Beanery sounds like a promising place to start. I'll "
              "keep my senses sharp and look for those gossiping Nords you mentioned.")
SUMMARY = ("In a recent discussion between Mjoll the Lioness, Zachary Lex, and Dirge in Riften, Mjoll sought Dirge's "
           "insights regarding the recent deaths of Kolbeinn and Lilith. Dirge recommended that they visit local "
           "taverns, particularly the Beanery, where regulars often share valuable information.")


@pytest.fixture(autouse=True)
def fresh_gazetteer(monkeypatch, tmp_path):
    monkeypatch.setenv(G.INSTALLED_ENV, str(tmp_path / "none.json"))
    monkeypatch.delenv(C.ENV, raising=False)
    G.reset()
    yield
    G.reset()


@pytest.fixture
def store():
    return WorldStore(":memory:")


def npc(db, name, ref, player=False):
    return db.execute(
        "INSERT INTO npc (plugin, base_form_id, ref_form_id, display_name, is_player, is_generic, created_gt)"
        " VALUES ('Skyrim.esm', ?, ?, ?, ?, 0, 0)", (ref, f"Skyrim.esm|{ref}", name, int(player))).lastrowid


@pytest.fixture
def ratway(store):
    with store.transaction() as db:
        ids = {"player": npc(db, "Zachary Lex", "0x00000014", True), "dirge": npc(db, "Dirge", "0x00019DFA"),
               "mjoll": npc(db, "Mjoll the Lioness", "0x00019DF7"), "vekel": npc(db, "Vekel the Man", "0x00019DF9")}
        conv = db.execute("INSERT INTO conversation (location, kind, started_gt) VALUES ('The Ragged Flagon',"
                          " 'player', 89.0)").lastrowid
        for k in ("player", "dirge", "mjoll"):
            db.execute("INSERT INTO participant (conv_id, npc_id, joined_seq) VALUES (?,?,0)", (conv, ids[k]))
    ids["conv"] = conv
    return ids


def say(db, conv, seq, speaker, text, gt=89.0):
    return db.execute("INSERT INTO utterance (conv_id, seq, speaker_id, text, game_time) VALUES (?,?,?,?,?)",
                      (conv, seq, speaker, text, gt)).lastrowid


PEOPLE = D.people_keys(["Dirge", "Mjoll the Lioness", "Vekel the Man", "Zachary Lex", "Kolbeinn", "Lilith"])


def line(db, ids, seq, who, text):
    utt = say(db, ids["conv"], seq, ids[who], text)
    heard = [ids["player"], ids["dirge"], ids["mjoll"]]
    return C.check_line(db, text, ids[who], PEOPLE, ids["conv"], utt, "Riften", heard, 89.0)


# ---------------------------------------------------------------- Test A: known location
def test_a_dirge_can_recommend_the_ragged_flagon(store, ratway):
    with store.transaction() as db:
        check = line(db, ratway, 1, "dirge", "The Ragged Flagon is full of people who hear things. Start at the "
                                             "Ragged Flagon. Just don't expect everyone to talk.")
        assert check.recorded == []
        assert "the Ragged Flagon" in check.verified
        assert db.execute("SELECT COUNT(*) FROM place_claim").fetchone()[0] == 0
    # and the prompt puts it in front of him in the first place
    text = "\n".join(P.lines("The Ragged Flagon", "Dirge"))
    assert "Real places in Riften" in text and "The Ragged Flagon" in text and "The Bee and Barb" in text


# ---------------------------------------------------------------- Test B: verified alternative
@pytest.mark.parametrize("text", ["You could try the Bee and Barb; Keerava hears plenty.",
                                  "Ask around at the Bee & Barb.", "Head to Riften's Bee and Barb tonight.",
                                  "Drinks at the Bee and Barb Inn, then Mistveil Keep."])
def test_b_the_bee_and_barb_is_accepted(store, ratway, text):
    with store.transaction() as db:
        check = line(db, ratway, 1, "dirge", text)
    assert check.recorded == []
    assert any("Bee" in v for v in check.verified)


# ---------------------------------------------------------------- Test C: nonexistent location
def test_c_the_beanery_is_not_an_established_destination(store, ratway):
    with store.transaction() as db:
        check = line(db, ratway, 1, "dirge", DIRGE_LINE)
        assert [r.name for r in check.recorded] == ["the Beanery"]
        row = db.execute("SELECT name_key, said_by_id, origin_claim_id, exists_in_game, settlement, heard_by_json"
                         " FROM place_claim").fetchone()
        assert row[0] == "beanery" and row[1] == ratway["dirge"] and row[2] is None and row[3] == 0
        assert row[4] == "Riften"
        assert set(json.loads(row[5])) == {ratway["player"], ratway["mjoll"]}
    # the place is not in the world: not in the gazetteer, no map marker, nothing in place_known
    assert G.gazetteer().find("the Beanery") == []
    with store.reading() as db:
        assert db.execute("SELECT COUNT(*) FROM place_known WHERE name LIKE '%Beanery%'").fetchone()[0] == 0
    # what the dialogue model is told next turn: Dirge privately, Mjoll privately
    note = C.speaker_note("the Beanery", "Dirge", "Riften", C.real_alternatives(G.gazetteer(), "Riften"), False, "Dirge")
    assert "no place called 'the Beanery' in Riften" in note and "The Bee and Barb" in note
    assert "stand by the story" in note          # a deliberate liar keeps his lie
    heard = C.listener_note("the Beanery", "Mjoll the Lioness", "Dirge", "Riften")
    assert "only Dirge's word" in heard


def test_c_the_gossiping_nords_are_not_a_place(store, ratway):
    assert D.find("Look for a pair of Nords there; they love to gossip.", PEOPLE) == []


# ---------------------------------------------------------------- Test D: intentional deception
def test_d_a_deliberate_invention_is_an_attributed_lie(store, ratway):
    with store.transaction() as db:
        line(db, ratway, 1, "dirge", "The Guild? Never heard of them. Try the Copper Kettle Inn up by the north gate.")
    replies = {
        "Dirge": json.dumps({"memories": [{"text": "I sent the guard and her friend to the Copper Kettle Inn to "
                                                   "keep them away from the Flagon.", "importance": 0.6}],
                             "facts": [], "reports": [],
                             "place_claims": [{"place": "the Copper Kettle Inn", "said_by": "Dirge", "intent": "lie"}]}),
        "Mjoll the Lioness": json.dumps({"memories": [{"text": "Dirge told us to try the Copper Kettle Inn.",
                                                       "importance": 0.5}], "facts": [], "reports": []}),
    }

    def complete(system, user):
        assert "do not exist in the game" in system or "no such place exists in the game" in system
        return replies["Dirge" if "memory of one character in Skyrim, Dirge" in system else "Mjoll the Lioness"]

    Extractor(store, complete).extract_conversation(ratway["conv"])
    with store.reading() as db:
        assert db.execute("SELECT intent FROM place_claim WHERE said_by_id = ?", (ratway["dirge"],)).fetchone()[0] == "lie"
        dirge_mem = db.execute("SELECT content FROM memory WHERE owner_id = ?", (ratway["dirge"],)).fetchone()[0]
        mjoll_mem = db.execute("SELECT content FROM memory WHERE owner_id = ?", (ratway["mjoll"],)).fetchone()[0]
    assert "a place I made up, 'the Copper Kettle Inn'" in dirge_mem
    assert "a place Dirge called 'the Copper Kettle Inn' (made up by Dirge)" in mjoll_mem
    assert G.gazetteer().find("Copper Kettle Inn") == []


# ---------------------------------------------------------------- Test E: information propagation
def test_e_mjoll_repeating_it_is_on_record_as_dirges_claim(store, ratway):
    with store.transaction() as db:
        first = line(db, ratway, 1, "dirge", DIRGE_LINE).recorded[0]
        again = line(db, ratway, 2, "mjoll", MJOLL_LINE).recorded
        assert len(again) == 1 and again[0].is_repeat
        assert again[0].origin_id == first.claim_id and again[0].origin_speaker_id == ratway["dirge"]
        # the origin stays Dirge's; nothing made it a place
        assert db.execute("SELECT COUNT(*) FROM v_place_claim WHERE origin_claim_id IS NULL").fetchone()[0] == 1
        assert db.execute("SELECT MAX(exists_in_game) FROM place_claim").fetchone()[0] == 0
    note = C.speaker_note("The Beanery", "Mjoll the Lioness", "Riften", [], True, "Dirge")
    assert "only have Dirge's word" in note
    # her memory, written by extraction, says it was Dirge's tip
    reply = json.dumps({"memories": [{"text": "Dirge said the Beanery is where the regulars gossip, so we will start "
                                              "there.", "importance": 0.6}], "facts": [], "reports": []})
    Extractor(store, lambda s, u: reply).extract_for(ratway["conv"], ratway["mjoll"])
    with store.reading() as db:
        mem = db.execute("SELECT content FROM memory WHERE owner_id = ?", (ratway["mjoll"],)).fetchone()[0]
    assert "a place Dirge called 'the Beanery' (nobody has found such a place)" in mem


def test_e_gossip_reports_keep_the_teller(store, ratway):
    with store.transaction() as db:
        line(db, ratway, 1, "dirge", "Kolbeinn drank at the Copper Kettle Inn every night before he died.")
        ratway_k = npc(db, "Kolbeinn", "0x000AAAA1")
    reply = json.dumps({"memories": [], "facts": [], "reports": [
        {"about": "Kolbeinn", "did": "drank at the Copper Kettle Inn every night", "valence": -0.1,
         "said_by": "Dirge", "line": 1}]})
    Extractor(store, lambda s, u: reply).extract_for(ratway["conv"], ratway["mjoll"])
    with store.reading() as db:
        detail = db.execute("SELECT detail FROM claim WHERE subject_id = ?", (ratway_k,)).fetchone()[0]
    assert "a place Dirge called 'the Copper Kettle Inn'" in detail


# ---------------------------------------------------------------- Test F: conversation summaries
def test_f_a_new_summary_keeps_the_uncertainty_and_who_said_it(store, ratway):
    with store.transaction() as db:
        line(db, ratway, 1, "dirge", DIRGE_LINE)
        names, intents = C.claims_for_conversation(db, ratway["conv"])
    out = C.annotate(SUMMARY, names, None, intents)
    assert "particularly a place Dirge called 'the Beanery' (nobody has found such a place)" in out
    assert C.annotate(out, names, None, intents) == out        # running it twice changes nothing


def test_f_the_existing_dec1_summary_is_fixed_when_read_without_touching_the_file(store, ratway):
    # the Dec 1 lines were spoken before grounding existed: the one-time scan finds them
    with store.transaction() as db:
        say(db, ratway["conv"], 1, ratway["dirge"], DIRGE_LINE)
        say(db, ratway["conv"], 2, ratway["mjoll"], MJOLL_LINE)
        assert C.backfill(db) == 2
        assert C.backfill(db) == 0                              # cursor: never twice
        names, intents = C.claims_on_timeline(db)
    assert names == {"beanery": "Dirge"}
    mjoll_old = ("Dirge cautioned the duo about the dangerous nature of their inquiries, advising them to explore local "
                 "taverns, especially the Beanery, where the townsfolk often mingle and share whispers.")
    fixed = C.annotate(mjoll_old, names, None, intents)
    assert "especially a place Dirge called 'the Beanery'" in fixed


def test_f_summary_prompt_hint_and_guard_through_the_living_world(store, ratway, monkeypatch):
    from livingworld.integration import LivingWorld
    lw = LivingWorld.__new__(LivingWorld)
    lw.enabled, lw.grounding, lw.conv_id, lw.errors = True, True, ratway["conv"], 0
    lw._grounding_scanned = set()
    monkeypatch.setattr(lw, "_store_for", lambda world_id: store, raising=False)
    with store.transaction() as db:
        line(db, ratway, 1, "dirge", DIRGE_LINE)
    hint = lw.summary_place_hint("ZacharyLex1", "Dirge: " + DIRGE_LINE)
    assert "'beanery' (first said by Dirge)" in hint
    assert "a place Dirge called 'the Beanery'" in lw.summary_place_guard("ZacharyLex1", "", SUMMARY)
    read = lw.summary_place_read("ZacharyLex1", [SUMMARY, "Nothing about places here."])
    assert read[1] == "Nothing about places here." and "a place Dirge called" in read[0]


# ---------------------------------------------------------------- Test G: mod compatibility
def test_g_a_mod_added_place_is_accepted_once_the_installed_game_has_it(store, ratway, tmp_path, monkeypatch):
    text = "Meet me at Greymarch Hall tomorrow; the Wardens drill there."
    assert [m.status for m in D.find(text, PEOPLE)] == ["unverified"]      # vanilla data alone does not know it
    installed = tmp_path / "places_installed.json"
    installed.write_text(json.dumps({"places": [{"name": "Greymarch Hall", "kind": "guild", "settlement": None,
                                                 "hold": "Whiterun Hold", "plugin": "WhiterunCavalryTraining.esp",
                                                 "form_id": "0x00000D62", "source": "cell"}]}))
    monkeypatch.setenv(G.INSTALLED_ENV, str(installed))
    G.reset()
    assert [m.status for m in D.find(text, PEOPLE)] == ["verified"]
    with store.transaction() as db:
        assert line(db, ratway, 1, "dirge", text).recorded == []


def test_g_a_claim_made_before_the_mod_scan_is_marked_real_after_it(store, ratway, tmp_path, monkeypatch):
    with store.transaction() as db:
        line(db, ratway, 1, "dirge", "Meet me at Greymarch Hall tomorrow.")
    installed = tmp_path / "p.json"
    installed.write_text(json.dumps({"places": [{"name": "Greymarch Hall", "kind": "guild"}]}))
    monkeypatch.setenv(G.INSTALLED_ENV, str(installed))
    G.reset()
    with store.transaction() as db:
        assert C.rescan_existing(db) == 1
        assert C.claims_on_timeline(db)[0] == {}


# ---------------------------------------------------------------- Test H: generic recommendations
@pytest.mark.parametrize("text", [
    "Try the tavern near the market.", "Ask at the inn by the docks, someone always talks there.",
    "There's a smithy down past the bridge, can't recall the name.", "Check the taverns and the seedy corners.",
    "Go talk to Vekel, he knows. Then visit the Thieves Guild.", "I went to the Jarl about it.",
    "Pray to Mara at the temple.", "We sailed from Cyrodiil to Solitude last spring.",
])
def test_h_generic_and_ordinary_lines_raise_nothing(store, ratway, text):
    with store.transaction() as db:
        assert line(db, ratway, 1, "dirge", text).recorded == []


# ---------------------------------------------------------------- the rest
def test_off_switch(monkeypatch):
    monkeypatch.setenv(C.ENV, "0")
    assert not C.enabled()


def test_settlement_from_a_building_and_the_venues_listed():
    g = G.gazetteer()
    assert g.settlement_for("The Ragged Flagon") == "Riften"
    assert g.settlement_for("Riften Jail") == "Riften"
    assert g.settlement_for("Bannered Mare") == "Whiterun"
    names = [p.name for p in g.venues("Riften")]
    assert names[0] == "The Bee and Barb" and "The Ragged Flagon" in names and len(names) <= 14
    assert "Ivarstead" in g.other_settlements("Riften")


def test_prompt_lines_are_short_and_keep_lies_allowed():
    lines = P.lines("The Ragged Flagon", "Dirge")
    assert sum(len(l.split()) for l in lines) < 140
    assert "deliberate lie" in lines[-1]
    assert P.lines("Some Mod Cell Nobody Knows", "Dirge")[-1].startswith("When Dirge")   # rule line still there


def test_migration_036_is_additive_and_scoped_to_the_timeline(store, ratway):
    with store.reading() as db:
        assert 36 in {r[0] for r in db.execute("SELECT version FROM schema_version")}
        cols = {r[1] for r in db.execute("PRAGMA table_info(place_claim)")}
    assert {"said_by_id", "origin_claim_id", "intent", "exists_in_game", "heard_by_json"} <= cols
    with store.transaction() as db:
        line(db, ratway, 1, "dirge", DIRGE_LINE)
        # a reload to before the claim: it is out of scope on the loaded timeline, but still stored
        db.execute("UPDATE place_claim SET game_time = 999")
        assert db.execute("SELECT COUNT(*) FROM place_claim").fetchone()[0] == 1


# ---- plugin scanner, on a small plugin written here byte by byte ----
def _sub(t, data):
    return t + struct.pack("<H", len(data)) + data


def _rec(t, fid, subs, flags=0, compress=False):
    body = b"".join(subs)
    if compress:
        body = struct.pack("<I", len(body)) + zlib.compress(body)
        flags |= X.COMPRESSED
    return t + struct.pack("<IIIII", len(body), flags, fid, 0, 0) + body


def _grup(label, records, gtype=0):
    data = b"".join(records)
    return b"GRUP" + struct.pack("<I", 24 + len(data)) + label + struct.pack("<iII", gtype, 0, 0) + data


def _z(s):
    return s.encode("cp1252") + b"\0"


def test_scanner_reads_locations_cells_and_markers_with_parent_chain():
    master = (_rec(b"TES4", 0, [_sub(b"HEDR", b"\0" * 12)])
              + _grup(b"KYWD", [_rec(b"KYWD", 0x100, [_sub(b"EDID", _z("LocTypeHold"))]),
                                _rec(b"KYWD", 0x101, [_sub(b"EDID", _z("LocTypeCity"))]),
                                _rec(b"KYWD", 0x102, [_sub(b"EDID", _z("LocTypeInn"))])])
              + _grup(b"LCTN", [_rec(b"LCTN", 0x200, [_sub(b"FULL", _z("The Rift")), _sub(b"KWDA", struct.pack("<I", 0x100))]),
                                _rec(b"LCTN", 0x201, [_sub(b"FULL", _z("Riften")), _sub(b"PNAM", struct.pack("<I", 0x200)),
                                                      _sub(b"KWDA", struct.pack("<I", 0x101))]),
                                _rec(b"LCTN", 0x202, [_sub(b"FULL", _z("The Ratway")), _sub(b"PNAM", struct.pack("<I", 0x201))]),
                                _rec(b"LCTN", 0x203, [_sub(b"FULL", _z("The Ragged Flagon")), _sub(b"PNAM", struct.pack("<I", 0x202)),
                                                      _sub(b"KWDA", struct.pack("<I", 0x102))], compress=True)]))
    # a mod: a new inn cell in Riften (its own location) plus a map marker; masters = [Skyrim.esm]
    mod = (_rec(b"TES4", 0, [_sub(b"HEDR", b"\0" * 12), _sub(b"MAST", _z("Skyrim.esm")), _sub(b"DATA", b"\0" * 8)])
           + _grup(b"LCTN", [_rec(b"LCTN", 0x01000800, [_sub(b"FULL", _z("Greymarch Hall")),
                                                        _sub(b"PNAM", struct.pack("<I", 0x201))])])
           + _grup(b"CELL", [_rec(b"CELL", 0x01000801, [_sub(b"EDID", _z("WCTGHall")), _sub(b"FULL", _z("Greymarch Hall")),
                                                        _sub(b"DATA", b"\x01\x00"),
                                                        _sub(b"XLCN", struct.pack("<I", 0x01000800))]),
                             _rec(b"CELL", 0x01000802, [_sub(b"FULL", _z("Wardens Barracks")), _sub(b"DATA", b"\x01\x00")])])
           + _grup(b"WRLD", [_rec(b"REFR", 0x01000900, [_sub(b"NAME", struct.pack("<I", 0x10)), _sub(b"XMRK", b""),
                                                        _sub(b"FULL", _z("Greymarch Watch"))])]))
    s = X.Scan()
    s.read(master, "Skyrim.esm")
    s.read(mod, "WhiterunCavalryTraining.esp")
    by = {(p["name"], p["source"]): p for p in s.places()}
    flagon = by[("The Ragged Flagon", "location")]
    assert flagon["kind"] == "inn" and flagon["settlement"] == "Riften" and flagon["hold"] == "The Rift"
    hall = next(p for p in s.places() if p["name"] == "Greymarch Hall")
    assert hall["settlement"] == "Riften" and hall["plugin"] == "WhiterunCavalryTraining.esp"
    assert any(p["name"] == "Wardens Barracks" for p in s.places())
    assert any(p["name"] == "Greymarch Watch" and p["source"] == "marker" for p in s.places())


def test_load_order_reads_only_active_plugins(tmp_path):
    (tmp_path / "Skyrim.esm").write_bytes(b"")
    txt = tmp_path / "plugins.txt"
    txt.write_text("# Vortex\n*Mantella.esp\nOCum UBE patch.esp\n*WhiterunCavalryTraining.esp\n")
    assert X.load_order(txt, tmp_path) == ["Skyrim.esm", "Mantella.esp", "WhiterunCavalryTraining.esp"]


# ---- timing: the per-line check runs on every NPC sentence ----
def test_timing_per_line_and_prompt(store, ratway):
    G.gazetteer()   # built once per process; measured separately below
    lines = [DIRGE_LINE, MJOLL_LINE, "The Ragged Flagon is full of people who hear things.",
             "You could try the Bee and Barb, or head to Mistveil Keep.", "Try the tavern near the market."] * 40
    with store.transaction() as db:
        start = time.perf_counter()
        for i, text in enumerate(lines):
            C.check_line(db, text, ratway["dirge"], PEOPLE, ratway["conv"], None, "Riften", [], 89.0)
        per_line = (time.perf_counter() - start) * 1000 / len(lines)
    start = time.perf_counter()
    for _ in range(100):
        P.lines("The Ragged Flagon", "Dirge")
    per_prompt = (time.perf_counter() - start) * 10
    G.reset()
    start = time.perf_counter()
    G.gazetteer()
    build = (time.perf_counter() - start) * 1000
    print(f"\ngrounding timing: {per_line:.2f} ms per NPC line, {per_prompt:.2f} ms per prompt block, "
          f"{build:.1f} ms gazetteer build")
    assert per_line < 5 and per_prompt < 5 and build < 500


# ---- misheard real places are corrected, not recorded as inventions ----
@pytest.mark.parametrize("said,real", [("Haunting Brew Metery", "Honningbrew Meadery"),
                                       ("Dragon's Reach", "Dragonsreach"), ("the Bannered Hare", "The Bannered Mare")])
def test_a_misheard_real_place_gets_its_real_name(store, ratway, said, real):
    with store.transaction() as db:
        check = line(db, ratway, 1, "dirge", f"We should head to {said} before dark.")
    assert check.recorded == [] and check.near == [(said, real)]
    assert real in C.near_note(said, real)


# ---- taken from 1,756 real NPC lines of the ZacharyLex1 saves: capitalised words that are not places ----
@pytest.mark.parametrize("text", [
    "As for where to begin, I believe starting at the Stables would be ideal.",
    "The patio adds a nice touch to the Guildhall.", "I'll be there for the initiation at the Guild Hall.",
    "The bounty on Kolbeinn was issued by the Riften Council.",
    "Our priority is to gather more information from Thalia and Lurian.",
    "The support from the Jarl and Irileth is a testament to your leadership.",
    "I'm not sure what you mean by the Calvary Unit.", "You can find me stationed at the Imperial Camp.",
    "It's essential to demonstrate our commitment to the Guard and our community.",
])
def test_real_lines_that_are_not_places(store, ratway, text):
    with store.transaction() as db:
        assert line(db, ratway, 1, "dirge", text).recorded == []


def test_refresh_scans_only_when_the_load_order_changed(tmp_path, monkeypatch):
    from livingworld.grounding import refresh as R
    out, plugins, data = tmp_path / "p.json", tmp_path / "plugins.txt", tmp_path / "Data"
    data.mkdir()
    plugins.write_text("*A.esp\n")
    assert R.stale(out, plugins, data)            # never scanned
    out.write_text("{}")
    import os
    later = out.stat().st_mtime + 10
    os.utime(out, (later, later))
    assert not R.stale(out, plugins, data)
    os.utime(plugins, (later + 10, later + 10))
    assert R.stale(out, plugins, data)            # plugins.txt changed after the scan
    monkeypatch.delenv(G.INSTALLED_ENV)
    assert R.start(str(tmp_path), None) == tmp_path / "data" / "livingworld" / "places_installed.json"
    assert G.installed_paths()[0] == tmp_path / "data" / "livingworld" / "places_installed.json"
    G.set_installed_path(None)


def test_data_folder_found_from_env_or_above_the_mod_folder(tmp_path, monkeypatch):
    from livingworld.grounding import refresh as R
    game = tmp_path / "SkyrimVR" / "Data"
    (game / "Sound" / "Voice").mkdir(parents=True)
    (game / "Skyrim.esm").write_bytes(b"")
    monkeypatch.delenv(R.DATA_ENV, raising=False)
    assert R.data_folder(str(game / "Sound" / "Voice" / "Mantella.esp")) == game
    assert R.data_folder(str(tmp_path / "Vortex" / "Mantella-1")) is None      # staging: nothing above it
    monkeypatch.setenv(R.DATA_ENV, str(game))
    assert R.data_folder(str(tmp_path / "Vortex" / "Mantella-1")) == game


# ---------------------------------------------------------------- the player putting a misheard name right, out loud
from livingworld.grounding import correction as K  # noqa: E402


@pytest.mark.parametrize("text, meant, spelled, heard", [
    ("I didn't mean Balltime Keep, I meant V-A-L-T-H-E-I-M Keep.", "Valtheim Keep", "VALTHEIM", "Balltime Keep"),
    ("You heard me wrong. V A L T H E I M.", "Valtheim Keep", "VALTHEIM", None),
    ("That's not what I said, I said Valtheim Keep.", "Valtheim Keep", None, None),
    ("You misheard me, it's Dragonsreach.", "Dragonsreach", None, None),
    ("No, Honningbrew: H O N N I N G B R E W.", "Honningbrew Meadery", "HONNINGBREW", None),
    ("you heard me wrong vee ay el tee aitch ee eye em keep", "Valtheim Keep", "VALTHEIM", None),
])
def test_spoken_corrections_are_read(text, meant, spelled, heard):
    sp = K.parse(text)
    assert sp is not None and sp.spelled == spelled and sp.heard == heard
    assert K.resolve(sp).name == meant


@pytest.mark.parametrize("text", ["No, I'm fine.", "Let's go to the Bee and Barb.", "I see a bee over there",
                                  "Did you say something?"])
def test_ordinary_lines_are_not_corrections(text):
    assert K.parse(text) is None


def test_a_bare_spelling_counts_only_after_the_game_asked():
    assert K.parse("V A L T H E I M") is None
    assert K.resolve(K.parse("V A L T H E I M", expecting=True)).name == "Valtheim Keep"


def _lw_in_ratway(store, ratway, monkeypatch):
    from types import SimpleNamespace
    from livingworld.integration import LivingWorld
    lw = LivingWorld.__new__(LivingWorld)
    lw.enabled, lw.grounding, lw.conv_id, lw.errors, lw.store = True, True, ratway["conv"], 0, store
    lw._grounding_scanned, lw._place_told, lw._place_notes, lw._place_hud = set(), set(), [], []
    lw._place_pending, lw._place_people, lw._tone_hud = None, None, []
    monkeypatch.setattr(lw, "_store_for", lambda world_id: store, raising=False)
    chars = [SimpleNamespace(name="Zachary Lex", ref_id="p", is_player_character=True),
             SimpleNamespace(name="Dirge", ref_id="d", is_player_character=False)]
    npcs = SimpleNamespace(get_player_character=lambda: chars[0], get_all_characters=lambda: chars)
    ctx = SimpleNamespace(npcs_in_conversation=npcs, game_days=89.0, location="The Ragged Flagon")
    lw._npc_ids = {"p": ratway["player"], "d": ratway["dirge"]}
    return lw, ctx


def test_player_correction_rewrites_the_conversation_and_stops_a_new_place(store, ratway, monkeypatch):
    lw, ctx = _lw_in_ratway(store, ratway, monkeypatch)
    with store.transaction() as db:
        say(db, ratway["conv"], 1, ratway["player"], "Meet me at Balltime Keep.")
        r = line(db, ratway, 2, "dirge", "Balltime Keep? I'll see you at Balltime Keep then.")
    assert [x.name for x in r.recorded] == ["Balltime Keep"]          # kept as Dirge's claim, so far
    lw._place_player("I didn't mean Balltime Keep, I meant V-A-L-T-H-E-I-M Keep.", ctx)
    assert lw.tone_hud_lines() == ["[Place] Corrected: Valtheim Keep (not Balltime Keep)."]
    assert any("not 'Balltime Keep' but Valtheim Keep (spelled V-A-L-T-H-E-I-M)" in str(n) for n in lw._place_notes)
    with store.reading() as db:
        texts = [r[0] for r in db.execute("SELECT text FROM v_utterance WHERE conv_id = ? ORDER BY seq",
                                          (ratway["conv"],))]
        raws = [r[0] for r in db.execute("SELECT raw_text FROM v_utterance WHERE conv_id = ? ORDER BY seq",
                                         (ratway["conv"],))]
        assert texts == ["Meet me at Valtheim Keep.", "Valtheim Keep? I'll see you at Valtheim Keep then."]
        assert raws[0] == "Meet me at Balltime Keep."                 # what was heard is kept
        assert C.claims_on_timeline(db)[0] == {}                      # no longer anyone's invented place
        again = line(db, ratway, 3, "mjoll", "Balltime Keep is a long walk.")
    assert again.recorded == [] and again.near == [("Balltime Keep", "Valtheim Keep")]
    assert lw.summary_place_guard("w", "", "They agreed to meet at Balltime Keep.") == \
        "They agreed to meet at Valtheim Keep."
    assert "'balltime keep' means Valtheim Keep" in lw.summary_place_hint("w", "Dirge: see you at Balltime Keep")


def test_an_unknown_place_from_the_player_asks_in_game_and_a_spelling_answers(store, ratway, monkeypatch):
    lw, ctx = _lw_in_ratway(store, ratway, monkeypatch)
    lw._place_player("Take me to Balltime Keep.", ctx)
    assert lw.tone_hud_lines() == ['[Place] Did you mean Valtheim Keep? If "Balltime Keep" is wrong, '
                                   'say "I meant Valtheim Keep".']
    lw._place_player("V A L T H E I M", ctx)                          # the answer, spelled
    assert lw.tone_hud_lines() == ["[Place] Corrected: Valtheim Keep (not Balltime Keep)."]
    with store.reading() as db:
        assert C.corrections_on_timeline(db) == {"balltime keep": "Valtheim Keep"}


def test_no_prompt_for_real_places_or_someone_elses_invention(store, ratway, monkeypatch):
    lw, ctx = _lw_in_ratway(store, ratway, monkeypatch)
    with store.transaction() as db:
        line(db, ratway, 1, "dirge", DIRGE_LINE)
    lw._place_player("Where is the Beanery, then?", ctx)              # Dirge's claim, not a mishearing
    lw._place_player("Let's go to the Bee and Barb.", ctx)
    lw._place_player("I said hello to you.", ctx)
    assert lw.tone_hud_lines() == [] and lw._place_notes == []


# ---- 2026-12-03: people and ordinary words were taken for invented places ----
ANURIEL_SUMMARY = ("Anuriel told Zachary Lex that Maven Black-Briar has more say in Riften than Jarl Laila Law-Giver, "
                   "and that Maul answers to Maven.")
BAD_SUMMARY = ("Anuriel told Zachary Lex that Maven Black-Briar has more say in Riften than Jarl a place Anuriel "
               "called 'Laila Law-Giver' (nobody has found such a place), and that Maul answers to Maven.")
ULFRIC_BAD = ("Ulfric spoke of being trained in a place Jarl Ulfric Stormcloak called 'the way' (nobody has found "
              "such a place) of the Voice and said Skyrim must find its own way.")


def test_known_characters_are_people_not_places():
    g = G.gazetteer()
    for name in ("Laila Law-Giver", "Jarl Laila Law-Giver", "Maul", "Indaryn", "Drifa", "Grelka", "Maven Black-Briar"):
        assert g.is_person(name), name
    assert not g.is_person("the Beanery")
    assert not g.is_person("Riften")


@pytest.mark.parametrize("line", [
    "Go to Laila Law-Giver if you want the Jarl's ear.",
    "You should speak to Jarl Laila Law-Giver about that.",
    "Ask at Maul, he knows everyone.",
    "Bring it to Indaryn at the farm.",
    "I was trained in the Way of the Voice at High Hrothgar.",
    "Lead us to the Way, and we'll follow.",
    "We'll meet at the End of all this.",
    "Head to Grelka's stall in the market.",
])
def test_people_and_ordinary_words_are_not_unverified_places(line):
    assert D.unverified(line, set()) == []


def test_beanery_still_found():
    assert [m.key for m in D.unverified(DIRGE_LINE, set())] == ["beanery"]


def test_annotate_leaves_people_and_lowercase_words_alone():
    claims = {"laila law-giver": "Anuriel", "way": "Ulfric Stormcloak", "beanery": "Dirge"}
    assert C.annotate(ANURIEL_SUMMARY, claims) == ANURIEL_SUMMARY
    text = "Ulfric said Skyrim must find its own way. Dirge sent them to the Beanery."
    out = C.annotate(text, claims)
    assert "its own way" in out
    assert "a place Dirge called 'the Beanery' (nobody has found such a place)" in out


def test_annotate_needs_a_capital():
    assert C.annotate("They lost the beanery receipt.", {"beanery": "Dirge"}) == "They lost the beanery receipt."


def test_repeats_need_a_capital():
    assert C.repeats("That is the way of things.", ["way"]) == []
    assert C.repeats("The Beanery sounds promising.", ["beanery"]) == [("beanery", "The Beanery")]


def test_unannotate_restores_people_and_words_keeps_real_claims():
    assert C.unannotate(BAD_SUMMARY) == ANURIEL_SUMMARY
    assert C.unannotate(ULFRIC_BAD) == ("Ulfric spoke of being trained in the way of the Voice and said Skyrim must "
                                         "find its own way.")
    good = C.annotate(SUMMARY, {"beanery": "Dirge"})
    assert "a place Dirge called 'the Beanery'" in good
    assert C.unannotate(good) == good
    mine = "a place I called 'Maul' (nobody has found such a place) and a place I made up, 'the Way'"
    assert C.unannotate(mine) == "Maul and the Way"


def test_old_bad_claim_rows_are_ignored(store, ratway):
    ids, conv = ratway, ratway["conv"]
    with store.transaction() as db:
        for name in ("Laila Law-Giver", "the way"):
            db.execute("INSERT INTO place_claim (timeline_id, name, name_key, said_by_id, conv_id, heard_by_json,"
                       " source, game_time) VALUES (1, ?, ?, ?, ?, '[]', 'live', 90.0)",
                       (name, G.norm(name), ids["dirge"], conv))
    with store.reading() as db:
        names, _ = C.claims_on_timeline(db)
        here, _ = C.claims_for_conversation(db, conv)
        known = C.known_claim_keys(db)
    assert "laila law-giver" not in names and "way" not in names
    assert "laila law-giver" not in here and "way" not in here
    assert "way" not in known
    with store.transaction() as db:
        res = C.check_line(db, "Skyrim will find its own way.", ids["dirge"], set(), conv, None, "Riften", [], 91.0)
    assert res.recorded == []


def test_repair_summaries_and_db(tmp_path):
    from livingworld.grounding import repair
    src = tmp_path / "ZacharyLex1" / "Anuriel"
    src.mkdir(parents=True)
    good = C.annotate(SUMMARY, {"beanery": "Dirge"})
    (src / "Anuriel_summary_1.txt").write_text(BAD_SUMMARY + "\n\n" + good + "\n", encoding="utf-8")
    other = tmp_path / "ZacharyLex1" / "Dirge"
    other.mkdir()
    (other / "Dirge_summary_1.txt").write_text(good, encoding="utf-8")
    out = tmp_path / "out"
    changed = repair.repair_summaries(tmp_path / "ZacharyLex1", out)
    assert [str(rel).replace("\\", "/") for rel, _ in changed] == ["Anuriel/Anuriel_summary_1.txt"]
    assert (out / "Anuriel" / "Anuriel_summary_1.txt").read_text(encoding="utf-8") == ANURIEL_SUMMARY + "\n\n" + good + "\n"
    assert (src / "Anuriel_summary_1.txt").read_text(encoding="utf-8").startswith(BAD_SUMMARY)   # original untouched

    import sqlite3
    path = tmp_path / "w.sqlite"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE memory (mem_id INTEGER PRIMARY KEY, content TEXT, n INTEGER)")
    db.execute("CREATE VIRTUAL TABLE memory_fts USING fts5(content, content='memory', content_rowid='mem_id')")
    db.execute("CREATE TRIGGER memory_fts_ai AFTER INSERT ON memory BEGIN"
               " INSERT INTO memory_fts(rowid, content) VALUES (NEW.mem_id, NEW.content); END")
    db.executemany("INSERT INTO memory (content, n) VALUES (?, 1)", [(BAD_SUMMARY,), (good,), ("plain",)])
    db.commit()
    db.close()
    found = repair.repair_db(path)
    assert [(t, c, r) for t, c, r, _o, _n in found] == [("memory", "content", 1)]
    db = sqlite3.connect(path)
    assert db.execute("SELECT content FROM memory WHERE mem_id = 1").fetchone()[0] == BAD_SUMMARY   # dry run
    db.close()
    repair.repair_db(path, apply=True)
    db = sqlite3.connect(path)
    assert db.execute("SELECT content FROM memory WHERE mem_id = 1").fetchone()[0] == ANURIEL_SUMMARY
    assert db.execute("SELECT content FROM memory WHERE mem_id = 2").fetchone()[0] == good
    # the full-text index follows the repaired text (rebuilt, never written row by row)
    assert db.execute("SELECT rowid FROM memory_fts WHERE memory_fts MATCH 'nobody'").fetchall() == [(2,)]
    assert db.execute("SELECT rowid FROM memory_fts WHERE memory_fts MATCH 'supported OR Maul'").fetchall() == [(1,)]
    db.execute("INSERT INTO memory_fts(memory_fts) VALUES ('integrity-check')")
    db.close()
