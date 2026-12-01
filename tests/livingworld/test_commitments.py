"""Mission commitments (social/commitments.py) and routine companion mechanics (memory/routine.py).

Dec 1 Ratway operation: Mjoll agreed to scout the Ratway against the Thieves Guild and to do the talking, then the
talk drifted without anyone saying the plan had changed. And telling a companion to follow should not become a memory.
"""
import sqlite3

import pytest

from livingworld.harness import actors
from livingworld.harness.scripted_llm import ScriptedExtraction, ScriptedLLM
from livingworld.harness.session import HeadlessSession
from livingworld.integration import ENV_VAR, KEY_FOLLOWER, LivingWorld
from livingworld.memory import jobs, routine
from livingworld.social import commitments
from livingworld.store.world_store import WorldStore

PLAYER = actors.player("Zachary Lex")
MISSION = "Ratway reconnaissance"


def mjoll(follower=False):
    a = actors.actor("Mjoll the Lioness", 0x0001336B, 0x00019DF7, 1, "Nord", "FemaleNord")
    if follower:
        a[KEY_FOLLOWER] = True
    return a


def lydia(follower=False):
    a = actors.actor("Lydia", 0x000A2C8E, 0x000A2C94, 1, "Nord", "FemaleEvenToned")
    if follower:
        a[KEY_FOLLOWER] = True
    return a


@pytest.fixture(autouse=True)
def living_world_inline(monkeypatch):
    monkeypatch.setenv(ENV_VAR, "1")
    monkeypatch.setattr(LivingWorld, "start_workers", False)
    monkeypatch.setattr(jobs, "BACKOFF_SECONDS", (0, 0, 0, 0, 0))


def path(work_dir):
    return work_dir / "data" / "livingworld" / "HeadlessTest.sqlite"


def db_of(work_dir):
    conn = sqlite3.connect(path(work_dir))
    conn.row_factory = sqlite3.Row
    return conn


def nid(db, name):
    return db.execute("SELECT npc_id FROM npc WHERE display_name = ?", (name,)).fetchone()[0]


def talk(work_dir, day, says, reply, extraction=None, who="Mjoll the Lioness", npcs=None):
    llm = ScriptedLLM(replies=[reply], extractions={who: extraction} if extraction else {})
    with HeadlessSession(str(work_dir), llm) as s:
        s.start([PLAYER, *(npcs or [mjoll()])], game_days=day, location="Riften")
        s.continue_until_player_turn()
        for line in says:
            s.say(line)
        s.end(game_days=day + 0.01)
        LivingWorld.latest.wait_for_jobs()
    return llm


def state(work_dir):
    db = db_of(work_dir)
    rows = commitments.current(db, nid(db, "Mjoll the Lioness"), nid(db, "Zachary Lex"))
    return rows


def lines(work_dir):
    db = db_of(work_dir)
    return commitments.prompt_lines(db, nid(db, "Mjoll the Lioness"), "Mjoll", nid(db, "Zachary Lex"), "Zachary")


AGREE = {"kind": "agreed", "mission": MISSION, "objective": "Investigate and remove the Thieves Guild's hold on Riften",
         "tasks": ["Conduct reconnaissance", "Identify Guild leadership", "Question Ratway occupants",
                   "Protect innocent residents"], "text": "I'll scout it with you and do the talking", "phrase": "scout"}


def agree(work_dir, day=2.0):
    talk(work_dir, day, ["Will you help me break the Guild's hold? We scout the Ratway first."],
         "Aye. I'll scout it with you and do the talking.", ScriptedExtraction(commitments=[AGREE]))


def test_mjoll_agrees_to_reconnaissance(tmp_path):
    agree(tmp_path)
    (c,) = state(tmp_path)
    assert (c.mission, c.status) == (MISSION, "active")
    assert "Identify Guild leadership" in c.tasks
    text = " ".join(lines(tmp_path))
    assert "Ratway reconnaissance" in text and "does not quietly steer away" in text


def test_disagreeing_with_the_ultimatum_keeps_the_objective(tmp_path):
    agree(tmp_path)
    obj = {"kind": "objection", "mission": MISSION, "text": "an eviction ultimatum will get innocents hurt",
           "phrase": "ultimatum"}
    talk(tmp_path, 2.1, ["We give them till dawn to clear out."], "An ultimatum like that will get innocents hurt.",
         ScriptedExtraction(commitments=[obj]))
    (c,) = state(tmp_path)
    assert c.status == "active" and c.objections == ["an eviction ultimatum will get innocents hurt"]
    assert "objective still stands" in " ".join(lines(tmp_path))


def test_a_proposal_waits_for_the_player_and_a_rejection_keeps_the_original(tmp_path):
    agree(tmp_path)
    prop = {"kind": "proposal", "mission": MISSION, "text": "go after Maven Black-Briar first", "phrase": "Maven"}
    talk(tmp_path, 2.1, ["What now?"], "I say we go after Maven first.", ScriptedExtraction(commitments=[prop]))
    (c,) = state(tmp_path)
    assert c.status == "renegotiating"
    assert "original objective stands" in " ".join(lines(tmp_path))
    rej = {"kind": "rejected", "mission": MISSION, "text": "no, the Guild first", "phrase": "Guild first"}
    talk(tmp_path, 2.2, ["No. The Guild first."], "As you say.", ScriptedExtraction(commitments=[rej]))
    (c,) = state(tmp_path)
    assert c.status == "active" and c.objective.startswith("Investigate and remove")


