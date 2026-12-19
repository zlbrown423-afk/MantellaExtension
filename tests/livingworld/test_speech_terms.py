"""Sure words (yarl -> Jarl every time), Whisper priming, the echo guard for the priming list, and modern words
kept out of NPC lines and summaries (livingworld/speech/terms.py)."""
import pytest

from livingworld.audio.prompt_echo import strip_prompt_echo
from livingworld.harness import actors
from livingworld.harness.scripted_llm import ScriptedLLM
from livingworld.harness.session import HeadlessSession
from livingworld.integration import ENV_VAR, LivingWorld
from livingworld.speech import terms
from livingworld.speech.normalize import SURE, normalize

PLAYER = actors.player("Torvar")


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setenv(ENV_VAR, "1")
    for env in (terms.SURE_ENV, terms.PRIME_ENV, terms.PERIOD_ENV, terms.FILE_ENV):
        monkeypatch.delenv(env, raising=False)
    monkeypatch.setattr(LivingWorld, "start_workers", False)
    terms.reset()
    yield
    terms.reset()


# ---- sure words ----

@pytest.mark.parametrize("heard, meant", [
    ("I spoke to the yarl.", "I spoke to the Jarl."),
    ("The Yarl's guards are here.", "The Jarl's guards are here."),
    ("Meetings with Yarls and guilds.", "Meetings with Jarls and guilds."),
    ("Meet me at dragons reach.", "Meet me at Dragonsreach."),
    ("Let's head up to Dragon's  Reach.", "Let's head up to Dragonsreach."),
    ("I went to rifton yesterday.", "I went to Riften yesterday."),
    ("i went to riften", "i went to Riften"),
    ("Rifting can govern itself.", "Riften can govern itself."),
    ("I serve Baalgruf.", "I serve Balgruuf."),
    ("Jarl Balgruf the Greater.", "Jarl Balgruuf the Greater."),
    ("an alliance with Yarl Borgriff", "an alliance with Jarl Balgruuf"),
    ("I spoke to the Yara of Wyrun, Yara Balgriffe.", "I spoke to the Jarl of Whiterun, Jarl Balgruuf."),
    ("Go find General Tollius.", "Go find General Tullius."),
    ("Perhaps a Calvary patrol.", "Perhaps a cavalry patrol."),
    ("the Plainsworthens ride at dawn", "the Plains Wardens ride at dawn"),
    ("We work the shift at the honing brew metery.", "We work the shift at the Honningbrew Meadery."),
    ("Jarl Layla Loggiver of Rifton", "Jarl Laila Law-Giver of Riften"),
    ("in case of Downmore backlash", "in case of Dunmer backlash"),
    ("As stain of rifton, I serve the yarl.", "As thane of Riften, I serve the Jarl."),
])
def test_sure_words_are_always_fixed(heard, meant):
    n = normalize(heard)
    assert n.text == meant
    assert any(c.context == SURE for c in n.applied())


@pytest.mark.parametrize("line", [
    "We should play a ball game.", "Why run when you can walk?", "Dragonsreach is big.", "Riften is far.",
    "Mjoll, come here.", "Stormcloaks hold Windhelm.", "a second chance", "Yara is a lovely name.",
])
def test_ordinary_words_are_left_alone(line):
    assert normalize(line).text == line


def test_sure_words_switch(monkeypatch):
    monkeypatch.setenv(terms.SURE_ENV, "0")
    n = normalize("I spoke to the yarl.")
    assert n.text == "I spoke to the yarl."   # back to a note only
    assert n.noted() and n.noted()[0].meant == "Jarl"


def test_rewrite_off_leaves_the_line(monkeypatch):
    assert normalize("tell the yarl", rewrite=False).text == "tell the yarl"


# ---- the player's words file ----

WORDS = """# my words
cobain | co bane = Colbjorn
Greymarch
!milady = my lady
!basically =
"""


def test_words_file_adds_to_the_lists(tmp_path):
    path = tmp_path / "words.txt"
    path.write_text(WORDS, encoding="utf-8")
    w = terms.Words(str(path))
    assert w.fix_names("Not a guard in sight, Cobain.") == "Not a guard in sight, Colbjorn."
    assert w.fix_names("Hello co bane") == "Hello Colbjorn"
    assert w.fix_names("the yarl") == "the Jarl"                 # built-ins still apply
    prime = w.prime_sentence("This is a conversation with Lydia in Whiterun.")
    assert prime.startswith("Colbjorn, Greymarch, Jarl")
    assert "Whiterun" not in prime                               # already in the hint
    assert w.fix_period("Yes, milady.") == "Yes, my lady."
    assert "milady" in w.prompt_line()


