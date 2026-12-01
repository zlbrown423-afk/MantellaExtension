"""Contact intent (perception/contact.py): a bump is not an attack.

Dec 1 Ratway session: two unarmed contacts with Lydia and Marcurio left Mjoll remembering Zachary "hitting" them,
judging him quick to violence and trusting him less. Real attacks must still count.
"""
import sqlite3

import pytest

from livingworld.harness import actors
from livingworld.harness.perception import KEY_EVENTS, hit, seen
from livingworld.harness.scripted_llm import ScriptedLLM
from livingworld.harness.session import HeadlessSession
from livingworld.integration import ENV_VAR, LivingWorld
from livingworld.memory import jobs
from livingworld.perception import contact
from livingworld.perception.records import parse_record

PLAYER = actors.player("Zachary Lex")


def lydia():
    return actors.actor("Lydia", 0x000A2C8E, 0x000A2C94, 1, "Nord", "FemaleEvenToned")


def marcurio():
    return actors.actor("Marcurio", 0x000B9986, 0x000B9988, 0, "Imperial", "MaleYoungEager")


def mjoll():
    return actors.actor("Mjoll the Lioness", 0x0001A6A9, 0x0001A6AB, 1, "Nord", "FemaleNord")


def bandit():
    return actors.actor("Bandit", 0x00039CFC, 0x0F039CFC, 0, "Nord", "MaleBrute")


@pytest.fixture(autouse=True)
def living_world_inline(monkeypatch):
    monkeypatch.setenv(ENV_VAR, "1")
    monkeypatch.setattr(LivingWorld, "start_workers", False)
    monkeypatch.setattr(jobs, "BACKOFF_SECONDS", (0, 0, 0, 0, 0))


def talk(work_dir, npcs, day, records=None):
    with HeadlessSession(str(work_dir), ScriptedLLM(replies=["Hm."])) as s:
        s.start([PLAYER, *npcs], game_days=day, context_extra={KEY_EVENTS: records or []})
        s.continue_until_player_turn()
        s.end(game_days=day + 0.01)
        LivingWorld.latest.wait_for_jobs()


def open_db(work_dir) -> sqlite3.Connection:
    conn = sqlite3.connect(work_dir / "data" / "livingworld" / "HeadlessTest.sqlite")
    conn.row_factory = sqlite3.Row
    return conn


def nid(db, name):
    return db.execute("SELECT npc_id FROM npc WHERE display_name = ?", (name,)).fetchone()[0]


def opinion_of_player(db, holder):
    row = db.execute("SELECT trust, fear FROM v_relationship WHERE from_id = ? AND to_id = ?",
                     (nid(db, holder), nid(db, "Zachary Lex"))).fetchone()
    return (row["trust"], row["fear"]) if row else (0.0, 0.0)


def gentleness(db, holder):
    row = db.execute("SELECT value FROM v_standing WHERE holder_id = ? AND subject_id = ? AND domain = 'gentleness'",
                     (nid(db, holder), nid(db, "Zachary Lex"))).fetchone()
    return row[0] if row else 0.0


def memories(db, owner):
    return [r[0] for r in db.execute("SELECT content FROM v_visible_memory WHERE owner_id = ? AND created_by = 'perception'",
                                     (nid(db, owner),))]


def intents(db):
    return [r[0] for r in db.execute("SELECT json_extract(payload_json, '$.intent') FROM world_event"
                                     " WHERE type = 'violence' ORDER BY event_id")]


def watched(day, *victims, **contact_fields):
    return [hit(PLAYER, v, day, via="conversation", witnesses=[seen(mjoll(), 3.0)], **contact_fields)
            for v in victims]


# ---- the classifier on its own ----

@pytest.mark.parametrize("fields,via,intent", [
    ({}, "assault", contact.INTENTIONAL),
    ({}, "conversation", contact.AMBIGUOUS),                                   # older game build
    ({"pre": 1, "hp0": 1, "hp1": 0.5}, "conversation", contact.DEFENSIVE),
    ({"hp0": 1, "hp1": 1, "src": "unarmed", "team": 1, "drawn": 0}, "conversation", contact.COLLISION),
    ({"hp0": 1, "hp1": 0.99, "src": "weapon", "team": 1, "drawn": 1}, "conversation", contact.ACCIDENTAL),
    ({"hp0": 1, "hp1": 0.88, "src": "weapon", "team": 1, "drawn": 1, "vc": "player"}, "conversation", contact.INTENTIONAL),
    ({"hp0": 1, "hp1": 0.98, "src": "weapon", "team": 0, "drawn": 1}, "conversation", contact.AMBIGUOUS),
    ({"hp0": 1, "hp1": 0.8, "src": "weapon", "team": 0, "drawn": 1}, "conversation", contact.INTENTIONAL),
    ({"hp0": 1, "hp1": 0.9, "src": "weapon", "team": 1, "streak": 3}, "conversation", contact.INTENTIONAL),
    ({"hp0": 1, "hp1": 0.97, "src": "unarmed", "pa": 1, "team": 0}, "conversation", contact.INTENTIONAL),
    ({"hp0": "x", "hp1": None}, "conversation", contact.AMBIGUOUS),
])
def test_classify(fields, via, intent):
    record = parse_record(hit(PLAYER, lydia(), 1.0, via=via, **{k: v for k, v in fields.items() if v is not None}))
    assert contact.classify(record).intent == intent


