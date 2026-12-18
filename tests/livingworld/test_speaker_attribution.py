"""Speaker attribution and conversational identity (thread "Fix speaker attribution and identity", 2026-12-18).

Every dialogue turn has an authoritative speaker taken from the structured record (``UserMessage.speaker_id``,
each sentence's ``Character``, the ``utterance`` rows), never inferred from proximity, from names in the text,
from the last NPC named or the last NPC to arrive. Speaker, recipient and referenced people stay separate.

The ten scenarios of the brief are the ``test_s01`` ... ``test_s10`` tests below; each fails if attribution
goes wrong again. The remaining tests pin the parts they rest on (direct address vs mention, duplicate names,
summaries, joins).
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field

import pytest

from livingworld.dialogue import attribution
from livingworld.dialogue.attribution import PLAYER, Turn
from livingworld.harness import actors
from livingworld.harness.scripted_llm import ScriptedLLM
from livingworld.harness.session import HeadlessSession
from livingworld.integration import ENV_VAR, LivingWorld
from src.http.communication_constants import communication_constants as comm_consts

PLAYER_NAME = "Zachary"


@pytest.fixture(autouse=True)
def living_world_inline(monkeypatch):
    monkeypatch.setenv(ENV_VAR, "1")
    monkeypatch.setattr(LivingWorld, "start_workers", False)


def vex():
    return actors.actor("Vex", 0x0001CD90, 0x00028938, 1, "Imperial", "FemaleSultry")


def lydia():
    return actors.actor("Lydia", 0x000A2C8E, 0x000A2C94, 1, "Nord", "FemaleEvenToned")


def brynjolf():
    return actors.actor("Brynjolf", 0x0001B07D, 0x00020545, 0, "Nord", "MaleSlyCynical")


def guard(ref_id):
    return actors.actor("Whiterun Guard", 0x000A2C90 + ref_id, 0x000B0000 + ref_id, 0, "Nord", "MaleGuard")


@dataclass
class CastLLM(ScriptedLLM):
    """Replies chosen by who is speaking (the one-on-one prompt starts "You are <name>"), in order."""
    lines: dict[str, list[str]] = field(default_factory=dict)

    def _choose_reply(self, openai_messages):
        system = str(openai_messages[0].get("content", "")) if openai_messages else ""
        for name, queue in self.lines.items():
            if f"You are {name}" in system and queue:
                return queue.pop(0)
        return super()._choose_reply(openai_messages)


def speaker_of(call) -> str:
    for name in ("Vex", "Lydia", "Brynjolf", "Whiterun Guard"):
        if f"You are {name}" in call.system_prompt:
            return name
    return "?"


def db(work_dir) -> sqlite3.Connection:
    conn = sqlite3.connect(work_dir / "data" / "livingworld" / "HeadlessTest.sqlite")
    conn.row_factory = sqlite3.Row
    return conn


def utterances(work_dir, conv_id=None):
    with db(work_dir) as conn:
        conv_id = conv_id or conn.execute("SELECT MAX(conv_id) FROM conversation").fetchone()[0]
        return [dict(r) for r in conn.execute(
            "SELECT u.seq, s.display_name AS speaker, a.display_name AS addressee, u.text FROM utterance u"
            " JOIN npc s ON s.npc_id = u.speaker_id LEFT JOIN npc a ON a.npc_id = u.addressee_id"
            " WHERE u.conv_id = ? ORDER BY u.seq", (conv_id,))]


def participants(work_dir):
    with db(work_dir) as conn:
        conv_id = conn.execute("SELECT MAX(conv_id) FROM conversation").fetchone()[0]
        return {r[0] for r in conn.execute("SELECT n.display_name FROM participant p JOIN npc n ON n.npc_id = p.npc_id"
                                           " WHERE p.conv_id = ?", (conv_id,))}


def non_system(call) -> list[dict]:
    return [m for m in call.messages if m.get("role") != "system"]


def assistant_text(call) -> str:
    return "\n".join(str(m.get("content") or "") for m in call.messages if m.get("role") == "assistant")


def line_with(text: str, phrase: str) -> str:
    return next((l.strip() for l in text.splitlines() if phrase in l), "")


def nearby(*names):
    return {comm_consts.KEY_CONTEXT_NPCS_NEARBY: [{"name": n, "distance": 100 + 50 * i} for i, n in enumerate(names)]}


# ---- 1. Player speaks with Vex while Lydia is nearby ------------------------------------------------------------

def test_s01_vex_addresses_the_player_while_lydia_is_only_nearby(tmp_path):
    llm = CastLLM(lines={"Vex": ["What do you want?", "Then listen closely, friend."]})
    with HeadlessSession(str(tmp_path), llm) as s:
        s.start([actors.player(PLAYER_NAME), vex()], location="Ragged Flagon", game_days=5.0,
                context_extra=nearby("Lydia"))
        s.continue_until_player_turn()
        s.say("Hello Vex, any work for me?")
        s.end(game_days=5.1)

    assert {speaker_of(c) for c in llm.dialogue_calls} == {"Vex"}          # every reply generated as Vex
    assert "Lydia" not in participants(tmp_path)                            # presence is not participation
    rows = utterances(tmp_path)
    player_rows = [r for r in rows if r["speaker"] == PLAYER_NAME]
    assert player_rows and all(r["addressee"] == "Vex" for r in player_rows)
    assert all(r["addressee"] == PLAYER_NAME for r in rows if r["speaker"] == "Vex")
    last = llm.dialogue_calls[-1]
    text = "\n".join(str(m.get("content")) for m in non_system(last))
    assert "Nearby but not part of this conversation" in text               # the hint says they are not talking
    assert "Lydia:" not in text                                             # nothing is labelled as said by her


# ---- 2. Player mentions Lydia; Vex must not take Lydia as the speaker or the one spoken to ---------------------

def test_s02_a_mentioned_npc_is_neither_speaker_nor_addressee(tmp_path):
    llm = CastLLM(lines={"Vex": ["Hm.", "Lydia talks too much."], "Lydia": ["I did say that."]})
    with HeadlessSession(str(tmp_path), llm) as s:
        s.start([actors.player(PLAYER_NAME), vex(), lydia()], location="Ragged Flagon", game_days=5.0)
        s.continue_until_player_turn()
        before = len(llm.dialogue_calls)
        s.say("Vex, Lydia told me you have a job going.")
        s.end(game_days=5.1)

    turn_calls = llm.dialogue_calls[before:]
    assert speaker_of(turn_calls[0]) == "Vex"                               # addressed by name: Vex answers
    assert all(speaker_of(c) != "Lydia" for c in turn_calls)                # only mentioned: Lydia is not asked
    assert line_with(turn_calls[0].last_user_text, "job going").startswith(f"{PLAYER_NAME}:")   # the player's, by name
    row = [r for r in utterances(tmp_path) if "job going" in r["text"]][0]
    assert row["speaker"] == PLAYER_NAME and row["addressee"] == "Vex"


def test_s02b_mentioned_npc_is_recorded_as_referenced_not_participant():
    v, l, p = Person("Vex", "v"), Person("Lydia", "l"), Person(PLAYER_NAME, None, True)
    turns = attribution.build_turns(Thread(player_line("Lydia told me you have a job going.")),
                                    people=[v, l], player=p)
    assert turns[0].speaker_id == PLAYER
    assert turns[0].referenced_ids == (attribution.speaker_key(l),)
    assert turns[0].recipient_id != attribution.speaker_key(l)


# ---- 3. Lydia speaks, then the player: the player is the latest speaker ---------------------------------------

def test_s03_after_lydia_speaks_the_players_next_line_is_the_players(tmp_path):
    llm = CastLLM(lines={"Lydia": ["We should be careful in here."], "Vex": ["Careful is boring."]})
    with HeadlessSession(str(tmp_path), llm) as s:
        s.start([actors.player(PLAYER_NAME), vex(), lydia()], location="Ragged Flagon", game_days=5.0)
        s.continue_until_player_turn()
        s.say("Lydia, what do you think?")
        before = len(llm.dialogue_calls)
        s.say("And you, Vex?")
        s.end(game_days=5.1)

    vex_call = next(c for c in llm.dialogue_calls[before:] if speaker_of(c) == "Vex")
    lines = [l for l in vex_call.last_user_text.splitlines() if l.strip() and not l.startswith("(")]
    assert lines[-1] == f"{PLAYER_NAME}: And you, Vex?"                     # the latest line is the player's
    assert any(line == "Lydia: We should be careful in here." for m in non_system(vex_call)
               for line in str(m.get("content")).splitlines())


def test_s03b_latest_turn_from_the_record_is_the_player():
    v, l, p = Person("Vex", "v"), Person("Lydia", "l"), Person(PLAYER_NAME, None, True)
    turns = attribution.build_turns(Thread(npc_reply((l, "We should be careful.")), player_line("And you?")),
                                    people=[v, l], player=p)
    assert attribution.latest_speaker(turns).speaker_id == PLAYER
    assert [t.speaker_name for t in turns] == ["Lydia", PLAYER_NAME]


# ---- 4. Vex refers to something Lydia actually said -----------------------------------------------------------

def test_s04_vex_crediting_lydias_words_to_the_player_gets_a_private_correction(tmp_path):
    llm = CastLLM(lines={"Lydia": ["The bandits are camped by the old mill."],
                         "Vex": ["Well?", "Like you said, the bandits are camped by the old mill.", "Fine."]})
    with HeadlessSession(str(tmp_path), llm) as s:
        s.start([actors.player(PLAYER_NAME), vex(), lydia()], location="Ragged Flagon", game_days=5.0)
        s.continue_until_player_turn()
        s.say("Lydia, where are the bandits?")
        s.say("Vex, can we take them?")
        before = len(llm.dialogue_calls)
        s.say("Vex, what now?")
        s.end(game_days=5.1)

    vex_now = next(c for c in llm.dialogue_calls[before:] if speaker_of(c) == "Vex")
    assert "it was Lydia, not" in vex_now.all_text                           # Vex is told who really said it
    lydia_calls = [c for c in llm.dialogue_calls if speaker_of(c) == "Lydia"]
    assert all("it was Lydia, not" not in c.all_text for c in lydia_calls)  # ...and only Vex


def test_s04b_reference_checked_against_what_was_actually_said():
    v, l, p = Person("Vex", "v"), Person("Lydia", "l"), Person(PLAYER_NAME, None, True)
    turns = attribution.build_turns(Thread(npc_reply((l, "The bandits are camped by the old mill.")),
                                           player_line("We should rest first.")), people=[v, l], player=p)
    right = attribution.attributions_in("As Lydia said, the bandits are camped by the mill.", v, turns, [v, l, p])
    assert right and right[0].correct is True and right[0].actual.speaker_name == "Lydia"
    wrong = attribution.attributions_in("You told me the bandits are camped by the old mill.", v, turns, [v, l, p])
    assert wrong and wrong[0].correct is False and wrong[0].actual.speaker_name == "Lydia"
    assert "it was Lydia, not" in attribution.correction_note(wrong[0])
    unknown = attribution.attributions_in("Lydia said the moon is made of cheese wheels.", v, turns, [v, l, p])
    assert unknown and unknown[0].correct is None and attribution.correction_note(unknown[0]) is None


# ---- 5. Player leaves and comes back: who said what survives --------------------------------------------------

def test_s05_recap_after_leaving_keeps_every_speaker(tmp_path):
    llm = CastLLM(lines={"Lydia": ["I'll guard the door."], "Vex": ["Don't touch anything.", "You again."]})
    with HeadlessSession(str(tmp_path), llm) as s:
        s.start([actors.player(PLAYER_NAME), vex(), lydia()], location="Ragged Flagon", game_days=5.0)
        s.continue_until_player_turn()
        s.say("Lydia, watch the door.")
        s.say("Vex, I'll be careful.")
        s.end(game_days=5.05)
    with HeadlessSession(str(tmp_path), llm) as s:
        s.start([actors.player(PLAYER_NAME), vex()], location="Ragged Flagon", game_days=5.2)
        s.continue_until_player_turn()
        s.end(game_days=5.25)

    prompt = llm.dialogue_calls[-1].system_prompt
    assert "Lydia: I'll guard the door." in prompt                          # Lydia's line stays Lydia's
    assert "Vex (me): I'll guard the door." not in prompt
    assert f"{PLAYER_NAME}: Vex, I'll be careful." in prompt or "stranger" in prompt.lower()
    assert "Vex (me): Don't touch anything." in prompt


def test_s05b_recap_marks_my_lines_by_speaker_id_not_by_name():
    """Two people can share a display name ("Whiterun Guard"); only the NPC's own rows are "(me)"."""
    from livingworld.memory import recall as recall_mod

    class R:
        name, npc_id, recap = "Whiterun Guard", 7, []

    r = R()
    rows = [("Whiterun Guard", "Move along.", 5.0, 8), ("Whiterun Guard", "No lollygagging.", 4.9, 7),
            (PLAYER_NAME, "Anything to report?", 4.8, 1)]   # newest first, as _visible_lines returns them
    recall_mod._recap_lines(r, rows, 200)
    assert r.recap == [f"    {PLAYER_NAME}: Anything to report?", "    Whiterun Guard (me): No lollygagging.",
                       "    Whiterun Guard: Move along."]


