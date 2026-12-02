"""Evidence layer E2: statements read on the extraction call, investigator prompt lines, the guard's arrest rules,
the developer CLI; and E0 through extraction (a rumour heard again moves nobody twice)."""
import json

import pytest

from livingworld.evidence import extract as EX, prompts, records as R, review as RV, support as SU
from livingworld.memory.extraction import Extractor
from livingworld.store.world_store import WorldStore

GT = 86.0


@pytest.fixture
def store(tmp_path):
    s = WorldStore(str(tmp_path / "World.sqlite"))
    yield s
    s.close()


def npc(db, name, player=0):
    return db.execute("INSERT INTO npc (plugin, base_form_id, display_name, is_player, created_gt) VALUES (?,?,?,?,0)",
                      ("Skyrim.esm", f"0x{abs(hash(name)) % 0xFFFFFF:06X}", name, player)).lastrowid


@pytest.fixture
def w(store):
    with store.transaction() as db:
        ids = {n: npc(db, n) for n in ("Maven Black-Briar", "Grelka", "Snilf", "Mjoll the Lioness", "Keerava",
                                       "Riften Guard")}
        ids["player"] = npc(db, "Zachary Lex", player=1)
    return ids


def talk(store, w, who, lines, gt=GT, location="Riften"):
    with store.transaction() as db:
        conv = db.execute("INSERT INTO conversation (timeline_id, location, kind, started_gt, ended_gt) VALUES"
                          " ((SELECT timeline_id FROM timeline WHERE is_active = 1), ?, 'player', ?, ?)",
                          (location, gt, gt + 0.02)).lastrowid
        for k in who:
            db.execute("INSERT INTO participant (conv_id, npc_id, joined_seq) VALUES (?,?,0)", (conv, w[k]))
        for seq, (k, text) in enumerate(lines, start=1):
            db.execute("INSERT INTO utterance (timeline_id, conv_id, seq, speaker_id, text, game_time) VALUES"
                       " ((SELECT timeline_id FROM timeline WHERE is_active = 1), ?,?,?,?,?)",
                       (conv, seq, w[k], text, gt))
    return conv


def run_extraction(store, conv, replies: dict):
    """replies: owner name -> extra JSON keys. Returns the system prompts, by owner."""
    seen = {}

    def complete(system, user):
        owner = system.split("one character in Skyrim, ", 1)[1].split(".", 1)[0]
        seen[owner] = system
        return json.dumps({"facts": [], "memories": [], "reports": [], **replies.get(owner, {})})
    Extractor(store, complete).extract_conversation(conv)
    return seen


def matter(store, w, investigator="Mjoll the Lioness", witnesses=("Grelka",)):
    with store.transaction() as db:
        m = R.open_matter(db, "murder", "Deaths of Kolbeinn and Lilith", GT, opened_from="admin",
                          jurisdiction="The Rift", suspects=["a stranger in dark clothes"])
        R.add_party(db, m.matter_id, "investigator", GT, npc_id=w[investigator])
        for k in witnesses:
            R.add_party(db, m.matter_id, "witness", GT, npc_id=w[k])
        RV.investigate(db, m.matter_id, w[investigator], GT, check_authority=False)
        return m.matter_id


# ---- extraction ----

def test_no_matter_no_section_and_prompt_unchanged(store, w):
    conv = talk(store, w, ("player", "Grelka"), [("player", "Fine day."), ("Grelka", "If you say so.")])
    seen = run_extraction(store, conv, {})
    assert '"evidence"' not in seen["Grelka"] and '"complaints"' not in seen["Grelka"]


def test_witness_statement_to_the_investigator_is_recorded_once(store, w):
    mid = matter(store, w)
    lines = [("Mjoll the Lioness", "Grelka, what did you see at the docks?"),
             ("Grelka", "I saw a man in dark clothes cut them down, near the warehouse.")]
    conv = talk(store, w, ("player", "Mjoll the Lioness", "Grelka"), lines)
    item = {"matter": mid, "line": 2, "said_by": "Grelka", "statement": "saw a man in dark clothes cut them down",
            "basis": "saw", "supports": ["death", "not_a_part"], "contradicts": [], "retracts": False}
    seen = run_extraction(store, conv, {"Grelka": {"evidence": [item]}})
    assert f"[{mid}] Deaths of Kolbeinn and Lilith" in seen["Grelka"]
    assert "Zachary Lex's lines" in seen["Mjoll the Lioness"]     # she runs it: the player's words count on her call
    with store.reading() as db:
        ex = R.exhibits(db, mid)
        assert [(e.cls, e.source_id, e.root_key) for e in ex] == [("FIRSTHAND_TESTIMONY", w["Grelka"],
                                                                     f"npc:{w['Grelka']}")]
        assert R.bearings(db, ex[0].exhibit_id) == [("death", "event", "supports", 0.6)]
        assert ex[0].acquisition == "interview"
    conv2 = talk(store, w, ("player", "Mjoll the Lioness", "Grelka"), lines, gt=GT + 1)
    run_extraction(store, conv2, {"Grelka": {"evidence": [item]}})
    with store.reading() as db:
        assert len(R.exhibits(db, mid)) == 1     # the same person saying it again adds nothing


