"""Party command: a companion speaks for the player (livingworld/dialogue/party.py).

Speaker switching, identity isolation, conversation continuity and party availability, first as rules
(the words) and then end to end through a headless Mantella session with a scripted AI.
"""
import sqlite3

import pytest

from livingworld.dialogue import party
from livingworld.harness import actors
from livingworld.harness.scripted_llm import ScriptedLLM
from livingworld.harness.session import HeadlessSession
from livingworld.integration import ENV_VAR, LivingWorld
from src.http.communication_constants import communication_constants as comm_consts


@pytest.fixture(autouse=True)
def living_world_inline(monkeypatch):
    monkeypatch.setenv(ENV_VAR, "1")
    monkeypatch.setattr(LivingWorld, "start_workers", False)
    monkeypatch.delenv(party.ENV, raising=False)
    monkeypatch.delenv(party.ROUNDS_ENV, raising=False)
    monkeypatch.setenv(party.INTERJECT_ENV, "0")   # interjections have their own tests


PARTY = ["Lydia"]
OTHERS = ["Hulda"]


# ---- the words ---------------------------------------------------------------------------------

@pytest.mark.parametrize("line", [
    "Lydia, speak for me.",
    "Lydia, take over.",
    "Lydia, you talk to her.",
    "Lydia, question her.",
    "Lydia, ask her about the rooms.",
    "Lydia, ask Hulda about the dragon.",
    "Okay Lydia, you do the talking.",
    "Handle this, Lydia.",
    "Lydia speak on my behalf",
])
def test_handover_phrases(line):
    command = party.parse(line, PARTY, OTHERS)
    assert command is not None and command.kind == "delegate" and command.name == "Lydia", line


@pytest.mark.parametrize("line", [
    "Lydia, don't speak for me.",
    "Lydia, tell me about Whiterun.",
    "Hulda, ask Lydia about it.",          # Lydia is not the one spoken to
    "Can you take over the farm?",         # nobody addressed
    "I asked Lydia to take over yesterday.",
    "Lydia, ask yourself why.",
    "",
])
def test_lines_that_are_not_a_handover(line):
    command = party.parse(line, PARTY, OTHERS)
    assert command is None or command.kind != "delegate", line


@pytest.mark.parametrize("line", [
    "I'll handle this.", "Let me talk.", "That's enough, Lydia.", "I'll take it from here.",
    "I've got this.", "I can handle this.", "Let me do the talking.", "I'll speak for myself.",
])
def test_take_back_phrases(line):
    assert party.parse(line, PARTY, OTHERS) == party.Command("reclaim")


def test_i_can_alone_is_not_a_take_back():
    assert party.parse("I can pay for the room.", PARTY, OTHERS) is None


def test_a_named_target_wins():
    assert party.parse("Lydia, ask Hulda about rooms.", PARTY, ["Saadia", "Hulda"]).target == "Hulda"
    assert party.parse("Lydia, take over.", PARTY, OTHERS).target is None


def test_settings(monkeypatch):
    assert party.enabled() and party.rounds() == 2
    monkeypatch.setenv(party.ROUNDS_ENV, "9")
    assert party.rounds() == party.MAX_ROUNDS
    monkeypatch.setenv(party.ROUNDS_ENV, "x")
    assert party.rounds() == 2
    monkeypatch.setenv(party.ENV, "0")
    assert not party.enabled()


def test_silent_remark():
    assert party.is_silent("...") and party.is_silent(" - ") and not party.is_silent("Watch her prices.")


# ---- end to end --------------------------------------------------------------------------------

def follower(a):
    a[comm_consts.KEY_ACTOR_CUSTOMVALUES] = {party.FOLLOWER_KEY: True}
    return a


def lydia(follows=True):
    a = actors.actor("Lydia", 0x000A2C8E, 0x000A2C94, 1, "Nord", "FemaleEvenToned")
    return follower(a) if follows else a


def hulda():
    a = actors.actor("Hulda", 0x00013BA3, 0x0001A66E, 1, "Nord", "FemaleNord")
    a[comm_consts.KEY_ACTOR_CUSTOMVALUES] = {party.FOLLOWER_KEY: False}
    return a


class SpeakerLLM(ScriptedLLM):
    """Each NPC answers in their own words, so lines can be told apart: "<Name> line <n>"."""

    def _choose_reply(self, openai_messages):
        system = str(openai_messages[0].get("content", "")) if openai_messages else ""
        for name in ("Lydia", "Hulda", "Gerdur"):
            if f"You are {name}" in system:
                self.counts = getattr(self, "counts", {})
                self.counts[name] = self.counts.get(name, 0) + 1
                return f"{name} line {self.counts[name]}."
        return super()._choose_reply(openai_messages)


def calls_for(llm, name):
    return [c for c in llm.dialogue_calls if f"You are {name}" in c.system_prompt]