def test_switch_off_makes_every_hit_an_attack(monkeypatch):
    monkeypatch.setenv(contact.ENV, "0")
    record = parse_record(hit(PLAYER, lydia(), 1.0, via="conversation", hp0=1, hp1=1, src="unarmed", team=1))
    assert contact.classify(record).intent == contact.INTENTIONAL


# ---- through the pipeline ----

def test_bumping_lydia_and_marcurio_leaves_no_violence(tmp_path):
    talk(tmp_path, [lydia(), marcurio(), mjoll()], 3.0)
    recs = watched(3.2, lydia(), marcurio(), hp0=1, hp1=1, src="unarmed", team=1, drawn=0)
    talk(tmp_path, [lydia(), marcurio(), mjoll()], 3.2, records=recs)
    db = open_db(tmp_path)
    assert intents(db) == [contact.COLLISION, contact.COLLISION]      # kept for the record
    assert memories(db, "Mjoll the Lioness") == [] and memories(db, "Lydia") == []
    assert opinion_of_player(db, "Mjoll the Lioness") == (0.0, 0.0) or opinion_of_player(db, "Mjoll the Lioness")[0] == 0
    assert gentleness(db, "Mjoll the Lioness") == 0
    assert db.execute("SELECT COUNT(*) FROM claim WHERE act = 'hit'").fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM v_belief").fetchone()[0] == 0


def test_accidental_contact_with_a_drawn_weapon(tmp_path):
    talk(tmp_path, [marcurio(), mjoll()], 3.0)
    talk(tmp_path, [marcurio(), mjoll()], 3.2,
         records=watched(3.2, marcurio(), hp0=1, hp1=0.995, src="weapon", team=1, drawn=1))
    db = open_db(tmp_path)
    assert intents(db) == [contact.ACCIDENTAL]
    assert memories(db, "Mjoll the Lioness") == []


def test_deliberate_strike_on_lydia_is_still_an_attack(tmp_path):
    talk(tmp_path, [lydia(), mjoll()], 3.0)
    talk(tmp_path, [lydia(), mjoll()], 3.2,
         records=watched(3.2, lydia(), hp0=1, hp1=0.85, src="unarmed", team=1, drawn=0, vc="player"))
    db = open_db(tmp_path)
    assert intents(db) == [contact.INTENTIONAL]
    assert any("hit Lydia" in m for m in memories(db, "Mjoll the Lioness"))
    assert opinion_of_player(db, "Mjoll the Lioness")[0] < 0
    assert gentleness(db, "Mjoll the Lioness") < 0
    assert db.execute("SELECT COUNT(*) FROM claim WHERE act = 'hit'").fetchone()[0] == 1


def test_attacking_a_hostile_who_was_already_fighting_is_defensive(tmp_path):
    talk(tmp_path, [mjoll()], 3.0)
    talk(tmp_path, [mjoll()], 3.2, records=[hit(PLAYER, bandit(), 3.2, via="conversation", pre=1, hp0=1, hp1=0.6,
                                                 witnesses=[seen(mjoll(), 3.0)])])
    db = open_db(tmp_path)
    assert intents(db) == [contact.DEFENSIVE]
    assert memories(db, "Mjoll the Lioness") == []


def test_repeated_collisions_never_add_up(tmp_path):
    talk(tmp_path, [lydia(), mjoll()], 3.0)
    for i in range(10):
        day = 3.2 + i * 0.002
        talk(tmp_path, [lydia(), mjoll()], day,
             records=watched(day, lydia(), hp0=1, hp1=1, src="unarmed", team=1, drawn=0))
    db = open_db(tmp_path)
    assert intents(db) == [contact.COLLISION] * 10
    assert memories(db, "Mjoll the Lioness") == []
    assert gentleness(db, "Mjoll the Lioness") == 0
    assert opinion_of_player(db, "Mjoll the Lioness")[0] == 0


def test_ambiguous_contact_is_remembered_once_without_a_verdict(tmp_path):
    talk(tmp_path, [mjoll()], 3.0)
    stranger = actors.actor("Bersi Honey-Hand", 0x0001335E, 0x00013360, 0, "Nord", "MaleCommoner")
    for i in range(3):
        day = 3.2 + i * 0.01
        talk(tmp_path, [mjoll()], day, records=[hit(PLAYER, stranger, day, via="conversation", hp0=1, hp1=0.98,
                                                    src="weapon", team=0, drawn=1, witnesses=[seen(mjoll(), 3.0)])])
    db = open_db(tmp_path)
    assert intents(db) == [contact.AMBIGUOUS] * 3
    mine = memories(db, "Mjoll the Lioness")
    assert len(mine) == 1 and "couldn't tell" in mine[0]
    row = db.execute("SELECT interpretation FROM v_visible_memory WHERE owner_id = ? AND created_by = 'perception'",
                     (nid(db, "Mjoll the Lioness"),)).fetchone()
    assert row[0] is None
    assert gentleness(db, "Mjoll the Lioness") == 0
    assert db.execute("SELECT COUNT(*) FROM relationship_change WHERE cause_event_id IN"
                      " (SELECT event_id FROM world_event WHERE type = 'violence')").fetchone()[0] == 0