def test_someone_elses_line_and_absent_investigator_are_refused(store, w):
    mid = matter(store, w, witnesses=("Grelka", "Snilf"))
    conv = talk(store, w, ("player", "Grelka", "Snilf"),
                [("Snilf", "I saw it."), ("Grelka", "So did I.")])
    item = {"matter": mid, "line": 1, "said_by": "Snilf", "statement": "saw it", "basis": "saw",
            "supports": ["death"]}
    seen = run_extraction(store, conv, {"Grelka": {"evidence": [item]}})
    assert '"evidence"' not in seen["Grelka"]          # Mjoll is not here: no investigation in the room
    with store.reading() as db:
        assert R.exhibits(db, mid) == []
    conv = talk(store, w, ("player", "Mjoll the Lioness", "Grelka", "Snilf"),
                [("Snilf", "I saw it."), ("Grelka", "So did I.")], gt=GT + 1)
    run_extraction(store, conv, {"Grelka": {"evidence": [item]}})   # Snilf's line on Grelka's call
    with store.reading() as db:
        assert R.exhibits(db, mid) == []


def test_player_tells_the_investigator_and_a_retraction(store, w):
    mid = matter(store, w)
    conv = talk(store, w, ("player", "Mjoll the Lioness"),
                [("player", "I read a letter from Maven demanding a price for the job."),
                 ("Mjoll the Lioness", "Show me.")])
    item = {"matter": mid, "line": 1, "said_by": "Zachary Lex", "statement": "read a letter from Maven demanding a price",
            "basis": "read", "supports": ["intent_to_kill"]}
    run_extraction(store, conv, {"Mjoll the Lioness": {"evidence": [item]}})
    with store.reading() as db:
        [e] = R.exhibits(db, mid)
        # a letter nobody has handed over: documentary, but unverified, so an allegation's weight
        assert e.cls == "DOCUMENTARY_EVIDENCE" and e.source_id == w["player"] and not e.game_verified
        assert SU.element_support(db, mid, "intent_to_kill").support <= 0.2
    conv = talk(store, w, ("player", "Mjoll the Lioness"),
                [("player", "Forget the letter, I was wrong about it."), ("Mjoll the Lioness", "Noted.")], gt=GT + 1)
    run_extraction(store, conv, {"Mjoll the Lioness": {"evidence": [
        {"matter": mid, "line": 1, "said_by": "Zachary Lex", "statement": "takes back the letter", "retracts": True}]}})
    with store.reading() as db:
        assert R.exhibits(db, mid)[0].standing == "retracted"


def test_a_complaint_to_a_sergeant_opens_and_starts_an_investigation(store, w):
    from livingworld.guard import store as S
    with store.transaction() as db:
        S.enlist(db, "whiterun_guard", w["Riften Guard"], "admin", GT - 40, rank_key="sergeant", status="active")
    conv = talk(store, w, ("player", "Riften Guard", "Grelka"),
                [("Grelka", "Sergeant, Snilf stole my purse in the market, I saw him do it."),
                 ("Riften Guard", "I'll look into it.")], location="Whiterun")
    complaint = {"line": 1, "said_by": "Grelka", "offense": "theft", "suspect": "Snilf",
                 "what": "Snilf stole her purse in the market", "basis": "saw"}
    seen = run_extraction(store, conv, {"Riften Guard": {"complaints": [complaint]}})
    assert '"complaints"' in seen["Riften Guard"] and '"complaints"' not in seen["Grelka"]
    with store.reading() as db:
        [m] = R.matters(db)
        assert m.offense_key == "theft" and m.status == "UNDER_INVESTIGATION" and m.jurisdiction == "Whiterun"
        assert R.suspects(db, m.matter_id) == [w["Snilf"]]
        roles = {(p.npc_id, p.role) for p in R.parties(db, m.matter_id)}
        assert (w["Grelka"], "complainant") in roles and (w["Riften Guard"], "investigator") in roles
        # the complainant's word, with her stake: firsthand, x0.75
        assert SU.element_support(db, m.matter_id, "taker").support == pytest.approx(0.45)
        assert SU.element_support(db, m.matter_id, "taker").status == SU.UNSUPPORTED
    run_extraction(store, talk(store, w, ("player", "Riften Guard", "Grelka"),
                               [("Grelka", "Snilf took my purse!"), ("Riften Guard", "Yes, yes.")], gt=GT + 1),
                   {"Riften Guard": {"complaints": [dict(complaint, line=1)]}})
    with store.reading() as db:
        assert len(R.matters(db)) == 1        # telling it again is not a second matter