# ---- 6. An observer knows only what they could hear -----------------------------------------------------------

def test_s06_a_late_joiner_hears_only_from_when_they_arrived(tmp_path):
    llm = CastLLM(lines={"Vex": ["Your secret is safe.", "Ask her yourself."], "Lydia": ["My Thane?"]})
    with HeadlessSession(str(tmp_path), llm) as s:
        s.start([actors.player(PLAYER_NAME), vex()], location="Ragged Flagon", game_days=5.0,
                context_extra=nearby("Lydia"))
        s.continue_until_player_turn()
        s.say("Vex, I stole the Jarl's crown.")
        s.continue_until_player_turn(actors=[actors.player(PLAYER_NAME), vex(), lydia()])
        s.say("Lydia, come here.")
        s.end(game_days=5.1)

    lydia_calls = [c for c in llm.dialogue_calls if speaker_of(c) == "Lydia"]
    assert lydia_calls
    assert all("Jarl's crown" not in c.all_text for c in lydia_calls)       # said before she was in earshot
    assert all("Lydia, come here." in c.all_text for c in lydia_calls)


# ---- 7. Group conversation: every turn keeps its real speaker -------------------------------------------------

def test_s07_group_turns_keep_their_speakers_in_views_log_and_summary(tmp_path):
    llm = CastLLM(lines={"Vex": ["I'll take the left.", "Agreed."], "Lydia": ["I'll take the right."]},
                  summary_reply="They planned the job.")
    with HeadlessSession(str(tmp_path), llm) as s:
        s.start([actors.player(PLAYER_NAME), vex(), lydia()], location="Ragged Flagon", game_days=5.0)
        s.continue_until_player_turn()
        s.say("Vex, Lydia, how do we split up?")
        s.say("Vex, ready?")
        s.end(game_days=5.1)

    rows = utterances(tmp_path)
    by_text = {r["text"]: r["speaker"] for r in rows}
    assert by_text.get("I'll take the left.") == "Vex" and by_text.get("I'll take the right.") == "Lydia"
    vex_last = [c for c in llm.dialogue_calls if speaker_of(c) == "Vex"][-1]
    assert "I'll take the left." in assistant_text(vex_last)                # own line as her own
    assert "I'll take the right." not in assistant_text(vex_last)           # Lydia's is never Vex's
    assert "Lydia: I'll take the right." in vex_last.all_text
    summaries = [c for c in llm.calls if c.kind == "request" and "I'll take the right." in c.all_text]
    assert summaries and all("Lydia: I'll take the right." in c.all_text for c in summaries)


