"""Context-aware speech normalization and intent (livingworld/speech, Issue 8).

The cases from the brief (section G): mispronounced NPC names, similar-sounding places, modern military
words, complex companion orders, noisy microphone input, homophones, sarcasm and profanity, orders to
several NPCs, and ambiguous orders with materially different meanings. Then end to end through a headless
Mantella session: the NPC hears the corrected line, the raw one is kept in the audit log, consequential
actions wait for clarification, and the switch turns it all off.
"""
import json
import os

import pytest

from livingworld import speech
from livingworld.harness import actors
from livingworld.harness.scripted_llm import ScriptedLLM
from livingworld.harness.session import HeadlessSession
from livingworld.integration import ENV_VAR, LivingWorld
from livingworld.speech import audit, intent, lexicon, quality, safeguard, vocabulary
from livingworld.speech.layer import SpeechLayer
from livingworld.speech.normalize import APPLY, Person, SpeechContext, normalize

LYDIA = Person("Lydia", "female", "Lydia is a housecarl sworn to the Thane of Whiterun, a trained warrior.")
HULDA = Person("Hulda", "female", "Hulda is the innkeeper of the Bannered Mare in Whiterun.")
FAENDAL = Person("Faendal", "male", "Faendal is a Wood Elf hunter and archer living in Riverwood.")


def ctx(*people, location="Whiterun", recent=(), leads=(), from_mic=True):
    return SpeechContext("Torvar", list(people), location, list(recent), list(leads), from_mic=from_mic)


@pytest.fixture(autouse=True)
def speech_on(monkeypatch):
    for env in (speech.ENV, speech.REWRITE_ENV, speech.INTENT_ENV, speech.CLARIFY_ENV, speech.AUDIT_ENV):
        monkeypatch.delenv(env, raising=False)
    quality.clear()


# ---- A. names, places and terms corrected from context ----------------------------------------------

@pytest.mark.parametrize("raw, meant", [
    ("Lidia, follow me.", "Lydia"),            # someone in the scene
    ("What do you think, Hildah?", "Hulda"),
    ("Fendal, have you got any arrows?", "Faendal"),
])
def test_mispronounced_names_in_the_scene_are_corrected(raw, meant):
    n = normalize(raw, ctx(LYDIA, HULDA, FAENDAL))
    assert meant in n.text and n.raw == raw
    c = n.applied()[0]
    assert c.meant == meant and c.confidence >= APPLY and c.context == "in the conversation"


def test_a_famous_name_out_of_the_scene_comes_from_the_catalogue():
    n = normalize("Have you seen Devlin Malory around?", ctx(HULDA))
    assert n.text == "Have you seen Delvin Mallory around?"
    assert n.applied()[0].context == "known Skyrim name" and n.applied()[0].confidence >= APPLY


def test_a_name_said_right_is_left_alone():
    n = normalize("Delvin Mallory sent me.", ctx(HULDA))
    assert n.text == "Delvin Mallory sent me." and not n.corrections


def test_recent_dialogue_makes_a_name_likely():
    line = "Who is Brinjolff?"
    without = normalize(line, ctx(HULDA))
    with_recent = normalize(line, ctx(HULDA, recent=["Hulda: Brynjolf sells his elixirs in the market."]))
    assert "Brynjolf" in with_recent.text
    assert with_recent.applied()[0].context == "named in recent dialogue"
    assert without.text == line or "Brynjolf" in without.text   # the catalogue may know him too


@pytest.mark.parametrize("raw, meant", [
    ("Let's go to Fall Creek.", "Falkreath"),
    ("We ride for Dawn Star at first light.", "Dawnstar"),
    ("Is the road to Wind Helm safe?", "Windhelm"),
    ("I came here from white run.", "Whiterun"),
])
def test_similar_sounding_places(raw, meant):
    n = normalize(raw, ctx(HULDA))
    assert meant in n.text, n


@pytest.mark.parametrize("line", [
    "I need some solitude.",          # a real word, not the city
    "We are only mortal.",            # not Morthal
    "Check the vault.",               # not the lead Vald
    "Hold the line!",                 # not Hulda
])
def test_real_words_are_never_rewritten_into_names(line):
    n = normalize(line, ctx(LYDIA, HULDA, leads=["Vald"]))
    assert n.text == line


def test_known_mishearing_of_a_title():
    n = normalize("As stain of white run, I need your help.", ctx(LYDIA))
    assert n.text == "As thane of Whiterun, I need your help."


