"""Memory provenance (memory/provenance.py): what an NPC saw or took part in never turns into hearsay.

Dec 1: Mjoll answered Zachary's proclamation to Delvin in the Ragged Flagon, yet later "remembered" being told about
it and not seeing it herself.
"""
import sqlite3

import pytest

from livingworld.harness import actors
from livingworld.harness.perception import KEY_EVENTS, grab, seen
from livingworld.harness.scripted_llm import ScriptedExtraction, ScriptedLLM
from livingworld.harness.session import HeadlessSession
from livingworld.integration import ENV_VAR, KEY_FOLLOWER, LivingWorld
from livingworld.memory import jobs, provenance
from livingworld.memory.recall import recall_for
from livingworld.social import claims
from livingworld.store.world_store import WorldStore

PLAYER = actors.player("Zachary Lex")
PROCLAIM = "Delvin Mallory, by this proclamation the Ratway is put on notice."


def mjoll(follower=False):
    a = actors.actor("Mjoll the Lioness", 0x0001A6A9, 0x0001A6AB, 1, "Nord", "FemaleNord")
    if follower:
        a[KEY_FOLLOWER] = True
    return a


def delvin():
    return actors.actor("Delvin Mallory", 0x0001B07C, 0x0001B07E, 0, "Breton", "MaleSlyCynical")


def lydia(follower=False):
    a = actors.actor("Lydia", 0x000A2C8E, 0x000A2C94, 1, "Nord", "FemaleEvenToned")
    if follower:
        a[KEY_FOLLOWER] = True
    return a


def vex():
    return actors.actor("Vex", 0x0001CD90, 0x0001CD92, 1, "Imperial", "FemaleCondescending")


@pytest.fixture(autouse=True)
def living_world_inline(monkeypatch):
    monkeypatch.setenv(ENV_VAR, "1")
    monkeypatch.setattr(LivingWorld, "start_workers", False)
    monkeypatch.setattr(jobs, "BACKOFF_SECONDS", (0, 0, 0, 0, 0))


def world(work_dir):
    return work_dir / "data" / "livingworld" / "HeadlessTest.sqlite"


def open_db(work_dir) -> sqlite3.Connection:
    conn = sqlite3.connect(world(work_dir))
    conn.row_factory = sqlite3.Row
    return conn


def nid(db, name):
    return db.execute("SELECT npc_id FROM npc WHERE display_name = ?", (name,)).fetchone()[0]


def talk(work_dir, npcs, day, llm=None, says=(), late=None, records=None):
    """``late``: actors added to the conversation after the player's first line."""
    llm = llm or ScriptedLLM(replies=["Hm."])
    with HeadlessSession(str(work_dir), llm) as s:
        s.start([PLAYER, *npcs], game_days=day, location="Ragged Flagon", context_extra={KEY_EVENTS: records or []})
        s.continue_until_player_turn()
        for i, line in enumerate(says):
            s.say(line)
            if i == 0 and late:
                s.continue_until_player_turn(actors=[PLAYER, *npcs, *late])
        s.end(game_days=day + 0.01)
        LivingWorld.latest.wait_for_jobs()
    return llm


def proclamation_report(phrase):
    return {"about": "Zachary Lex", "did": "announced the Proclamation to Delvin", "valence": -0.2, "phrase": phrase}


def heard_lines(work_dir, holder, day):
    store = WorldStore(str(world(work_dir)))
    db = open_db(work_dir)
    r = recall_for(store, nid(db, holder), day, nid(db, "Zachary Lex"), mark_rehearsed=False)
    return r.heard


def told_copies(db, holder):
    return db.execute("SELECT * FROM v_claim_knowledge WHERE holder_id = ? AND origin = 'told'",
                      (nid(db, holder),)).fetchall()


# ---- the listening window ----

def test_a_companion_added_late_heard_the_proclamation(tmp_path):
    talk(tmp_path, [delvin()], 2.0, says=[PROCLAIM, "Think on it."], late=[mjoll(follower=True)])
    db = open_db(tmp_path)
    conv = db.execute("SELECT MAX(conv_id) FROM conversation").fetchone()[0]
    joined = db.execute("SELECT joined_seq FROM participant WHERE conv_id = ? AND npc_id = ?",
                        (conv, nid(db, "Mjoll the Lioness"))).fetchone()[0]
    assert joined == 0