def speakers(lines):
    return [l.speaker for l in lines]


def bannered_mare(tmp_path, llm, cast=None):
    s = HeadlessSession(str(tmp_path), llm)
    s.__enter__()
    s.start(cast or [actors.player("Torvar"), hulda(), lydia()], location="The Bannered Mare", game_days=20.0)
    s.continue_until_player_turn()
    return s


def test_handover_lydia_speaks_first_then_hulda_answers_then_two_more_rounds(tmp_path):
    llm = SpeakerLLM()
    s = bannered_mare(tmp_path, llm)
    try:
        lines = s.say("Lydia, ask her about the rooms.")
        assert speakers(lines) == ["Lydia", "Hulda"] * 3            # 1 + 2 extra rounds, then the player
        first = calls_for(llm, "Lydia")[0].system_prompt
        assert "has asked you to speak for them to Hulda" in first and "ask her about the rooms" in first
        assert "Never speak as Torvar" in first
        assert "speaking to Hulda for Torvar" in calls_for(llm, "Lydia")[1].system_prompt   # the rounds after
        assert all("# Lydia speaks for Torvar" in c.system_prompt for c in calls_for(llm, "Hulda")[1:])
    finally:
        s.__exit__(None, None, None)


def test_take_back_returns_the_floor_to_the_player(tmp_path, monkeypatch):
    monkeypatch.setenv(party.ROUNDS_ENV, "0")
    llm = SpeakerLLM()
    s = bannered_mare(tmp_path, llm)
    try:
        assert speakers(s.say("Lydia, take over.")) == ["Lydia", "Hulda"]
        lines = s.say("I'll handle this. Hulda, how much for a room?")
        assert speakers(lines)[0] == "Hulda"
        assert "speak for" not in calls_for(llm, "Hulda")[-1].system_prompt.split("# Others present")[-1]
        assert "takes the talking back from Lydia" in calls_for(llm, "Hulda")[-1].all_text
    finally:
        s.__exit__(None, None, None)


def test_followers_do_not_answer_questions_meant_for_someone_else(tmp_path):
    llm = SpeakerLLM()
    s = bannered_mare(tmp_path, llm)
    try:
        for _ in range(3):
            assert speakers(s.say("Any news from the road?"))[0] == "Hulda"
        assert speakers(s.say("Lydia, what do you think?"))[0] == "Lydia"   # named: she answers
    finally:
        s.__exit__(None, None, None)


def test_identity_isolation_each_prompt_holds_one_identity(tmp_path):
    llm = SpeakerLLM()
    s = bannered_mare(tmp_path, llm)
    try:
        s.say("Lydia, speak for me.")
        for call in calls_for(llm, "Lydia"):
            assert "You are Hulda" not in call.system_prompt and "Auburn-titian" not in call.system_prompt
        for call in calls_for(llm, "Hulda"):
            assert "You are Lydia" not in call.system_prompt and "Blue-green eyes" not in call.system_prompt
    finally:
        s.__exit__(None, None, None)


def id_of(lw, name):
    with lw.store.reading() as db:
        return db.execute("SELECT npc_id FROM npc WHERE display_name = ?", (name,)).fetchone()[0]


def open_db(work_dir):
    conn = sqlite3.connect(work_dir / "data" / "livingworld" / "HeadlessTest.sqlite")
    conn.row_factory = sqlite3.Row
    return conn


def test_continuity_lines_are_stored_under_whoever_said_them(tmp_path, monkeypatch):
    monkeypatch.setenv(party.ROUNDS_ENV, "0")
    llm = SpeakerLLM()
    s = bannered_mare(tmp_path, llm)
    try:
        s.say("Lydia, ask her about the rooms.")
    finally:
        s.end(game_days=20.1)
        s.__exit__(None, None, None)
    db = open_db(tmp_path)
    rows = db.execute("SELECT n.display_name AS who, u.text FROM utterance u JOIN npc n ON n.npc_id = u.speaker_id"
                      " ORDER BY u.utt_id").fetchall()
    said = [(r["who"], r["text"]) for r in rows]
    assert ("Torvar", "Lydia, ask her about the rooms.") in said
    assert any(who == "Lydia" and text.startswith("Lydia line") for who, text in said)
    assert not any(who == "Torvar" and "line" in text and text != "Lydia, ask her about the rooms." for who, text in said)


def test_the_handover_is_heard_by_everyone_present(tmp_path, monkeypatch):
    monkeypatch.setenv(party.ROUNDS_ENV, "0")
    llm = SpeakerLLM()
    s = bannered_mare(tmp_path, llm)
    try:
        s.say("Lydia, take over.")
        assert "Torvar asks Lydia to speak to Hulda for them." in calls_for(llm, "Hulda")[-1].all_text
        assert "Torvar asks Lydia to speak to Hulda for them." in calls_for(llm, "Lydia")[-1].all_text
    finally:
        s.__exit__(None, None, None)