def test_a_lead_lifts_a_hinted_name():
    n = normalize("I'm looking for a man named vault.", ctx(HULDA, leads=["Vald"]))
    assert n.text.endswith("named Vald.")
    assert n.applied()[0].context == "a lead the player is following"


def test_game_terms():
    n = normalize("Fuss row dah! Then grab the sole gems.", ctx(LYDIA))
    assert "Fus Ro Dah" in n.text
    # "sole gems" is real English, so it is only noted
    assert "sole gems" in n.text and any(c.meant == "soul gem" and not c.applied for c in n.corrections)


@pytest.mark.parametrize("line", [
    "The river would be a good place to camp.",
    "I'm the Dragonborn, the Greybeards summoned me.",
    "We should head to Dragonsreach and speak with Balgruuf.",
    "Thanks Lydia, that was well done.",
    "Hold on, let me check my pack.",
    "Mark my words, trouble is coming.",
    "Did you see Heimskr preaching again?",
    "Ulfric Stormcloak killed the High King.",
])
def test_ordinary_lines_are_left_alone(line):
    n = normalize(line, ctx(LYDIA, HULDA))
    assert n.text == line and n.stt_quality >= APPLY


# ---- B. the raw transcript is kept, every correction is auditable -----------------------------------

def test_raw_and_normalized_are_both_kept_with_reasons():
    n = normalize("Lidia, guard Fall Creek's gate.", ctx(LYDIA, HULDA))
    d = n.as_dict()
    assert d["raw"] == "Lidia, guard Fall Creek's gate."
    assert d["text"] == "Lydia, guard Falkreath's gate." and d["changed"]
    for c in d["corrections"]:
        assert {"heard", "meant", "confidence", "reason", "context", "applied"} <= set(c)
    assert d["context_used"]["people"] == ["Lydia", "Hulda"]
    assert d["at"] > 0


def test_rewrite_off_notes_but_never_changes(monkeypatch):
    n = normalize("Lidia, follow me.", ctx(LYDIA), rewrite=False)
    assert n.text == n.raw and n.corrections and not n.applied()


def test_audit_log_roundtrip(tmp_path):
    path = audit.path_for(str(tmp_path / "data" / "livingworld" / "World1.sqlite"))
    assert path.endswith(os.path.join("speech", "World1.jsonl"))
    layer = SpeechLayer(path)
    layer.process("Lidia, tell her to attack the bandits.", ctx(LYDIA, HULDA), audit_extra={"conv_id": 7})
    recs = audit.read(path)
    assert len(recs) == 1
    r = recs[0]
    assert r["normalized"]["raw"] == "Lidia, tell her to attack the bandits."
    assert r["normalized"]["text"].startswith("Lydia,")
    assert r["conv_id"] == 7 and r["timestamp"] and r["verdict"]["clarify"]
    assert "CLARIFY" in audit.describe(r) and "raw:" in audit.describe(r)
    assert audit.main([path, "--changed"]) == 0


# ---- C/D/E. modern words, intent, lore-appropriate replies ------------------------------------------

def test_the_perimeter_example():
    it = intent.interpret("Have Lydia establish a perimeter around the entrance.", [LYDIA, HULDA])
    p = it.parts[0]
    assert it.kind == intent.COMMAND
    assert p.targets == ["Lydia"] and p.action == "perimeter" and p.location == "the entrance"
    assert "watch every way in" in p.gloss and p.objective and p.consequential
    assert it.modern_terms == ["perimeter"]


@pytest.mark.parametrize("line, key", [
    ("Lydia, run reconnaissance on the bandit camp.", "recon"),
    ("We need to sort out the logistics before we march.", "logistics"),
    ("Who's in your chain of command?", "command_chain"),
    ("Hulda, I need some intelligence gathering on the Gray-Manes.", "intel"),
    ("Set up a security checkpoint on the road.", "checkpoint"),
    ("Everyone, get into a defensive formation!", "formation"),
    ("Can you handle supply distribution to the farms?", "logistics"),
    ("Let me handle the negotiation.", "negotiate"),
    ("We need an evacuation of the village.", "evacuate"),
])
def test_modern_military_and_administrative_words_are_understood(line, key):
    assert key in [f.concept.key for f in vocabulary.find(line)]