def test_a_stranger_added_late_did_not_hear_what_came_before(tmp_path):
    talk(tmp_path, [delvin()], 2.0, says=[PROCLAIM, "Think on it."], late=[vex()])
    db = open_db(tmp_path)
    conv = db.execute("SELECT MAX(conv_id) FROM conversation").fetchone()[0]
    joined = db.execute("SELECT joined_seq FROM participant WHERE conv_id = ? AND npc_id = ?",
                        (conv, nid(db, "Vex"))).fetchone()[0]
    proclaimed = db.execute("SELECT seq FROM utterance WHERE conv_id = ? AND text LIKE '%proclamation%'",
                            (conv,)).fetchone()[0]
    assert joined >= proclaimed


def test_a_companion_hears_the_whole_conversation_others_only_their_span():
    from livingworld.dialogue.group import heard_spans

    class Chars:
        def get_participation_log(self):
            return [("join", "Delvin Mallory", 1), ("join", "Vex", 5), ("join", "Mjoll the Lioness", 7)]

    class C:
        def __init__(self, name, ref):
            self.name, self.ref_id, self.is_player_character = name, ref, False

    lw = LivingWorld.__new__(LivingWorld)
    lw._followers = {"01A6AB": True}
    lw.squad, lw.store, lw._npc_ids = False, None, {}
    assert heard_spans(Chars(), "Vex", 10) == [(5, 10)]
    assert not lw.hears_whole_conversation(C("Vex", "01CD92"))
    assert lw.hears_whole_conversation(C("Mjoll the Lioness", "01A6AB"))      # a companion: from the start


# ---- reports ----

def test_participant_in_the_proclamation_holds_no_hearsay(tmp_path):
    talk(tmp_path, [mjoll(), delvin()], 2.0)
    llm = ScriptedLLM(replies=["Bold words."],
                      extractions={"Mjoll the Lioness": ScriptedExtraction(reports=[proclamation_report("by this proclamation")])})
    talk(tmp_path, [mjoll(), delvin()], 2.1, llm=llm, says=[PROCLAIM])
    db = open_db(tmp_path)
    assert told_copies(db, "Mjoll the Lioness") == []
    assert not any("did not see it myself" in line for line in heard_lines(tmp_path, "Mjoll the Lioness", 2.2))


def test_retelling_after_the_fact_to_someone_who_was_there_is_not_hearsay(tmp_path):
    talk(tmp_path, [mjoll(), delvin()], 2.0, says=[PROCLAIM])
    llm = ScriptedLLM(replies=["I was there."],
                      extractions={"Mjoll the Lioness": ScriptedExtraction(reports=[proclamation_report("delivered")])})
    talk(tmp_path, [mjoll()], 2.05, llm=llm, says=["We announced the proclamation to Delvin, you heard it."])
    db = open_db(tmp_path)
    assert told_copies(db, "Mjoll the Lioness") == []


def test_someone_who_was_not_there_holds_it_as_hearsay(tmp_path):
    talk(tmp_path, [mjoll(), delvin()], 2.0, says=[PROCLAIM])
    llm = ScriptedLLM(replies=["Is that so?"],
                      extractions={"Lydia": ScriptedExtraction(reports=[proclamation_report("announced")])})
    talk(tmp_path, [lydia()], 2.05, llm=llm, says=["I announced the proclamation to Delvin earlier."])
    db = open_db(tmp_path)
    assert len(told_copies(db, "Lydia")) == 1
    assert any("did not see it myself" in line for line in heard_lines(tmp_path, "Lydia", 2.1))