# ---- 8. An NPC talked about over and over never becomes a participant -----------------------------------------

def test_s08_repeatedly_mentioned_npc_never_becomes_a_participant(tmp_path):
    llm = CastLLM(lines={"Vex": ["Brynjolf? What about him?", "He's busy.", "Drop it."]})
    with HeadlessSession(str(tmp_path), llm) as s:
        s.start([actors.player(PLAYER_NAME), vex()], location="Ragged Flagon", game_days=5.0,
                context_extra=nearby("Brynjolf"))
        s.continue_until_player_turn()
        s.say("Brynjolf sent me.")
        s.say("Brynjolf said you'd have work.")
        s.say("Is Brynjolf around?")
        s.end(game_days=5.1)

    assert {speaker_of(c) for c in llm.dialogue_calls} == {"Vex"}
    assert "Brynjolf" not in participants(tmp_path)
    assert all(r["addressee"] != "Brynjolf" for r in utterances(tmp_path))


def test_s08b_mentioned_npc_is_not_let_in_by_the_join_filter():
    from livingworld.dialogue.joins import keep_asked
    add = {"identifier": "mantella_npc_addtoconversation", "arguments": {"source": ["Brynjolf"]}}
    assert keep_asked([add], "Brynjolf said you'd have work.")[0] == []      # talk about him: not a call
    assert keep_asked([add], "Brynjolf, come here.")[0] == [add]             # spoken to: he may join
    assert keep_asked([add], "Bring Brynjolf over here.")[0] == [add]         # asked for: he may join