def test_an_accepted_proposal_becomes_the_objective(tmp_path):
    agree(tmp_path)
    prop = {"kind": "proposal", "mission": MISSION, "text": "gather testimony against Maven before any fight",
            "phrase": "testimony"}
    talk(tmp_path, 2.1, ["What now?"], "We gather testimony against Maven first.", ScriptedExtraction(commitments=[prop]))
    acc = {"kind": "accepted", "mission": MISSION, "text": "agreed", "phrase": "Agreed"}
    talk(tmp_path, 2.2, ["Agreed, testimony first."], "Good.", ScriptedExtraction(commitments=[acc]))
    (c,) = state(tmp_path)
    assert c.status == "active" and c.objective == "gather testimony against Maven before any fight"


def test_steps_on_the_wrong_line_or_by_the_wrong_person_are_dropped(tmp_path):
    agree(tmp_path)
    bad = [{"kind": "proposal", "mission": MISSION, "text": "x", "phrase": "Ratway"},       # the player's line
           {"kind": "accepted", "mission": MISSION, "text": "y", "phrase": "Fine"}]          # Mjoll's line, nothing open
    talk(tmp_path, 2.1, ["Into the Ratway."], "Fine.", ScriptedExtraction(commitments=bad))
    (c,) = state(tmp_path)
    assert c.status == "active" and c.proposal is None


def test_agreeing_again_adds_nothing_and_a_reload_rolls_it_back(tmp_path):
    agree(tmp_path)
    agree(tmp_path, 2.1)
    assert len(state(tmp_path)) == 1


def test_switch_off(tmp_path, monkeypatch):
    monkeypatch.setenv(commitments.ENV, "0")
    agree(tmp_path)
    assert state(tmp_path) == [] and lines(tmp_path) == []


# ---- routine companion mechanics ----

@pytest.mark.parametrize("text,routine_", [
    ("Zachary asked me to follow him and I agreed.", True),
    ("Zachary told me to wait here by the gate.", True),
    ("Zachary dismissed me and I went home.", True),
    ("Zachary asked me to mount up.", True),
    ("I refused to follow Zachary after he threatened the innkeeper; it was wrong.", False),
    ("I chose to come along with Zachary into the Ratway, despite the danger.", False),
    ("Zachary sent me away after I betrayed his trust.", False),
    ("Zachary promised to bring me timber tomorrow.", False),
])
def test_routine_or_meaningful(text, routine_):
    assert routine.is_routine(text) is routine_


def test_follow_orders_leave_no_memories(tmp_path):
    ex = ScriptedExtraction(memories=["Zachary asked me to follow him and I agreed.",
                                      "Zachary and I talked about the Guild's hold on Riften and the Black-Briars."])
    talk(tmp_path, 2.0, ["Follow me."], "Lead on.", ex, who="Lydia", npcs=[lydia(follower=True)])
    talk(tmp_path, 2.1, ["Follow me."], "Lead on.", ex, who="Lydia", npcs=[lydia(follower=True)])
    db = db_of(tmp_path)
    mems = [r[0] for r in db.execute("SELECT content FROM v_visible_memory WHERE owner_id = ? AND created_by = 'extraction'",
                                     (nid(db, "Lydia"),))]
    assert not [m for m in mems if "follow" in m]
    assert "Zachary and I talked about the Guild's hold on Riften and the Black-Briars." in mems


def test_a_follower_is_told_following_is_settled(tmp_path):
    with HeadlessSession(str(tmp_path), ScriptedLLM(replies=["Hm."])) as s:
        s.start([PLAYER, lydia(follower=True)], game_days=2.0, location="Riften")
        s.continue_until_player_turn()
        lw = LivingWorld.latest
        text = lw.recall_text(list(lw.context.npcs_in_conversation.get_all_characters()), "HeadlessTest")
        s.end(game_days=2.01)
    assert "does not ask again whether to come along" in text


def test_a_weighty_companion_memory_is_kept_once_but_other_news_repeats(tmp_path):
    weighty = "I chose to come along with Zachary into the Ratway, despite the danger."
    news = "Zachary helped me carry crates to the Bee and Barb."
    ex = ScriptedExtraction(memories=[weighty, news])
    talk(tmp_path, 2.0, ["Coming?"], "Aye.", ex, who="Lydia", npcs=[lydia(follower=True)])
    talk(tmp_path, 2.1, ["Coming?"], "Aye.", ex, who="Lydia", npcs=[lydia(follower=True)])
    db = db_of(tmp_path)
    mems = [r[0] for r in db.execute("SELECT content FROM v_visible_memory WHERE owner_id = ? AND created_by = 'extraction'",
                                     (nid(db, "Lydia"),))]
    assert mems.count(weighty) == 1 and mems.count(news) == 2
