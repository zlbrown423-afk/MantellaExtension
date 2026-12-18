"""Sensory awareness and knowledge boundaries (perception/senses.py, knowing.py, overhear.py).

Regression set for the user's brief of 2026-12-18: NPCs see only what is in front of them, hear and see
separately, catch only part of a conversation from a distance, and every piece of knowledge carries the way it
was acquired. Every rule is enforced in code; prompts only receive what the code allowed.
"""
import json
import sqlite3

import pytest

from src.http.communication_constants import communication_constants as comm_consts

from livingworld.harness import actors
from livingworld.harness.perception import KEY_EVENTS, grab, seen
from livingworld.harness.scripted_llm import ScriptedLLM
from livingworld.harness.session import HeadlessSession
from livingworld.initiative.observe import Actor, Observation
from livingworld.initiative import occasions as occ
from livingworld.integration import ENV_VAR, LivingWorld
from livingworld.memory import jobs
from livingworld.memory.recall import recall_for
from livingworld.perception import awareness, formation, knowing, overhear, senses
from livingworld.perception.records import parse_record
from livingworld.store.world_store import WorldStore

PLAYER = actors.player("Zachary Lex")
SVEN = actors.actor("Sven", 0x0001348B, 0x0001348C, 0, "Nord", "MaleYoungEager")


@pytest.fixture(autouse=True)
def living_world_inline(monkeypatch):
    monkeypatch.setenv(ENV_VAR, "1")
    monkeypatch.delenv(senses.ENV, raising=False)
    monkeypatch.setattr(LivingWorld, "start_workers", False)
    monkeypatch.setattr(jobs, "BACKOFF_SECONDS", (0, 0, 0, 0, 0))


def S(d, los=True, angle=None, asleep=False):
    return senses.Senses(d, los, angle, asleep)


# ---- 1. sight: line of sight, range, facing, sleep ----

def test_no_line_of_sight_means_nothing_seen_however_close():
    assert senses.sight(S(1.0, los=False)).level == "none"


def test_out_of_range_is_not_seen():
    assert senses.sight(S(25.0)).level == "none"


def test_behind_their_back_is_not_seen_for_an_instant_event():
    assert senses.sight(S(3.0, angle=160.0), instant=True).level == "none"


def test_corner_of_the_eye_is_unsure():
    look = senses.sight(S(3.0, angle=90.0), instant=True)
    assert look.level == "unclear" and look.confidence < 0.8


def test_a_lasting_state_ignores_facing():
    assert senses.sight(S(3.0, angle=170.0), instant=False).level == "clear"


def test_asleep_sees_nothing():
    assert senses.sight(S(2.0, asleep=True)).level == "none"


def test_older_builds_without_facing_keep_the_old_rule():
    assert senses.sight(S(3.0, angle=None), instant=True).level == "clear"


# ---- 2. hearing: bands, walls, loud sounds, sleep, attention ----

@pytest.mark.parametrize("d,los,level", [(3, True, "clear"), (7, True, "partial"), (14, True, "indistinct"),
                                         (25, True, "none"), (2, False, "clear"), (4, False, "partial"),
                                         (8, False, "indistinct"), (12, False, "none")])
def test_hearing_bands(d, los, level):
    assert senses.hearing(S(d, los)).level == level


def test_hearing_without_seeing():
    sight, hear = senses.can_perceive(S(4.0, los=False))
    assert sight.level == "none" and hear.level == "partial"


def test_loud_sounds_carry_further():
    assert senses.hearing(S(12.0, los=False), loud=True).level != "none"
    assert senses.hearing(S(12.0, los=False)).level == "none"


def test_sleepers_hear_only_loud_and_close():
    assert senses.hearing(S(2.0, asleep=True)).level == "none"
    assert senses.hearing(S(2.0, asleep=True), loud=True).level == "indistinct"


def test_attention_follows_personality_but_stays_small():
    nosy = senses.attention({"gossipy": 1.0, "anxiety": 0.9, "trusting": 0.1})
    easy = senses.attention({"gossipy": 0.0, "anxiety": 0.1, "trusting": 0.9})
    assert 1.0 < nosy <= 1.2 and 0.8 <= easy < 1.0 and senses.attention(None) == 1.0
    assert senses.hearing(S(10.5), attention_factor=nosy).level == "partial"
    assert senses.hearing(S(10.5), attention_factor=easy).level == "indistinct"