def test_words_file_is_created_and_reloaded(tmp_path):
    path = tmp_path / "speech" / "words.txt"
    w = terms.Words(str(path))
    assert path.exists() and "heard words = Right Word" in path.read_text(encoding="utf-8")
    assert w.fix_names("Cobain") == "Cobain"
    import os
    import time
    path.write_text(path.read_text(encoding="utf-8") + "\ncobain = Colbjorn\n", encoding="utf-8")
    os.utime(path, (time.time() + 5, time.time() + 5))
    assert w.fix_names("Cobain") == "Colbjorn"


def test_bad_file_lines_are_skipped(tmp_path):
    path = tmp_path / "words.txt"
    path.write_text("= Nothing\n!= x\n   \n#only a comment\nyarl =\n", encoding="utf-8")
    w = terms.Words(str(path))
    assert w.fix_names("the yarl") == "the Jarl"


# ---- priming + echo guard ----

def test_prime_sentence_is_short_enough():
    s = terms.Words(None).prime_sentence("")
    assert s.endswith(".") and len(s.split(",")) <= terms.MAX_PRIME
    assert "Dragonsreach" in s and "Jarl Balgruuf" in s and "Riften" in s


PROMPT = "This is a conversation with Mjoll the Lioness and Marise Aravel in Riften. Jarl, Jarl Balgruuf, Dragonsreach, Whiterun."


@pytest.mark.parametrize("heard, kept", [
    ("The Lioness and Marise Aravel in Riften.", ""),
    (PROMPT, ""),
    ("Jarl Balgruuf, Dragonsreach, Whiterun.", ""),
    ("Hello Mjoll. Jarl Balgruuf, Dragonsreach, Whiterun.", "Hello Mjoll."),
    ("Go tell Jarl Balgruuf in Dragonsreach.", "Go tell Jarl Balgruuf in Dragonsreach."),
    ("Jarl Balgruuf.", "Jarl Balgruuf."),
    ("Mjoll, come here.", "Mjoll, come here."),
])
def test_echo_guard_drops_hint_and_priming_echoes(heard, kept):
    assert strip_prompt_echo(heard, PROMPT) == kept


# ---- period words ----

@pytest.mark.parametrize("line, fixed", [
    ("Okay, guys, the mission is a go.", "All right, friends, the task is a go."),
    ("We should gather intel first.", "We should gather information first."),
    ("It's all about the team we build.", "It's all about the company we build."),
    ("Yeah, wait a second.", "Aye, wait a moment."),
    ("Give me an update on the camp.", "Give me any news on the camp."),
    ("You guys are awesome!", "You all are splendid!"),
    ("I'm gonna need teamwork here.", "I'm going to need working together here."),
])
def test_modern_words_are_swapped(line, fixed):
    assert terms.Words(None).fix_period(line) == fixed


@pytest.mark.parametrize("line", [
    "a second chance", "my second in command", "cleaning up ", "for... other things",
    "The cool water of the river.", "Hey, you. You're finally awake.",
])
def test_period_words_leave_these_alone(line):
    assert terms.Words(None).fix_period(line) == line


# ---- in a session ----

def test_session_npc_lines_prompt_and_mic_hint(tmp_path):
    llm = ScriptedLLM(replies=["Okay, the mission at Dragon's Reach is ready.", "Aye."])
    with HeadlessSession(str(tmp_path), llm) as s:
        s.start([PLAYER, actors.gerdur()], game_days=2.0)
        lines = s.continue_until_player_turn()
        spoken = " ".join(l.text for l in lines if l.speaker == "Gerdur")
        assert "All right, the task at Dragonsreach is ready." in spoken
        assert "Speaking like Skyrim:" in llm.dialogue_calls[-1].system_prompt
        s.say("Tell the yarl I came from rifton.")
        assert "Tell the Jarl I came from Riften." in llm.dialogue_calls[-1].last_user_text
        lw = s.living_world if hasattr(s, "living_world") else None
        if lw is not None:
            assert "Dragonsreach" in lw.mic_prompt("This is a conversation with Gerdur in Riverwood.")


def test_session_switched_off(tmp_path, monkeypatch):
    monkeypatch.setenv(terms.PERIOD_ENV, "0")
    llm = ScriptedLLM(replies=["Okay, the mission is ready.", "Aye."])
    with HeadlessSession(str(tmp_path), llm) as s:
        s.start([PLAYER, actors.gerdur()], game_days=2.0)
        lines = s.continue_until_player_turn()
        assert "Okay, the mission is ready." in " ".join(l.text for l in lines)
        assert "Speaking like Skyrim:" not in llm.dialogue_calls[-1].system_prompt


