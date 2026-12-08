"""S1 of autonomous social scenes (livingworld/social/scenes): two NPCs talk among themselves after the player
steps back. End to end through Mantella's HTTP route with a scripted LLM, plus unit tests of the coordinator parts.
"""
import json
import sqlite3

import pytest

from livingworld.harness import actors
from livingworld.harness.scripted_llm import ScriptedExtraction, ScriptedLLM
from livingworld.harness.session import HeadlessSession
from livingworld.integration import ENV_VAR, LivingWorld
from livingworld.social import scenes
from livingworld.social.scenes import scoring, tags, words
from livingworld.social.scenes.manager import SceneDesk, cooldown_ok
from src.http.communication_constants import communication_constants as comm_consts

GERDUR_BIO = "Attractive adult woman with long blonde hair"
HOD_BIO = "Thick mustache"
STEP_BACK = "I'll leave you two to talk."


@pytest.fixture(autouse=True)
def living_world_inline(monkeypatch):
    monkeypatch.setenv(ENV_VAR, "1")
    monkeypatch.setenv(scenes.ENV, "1")
    monkeypatch.setenv(scenes.MAX_LINES_ENV, "4")
    monkeypatch.setattr(LivingWorld, "start_workers", False)
    monkeypatch.setattr(SceneDesk, "pause_seconds", 0)


def open_db(work_dir) -> sqlite3.Connection:
    conn = sqlite3.connect(work_dir / "data" / "livingworld" / "HeadlessTest.sqlite")
    conn.row_factory = sqlite3.Row
    return conn


def ids(db):
    return {r["display_name"]: r["npc_id"] for r in db.execute("SELECT npc_id, display_name FROM npc")}


class Game:
    """Plays the game's side of a step back: when the player-talk reply asks for it, the next continue request
    lists only the NPCs (MantellaConversation.psc removes the player)."""

    def __init__(self, s: HeadlessSession) -> None:
        self.s = s

    def step_back_asked(self) -> bool:
        for request, reply in reversed(self.s.exchanges):
            if reply.get(comm_consts.KEY_REPLYTYPE) == comm_consts.KEY_REPLYTYPE_PLAYERTALK:
                return bool(reply.get(scenes.KEY_STEP_BACK))
        return False

    def run_scene(self, npcs=None, max_steps: int = 80):
        return self.s.continue_until_player_turn(actors=npcs or [actors.gerdur(), actors.hod()], max_steps=max_steps)


def gathered(work_dir, llm, day=11.0, end=True, extra_npcs=()):
    s = HeadlessSession(str(work_dir), llm)
    s.__enter__()
    s.start([actors.player("Torvar"), actors.gerdur(), actors.hod(), *extra_npcs], location="Riverwood", game_days=day)
    s.continue_until_player_turn()
    return s


def scene_rows(work_dir):
    with open_db(work_dir) as db:
        return [dict(r) for r in db.execute("SELECT * FROM social_scene ORDER BY scene_id")]


# ---- unit: words, tags, scoring ------------------------------------------------------------------

@pytest.mark.parametrize("text", ["I'll leave you two to talk.", "You two should get acquainted.",
                                  "Talk amongst yourselves.", "I'll let you both chat", "I will leave you to it"])
def test_step_back_phrases(text):
    assert words.is_step_back(text)


@pytest.mark.parametrize("text", ["Leave me alone.", "I left the bread at home.", "Can you two talk to Hod?"])
def test_not_step_back(text):
    assert not words.is_step_back(text)


def test_scene_tags_are_parsed_and_cut_even_across_chunks():
    seen = []
    f = tags.SceneTagFilter(seen.append)
    out = f.feed("<sce") + f.feed("ne topic smithing in Whiterun> Have you seen ") + f.feed("the new forge?")
    assert out == "Have you seen the new forge?"
    assert seen == [tags.Tag("topic", "smithing in Whiterun")]
    seen.clear()
    f = tags.SceneTagFilter(seen.append)
    assert f.feed("<mood calm 5><scene leave tired> I need my bed.") == "I need my bed."
    assert seen == [tags.Tag("leave", "tired")]
    assert tags.parse("<scene pass>") == tags.Tag("pass", "")
    assert tags.parse("<scene leave because I'm cross>").kind == "leave"
    assert tags.parse("<b>") is None