def test_complaints_are_only_asked_of_serving_guards(store, w):
    conv = talk(store, w, ("player", "Keerava", "Grelka"), [("Grelka", "Snilf stole my purse!"), ("Keerava", "Hm.")])
    seen = run_extraction(store, conv, {"Keerava": {"complaints": [
        {"line": 1, "said_by": "Grelka", "offense": "theft", "suspect": "Snilf", "what": "x", "basis": "saw"}]}})
    assert '"complaints"' not in seen["Keerava"]
    with store.reading() as db:
        assert R.matters(db) == []


# ---- prompt lines ----

def test_investigator_lines_say_what_is_missing_and_who_is_unheard(store, w):
    mid = matter(store, w, witnesses=("Grelka", "Snilf"))
    with store.transaction() as db:
        R.add_exhibit(db, mid, "Guard house record: two dead at the docks", GT, provenance="record",
                      acquisition="official_request", source_desc="Riften guard house record", game_verified=True,
                      bearings=[("death", "supports")])
        text = "\n".join(prompts.lines_for(db, w["Mjoll the Lioness"], "Mjoll", [w["Mjoll the Lioness"], w["Snilf"]],
                                           GT + 2))
    assert "Deaths of Kolbeinn and Lilith" in text
    assert "supports: someone was killed" in text
    assert "who killed them" in text and "rumour" in text
    assert "Grelka" in text and "Snilf (here now)" in text
    assert "12 days" in text


def test_witness_remembers_their_statement_and_strangers_see_nothing(store, w):
    mid = matter(store, w)
    with store.transaction() as db:
        R.add_exhibit(db, mid, "a man in dark clothes", GT, provenance="witnessed", acquisition="interview",
                      source_id=w["Grelka"], bearings=[("killer", "supports")], weight=0.3)
        g = " ".join(prompts.lines_for(db, w["Grelka"], "Grelka", [], GT))
        k = prompts.lines_for(db, w["Keerava"], "Keerava", [], GT)
    assert "a man in dark clothes" in g and k == []


def test_suspect_hears_nothing_until_questioned_or_charged(store, w):
    with store.transaction() as db:
        m = R.open_matter(db, "bribery", "Payments to the guard captain", GT, opened_from="admin",
                          suspects=[w["Maven Black-Briar"]])
        assert prompts.lines_for(db, w["Maven Black-Briar"], "Maven", [], GT) == []


# ---- guard bridge ----

def test_arrest_counts_identity_support_not_suspicion(store, w):
    from livingworld.evidence import bridge
    with store.transaction() as db:
        m = R.open_matter(db, "theft", "Market purse", GT, opened_from="admin", jurisdiction="Whiterun",
                          suspects=[w["Snilf"]])
        RV.investigate(db, m.matter_id, w["Mjoll the Lioness"], GT, check_authority=False)
        assert bridge.arrest_grounds(db, "Whiterun", w["Snilf"]) == []        # suspected, nothing shown
        R.add_exhibit(db, m.matter_id, "I saw Snilf take it", GT, provenance="witnessed", acquisition="interview",
                      source_id=w["Keerava"], bearings=[("taker", "supports")])
        [(offense, why, strength, mid)] = bridge.arrest_grounds(db, "Whiterun", w["Snilf"])
        assert offense == "theft" and strength == pytest.approx(0.6) and mid == m.matter_id
        assert bridge.arrest_grounds(db, "The Rift", w["Snilf"]) == []        # another hold's guard
        assert bridge.arrest_grounds(db, "Whiterun", w["Grelka"]) == []


# ---- developer CLI ----

def test_dev_cli_open_and_show(store, w, tmp_path, monkeypatch):
    from livingworld.evidence import dev
    monkeypatch.setattr(dev, "server_running", lambda: False)
    path = store.path if hasattr(store, "path") else str(tmp_path / "World.sqlite")
    out = []
    assert dev.run(["--db", path, "--now", str(GT), "open", "murder", "Deaths at the docks", "--jurisdiction",
                    "The Rift", "--suspect", "a stranger in dark clothes", "--investigator", "player"], out.append) == 0
    assert any("UNDER_INVESTIGATION" in line for line in out)
    out.clear()
    assert dev.run(["--db", path, "list"], out.append) == 0 and "Deaths at the docks" in out[0]


# ---- E0 through extraction ----

def test_a_rumour_heard_twice_moves_the_listener_once(store, w):
    reply = {"reports": [{"about": "Maven Black-Briar", "did": "paid the guard captain to look away", "valence": -0.7,
                          "said_by": "Snilf", "line": 1}]}
    for i in range(2):
        conv = talk(store, w, ("player", "Snilf", "Keerava"),
                    [("Snilf", "Maven paid the guard captain to look away."), ("Keerava", "Is that so.")], gt=GT + i)
        run_extraction(store, conv, {"Keerava": reply})
    with store.reading() as db:
        held = db.execute("SELECT COUNT(*) FROM v_claim_knowledge WHERE holder_id = ? AND subject_id = ?",
                          (w["Keerava"], w["Maven Black-Briar"])).fetchone()[0]
    assert held == 1