def test_the_npc_is_told_the_meaning_and_to_answer_in_their_own_words():
    t = SpeechLayer().process("Lydia, establish a perimeter around the entrance.", ctx(LYDIA, HULDA))
    notes = " ".join(t.notes)
    assert "What Torvar is asking: Lydia: set a guard around it and watch every way in, at the entrance" in notes
    assert '"perimeter"' in notes and "never these" in notes
    assert "Lydia knows such ideas from soldiering" in notes            # a housecarl knows tactics
    assert "Hulda follows the gist, though it is not their trade" in notes   # an innkeeper less so
    assert not t.verdict.clarify


def test_backgrounds():
    assert vocabulary.background(LYDIA.name, LYDIA.bio) == vocabulary.MILITARY
    assert vocabulary.background(HULDA.name, HULDA.bio) == vocabulary.TRADE
    assert vocabulary.background("Whiterun Guard", "") == vocabulary.MILITARY
    assert vocabulary.background("Brynjolf", "Brynjolf is a member of the Thieves Guild.") == vocabulary.UNDERWORLD
    assert vocabulary.background("Farengar Secret-Fire", "Farengar is the court wizard.") == vocabulary.LEARNED
    assert vocabulary.background("Dorthe", "") == vocabulary.COMMON


def test_standing_prompt_rule():
    lines = vocabulary.prompt_lines(["Lydia"], "Torvar")
    assert any("plain speech of Skyrim" in l for l in lines)


# ---- complex orders and several NPCs ----------------------------------------------------------------

def test_orders_to_several_npcs_in_one_line():
    it = intent.interpret("Lydia, hold the bridge while Faendal scouts ahead.", [LYDIA, FAENDAL])
    a, b = it.parts
    assert (a.targets, a.action, a.location) == (["Lydia"], "guard_post", "the bridge")
    assert (b.targets, b.action) == (["Faendal"], "recon")


def test_one_order_to_two_named_npcs():
    it = intent.interpret("Lydia and Faendal, guard the gate.", [LYDIA, FAENDAL, HULDA])
    assert it.parts[0].targets == ["Lydia", "Faendal"] and it.parts[0].location == "the gate"


def test_an_order_for_everyone():
    it = intent.interpret("Everyone, fall back to the inn!", [LYDIA, FAENDAL])
    assert it.parts[0].targets == ["Lydia", "Faendal"] and it.parts[0].action in ("retreat", "rendezvous")


def test_a_chained_order_keeps_its_target():
    it = intent.interpret("Lydia, scout the cave and then meet me back at the camp.", [LYDIA, HULDA])
    assert [p.targets for p in it.parts] == [["Lydia"], ["Lydia"]]


def test_delegated_order_names_the_target():
    it = intent.interpret("Tell Faendal to keep watch on the road.", [LYDIA, FAENDAL])
    assert it.parts[0].targets == ["Faendal"] and it.parts[0].action == "guard_post"


def test_a_pronoun_that_fits_one_person_resolves():
    it = intent.interpret("Have him scout the ridge.", [LYDIA, FAENDAL])
    assert it.parts[0].targets == ["Faendal"]


def test_questions_and_remarks_are_not_orders():
    assert intent.interpret("Where did the bandits go?", [LYDIA]).kind == intent.QUESTION
    assert intent.interpret("I'll kill him myself.", [LYDIA]).consequential is False
    assert intent.interpret("I could kill for a mead.", [LYDIA, HULDA]).consequential is False


def test_a_polite_request_is_still_an_order():
    it = intent.interpret("Could you guard the door?", [LYDIA])
    assert it.kind == intent.COMMAND and it.parts[0].targets == ["Lydia"]


# ---- noisy microphone input -------------------------------------------------------------------------

def test_noisy_text_scores_low():
    q, why = quality.quality("flurb flurb flurb gnarr the blorp", None, set())
    assert q < 0.5 and why


def test_clean_text_scores_high_and_typed_text_is_trusted():
    assert quality.quality("Lydia, wait here for me.", None, {"lydia"})[0] >= APPLY
    assert quality.quality("zzk qwv", None, set(), from_mic=False)[0] == 1.0


def test_whisper_confidence_is_used(monkeypatch):
    class Seg:
        def __init__(self, text, lp, ns):
            self.text, self.avg_logprob, self.no_speech_prob = text, lp, ns
    quality.record_segments([Seg(" Lydia, attack them.", -1.3, 0.7)])
    sig = quality.latest()
    assert sig is not None and sig.avg_logprob == -1.3
    q, why = quality.quality("Lydia, attack them.", sig, {"lydia"})
    assert q < 0.5 and any("unsure" in w for w in why)