def test_s08c_registry_keeps_mentioned_nearby_and_participants_apart():
    from src.characters_manager import Characters
    chars = Characters()
    v, p = Person("Vex", "v"), Person(PLAYER_NAME, None, True)
    chars.add_or_update_character(p)
    chars.add_or_update_character(v)
    chars.set_nearby_npcs([{"name": "Lydia", "distance": 90}])
    b = Person("Brynjolf", "b")
    turns = attribution.build_turns(Thread(player_line("Brynjolf sent me."), player_line("Brynjolf again.")),
                                    people=[v, b], player=p)
    reg = attribution.ParticipantRegistry.from_characters(chars, turns)
    assert [c.name for c in reg.participants()] == ["Vex"]
    assert reg.role(attribution.speaker_key(b)) == "mentioned"
    assert reg.role("nearby:Lydia") == "observer"
    assert reg.role(PLAYER) == "player"


# ---- 9. Interrupted and resumed: a group that shrinks back to one NPC -----------------------------------------

def test_s09_after_lydia_leaves_her_lines_are_never_vexs_own(tmp_path):
    llm = CastLLM(lines={"Lydia": ["I'll keep watch outside."], "Vex": ["Good.", "Now we can talk."]},
                  summary_reply="They talked.")
    with HeadlessSession(str(tmp_path), llm) as s:
        s.start([actors.player(PLAYER_NAME), vex(), lydia()], location="Ragged Flagon", game_days=5.0)
        s.continue_until_player_turn()
        s.say("Lydia, keep watch.")
        s.continue_until_player_turn(actors=[actors.player(PLAYER_NAME), vex()])   # Lydia walks off
        before = len(llm.dialogue_calls)
        s.say("Vex, what now?")
        s.end(game_days=5.1)

    vex_call = llm.dialogue_calls[before]
    assert speaker_of(vex_call) == "Vex"
    assert "I'll keep watch outside." not in assistant_text(vex_call)       # was: shown as Vex's own words
    assert "Lydia: I'll keep watch outside." in vex_call.all_text
    assert line_with(vex_call.last_user_text, "what now").endswith(f"{PLAYER_NAME}: Vex, what now?")
    vex_summaries = [c for c in llm.calls if c.kind == "request" and "keep watch outside" in c.all_text
                     and "Vex" in c.system_prompt]
    assert all("Lydia: I'll keep watch outside." in c.all_text for c in vex_summaries)