def member(npc_id, name, **kw):
    return scoring.Member(npc_id=npc_id, name=name, **kw)


def test_scoring_is_seeded_and_never_picks_the_last_speaker_over_an_eager_listener():
    a = member(1, "A", spoke_last=True, lines=3)
    b = member(2, "B", lines=2)
    first = scoring.choose([a, b], 5, scoring.seed_for(1, 5, 0))
    again = scoring.choose([a, b], 5, scoring.seed_for(1, 5, 0))
    assert first.speaker.name == "B" and first.scores == again.scores
    assert first.scores["A"] < 0


def test_being_addressed_and_traits_raise_the_score():
    rng = scoring.seed_for("x")
    quiet = scoring.score(member(1, "Q", traits={"reserve": 0.9, "bold": 0.2}), 0, scoring.seed_for("x"))[0]
    bold = scoring.score(member(2, "B", traits={"reserve": 0.2, "bold": 0.9}), 0, scoring.seed_for("x"))[0]
    named = scoring.score(member(3, "N", addressed=True), 0, rng)[0]
    assert bold > quiet and named > 0.7


def test_a_disengaged_member_does_not_take_the_floor_and_silence_is_possible():
    tired = member(1, "T", engagement=0.05)
    assert scoring.score(tired, 0, scoring.seed_for(1))[0] == 0.0
    choice = scoring.choose([tired, member(2, "U", spoke_last=True, lines=1)], 1, scoring.seed_for(2))
    assert choice.speaker is None


def test_engagement_moves_with_the_talk():
    after = scoring.after_line({1: 0.6, 2: 0.6}, 1, {2}, repeated=False, new_subject=False)
    assert after[1] == pytest.approx(0.61) and after[2] == pytest.approx(0.66)
    assert scoring.after_line({1: 0.6}, 1, set(), repeated=True, new_subject=False)[1] < 0.6
    assert scoring.after_pass(0.5) == pytest.approx(0.35)
    assert scoring.repeats("The forge is hot today, very hot indeed", ["Indeed the forge is very hot today"])


# ---- end to end: two NPCs ------------------------------------------------------------------------

def two_npc_scene(tmp_path, replies, end=True, **llm_kw):
    llm = ScriptedLLM(replies=["Welcome to Riverwood.", "Hod, are you listening?", *replies], **llm_kw)
    s = gathered(tmp_path, llm)
    s.say(STEP_BACK)
    game = Game(s)
    assert game.step_back_asked()
    scene_lines = game.run_scene()
    if end:
        s.end(game_days=11.2)
        LivingWorld.latest.wait_for_jobs()
        s.__exit__(None, None, None)
    return s, llm, scene_lines


def test_step_back_starts_a_scene_and_the_two_talk_until_the_line_cap(tmp_path):
    s, llm, lines = two_npc_scene(tmp_path, ["Gerdur, the mill needs a new saw.",
                                             "Then buy one, Hod. You know the price of timber.",
                                             "Timber is dear since the war.", "Everything is dear since the war."])
    turns = []   # one reply can be several sentences: count speaker changes
    for l in lines:
        if l.text and {"identifier": comm_consts.ACTION_ENDCONVERSATION} not in l.actions:
            if not turns or turns[-1] != l.speaker:
                turns.append(l.speaker)
    speakers = turns
    assert len(speakers) == 4
    assert all(a != b for a, b in zip(speakers, speakers[1:]))   # two people answering each other
    (row,) = scene_rows(tmp_path)
    assert row["status"] == "ended" and row["end_reason"] == "cap_lines" and row["lines"] == 4
    assert row["origin"] == "step_back" and row["conv_id"] is not None


def test_each_scene_prompt_is_the_speakers_own(tmp_path):
    s, llm, lines = two_npc_scene(tmp_path, ["The mill needs a new saw.", "Then buy one.", "Timber is dear.", "So is bread."])
    scene_calls = [c for c in llm.dialogue_calls if "# Talking among yourselves" in c.system_prompt]
    assert len(scene_calls) == 4
    for call in scene_calls:
        p = call.system_prompt
        if "You are Gerdur" in p:
            assert GERDUR_BIO in p and HOD_BIO not in p and "- Hod:" in p
        else:
            assert "You are Hod" in p and HOD_BIO in p and GERDUR_BIO not in p and "- Gerdur:" in p
        assert "Torvar has stepped back" in p
        assert "Others present" not in p and "talking with Torvar (the player)" not in p