def test_mic_prompt_and_summary_words():
    lw = LivingWorld.__new__(LivingWorld)
    lw.speech_prime, lw.period_words, lw.speech, lw.store, lw.errors = True, True, True, None, 0
    hint = lw.mic_prompt("This is a conversation with Gerdur in Riverwood.")
    assert hint.startswith("This is a conversation with Gerdur in Riverwood. Jarl,")
    assert lw.summary_words("Zachary told the Yarl about the mission in Rifton.") == \
        "Zachary told the Jarl about the task in Riften."
    lw.speech_prime = False
    assert lw.mic_prompt("x y z") == "x y z"


# ---- repair of stored memories ----

def test_repair_db_dry_run_then_apply(tmp_path):
    import sqlite3
    from livingworld.speech import repair
    db_path = tmp_path / "w.sqlite"
    db = sqlite3.connect(db_path)
    db.executescript("""
        CREATE TABLE memory (mem_id INTEGER PRIMARY KEY, content TEXT);
        CREATE VIRTUAL TABLE memory_fts USING fts5(content, content='memory', content_rowid='mem_id');
        CREATE TABLE utterance (utt_id INTEGER PRIMARY KEY, text TEXT);
        INSERT INTO memory (content) VALUES ('Zachary told the Yarl about our mission in Rifton.'), ('A quiet day.');
        INSERT INTO utterance (text) VALUES ('Okay, the yarl wants you at dragons reach.');
        INSERT INTO memory_fts(memory_fts) VALUES ('rebuild');
    """)
    db.commit()
    db.close()
    w = terms.Words(None)
    found = repair.repair_db(db_path, w)
    assert [(t, new) for t, _c, _r, _o, new in found] == [
        ("memory", "Zachary told the Jarl about our task in Riften."),
        ("utterance", "Okay, the Jarl wants you at Dragonsreach."),   # what was said: names only
    ]
    db = sqlite3.connect(db_path)
    assert db.execute("SELECT content FROM memory WHERE mem_id = 1").fetchone()[0].startswith("Zachary told the Yarl")
    db.close()
    repair.repair_db(db_path, w, apply=True)
    db = sqlite3.connect(db_path)
    assert db.execute("SELECT content FROM memory WHERE mem_id = 1").fetchone()[0] == \
        "Zachary told the Jarl about our task in Riften."
    assert db.execute("SELECT rowid FROM memory_fts WHERE memory_fts MATCH 'Riften'").fetchall() == [(1,)]
    db.close()


def test_repair_summaries_keeps_timeline_notes(tmp_path):
    import hashlib
    import sqlite3
    from livingworld.speech import repair
    world = tmp_path / "ZacharyLex1"
    (world / "Mjoll - 019DF7").mkdir(parents=True)
    line = "Zachary confirmed the Yarl's order for an inspection at Dragon's Reach."
    (world / "Mjoll - 019DF7" / "Mjoll_summary_1.txt").write_text(line + "\n\nA calm talk.\n", encoding="utf-8")
    db_path = tmp_path / "w.sqlite"
    db = sqlite3.connect(db_path)
    db.execute("CREATE TABLE summary_line (line_id INTEGER PRIMARY KEY, timeline_id INT, folder TEXT, line_hash TEXT, game_time REAL)")
    h = lambda s: hashlib.sha1(s.strip().encode("utf-8")).hexdigest()
    db.execute("INSERT INTO summary_line (timeline_id, folder, line_hash, game_time) VALUES (7, 'ZacharyLex1/Mjoll - 019DF7', ?, 3.5)", (h(line),))
    db.commit()
    db.close()
    out = tmp_path / "out"
    changed = repair.repair_summaries(world, out, terms.Words(None), db_path=db_path)
    assert len(changed) == 1
    new = (out / "Mjoll - 019DF7" / "Mjoll_summary_1.txt").read_text(encoding="utf-8")
    assert new.startswith("Zachary confirmed the Jarl's order for an inspection at Dragonsreach.")
    assert (world / "Mjoll - 019DF7" / "Mjoll_summary_1.txt").read_text(encoding="utf-8").startswith(line)
    db = sqlite3.connect(db_path)
    rows = db.execute("SELECT timeline_id, game_time FROM summary_line WHERE line_hash = ?",
                      (h(new.split("\n")[0]),)).fetchall()
    assert rows == [(7, 3.5)]