def test_a_non_follower_cannot_take_the_floor(tmp_path):
    llm = SpeakerLLM()
    s = bannered_mare(tmp_path, llm, [actors.player("Torvar"), hulda(), lydia(follows=False)])
    try:
        lines = s.say("Lydia, take over.")
        assert "speak for" not in " ".join(c.system_prompt for c in calls_for(llm, "Lydia"))
        assert len(lines) <= 2
    finally:
        s.__exit__(None, None, None)


def test_a_squad_member_counts_when_the_game_sends_no_flag(tmp_path, monkeypatch):
    monkeypatch.setenv(party.ROUNDS_ENV, "0")
    old = lydia(follows=False)
    old[comm_consts.KEY_ACTOR_CUSTOMVALUES] = {}
    llm = SpeakerLLM(rules=[])
    s = bannered_mare(tmp_path, llm, [actors.player("Torvar"), hulda(), old])
    try:
        lw = LivingWorld.latest
        lydia_id, player_id = id_of(lw, "Lydia"), id_of(lw, "Torvar")
        from livingworld.squad import service as squad_service
        with lw.store.transaction() as db:
            squad_service.ask(db, player_id, [lydia_id], 20.0)
            squad_service.answer(db, lydia_id, True, 20.0)
        assert speakers(s.say("Lydia, take over."))[:1] == ["Lydia"]
        assert "has asked you to speak for them" in calls_for(llm, "Lydia")[-1].system_prompt
    finally:
        s.__exit__(None, None, None)


def test_a_nearby_follower_is_called_over_first(tmp_path):
    llm = SpeakerLLM()
    with HeadlessSession(str(tmp_path), llm) as s:
        s.start([actors.player("Torvar"), hulda()], location="The Bannered Mare", game_days=20.0,
                context_extra={comm_consts.KEY_CONTEXT_NPCS_NEARBY: [{"name": "Lydia", "distance": 2.0, "follower": True}]})
        s.continue_until_player_turn()
        lines = s.say("Lydia, speak for me.")
        adds = [a for l in lines for a in l.actions if isinstance(a, dict) and a.get("identifier") == party.ADD_ACTION]
        assert adds == [party.add_action("Lydia")]
        floor = LivingWorld.latest._floor
        assert floor.delegate == "Lydia" and floor.target == "Hulda" and floor.waiting_to_join


def test_a_child_is_never_a_party_member(tmp_path):
    llm = SpeakerLLM()
    kid = follower(actors.actor("Lucia", 0x00003F5F, 0x00003F5E, 1, "Imperial", "FemaleChild"))
    s = bannered_mare(tmp_path, llm, [actors.player("Torvar"), hulda(), kid])
    try:
        lw = LivingWorld.latest
        kid_id = id_of(lw, "Lucia")
        with lw.store.transaction() as db:
            db.execute("UPDATE npc SET is_child = 1 WHERE npc_id = ?", (kid_id,))
        s.say("Lucia, speak for me.")
        assert LivingWorld.latest._floor.delegate is None
    finally:
        s.__exit__(None, None, None)


def test_switched_off_changes_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv(party.ENV, "0")
    llm = SpeakerLLM()
    s = bannered_mare(tmp_path, llm)
    try:
        s.say("Lydia, take over.")
        assert all("speak for" not in c.system_prompt for c in llm.dialogue_calls)
        assert LivingWorld.latest._floor.delegate is None
    finally:
        s.__exit__(None, None, None)


def test_one_on_one_talk_is_untouched(tmp_path):
    llm = SpeakerLLM()
    with HeadlessSession(str(tmp_path), llm) as s:
        s.start([actors.player("Torvar"), lydia()], location="Whiterun", game_days=20.0)
        s.continue_until_player_turn()
        lines = s.say("Lydia, take over.")
        assert speakers(lines) == ["Lydia"]
        assert LivingWorld.latest._floor.delegate is None     # nobody else to talk to


def test_interjection_is_rare_and_silence_is_dropped(tmp_path, monkeypatch):
    monkeypatch.setenv(party.INTERJECT_ENV, "2")

    class Quiet(SpeakerLLM):
        def _choose_reply(self, openai_messages):
            reply = super()._choose_reply(openai_messages)
            return "..." if reply.startswith("Lydia") else reply

    llm = Quiet()
    s = bannered_mare(tmp_path, llm)
    try:
        seen = [speakers(s.say("Any news from the road?")) for _ in range(4)]
        assert all(turn == ["Hulda"] for turn in seen)           # Lydia's "..." never reaches the game
        asked = [c for c in calls_for(llm, "Lydia") if "A remark, if you have one" in c.system_prompt]
        assert len(asked) == 2                                    # turns 2 and 4 only
    finally:
        s.__exit__(None, None, None)