def test_private_memories_never_reach_the_other_npcs_prompt(tmp_path):
    secret = "I buried the Golden Claw under the third stone by the river"
    llm = ScriptedLLM(replies=["Welcome.", "Hm."],
                      extractions={"Gerdur": ScriptedExtraction(memories=[secret])})
    s = gathered(tmp_path, llm, day=3.0)
    s.say("Nice weather.")
    s.end(game_days=3.1)
    LivingWorld.latest.wait_for_jobs()
    s.__exit__(None, None, None)
    with open_db(tmp_path) as db:
        n = ids(db)
        owners = [r[0] for r in db.execute("SELECT owner_id FROM memory WHERE content = ?", (secret,))]
    assert owners == [n["Gerdur"]]   # a memory only Gerdur owns
    s, llm, _ = two_npc_scene(tmp_path, ["We should fix the fence.", "Aye.", "Tomorrow, then.", "Tomorrow."])
    scene_calls = [c for c in llm.dialogue_calls if "# Talking among yourselves" in c.system_prompt]
    hod_calls = [c for c in scene_calls if "You are Hod" in c.system_prompt]
    gerdur_calls = [c for c in scene_calls if "You are Gerdur" in c.system_prompt]
    assert hod_calls and gerdur_calls
    assert any("Golden Claw" in c.system_prompt for c in gerdur_calls)
    assert not any("Golden Claw" in c.all_text for c in hod_calls)


def test_scene_tags_steer_the_scene_and_are_never_spoken(tmp_path):
    s, llm, lines = two_npc_scene(tmp_path, ["<scene topic the mill> The mill needs a new saw.",
                                             "<scene pass>", "Hod, did you hear me?", "<scene leave tired> I'm off to bed."],
                                  end=False)
    texts = [l.text for l in lines]
    assert all("<scene" not in t for t in texts)
    assert "The mill needs a new saw." in texts
    leaving = next(l for l in lines if l.text == "I'm off to bed.")
    assert {"identifier": comm_consts.ACTION_REMOVECHARACTER} in leaving.actions
    (row,) = scene_rows(tmp_path)
    assert row["subject"] == "the mill"
    # the game takes the leaver out: one NPC left, the scene ends
    leaver = leaving.speaker
    rest = [actors.gerdur()] if leaver == "Hod" else [actors.hod()]
    s.continue_until_player_turn(actors=rest)
    s.end(game_days=11.3)
    s.__exit__(None, None, None)
    with open_db(tmp_path) as db:
        left = db.execute("SELECT n.display_name, m.left_reason FROM social_scene_member m JOIN npc n"
                          " ON n.npc_id = m.npc_id WHERE m.left_gt IS NOT NULL").fetchall()
        assert [(r[0], r[1]) for r in left] == [(leaver, "tired")]
        assert db.execute("SELECT status FROM social_scene").fetchone()[0] == "ended"


def test_two_silent_ticks_end_the_scene_quietly(tmp_path):
    s, llm, lines = two_npc_scene(tmp_path, ["Nice day.", "<scene pass>", "<scene pass>", "<scene pass>"])
    (row,) = scene_rows(tmp_path)
    assert row["end_reason"] == "quiet" and row["lines"] == 1