# ---- 3. the record format: facing and sleep ride on the line-of-sight field ----

def test_witness_field_carries_facing_and_sleep():
    rec = parse_record(grab(PLAYER, actors.gerdur(), None, 2.0, 3.5,
                            witnesses=[seen(actors.hod(), 4.0, angle=135.5, asleep=True)]))
    w = rec.witnesses[0]
    assert w.had_los and w.angle == 135.5 and w.asleep


def test_old_witness_field_still_parses():
    rec = parse_record(grab(PLAYER, actors.gerdur(), None, 2.0, 3.5, witnesses=[seen(actors.hod(), 4.0)]))
    assert rec.witnesses[0].angle is None and not rec.witnesses[0].asleep


def test_formation_uses_the_gate_and_the_switch_restores_the_old_rule(monkeypatch):
    rec = parse_record(grab(PLAYER, actors.gerdur(), None, 2.0, 3.5, witnesses=[seen(actors.hod(), 4.0, angle=150.0)]))
    assert formation.perceives(rec.witnesses[0], instant=True) is None
    monkeypatch.setenv(senses.ENV, "0")
    assert formation.perceives(rec.witnesses[0], instant=True) is not None


# ---- 4. events end to end: seen, heard only, not perceived ----

def hit(target, witnesses, key):
    return "|".join(["v=1", f"key={key}", "type=hit", "gt=3.5", "loc=Riverwood",
                     f"actor={_actor(PLAYER)}",
                     f"target={_actor(target)}", "item=Iron Sword", "via=assault"] + [f"w={w}" for w in witnesses])


def _actor(a):
    from livingworld.harness.perception import actor_field
    return actor_field(a)


def run_events(tmp_path, records):
    with HeadlessSession(str(tmp_path), ScriptedLLM(replies=["Hm."])) as s:
        s.start([PLAYER, actors.gerdur()], location="Riverwood", game_days=3.5, context_extra={KEY_EVENTS: records})
        s.continue_until_player_turn()
        s.end(game_days=3.51)
        LivingWorld.latest.wait_for_jobs()
    conn = sqlite3.connect(tmp_path / "data" / "livingworld" / "HeadlessTest.sqlite")
    conn.row_factory = sqlite3.Row
    return conn


def npc(conn, name):
    return conn.execute("SELECT npc_id FROM npc WHERE display_name = ?", (name,)).fetchone()[0]


def test_a_blow_behind_a_wall_is_heard_not_seen(tmp_path):
    rec = hit(actors.hod(), [seen(SVEN, 4.0, los=False)], "hit-wall")
    conn = run_events(tmp_path, [rec])
    sven = npc(conn, "Sven")
    mem = conn.execute("SELECT content, source_kind, about_ids_json FROM memory WHERE owner_id = ?", (sven,)).fetchone()
    assert mem["source_kind"] == "heard"
    assert "couldn't see" in mem["content"] and "Zachary" not in mem["content"] and "Hod" not in mem["content"]
    assert json.loads(mem["about_ids_json"]) == []
    # not a witness: no event_witness row, so no claim, no "I saw it myself", no gossip as a witness
    assert conn.execute("SELECT 1 FROM event_witness WHERE npc_id = ?", (sven,)).fetchone() is None
    assert conn.execute("SELECT 1 FROM knowledge WHERE holder_id = ? AND origin = 'witnessed'", (sven,)).fetchone() is None
    assert conn.execute("SELECT 1 FROM relationship_change WHERE from_id = ?", (sven,)).fetchone() is None


def test_a_blow_behind_their_back_is_heard_not_seen(tmp_path):
    rec = hit(actors.hod(), [seen(SVEN, 3.0, angle=170.0)], "hit-back")
    conn = run_events(tmp_path, [rec])
    sven = npc(conn, "Sven")
    assert conn.execute("SELECT source_kind FROM memory WHERE owner_id = ?", (sven,)).fetchone()[0] == "heard"


