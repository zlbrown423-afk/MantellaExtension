"""Established local knowledge (social/data/riften.json) and knowledge isolation (2026-12-01 audit, issue 3)."""
import sqlite3

import pytest

from livingworld.harness import actors
from livingworld.harness.scripted_llm import Fact, ScriptedExtraction, ScriptedLLM
from livingworld.harness.session import HeadlessSession
from livingworld.integration import ENV_VAR, LivingWorld
from livingworld.memory import jobs
from livingworld.memory.recall import recall_for
from livingworld.social import seed
from livingworld.store.world_store import WorldStore

PLAYER = actors.player("Zachary Lex")


def mjoll():   # real base and ref ids, as the seed matches them
    return actors.actor("Mjoll the Lioness", 0x0001336B, 0x00019DF7, 1, "Nord", "FemaleNord")


def aerin():
    return actors.actor("Aerin", 0x00013346, 0x00019DF8, 0, "Imperial", "MaleEvenToned")


def lydia():
    return actors.actor("Lydia", 0x000A2C8E, 0x000A2C94, 1, "Nord", "FemaleEvenToned")


def delvin():
    return actors.actor("Delvin Mallory", 0x0001CB78, 0x0001DA41, 0, "Breton", "MaleSlyCynical")


def brynjolf():
    return actors.actor("Brynjolf", 0x0001B07D, 0x00020545, 0, "Nord", "MaleSlyCynical")


@pytest.fixture(autouse=True)
def living_world_inline(monkeypatch):
    monkeypatch.setenv(ENV_VAR, "1")
    monkeypatch.setattr(LivingWorld, "start_workers", False)
    monkeypatch.setattr(jobs, "BACKOFF_SECONDS", (0, 0, 0, 0, 0))


def db_of(work_dir):
    conn = sqlite3.connect(work_dir / "data" / "livingworld" / "HeadlessTest.sqlite")
    conn.row_factory = sqlite3.Row
    return conn


def talk(work_dir, npcs, day, llm=None, says=()):
    with HeadlessSession(str(work_dir), llm or ScriptedLLM(replies=["Hm."])) as s:
        s.start([PLAYER, *npcs], game_days=day, location="Riften")
        s.continue_until_player_turn()
        for line in says:
            s.say(line)
        s.end(game_days=day + 0.01)
        LivingWorld.latest.wait_for_jobs()


def facts(work_dir, name):
    db = db_of(work_dir)
    row = db.execute("SELECT npc_id FROM npc WHERE display_name = ?", (name,)).fetchone()
    return [r[0] for r in db.execute("SELECT prompt_line FROM v_known_facts WHERE holder_id = ?", (row[0],))]


def test_mjoll_knows_the_flagon_is_the_guilds_and_her_own_stand(tmp_path):
    talk(tmp_path, [mjoll(), lydia(), delvin()], 2.0)
    mine = " ".join(facts(tmp_path, "Mjoll the Lioness"))
    assert "Ragged Flagon" in mine and "Thieves Guild" in mine and "will not make peace" in mine
    assert "Delvin" not in mine                       # no Guild member's name from the seed
    assert facts(tmp_path, "Lydia") == []             # not a Riftener: knows none of it
    assert facts(tmp_path, "Delvin Mallory") == []    # his own bio is not copied anywhere


def test_the_seed_is_written_once_and_never_over_what_was_learnt(tmp_path):
    talk(tmp_path, [mjoll()], 2.0)
    talk(tmp_path, [mjoll()], 2.1)
    db = db_of(tmp_path)
    assert db.execute("SELECT COUNT(*) FROM knowledge WHERE topic = 'the Ragged Flagon'").fetchone()[0] == 1
    assert db.execute("SELECT COUNT(*) FROM seed_applied WHERE kind = 'knowledge'").fetchone()[0] == 3


def test_switch_off_writes_none(tmp_path, monkeypatch):
    monkeypatch.setenv(seed.COMMON_KNOWLEDGE_ENV, "0")
    talk(tmp_path, [mjoll(), aerin()], 2.0)
    assert facts(tmp_path, "Mjoll the Lioness") == []


def test_what_one_npc_learns_stays_with_them(tmp_path):
    talk(tmp_path, [mjoll(), lydia(), delvin(), brynjolf()], 2.0)
    fact = Fact(about="Delvin Mallory", predicate="guild_role", value="gives out the Guild's jobs",
                said_by="Delvin Mallory", phrase="jobs")
    llm = ScriptedLLM(replies=["Aye, I hand out the jobs."],
                      extractions={"Brynjolf": ScriptedExtraction(facts=[fact])})
    with HeadlessSession(str(tmp_path), llm) as s:
        s.start([PLAYER, delvin(), brynjolf()], game_days=2.2, location="Ragged Flagon")
        s.continue_until_player_turn()
        s.say("Who runs things here?")
        s.end(game_days=2.21)
        LivingWorld.latest.wait_for_jobs()
    assert any("guild_role" in f for f in facts(tmp_path, "Brynjolf"))
    assert not any("guild_role" in f for f in facts(tmp_path, "Mjoll the Lioness"))
    store = WorldStore(str(tmp_path / "data" / "livingworld" / "HeadlessTest.sqlite"))
    db = db_of(tmp_path)
    mj = db.execute("SELECT npc_id FROM npc WHERE display_name = 'Mjoll the Lioness'").fetchone()[0]
    assert "guild_role" not in recall_for(store, mj, 2.3, mark_rehearsed=False).text()


def test_mavens_hold_on_the_guard_is_a_conviction_not_a_fact(tmp_path):
    """Evidence layer E0: Mjoll is sure of it, but nobody has proved it; the line must not read as known fact."""
    talk(tmp_path, [mjoll(), aerin()], 2.0)
    mine = [f for f in facts(tmp_path, "Mjoll the Lioness") if "Maven" in f]
    assert mine and all(f.startswith("I am convinced, though I have never proved it") for f in mine)
    assert "protection is Maven" in mine[0]