def test_the_player_rejoining_suspends_the_scene_and_stepping_back_resumes_it(tmp_path, monkeypatch):
    monkeypatch.setenv(scenes.MAX_LINES_ENV, "6")
    llm = ScriptedLLM(replies=["Welcome.", "Hm.", "One.", "Two.", "Three.", "Yes, Torvar?", "Fine.",
                               "Four.", "Five.", "Six.", "Seven."])
    s = gathered(tmp_path, llm)
    s.say(STEP_BACK)
    first = s.post({comm_consts.KEY_REQUESTTYPE: comm_consts.KEY_REQUESTTYPE_CONTINUECONVERSATION,
                    comm_consts.KEY_ACTORS: [actors.gerdur(), actors.hod()]})
    assert first[comm_consts.KEY_REPLYTYPE] == comm_consts.KEY_REPLYTYPE_NPCTALK
    # the player casts on Gerdur: the game adds the player back
    s.continue_until_player_turn(actors=[actors.player("Torvar"), actors.gerdur(), actors.hod()])
    assert scene_rows(tmp_path)[0]["status"] == "suspended"
    calls_before = len(llm.dialogue_calls)
    reply = s.say("Gerdur, a word.")
    assert scene_rows(tmp_path)[0]["status"] == "suspended"
    assert all("# Talking among yourselves" not in c.system_prompt for c in llm.dialogue_calls[calls_before:])
    s.say(STEP_BACK)
    Game(s).run_scene()
    rows = scene_rows(tmp_path)
    assert len(rows) == 1 and rows[0]["status"] == "ended" and rows[0]["end_reason"] == "cap_lines"
    with open_db(tmp_path) as db:
        kinds = [r[0] for r in db.execute("SELECT type FROM world_event WHERE type LIKE 'social.%' ORDER BY event_id")]
    assert kinds == ["social.scene_start", "social.scene_suspend", "social.scene_resume", "social.scene_end"]
    s.end(game_days=11.4)
    s.__exit__(None, None, None)


def test_a_save_load_stops_the_scene_and_memories_stay_on_the_old_timeline(tmp_path, monkeypatch):
    monkeypatch.setenv(scenes.MAX_LINES_ENV, "10")
    llm = ScriptedLLM(replies=["Welcome.", "Hm.", "The mill needs a saw.", "Buy one."],
                      extractions={"Gerdur": ScriptedExtraction(memories=["Hod and I argued about the saw."])})
    s = gathered(tmp_path, llm)
    s.say(STEP_BACK)
    s.post({comm_consts.KEY_REQUESTTYPE: comm_consts.KEY_REQUESTTYPE_CONTINUECONVERSATION,
            comm_consts.KEY_ACTORS: [actors.gerdur(), actors.hod()]})
    # an older save is loaded elsewhere: a new timeline becomes active
    store = LivingWorld.latest.store
    with store.transaction() as db:
        old = db.execute("SELECT timeline_id FROM timeline WHERE is_active = 1").fetchone()[0]
        db.execute("UPDATE timeline SET is_active = 0")
        new = db.execute("INSERT INTO timeline (parent_id, branch_game_time, is_active) VALUES (?, 1.0, 1)",
                         (old,)).lastrowid
    s.continue_until_player_turn()
    # the line already asked for may finish; no further scene line once the save changed
    assert "Buy one." not in [c.reply for c in llm.dialogue_calls]
    (row,) = scene_rows(tmp_path)
    assert row["end_reason"] == "reload" and row["timeline_id"] == old and row["lines"] <= 1
    s.end(game_days=11.2)
    LivingWorld.latest.wait_for_jobs()
    s.__exit__(None, None, None)
    with open_db(tmp_path) as db:
        timelines = {r[0] for r in db.execute("SELECT timeline_id FROM memory WHERE content LIKE '%argued about the saw%'")}
    assert timelines == {old}


def test_switching_the_feature_off_mid_scene_ends_it(tmp_path, monkeypatch):
    monkeypatch.setenv(scenes.MAX_LINES_ENV, "10")
    llm = ScriptedLLM(replies=["Welcome.", "Hm.", "One.", "Two."])
    s = gathered(tmp_path, llm)
    s.say(STEP_BACK)
    s.post({comm_consts.KEY_REQUESTTYPE: comm_consts.KEY_REQUESTTYPE_CONTINUECONVERSATION,
            comm_consts.KEY_ACTORS: [actors.gerdur(), actors.hod()]})
    monkeypatch.setenv(scenes.ENV, "0")
    s.continue_until_player_turn()
    assert scene_rows(tmp_path)[0]["end_reason"] == "flag_off"
    s.end(game_days=11.2)
    s.__exit__(None, None, None)


def test_a_failed_ai_call_counts_as_silence(tmp_path, monkeypatch):
    llm = ScriptedLLM(replies=["Welcome.", "Hm.", "The mill needs a saw."])
    original = llm.streaming_call
    state = {"n": 0}

    async def flaky(messages, is_multi_npc, tools=None):
        state["n"] += 1
        if state["n"] == 4:   # the second scene line
            raise RuntimeError("service unavailable")
        async for item in original(messages, is_multi_npc, tools):
            yield item

    monkeypatch.setattr(llm, "streaming_call", flaky)
    s = gathered(tmp_path, llm)
    s.say(STEP_BACK)
    Game(s).run_scene()
    row = scene_rows(tmp_path)[0]
    assert row["status"] == "ended"
    s.end(game_days=11.2)
    s.__exit__(None, None, None)