def test_a_blow_in_front_of_them_is_seen(tmp_path):
    rec = hit(actors.hod(), [seen(SVEN, 3.0, angle=10.0)], "hit-front")
    conn = run_events(tmp_path, [rec])
    sven = npc(conn, "Sven")
    assert conn.execute("SELECT source_kind FROM memory WHERE owner_id = ?", (sven,)).fetchone()[0] == "witnessed"
    assert conn.execute("SELECT how FROM event_witness WHERE npc_id = ?", (sven,)).fetchone()[0] == "saw"


def test_a_quiet_grab_behind_a_wall_leaves_nothing(tmp_path):
    rec = grab(PLAYER, actors.gerdur(), None, 2.0, 3.5, key="grab-wall", witnesses=[seen(SVEN, 3.0, los=False)])
    conn = run_events(tmp_path, [rec])
    row = conn.execute("SELECT npc_id FROM npc WHERE display_name = 'Sven'").fetchone()
    assert row is None or conn.execute("SELECT 1 FROM memory WHERE owner_id = ?", (row[0],)).fetchone() is None


def test_far_out_of_earshot_leaves_nothing(tmp_path):
    rec = hit(actors.hod(), [seen(SVEN, 24.0, los=False)], "hit-far")
    conn = run_events(tmp_path, [rec])
    row = conn.execute("SELECT npc_id FROM npc WHERE display_name = 'Sven'").fetchone()
    assert row is None or conn.execute("SELECT 1 FROM memory WHERE owner_id = ?", (row[0],)).fetchone() is None


# ---- 5. knowledge source classes in every recalled line ----

def test_source_classes_cover_both_columns():
    assert knowing.source_class(source_kind="heard") == "heard"
    assert knowing.source_class(origin="rumor") == "rumor"
    assert knowing.source_class(origin="self") == "participated"
    assert knowing.source_class() == "unknown"
    assert set(knowing.SOURCE_CLASSES) >= {"witnessed", "overheard", "told", "rumor", "inferred", "unknown"}


def test_overheard_and_read_no_longer_credit_the_teller_with_overhearing():
    assert knowing.fact_line("Hilde overheard that Hod's wife is Gerdur", "overheard", "Hilde", "Hod", None, "wife",
                             "Gerdur") == "I overheard Hilde say that Hod's wife is Gerdur"
    assert knowing.fact_line("x", "read", "Hilde", "Hod", None, "wife", "Gerdur").startswith("I read, in something Hilde wrote")


def test_speculation_is_never_shown_as_knowledge():
    line = knowing.fact_line("I know Hod's mood is angry", "inferred", None, "Hod", None, "mood", "angry")
    assert line == "I suspect, but do not know, that Hod's mood is angry"
    belief = "I am convinced, though I have never proved it, that Hod's honesty is low"
    assert knowing.fact_line(belief, "inferred", None, "Hod", None, "belief:honesty", "low") == belief


def test_memory_tags_say_how_each_memory_was_come_by():
    assert knowing.memory_tag("heard") == ", I heard it but did not see it"
    assert "guess" in knowing.memory_tag("inferred")
    assert knowing.memory_tag(None) == ""


def test_secondhand_wording_by_route():
    assert knowing.secondhand_line("rumor", "Hilde", "Hod drinks", "I believe it.").endswith("It is only a rumour; I did not see it.")
    assert knowing.secondhand_line("overheard", "Hilde", "Hod drinks", "I believe it.").startswith("I overheard Hilde")
    assert knowing.secondhand_line("told", "Hilde", "Hod drinks", "I believe it.").startswith("Hilde told me")


def test_switch_off_restores_old_wording(monkeypatch):
    monkeypatch.setenv(senses.ENV, "0")
    assert knowing.memory_tag("heard") == ""
    assert knowing.fact_line("old", "inferred", None, "Hod", None, "mood", "angry") == "old"
    assert knowing.heard_origins_sql() == "'told'"