def test_a_noisy_order_is_not_acted_on():
    sig = quality.SttSignal(-1.4, 0.8, 1.0)
    n = normalize("Lydia attack them now", ctx(LYDIA), sig)
    it = intent.interpret(n.text, [LYDIA])
    v = safeguard.decide(n, it)
    assert n.tier == "low" and v.clarify and "came through badly" in v.reasons[0]


def test_a_noisy_question_is_still_answered():
    sig = quality.SttSignal(-1.4, 0.8, 1.0)
    n = normalize("where the bandits go", ctx(LYDIA), sig)
    assert not safeguard.decide(n, intent.interpret(n.text, [LYDIA])).clarify


# ---- homophones, sarcasm, profanity ------------------------------------------------------------------

@pytest.mark.parametrize("line", [
    "There knight is over their by the gate.",
    "It's a long night, and the knight's horse is tired.",
    "Wait for the right time to write it down.",
    "Their weight is too much; wait here.",
])
def test_homophones_are_left_as_spoken(line):
    n = normalize(line, ctx(LYDIA, HULDA))
    assert n.text == line


@pytest.mark.parametrize("line", [
    "What the fuck was that?",
    "Shit, the bloody dragon is back.",
    "Fucking Hulda, she charged me double.",
])
def test_profanity_is_never_censored_or_corrected(line):
    n = normalize(line, ctx(LYDIA, HULDA))
    assert n.text == line
    assert not safeguard.decide(n, intent.interpret(n.text, [LYDIA, HULDA])).clarify


def test_sarcasm_holds_a_consequential_order():
    n = normalize("Oh great, sure, Lydia, attack the Jarl, brilliant idea.", ctx(LYDIA, HULDA))
    it = intent.interpret(n.text, [LYDIA, HULDA])
    v = safeguard.decide(n, it)
    assert it.sarcasm and v.clarify and any("sarcasm" in r for r in v.reasons)


def test_a_sincere_order_goes_through():
    n = normalize("Lydia, attack the bandit!", ctx(LYDIA, HULDA))
    assert not safeguard.decide(n, intent.interpret(n.text, [LYDIA, HULDA])).clarify


# ---- F. ambiguous orders with materially different meanings -----------------------------------------

def test_stay_or_slay():
    n = normalize("Lydia, stay him!", ctx(LYDIA))
    v = safeguard.decide(n, intent.interpret(n.text, [LYDIA]))
    assert v.clarify and "slay him" in v.readings


def test_an_unclear_pronoun_target_is_asked_about():
    t = SpeechLayer().process("Tell her to attack the bandits.", ctx(LYDIA, HULDA))
    assert t.verdict.clarify
    assert any("Do not carry it out yet" in n for n in t.notes)


def test_an_unnamed_order_among_many_is_asked_about():
    n = normalize("Attack the guard!", ctx(LYDIA, HULDA))
    v = safeguard.decide(n, intent.interpret(n.text, [LYDIA, HULDA]))
    assert v.clarify and any(r.startswith("who") for r in v.reasons)


def test_let_him_go_or_know_only_when_the_line_was_unclear():
    clear = normalize("Lydia, let him go.", ctx(LYDIA))
    assert not safeguard.decide(clear, intent.interpret(clear.text, [LYDIA])).clarify
    noisy = normalize("Lydia, let him go.", ctx(LYDIA), quality.SttSignal(-1.0, 0.2, 1.0))
    v = safeguard.decide(noisy, intent.interpret(noisy.text, [LYDIA]))
    assert v.clarify and "Lydia, let him know" in " ".join(v.readings) or "let him know" in " ".join(v.readings)


def test_a_doubtful_name_in_an_order_is_asked_about():
    # "Gertrude" is only a guess for Gerdur (not here), and the order hangs on who is meant
    n = normalize("Gertrude, attack them!", ctx(LYDIA, HULDA))
    v = safeguard.decide(n, intent.interpret(n.text, [LYDIA, HULDA]))
    assert v.clarify


def test_held_actions_are_only_the_consequential_ones():
    kept, dropped = safeguard.hold_actions([{"identifier": "mantella_npc_offended"},
                                            {"identifier": "mantella_npc_emote"},
                                            {"identifier": "mantella_npc_follow"}])
    assert [a["identifier"] for a in kept] == ["mantella_npc_emote"]
    assert dropped == ["mantella_npc_offended", "mantella_npc_follow"]