def test_flag_off_means_no_step_back(tmp_path, monkeypatch):
    monkeypatch.setenv(scenes.ENV, "0")
    s = gathered(tmp_path, ScriptedLLM(replies=["Welcome.", "Hm.", "Sure.", "Bye."]))
    s.say(STEP_BACK)
    assert not Game(s).step_back_asked()
    s.end(game_days=11.2)
    s.__exit__(None, None, None)
    assert scene_rows(tmp_path) == []


def test_too_many_people_for_the_slice(tmp_path):
    s = gathered(tmp_path, ScriptedLLM(replies=["Welcome.", "Hm.", "Hello.", "Sure."]),
                 extra_npcs=[actors.alfhild()])
    s.say(STEP_BACK)
    assert not Game(s).step_back_asked()
    s.end(game_days=11.2)
    s.__exit__(None, None, None)


# ---- memories and relationships --------------------------------------------------------------------

def test_impressions_are_line_cited_capped_and_written_once(tmp_path):
    extraction = {
        "Gerdur": ScriptedExtraction(memories=["Hod finally agreed to buy the saw."], impressions=[
            {"of": "Hod", "phrase": "buy one", "affinity": 0.5, "respect": 0.04, "why": "he listened"},
            {"of": "Torvar", "phrase": "buy one", "affinity": 0.05},        # the player is not a scene member
            {"of": "Hod", "line": 9999, "trust": 0.05}]),                    # no such line
        "Hod": ScriptedExtraction(memories=["Gerdur nagged me about the saw."]),   # no impressions: nothing changes
    }
    s, llm, _ = two_npc_scene(tmp_path, ["The mill needs a saw.", "Then buy one.", "Timber is dear.", "So is bread."],
                              extractions=extraction)
    with open_db(tmp_path) as db:
        n = ids(db)
        rows = db.execute("SELECT from_id, to_id, deltas_json, reason, cause_mem_id FROM relationship_change"
                          " WHERE reason LIKE 'social_scene%'").fetchall()
        assert len(rows) == 1
        r = rows[0]
        assert (r["from_id"], r["to_id"]) == (n["Gerdur"], n["Hod"])
        assert json.loads(r["deltas_json"]) == {"affinity": 0.08, "respect": 0.04}
        assert r["cause_mem_id"] is not None
        # the extraction prompt asked about the scene only for scene members
        gerdur_call = next(c for c in llm.extraction_calls if "of one character in Skyrim, Gerdur" in c.system_prompt)
        assert "impressions" in gerdur_call.system_prompt and "talking with Hod" in gerdur_call.system_prompt
    # a retried extraction of the same conversation adds nothing
    from livingworld.memory.extraction import Extractor
    lw = LivingWorld.latest
    conv = scene_rows(tmp_path)[0]["conv_id"]
    Extractor(lw.store, lw.complete).extract_conversation(conv, False)
    with open_db(tmp_path) as db:
        assert db.execute("SELECT COUNT(*) FROM relationship_change WHERE reason LIKE 'social_scene%'").fetchone()[0] == 1


def test_sharing_a_scene_changes_no_relationship_by_itself(tmp_path):
    s, llm, _ = two_npc_scene(tmp_path, ["Nice day.", "It is.", "Rain later.", "Maybe."])
    with open_db(tmp_path) as db:
        assert db.execute("SELECT COUNT(*) FROM relationship_change WHERE reason LIKE 'social_scene%'").fetchone()[0] == 0


def test_pair_cooldown_reads_the_last_shared_scene(tmp_path):
    s, llm, _ = two_npc_scene(tmp_path, ["Nice day.", "It is.", "Rain later.", "Maybe."])
    store = LivingWorld.latest.store
    with store.reading() as db:
        n = {r[1]: r[0] for r in db.execute("SELECT npc_id, display_name FROM npc")}
        assert not cooldown_ok(db, n["Gerdur"], n["Hod"], 11.3)
        assert cooldown_ok(db, n["Gerdur"], n["Hod"], 12.5)
