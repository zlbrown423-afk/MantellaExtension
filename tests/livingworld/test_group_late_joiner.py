"""Group talk: a speaker sees only what was said while they were there.

Before this, ``group.thread_for`` replayed the whole conversation to every speaker, so an NPC who joined
halfway (called over, or added by a spell) "knew" everything said before they arrived. Mantella's own
summaries already cut each NPC's thread at their join / leave indexes; the per-speaker AI view now does too.
"""
from livingworld.dialogue.group import heard_spans, thread_for
from src.characters_manager import Characters
from src.llm.message_thread import message_thread
from src.llm.messages import UserMessage


class Who:
    def __init__(self, name, ref_id="x", is_player=False):
        self.name, self.ref_id, self.is_player_character = name, ref_id, is_player


class Log:
    def __init__(self, log):
        self.log = log

    def get_participation_log(self):
        return list(self.log)


def said(config, text):
    m = UserMessage(config, text, "Torvar")
    return m


def thread_text(who, thread, config, spans):
    return "\n".join(m["content"] for m in thread_for(who, "prompt", thread, config, [], spans).get_openai_messages())


def conversation(config):
    thread = message_thread(config, "system")                        # 0
    thread.add_message(said(config, "My secret: I stole the claw."))   # 1
    thread.add_message(said(config, "Hulda, any rooms free?"))         # 2
    thread.add_message(said(config, "Lydia, come here."))              # 3 the line that calls her over
    thread.add_message(said(config, "Ask her about the rooms."))       # 4 Lydia joined at 4
    return thread


def test_a_late_joiner_does_not_hear_what_was_said_before_she_came(default_config):
    thread = conversation(default_config)
    spans = heard_spans(Log([("join", "Hulda", 0), ("join", "Lydia", 4)]), "Lydia", len(thread))
    assert spans == [(4, 5)]
    lydia = thread_text(Who("Lydia"), thread, default_config, spans)
    assert "stole the claw" not in lydia and "any rooms free" not in lydia
    assert "Lydia, come here." in lydia            # she heard the line that called her over
    assert "Ask her about the rooms." in lydia


def test_someone_there_from_the_start_hears_everything(default_config):
    thread = conversation(default_config)
    spans = heard_spans(Log([("join", "Hulda", 0), ("join", "Lydia", 4)]), "Hulda", len(thread))
    hulda = thread_text(Who("Hulda"), thread, default_config, spans)
    assert "stole the claw" in hulda and "Ask her about the rooms." in hulda


def test_after_leaving_nothing_more_is_heard(default_config):
    thread = conversation(default_config)
    spans = heard_spans(Log([("join", "Hod", 0), ("leave", "Hod", 2), ("join", "Hod", 4)]), "Hod", len(thread))
    assert spans == [(0, 2), (4, 5)]
    hod = thread_text(Who("Hod"), thread, default_config, spans)
    assert "stole the claw" in hod
    assert "any rooms free" not in hod
    assert "Lydia, come here." in hod and "Ask her about the rooms." in hod


def test_no_log_entry_means_the_old_behaviour(default_config):
    thread = conversation(default_config)
    assert heard_spans(Log([]), "Lydia", len(thread)) is None
    assert heard_spans(object(), "Lydia", len(thread)) is None
    assert "stole the claw" in thread_text(Who("Lydia"), thread, default_config, None)


def test_real_characters_log_is_read(default_config, example_skyrim_npc_character, another_example_skyrim_npc_character):
    chars = Characters()
    chars.add_or_update_character(example_skyrim_npc_character, 0)
    chars.add_or_update_character(another_example_skyrim_npc_character, 7)
    assert heard_spans(chars, another_example_skyrim_npc_character.name, 9) == [(7, 9)]