def test_hearing_from_another_npc_is_hearsay_and_contradictory_reports_both_stay(tmp_path):
    talk(tmp_path, [mjoll(), lydia(), vex()], 2.0)
    r1 = {"about": "Zachary Lex", "did": "killed a troll in the Rift", "valence": 0.4, "phrase": "troll"}
    r2 = {"about": "Zachary Lex", "did": "ran from a troll in the Rift", "valence": -0.3, "phrase": "ran"}
    llm = ScriptedLLM(replies=["Hm."], extractions={"Mjoll the Lioness": ScriptedExtraction(reports=[r1])})
    with HeadlessSession(str(tmp_path), llm) as s:
        s.start([PLAYER, mjoll(), lydia()], game_days=2.5)
        s.continue_until_player_turn()
        s.end(game_days=2.51)
        LivingWorld.latest.wait_for_jobs()
    db = open_db(tmp_path)
    # stage the two tellers' lines directly: the report validator only needs a real line by each teller
    conv = db.execute("SELECT MAX(conv_id) FROM conversation").fetchone()[0]
    store = WorldStore(str(world(tmp_path)))
    with store.transaction() as w:
        mj, ly, vx, zl = (nid(w, n) for n in ("Mjoll the Lioness", "Lydia", "Vex", "Zachary Lex"))
        tl = w.execute("SELECT timeline_id FROM conversation WHERE conv_id = ?", (conv,)).fetchone()[0]
        for teller, rep in ((ly, r1), (vx, r2)):
            cid = w.execute("INSERT INTO claim (timeline_id, subject_id, act, detail, valence, magnitude, game_time)"
                            " VALUES (?,?,?,?,?,?,?)", (tl, zl, "reported", rep["did"], rep["valence"], 0.4, 2.5)).lastrowid
            claims.hear(w, tl, mj, teller, {"claim_id": cid, "subject_id": zl, "act": "reported", "object_id": None,
                                            "valence": rep["valence"]}, None, 1.0, 0.4, 2.5)
    db = open_db(tmp_path)
    copies = told_copies(db, "Mjoll the Lioness")
    assert {c["detail"] for c in copies} == {"killed a troll in the Rift", "ran from a troll in the Rift"}
    assert {c["told_by_id"] for c in copies} == {nid(db, "Lydia"), nid(db, "Vex")}


# ---- never downgrade ----

def test_a_witness_never_gets_a_told_copy_of_what_they_saw(tmp_path):
    talk(tmp_path, [mjoll(), lydia()], 2.0)
    rec = grab(PLAYER, lydia(), "NPC L Forearm [LLar]", 4.0, 2.2, key="gp1", witnesses=[seen(mjoll(), 3.0)])
    talk(tmp_path, [mjoll(), lydia()], 2.2, records=[rec])
    db = open_db(tmp_path)
    claim = db.execute("SELECT claim_id, subject_id, act, object_id, valence FROM claim WHERE act = 'grabbed'").fetchone()
    assert claim is not None
    store = WorldStore(str(world(tmp_path)))
    with store.transaction() as w:
        tl = w.execute("SELECT timeline_id FROM timeline WHERE is_active = 1").fetchone()[0]
        out = claims.hear(w, tl, nid(w, "Mjoll the Lioness"), nid(w, "Lydia"), dict(claim), None, 1.0, 0.4, 2.3)
    assert out is None
    assert told_copies(open_db(tmp_path), "Mjoll the Lioness") == []


def test_a_hearsay_row_written_before_the_fix_reads_as_being_there(tmp_path, monkeypatch):
    """The Dec 1 row: a told copy already in the database for a proclamation she heard (late joiner, old build)."""
    monkeypatch.setenv(provenance.ENV, "0")      # store it the way the old build did
    llm = ScriptedLLM(replies=["Hm."],
                      extractions={"Mjoll the Lioness": ScriptedExtraction(reports=[proclamation_report("we told him")])})
    talk(tmp_path, [delvin()], 2.0, llm=llm, says=[PROCLAIM, "Well, we told him."], late=[mjoll()])
    db = open_db(tmp_path)
    assert len(told_copies(db, "Mjoll the Lioness")) == 1
    old = heard_lines(tmp_path, "Mjoll the Lioness", 2.1)
    assert any("did not see it myself" in line for line in old)
    monkeypatch.setenv(provenance.ENV, "1")
    new = heard_lines(tmp_path, "Mjoll the Lioness", 2.1)
    assert new and all("did not see it myself" not in line for line in new)
    assert any("I was there" in line for line in new)


@pytest.mark.parametrize("did,line,there", [
    ("announced the Proclamation to Delvin", PROCLAIM, True),
    ("announced the Proclamation to Delvin", "We announced the proclamation to Delvin yesterday.", False),
    ("helped Gerdur fix the mill wheel", "I helped Gerdur fix the mill wheel yesterday.", False),
    ("threatened Delvin", "I bought bread.", False),
])
def test_line_is_the_act_or_a_telling(did, line, there):
    assert (provenance.matches(did, line) and not provenance.narrates(did, line)) is there