def test_recall_labels_inferred_facts_and_heard_memories(tmp_path):
    store = WorldStore(str(tmp_path / "w.sqlite"))
    with store.transaction() as db:
        tl = db.execute("SELECT timeline_id FROM timeline WHERE is_active = 1").fetchone()[0]
        a = db.execute("INSERT INTO npc (plugin, base_form_id, display_name, is_player, created_gt)"
                       " VALUES ('Skyrim.esm', 1, 'Hilde', 0, 0)").lastrowid
        b = db.execute("INSERT INTO npc (plugin, base_form_id, display_name, is_player, created_gt)"
                       " VALUES ('Skyrim.esm', 2, 'Hod', 0, 0)").lastrowid
        db.execute("INSERT INTO knowledge (timeline_id, holder_id, subject_id, topic, predicate, value, origin,"
                   " confidence, learned_gt) VALUES (?,?,?,?,?,?, 'inferred', 0.5, 1.0)", (tl, a, b, None, "mood", "angry"))
        db.execute("INSERT INTO memory (timeline_id, owner_id, kind, content, about_ids_json, occurred_gt, importance,"
                   " valence, intensity, created_by, source_kind, confidence) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                   (tl, a, "episodic", "I heard a thump next door.", "[]", 1.0, 0.5, 0.0, 0.1, "perception", "heard", 0.5))
    r = recall_for(store, a, 1.1)
    text = r.text()
    assert "I suspect, but do not know, that Hod's mood is angry" in text
    assert "I heard it but did not see it) I heard a thump next door." in text
    assert "I know Hod" not in text


# ---- 6. partial overhearing ----

LINE = "Meet me behind the mill at midnight and bring the coin you owe the Black-Briar family"


def test_fragments_keep_only_part_and_mark_the_gaps():
    f = overhear.fragments(LINE, "s")
    kept = [w for w in f.split() if w != "..."]
    assert "..." in f and 0 < len(kept) < len(LINE.split())
    assert all(w.strip(",.") in LINE for w in kept)       # nothing reconstructed, nothing added
    assert overhear.fragments(LINE, "s") == f              # the same line always breaks the same way
    assert overhear.fragments("Hi.", "s") == "..."


def track(level_distance, los=True, asleep=False):
    t = overhear.OverhearTracker()
    t.start(7)
    t.note(7, 1, 100, "Zachary Lex", LINE, [(5, "Hilde", S(level_distance, los, None, asleep), 1.0)])
    return t


def test_clear_partial_indistinct_and_none():
    assert track(3).by[5].lines[0].text == LINE
    assert track(7).by[5].lines[0].level == "partial" and track(7).by[5].lines[0].text != LINE
    assert track(14).by[5].lines[0].text == ""
    assert 5 not in track(30).by
    assert 5 not in track(3, asleep=True).by


def test_unseen_speaker_is_someone():
    assert track(2, los=False).by[5].lines[0].speaker == "someone"
    assert track(2).by[5].lines[0].speaker == "Zachary Lex"


def test_late_joiner_gets_only_what_they_caught_before_joining():
    t = overhear.OverhearTracker()
    t.start(7)
    t.note(7, 1, 100, "Zachary Lex", LINE, [(5, "Hilde", S(7), 1.0)])
    t.note(7, 2, 101, "Lydia", "Aye, I'll keep watch by the door.", [(5, "Hilde", S(14), 1.0)])
    t.note(7, 3, 100, "Zachary Lex", "Hilde, come here a moment.", [])
    lines = t.join_lines(5, "Hilde", 2)
    assert "heard nothing else" in lines[0] and len(lines) == 3
    assert "only partly heard" in lines[1] and "too far off" in lines[2]
    assert "come here" not in " ".join(lines)
    assert t.join_lines(5, "Hilde", 0) == []     # a companion (heard it all) or someone there from the start


def test_overheard_memory_is_heard_not_told_and_says_that_is_all():
    t = track(7)
    text, importance = overhear.memory_text(t.by[5].lines, "Riverwood")
    assert "overheard some of a conversation between Zachary Lex in Riverwood" in text
    assert "That is all I heard of it." in text
    only_voices, _ = overhear.memory_text(track(14).by[5].lines, None)
    assert "couldn't make out the words" in only_voices


# ---- 7. the per-NPC sensory frame ----

def test_frame_tells_seen_from_unseen_and_asleep():
    near = senses.nearby_from_context([
        {"name": "Hilde", "distance": 3.0, "los": True, "angle": 20.0},
        {"name": "Sven", "distance": 4.0, "los": False},
        {"name": "Hod", "distance": 6.0, "los": True, "asleep": True},
        {"name": "Lydia", "distance": 1.0, "los": True}])
    lines = awareness.sense_lines(None, "Gerdur", {1: "Lydia"}, near)
    joined = " ".join(lines)
    assert "Hilde is about 3 m away, in plain view, and can see and hear this conversation." in joined
    assert "Sven is about 4 m away but out of sight" in joined and "Gerdur cannot see Sven" in joined
    assert "Hod is asleep nearby" in joined and "Lydia" not in joined


def test_frame_falls_back_when_the_game_sends_no_line_of_sight():
    near = senses.nearby_from_context([{"name": "Hilde", "distance": 3.0}])
    assert awareness.sense_lines(None, "Gerdur", {}, near) is None


# ---- 8. companion initiative shares the gate ----

def comp(form, dist, los):
    return Actor(form, f"Skyrim.esm|{form}", "Skyrim.esm", "0", "000000", f"C{form}", dist, los)


def test_initiative_crime_seen_needs_sight_and_crime_heard_names_nobody():
    obs = Observation("w", 3.5, 100.0, "Riverwood", "Riverwood", -1.0, False, 0, 600.0, frozenset(), {},
                      companions=[comp(1, 5.0, True), comp(2, 4.0, False), comp(3, 40.0, False)])
    found = occ.world_occasions(obs, occ.Recent(deltas={"Assaults": 1}))
    seen_ = [o for o in found if o.category == "crime_seen"]
    heard = [o for o in found if o.category == "crime_heard"]
    assert seen_ and seen_[0].perceivers == frozenset({1})
    assert heard and heard[0].perceivers == frozenset({2})
    assert "could not see" in heard[0].facts[0] and "who struck whom" in heard[0].facts[0]


# ---- 9. end to end: a bystander overhears part of a talk and keeps it as overheard ----

def test_bystander_overhears_part_and_remembers_it_as_heard(tmp_path):
    llm = ScriptedLLM(replies=["Aye, my Thane.", "As you say."])
    with HeadlessSession(str(tmp_path), llm) as s:
        # Hilde is met first so she has a row
        s.start([PLAYER, actors.actor("Hilde", 0x0001A6C0, 0x0001A6C2, 1, "Nord", "FemaleOldKindly")],
                location="Riverwood", game_days=3.0)
        s.continue_until_player_turn()
        s.end(game_days=3.01)
        nearby = {comm_consts.KEY_CONTEXT_NPCS_NEARBY: [
            {"name": "Hilde", "distance": 7.0, "los": True, "angle": 30.0, "asleep": False}]}
        s.start([PLAYER, actors.gerdur()], location="Riverwood", game_days=3.2, context_extra=nearby)
        s.continue_until_player_turn()
        s.say("Meet me behind the mill at midnight and bring the coin you owe me.", context_extra=nearby)
        prompt = llm.dialogue_calls[-1].system_prompt
        s.end(game_days=3.21)
        LivingWorld.latest.wait_for_jobs()
    assert "Hilde is about 7 m away, in plain view, and can see it and may catch parts of what is said." in prompt
    conn = sqlite3.connect(tmp_path / "data" / "livingworld" / "HeadlessTest.sqlite")
    hilde = conn.execute("SELECT npc_id FROM npc WHERE display_name = 'Hilde'").fetchone()[0]
    rows = conn.execute("SELECT content, source_kind FROM memory WHERE owner_id = ? AND created_by = 'perception'",
                        (hilde,)).fetchall()
    assert rows and rows[-1][1] == "heard" and "overheard" in rows[-1][0]
    assert "That is all I heard of it." in rows[-1][0]
    # fragments only: she did not get the whole sentence
    assert "Meet me behind the mill at midnight and bring the coin you owe me." not in rows[-1][0]
    # overhearing is not knowledge: no knowledge rows, no claims for her from it
    assert conn.execute("SELECT COUNT(*) FROM knowledge WHERE holder_id = ? AND origin = 'overheard'", (hilde,)).fetchone()[0] == 0