def test_s09b_one_on_one_view_keeps_tool_history_and_forwards_new_messages(default_config):
    from src.llm.message_thread import message_thread
    from src.llm.messages import ToolMessage
    v, l = Person("Vex", "v"), Person("Lydia", "l")
    thread = message_thread(default_config, "system")
    thread.add_message(npc_reply((l, "I'll keep watch.")))
    thread.add_message(ToolMessage("call_1"))
    view = attribution.one_on_one_view(v, thread, default_config)
    roles = [m["role"] for m in view.get_openai_messages()]
    assert roles == ["system", "user", "tool"]
    view.add_message(ToolMessage("call_2"))
    assert len(thread) == 4                                                  # tool calls reach the real history


# ---- 10. A reply to an older statement finds its real speaker -------------------------------------------------

def test_s10_older_statement_resolves_to_its_speaker_not_the_previous_turn():
    v, l, p = Person("Vex", "v"), Person("Lydia", "l"), Person(PLAYER_NAME, None, True)
    turns = attribution.build_turns(Thread(
        npc_reply((l, "The guards change shift at midnight.")),
        player_line("Good to know. What about the vault?"),
        npc_reply((v, "The vault has a new lock.")),
        player_line("Can you pick it?"),
    ), people=[v, l], player=p)
    found = attribution.find_statement(turns, "guards change shift at midnight")
    assert found is not None and found.speaker_name == "Lydia"               # not the previous turn's speaker
    assert found is not turns[-1]
    ok = attribution.attributions_in("Lydia mentioned the guards change shift at midnight.", v, turns, [v, l, p])
    assert ok[0].correct is True
    assert attribution.find_statement(turns, "dragons attacked Helgen yesterday") is None   # unsure: no one