def test_an_older_build_hit_in_conversation_is_ambiguous_but_an_assault_still_counts(tmp_path):
    talk(tmp_path, [lydia(), mjoll()], 3.0)
    talk(tmp_path, [lydia(), mjoll()], 3.2, records=[
        hit(PLAYER, lydia(), 3.2, via="conversation", witnesses=[seen(mjoll(), 3.0)]),
        hit(PLAYER, lydia(), 3.21, via="assault", witnesses=[seen(mjoll(), 3.0)])])
    db = open_db(tmp_path)
    assert intents(db) == [contact.AMBIGUOUS, contact.INTENTIONAL]
    assert gentleness(db, "Mjoll the Lioness") < 0


# ---- correcting a hit stored before contact intent existed (perception/reclassify.py) ----

def test_reclassify_hides_and_voids_with_history_and_undo(tmp_path):
    from livingworld.perception import reclassify
    talk(tmp_path, [lydia(), marcurio(), mjoll()], 3.0)
    # stored the way the Dec 1 build did: every conversation hit was an assault
    talk(tmp_path, [lydia(), marcurio(), mjoll()], 3.2, records=[
        hit(PLAYER, lydia(), 3.2, via="assault", witnesses=[seen(mjoll(), 3.0)]),
        hit(PLAYER, marcurio(), 3.21, via="assault", witnesses=[seen(mjoll(), 3.0)])])
    db = open_db(tmp_path)
    events = [r[0] for r in db.execute("SELECT event_id FROM world_event WHERE type = 'violence' ORDER BY event_id")]
    assert gentleness(db, "Mjoll the Lioness") <= -0.5   # two events, each capped at 0.25 (social/evidence.py)
    assert db.execute("SELECT COUNT(*) FROM v_belief WHERE holder_id = ?", (nid(db, "Mjoll the Lioness"),)).fetchone()[0]
    trust_before = opinion_of_player(db, "Mjoll the Lioness")[0]
    assert trust_before < 0
    counts = {t: db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
              for t in ("memory", "knowledge", "relationship_change", "standing_change", "belief", "world_event")}

    plans = []
    for e in events:
        p = reclassify.plan(db, e, contact.COLLISION)
        assert p.memories and p.relationship_changes and p.standing_changes
        plans.append(reclassify.apply(db, p, "player confirmed: followers bumped in the Ratway"))
    db.commit()
    assert memories(db, "Mjoll the Lioness") == []
    assert gentleness(db, "Mjoll the Lioness") == 0
    assert opinion_of_player(db, "Mjoll the Lioness")[0] == pytest.approx(0, abs=1e-9)
    assert db.execute("SELECT COUNT(*) FROM v_belief WHERE holder_id = ?", (nid(db, "Mjoll the Lioness"),)).fetchone()[0] == 0
    assert reclassify.candidates(db) == []
    # nothing deleted: every table holds at least what it held, beliefs gained the "no longer held" rows
    for t, n in counts.items():
        assert db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] >= n
    assert db.execute("SELECT COUNT(*) FROM event_reclass").fetchone()[0] == 2

    with pytest.raises(ValueError):
        reclassify.plan(db, events[0], contact.COLLISION)          # already corrected
    reclassify.undo(db, plans[0].reclass_id, "changed my mind")
    db.commit()
    assert any("hit Lydia" in m for m in memories(db, "Mjoll the Lioness"))
    assert gentleness(db, "Mjoll the Lioness") < 0
    with pytest.raises(ValueError):
        reclassify.undo(db, plans[0].reclass_id, "again")


def test_reclassify_cli_dry_run_changes_nothing(tmp_path, capsys):
    from livingworld.perception import reclassify
    talk(tmp_path, [lydia(), mjoll()], 3.0)
    talk(tmp_path, [lydia(), mjoll()], 3.2, records=[hit(PLAYER, lydia(), 3.2, via="conversation", hp0=1, hp1=0.8,
                                                         src="weapon", team=0, witnesses=[seen(mjoll(), 3.0)])])
    world = str(tmp_path / "data" / "livingworld" / "HeadlessTest.sqlite")
    assert reclassify.main([world, "--list"]) == 0
    out = capsys.readouterr().out
    event = int(out.split()[0])
    assert reclassify.main([world, str(event), "accidental"]) == 0
    assert "not applied" in capsys.readouterr().out
    db = open_db(tmp_path)
    assert db.execute("SELECT COUNT(*) FROM event_reclass").fetchone()[0] == 0
    assert memories(db, "Mjoll the Lioness")