def test_layer_hold_only_on_a_clarify_turn():
    layer = SpeechLayer()
    actions = [{"identifier": "mantella_npc_follow"}]
    layer.process("Lydia, follow me.", ctx(LYDIA))
    assert layer.hold(actions) == actions
    layer.process("Tell her to attack the bandits.", ctx(LYDIA, HULDA))
    assert layer.hold(actions) == []
    assert layer.last.held == ["mantella_npc_follow"]


def test_switches(monkeypatch):
    monkeypatch.setenv(speech.ENV, "0")
    assert not speech.speech_enabled()
    monkeypatch.setenv(speech.CLARIFY_ENV, "0")
    layer = SpeechLayer()
    t = layer.process("Tell her to attack the bandits.", ctx(LYDIA, HULDA))
    assert not t.verdict.clarify
    monkeypatch.setenv(speech.INTENT_ENV, "0")
    t = SpeechLayer().process("Lydia, establish a perimeter.", ctx(LYDIA, from_mic=False))
    assert t.notes == []


def test_speed():
    import time
    lexicon.catalog()
    layer = SpeechLayer()
    start = time.perf_counter()
    for _ in range(20):
        layer.process("Have Lydia and Faendal establish a perimeter around the entrance while Hulda scouts ahead.",
                      ctx(LYDIA, HULDA, FAENDAL))
    assert (time.perf_counter() - start) / 20 < 0.1     # well under a tenth of a second a line


# ---- end to end through Mantella -----------------------------------------------------------------------

@pytest.fixture
def lw_inline(monkeypatch):
    monkeypatch.setenv(ENV_VAR, "1")
    monkeypatch.setattr(LivingWorld, "start_workers", False)


def _session(tmp_path, llm):
    s = HeadlessSession(str(tmp_path), llm)
    s.__enter__()
    s.start([actors.player("Torvar"),
             actors.actor("Hulda", 0x00013BA3, 0x0001A66E, 1, "Nord", "FemaleNord"),
             actors.actor("Lydia", 0x000A2C8E, 0x000A2C94, 1, "Nord", "FemaleEvenToned")],
            location="The Bannered Mare", game_days=20.0)
    s.continue_until_player_turn()
    return s


def _audit_records(tmp_path):
    found = []
    for root, _dirs, files in os.walk(tmp_path):
        for f in files:
            if f.endswith(".jsonl") and os.path.basename(root) == "speech":
                found += audit.read(os.path.join(root, f), last=0)
    return found


def test_end_to_end_the_npc_hears_the_corrected_line_and_the_raw_is_audited(tmp_path, lw_inline):
    llm = ScriptedLLM()
    s = _session(tmp_path, llm)
    try:
        s.say("Lidia, what do you make of this place?")
        heard = llm.dialogue_calls[-1].last_user_text
        assert "Lydia, what do you make" in heard and "Lidia" not in heard
        assert "Words Torvar uses" in llm.dialogue_calls[-1].system_prompt
        recs = _audit_records(tmp_path)
        assert recs and recs[-1]["normalized"]["raw"] == "Lidia, what do you make of this place?"
        assert recs[-1]["normalized"]["text"] == "Lydia, what do you make of this place?"
        lw = LivingWorld.latest
        said = lw.store.scalar("SELECT text FROM utterance WHERE text LIKE '%make of this place%' ORDER BY rowid DESC LIMIT 1")
        assert said == "Lydia, what do you make of this place?"
    finally:
        s.__exit__(None, None, None)


def test_end_to_end_an_ambiguous_order_asks_and_holds_actions(tmp_path, lw_inline):
    llm = ScriptedLLM()
    s = _session(tmp_path, llm)
    try:
        s.say("Tell her to attack the bandits.")
        heard = llm.dialogue_calls[-1].last_user_text
        assert "not clear enough to act on" in heard
        lw = LivingWorld.latest
        kept = lw.filter_tool_actions([{"identifier": "mantella_npc_offended"}], None, None)
        assert kept == []
    finally:
        s.__exit__(None, None, None)


def test_end_to_end_switched_off_changes_nothing(tmp_path, lw_inline, monkeypatch):
    monkeypatch.setenv(speech.ENV, "0")
    llm = ScriptedLLM()
    s = _session(tmp_path, llm)
    try:
        s.say("Lidia, what do you make of this place?")
        call = llm.dialogue_calls[-1]
        assert "Lidia, what do you make" in call.last_user_text
        assert "Words Torvar uses" not in call.system_prompt
        assert not _audit_records(tmp_path)
    finally:
        s.__exit__(None, None, None)