# ---- the pieces the scenarios rest on -------------------------------------------------------------------------

@pytest.mark.parametrize("text, addressed, referenced", [
    ("Lydia, come here.", ["Lydia"], []),
    ("Hey Lydia, what do you think?", ["Lydia"], []),
    ("What do you think, Lydia?", ["Lydia"], []),
    ("Lydia what do you think", ["Lydia"], []),
    ("Lydia did you see that?", ["Lydia"], []),
    ("Lydia did it.", [], ["Lydia"]),
    ("Lydia told me about the job.", [], ["Lydia"]),
    ("Ask Lydia about it.", [], ["Lydia"]),
    ("That's Lydia's sword.", [], ["Lydia"]),
    ("Vex, Lydia told me you have work.", ["Vex"], ["Lydia"]),
    ("Gerdur, Hod, has anyone been up there?", ["Gerdur", "Hod"], []),
    ("Lydia is coming with us.", [], ["Lydia"]),
    ("As I said, Lydia, we leave at dawn.", ["Lydia"], []),
])
def test_direct_address_is_told_apart_from_mention(text, addressed, referenced):
    people = [Person(n, n) for n in ("Vex", "Lydia", "Gerdur", "Hod")]
    assert [p.name for p in attribution.addressed_in(text, people)] == addressed
    assert [p.name for p in attribution.referenced_in(text, people)] == referenced


def test_two_npcs_with_the_same_name_never_share_lines():
    from livingworld.dialogue.group import thread_for
    from src.config.config_loader import ConfigLoader  # noqa: F401  (config comes from the fixture below)
    a, b = Person("Whiterun Guard", "g1"), Person("Whiterun Guard", "g2")
    assert attribution.speaker_key(a) != attribution.speaker_key(b)
    msg = npc_reply((a, "Halt."), (b, "Move along."))
    runs = attribution.own_and_foreign(msg, a)
    assert runs == [("assistant", "Halt."), ("user", "Whiterun Guard: Move along.")]


def test_mixed_speaker_message_is_labelled_even_in_one_on_one(default_config):
    from src.llm.messages import AssistantMessage
    msg = npc_reply((Person("Vex", "v"), "Fine."), (Person("Lydia", "l"), "Watch it."))
    msg.is_multi_npc_message = False
    text = msg.get_formatted_content()
    assert "Vex:" in text and "Lydia:" in text


def test_player_identity_is_stable():
    from src.llm.messages import UserMessage
    m = UserMessage(None, "Hello.", PLAYER_NAME)
    stand_in = UserMessage(None, "(Lydia goes on speaking.)", "", True)
    assert m.speaker_id == PLAYER and stand_in.speaker_id is None
    assert attribution.is_player_speech(m) and not attribution.is_player_speech(stand_in)
    assert attribution.speaker_key(Person(PLAYER_NAME, None, True)) == PLAYER == attribution.speaker_key(Person("Anyone", "x", True))


# ---- small fakes ----------------------------------------------------------------------------------------------

class Person:
    def __init__(self, name, ref_id, is_player=False):
        self.name, self.ref_id, self.is_player_character = name, ref_id, is_player

    def __repr__(self):
        return f"Person({self.name!r})"


class Thread(list):
    def __init__(self, *messages):
        super().__init__(messages)


def player_line(text):
    from src.llm.messages import UserMessage
    return UserMessage(None, text, PLAYER_NAME)


def npc_reply(*runs):
    from src.llm.messages import AssistantMessage
    from src.llm.sentence import Sentence
    from src.llm.sentence_content import SentenceContent, SentenceTypeEnum
    m = AssistantMessage()
    for who, text in runs:
        m.add_sentence(Sentence(SentenceContent(who, text, SentenceTypeEnum.SPEECH, False), "", 0))
    return m
