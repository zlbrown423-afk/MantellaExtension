"""Companion initiative (livingworld/initiative): companions speak up on their own.

Rules first (traits, what the game measured, occasions and what each companion could perceive, the schedule),
then the poll on a real database, then end to end through a headless Mantella session with a scripted AI: the
companion's prompt carries the brief, the companion speaks first, the stand-in is never credited to the player,
and the remark's outcome is recorded. What these tests cannot show (the game polling, the companion walking over,
the voice, the unanswered remark ending in game) is the in-game check in the README.
"""
import random

import pytest

import livingworld.initiative as K
from livingworld.initiative import compose, history as H, observe
from livingworld.initiative.occasions import CATEGORIES, Recent, personal_occasions, world_occasions
from livingworld.initiative.schedule import Candidate, Scheduler, silence_threshold
from livingworld.initiative.service import InitiativeService
from livingworld.initiative.traits import ConversationalTraits, TraitBook, derive
from livingworld.store.world_store import WorldStore

VEX = (0x00019DF7, 0x0003B547)      # placeholder ids: base, ref
LYDIA = (0x000A2C8E, 0x000A2C94)
BRYNJOLF = (0x0001B07D, 0x0001B07E)


@pytest.fixture(autouse=True)
def on(monkeypatch):
    monkeypatch.setenv(K.ENV, "1")
    for env in (K.GAP_ENV, K.RATE_ENV, K.SILENCE_ENV, K.QUESTION_WAIT_ENV, K.TRAITS_FILE_ENV, K.DEBUG_ENV):
        monkeypatch.delenv(env, raising=False)


@pytest.fixture
def store():
    return WorldStore(":memory:")


def npc(db, name, ids, player=False, child=False):
    base, ref = ids
    return db.execute("INSERT INTO npc (plugin, base_form_id, ref_form_id, display_name, is_player, is_child, created_gt)"
                      " VALUES ('Skyrim.esm', ?, ?, ?, ?, ?, 0)",
                      (f"0x{base:08X}", None if player else f"Skyrim.esm|0x{ref:08X}", name, int(player),
                       int(child))).lastrowid


@pytest.fixture
def w(store):
    with store.transaction() as db:
        return {"player": npc(db, "Zachary", (0x7, 0x14), player=True), "vex": npc(db, "Vex", VEX),
                "lydia": npc(db, "Lydia", LYDIA), "brynjolf": npc(db, "Brynjolf", BRYNJOLF)}


def actor(name, ids, dist=4.0, los=True, busy=False, seen_by=(), hostile=False):
    base, ref = ids
    return {observe.KEY_REFID: ref, observe.KEY_BASEID: base, observe.KEY_NAME: name,
            "mantella_actor_base_plugin": "Skyrim.esm", "mantella_actor_ref_plugin": "Skyrim.esm",
            observe.KEY_DIST: dist, observe.KEY_LOS: los, observe.KEY_BUSY: busy,
            observe.KEY_SEEN_BY: list(seen_by), observe.KEY_HOSTILE: hostile}


def poll(real=100.0, days=10.0, location="Riften", prev="", loc_ago=-1.0, interior=False, weather=0, state=(),
         stats=None, companions=None, people=None, watchers=0, loaded_ago=500.0):
    stats = stats or {}
    return {K.KEY_WORLD_ID: "W", K.KEY_GAME_DAYS: days, K.KEY_REAL_TIME: real, K.KEY_LOCATION: location,
            K.KEY_LOCATION_PREV: prev, K.KEY_LOCATION_AGO: loc_ago, K.KEY_INTERIOR: interior, K.KEY_WEATHER: weather,
            K.KEY_LOADED_AGO: loaded_ago, K.KEY_STATE: list(state),
            K.KEY_STATS: [stats.get(n, 0) for n in K.STAT_NAMES],
            K.KEY_COMPANIONS: companions if companions is not None else [actor("Vex", VEX), actor("Lydia", LYDIA)],
            K.KEY_PEOPLE: people or [], K.KEY_WATCHERS: watchers}


class AlwaysRng(random.Random):
    """Every roll passes (questions too, unless ``question`` is False)."""
    def __init__(self, question=False):
        super().__init__(1)
        self.question = question
        self.n = 0

    def random(self):
        self.n += 1
        return 0.0 if (self.n % 2 == 1 or self.question) else 0.999


# ---- traits -------------------------------------------------------------------------------------------------

def test_builtin_companions_differ_vex_outspoken_lydia_reserved():
    book = TraitBook()
    vex, lydia = book.lookup("Vex"), book.lookup("lydia")
    assert vex.source == lydia.source == "builtin"
    assert vex.initiative > 0.7 > 0.35 > lydia.initiative
    assert vex.sarcasm > 0.8 and vex.challenge > lydia.challenge
    assert vex.calls_home("Riften") and not lydia.calls_home("Riften")
    assert "sarcastic" in " ".join(vex.style_words())


def test_derived_traits_follow_personality_and_bio():
    chatty = derive({"gossipy": 0.85, "reserve": 0.2}, "A talkative, cynical bard.", "a")
    quiet = derive({"gossipy": 0.2, "reserve": 0.85}, "A quiet, shy farmer.", "b")
    assert chatty.initiative > quiet.initiative + 0.3
    assert chatty.sarcasm > quiet.sarcasm and chatty.verbosity > quiet.verbosity
    assert quiet.silence_tolerance > chatty.silence_tolerance
    assert derive({}, "", "x") == derive({}, "", "x")          # fixed per person, never random


def test_hand_set_file_wins(tmp_path):
    f = tmp_path / "t.json"
    f.write_text('{"Lydia": {"initiative": 0.9, "style": "chatty today"}}')
    t = TraitBook([str(f)]).lookup("Lydia")
    assert t.initiative == 0.9 and t.style == "chatty today" and t.source == "file"
    assert t.challenge == TraitBook().lookup("Lydia").challenge   # the rest stays built-in


# ---- what the game measured -----------------------------------------------------------------------------------

def test_poll_is_parsed_and_companions_are_not_people():
    obs = observe.parse(poll(state=["in_combat", "nonsense"], people=[actor("Vex", VEX), actor("Brynjolf", BRYNJOLF)],
                             stats={"Items Stolen": 3}))
    assert obs.state == frozenset({"in_combat"})
    assert [p.name for p in obs.people] == ["Brynjolf"]
    assert obs.stats["Items Stolen"] == 3 and obs.companions[0].mantella_id == "03b547"


def test_far_or_busy_companions_take_no_part():
    obs = observe.parse(poll(companions=[actor("Vex", VEX, dist=60), actor("Lydia", LYDIA, busy=True)]))
    assert obs.near_companions() == []


# ---- occasions and perception --------------------------------------------------------------------------------

def test_arrival_waits_for_the_doorway_and_load_to_settle():
    early = observe.parse(poll(prev="The Ratway", loc_ago=2.0))
    settled = observe.parse(poll(prev="The Ratway", loc_ago=12.0))
    late = observe.parse(poll(prev="The Ratway", loc_ago=400.0))
    assert not [o for o in world_occasions(early, Recent()) if o.category == "arrival"]
    assert not [o for o in world_occasions(late, Recent()) if o.category == "arrival"]
    arrival = [o for o in world_occasions(settled, Recent()) if o.category == "arrival"][0]
    assert "arrived in Riften" in arrival.facts[0] and arrival.topic_key == "arrive:riften"


def test_only_companions_who_saw_the_theft_know_of_it():
    obs = observe.parse(poll(companions=[actor("Vex", VEX, los=True, dist=5), actor("Lydia", LYDIA, los=False, dist=5)],
                             watchers=2))
    theft = [o for o in world_occasions(obs, Recent(deltas={"Items Stolen": 1})) if o.category == "theft_seen"][0]
    assert theft.perceivers == frozenset({VEX[1]})
    assert any("2 other persons" in f or "2 other person" in f for f in theft.facts)
    # out of sight entirely: nobody knows
    blind = observe.parse(poll(companions=[actor("Vex", VEX, los=False)]))
    assert not [o for o in world_occasions(blind, Recent(deltas={"Items Stolen": 1})) if o.category == "theft_seen"]


def test_looting_needs_a_real_spree_and_a_companion_nearby():
    obs = observe.parse(poll())
    assert not [o for o in world_occasions(obs, Recent(window={"Chests Looted": 3})) if o.category == "looting"]
    loot = [o for o in world_occasions(obs, Recent(window={"Chests Looted": 6})) if o.category == "looting"]
    assert loot and "6 chests" in loot[0].facts[0]
    far = observe.parse(poll(companions=[actor("Vex", VEX, dist=24)]))
    assert not [o for o in world_occasions(far, Recent(window={"Chests Looted": 6})) if o.category == "looting"]


def test_weather_turning_and_a_fight_ending():
    obs = observe.parse(poll(weather=2))
    cats = {o.category for o in world_occasions(obs, Recent(weather_from=0, combat_ended_ago=8.0,
                                                             window={"People Killed": 2}))}
    assert {"weather", "after_fight"} <= cats
    indoors = observe.parse(poll(weather=2, interior=True))
    assert "weather" not in {o.category for o in world_occasions(indoors, Recent(weather_from=0))}


def conv(db, location, gt, members):
    c = db.execute("INSERT INTO conversation (location, kind, started_gt) VALUES (?, 'player', ?)", (location, gt)).lastrowid
    for npc_id, joined in members:
        db.execute("INSERT INTO participant (conv_id, npc_id, joined_seq) VALUES (?,?,?)", (c, npc_id, joined))
    return c


def line(db, c, seq, speaker, text, gt, to=None):
    return db.execute("INSERT INTO utterance (conv_id, seq, speaker_id, addressee_id, text, game_time) VALUES (?,?,?,?,?,?)",
                      (c, seq, speaker, to, text, gt)).lastrowid


def test_recalled_words_are_the_players_from_talks_the_companion_was_in(store, w):
    with store.transaction() as db:
        c1 = conv(db, "Riften", 9.0, [(w["player"], 0), (w["vex"], 0)])
        line(db, c1, 1, w["player"], "I think we should leave the Guild alone for a while.", 9.0, to=w["vex"])
        line(db, c1, 2, w["vex"], "I think the Guild owes us a great deal of coin, actually.", 9.0)
        c2 = conv(db, "Whiterun", 9.2, [(w["player"], 0), (w["lydia"], 0)])   # Vex was not there
        line(db, c2, 1, w["player"], "Tell nobody about the dragon we saw near the tower.", 9.2)
        c3 = conv(db, "Riften", 9.3, [(w["player"], 0), (w["vex"], 3)])        # Vex joined at seq 3
        line(db, c3, 1, w["player"], "This is a secret I said before Vex came over here.", 9.3)
        heard = H.player_words(db, w["vex"], w["player"], 10.0)
        assert [h.text for h in heard] == ["I think we should leave the Guild alone for a while."]
        assert heard[0].to_them
        obs = observe.parse(poll())
        occ = [o for o in personal_occasions(db, obs.companions[0], w["vex"], w["player"], obs,
                                             TraitBook().lookup("Vex"), {}) if o.category == "recall_words"][0]
    assert occ.private and occ.perceivers == frozenset({VEX[1]})
    assert "{player} said this to you" in occ.facts[0] and "leave the Guild alone" in occ.facts[0]


def test_a_known_face_needs_line_of_sight_and_a_real_acquaintance(store, w):
    with store.transaction() as db:
        db.execute("INSERT INTO relationship (from_id, to_id, status, affinity, trust, updated_gt) VALUES (?,?,?,?,?,0)",
                   (w["vex"], w["brynjolf"], "friend", 0.5, 0.4))
        seen = observe.parse(poll(people=[actor("Brynjolf", BRYNJOLF, dist=8, seen_by=[VEX[1]])]))
        unseen = observe.parse(poll(people=[actor("Brynjolf", BRYNJOLF, dist=8, seen_by=[LYDIA[1]])]))
        ids = {BRYNJOLF[1]: w["brynjolf"]}
        vex_t = TraitBook().lookup("Vex")
        got = [o for o in personal_occasions(db, seen.companions[0], w["vex"], w["player"], seen, vex_t, ids)
               if o.category == "known_face"]
        none = [o for o in personal_occasions(db, unseen.companions[0], w["vex"], w["player"], unseen, vex_t, ids)
                if o.category == "known_face"]
        lydia_view = [o for o in personal_occasions(db, seen.companions[1], w["lydia"], w["player"], seen,
                                                    TraitBook().lookup("Lydia"), ids) if o.category == "known_face"]
    assert got and "You know Brynjolf" in got[0].facts[1] and "friend you like" in got[0].facts[1]
    assert none == [] and lydia_view == []


def test_coming_home_is_personal(store, w):
    with store.transaction() as db:
        obs = observe.parse(poll(prev="The Rift", loc_ago=10.0))
        occ = personal_occasions(db, obs.companions[0], w["vex"], w["player"], obs, TraitBook().lookup("Vex"), {})
    home = [o for o in occ if o.category == "arrival"]
    assert home and any("call home" in f for f in home[0].facts)


# ---- the schedule --------------------------------------------------------------------------------------------

def cand(obs, who, ids, category="looting", interest=None, traits=None, topic=None):
    from livingworld.initiative.occasions import Occasion
    comp = [c for c in obs.companions if c.name == who][0]
    o = Occasion(category, topic or f"{category}:{who}", ["fact"], interest if interest is not None else CATEGORIES[category][2],
                 frozenset({comp.form}))
    return Candidate(comp, None, traits or TraitBook().lookup(who), o)


@pytest.mark.parametrize("state", ["in_combat", "menu", "swimming", "sneaking", "quiet"])
def test_no_remarks_in_inappropriate_states(state):
    obs = observe.parse(poll(state=[state]))
    choice, why = Scheduler().decide(obs, [cand(obs, "Vex", VEX, "theft_seen")], AlwaysRng())
    assert choice is None and state in why


def test_no_remarks_while_talking_just_after_a_load_or_in_a_doorway():
    obs = observe.parse(poll())
    assert Scheduler().decide(obs, [cand(obs, "Vex", VEX, "theft_seen")], AlwaysRng(), talking=True)[0] is None
    loaded = observe.parse(poll(loaded_ago=5))
    assert Scheduler().decide(loaded, [cand(loaded, "Vex", VEX, "theft_seen")], AlwaysRng())[0] is None
    door = observe.parse(poll(loc_ago=1.0, prev="x"))
    assert Scheduler().decide(door, [cand(door, "Vex", VEX, "theft_seen")], AlwaysRng())[0] is None


def test_a_drawn_weapon_allows_only_the_remark_after_a_fight():
    obs = observe.parse(poll(state=["weapon_drawn"]))
    s = Scheduler()
    assert s.decide(obs, [cand(obs, "Vex", VEX, "looting")], AlwaysRng())[0] is None
    assert s.decide(obs, [cand(obs, "Vex", VEX, "after_fight")], AlwaysRng())[0] is not None


def test_global_gap_and_category_cooldown():
    s = Scheduler()
    obs = observe.parse(poll(real=1000.0))
    first, _ = s.decide(obs, [cand(obs, "Vex", VEX, "looting")], AlwaysRng())
    s.spoke(first, 1000.0)
    soon = observe.parse(poll(real=1030.0))
    assert s.decide(soon, [cand(soon, "Lydia", LYDIA, "weather")], AlwaysRng())[0] is None     # global gap
    later = observe.parse(poll(real=1200.0))
    assert s.decide(later, [cand(later, "Lydia", LYDIA, "looting", topic="other")], AlwaysRng())[0] is None  # category
    assert s.decide(later, [cand(later, "Lydia", LYDIA, "weather")], AlwaysRng())[0] is not None


def test_the_most_relevant_companion_speaks_and_turns_are_shared():
    s = Scheduler()
    obs = observe.parse(poll(real=1000.0))
    choice, _ = s.decide(obs, [cand(obs, "Vex", VEX, "looting"), cand(obs, "Lydia", LYDIA, "looting")], AlwaysRng())
    assert choice.candidate.companion.name == "Vex"            # sarcastic, outspoken: looting is hers
    s.spoke(choice, 1000.0)
    even = ConversationalTraits(initiative=0.6)
    later = observe.parse(poll(real=5000.0))
    c2, _ = s.decide(later, [cand(later, "Vex", VEX, "weather", traits=even),
                             cand(later, "Lydia", LYDIA, "weather", traits=even)], AlwaysRng())
    assert c2.candidate.companion.name == "Lydia"              # equal claims: whoever did not speak last


def test_outspoken_companions_speak_up_far_more_often_than_reserved_ones():
    """Four hours of polls, one a minute, with something to talk about every time (a rotating category)."""
    cats = ["weather", "looting", "arrival", "known_face", "own_memory", "recall_words", "discovery", "lockpick"]
    counts = {}
    for who, ids in (("Vex", VEX), ("Lydia", LYDIA)):
        rng, s, counts[who] = random.Random(7), Scheduler(), 0
        for minute in range(240):
            obs = observe.parse(poll(real=minute * 60.0, companions=[actor(who, ids)]))
            choice, _ = s.decide(obs, [cand(obs, who, ids, cats[minute % len(cats)], topic=f"t{minute}")], rng)
            if choice:
                counts[who] += 1
                s.spoke(choice, obs.real_time)
    assert counts["Vex"] > counts["Lydia"] * 1.5 and counts["Lydia"] > 0
    assert counts["Vex"] <= 240 * 60 / 90                      # never more often than the global gap allows


def test_silence_is_broken_sooner_by_the_restless():
    vex, lydia = TraitBook().lookup("Vex"), TraitBook().lookup("Lydia")
    assert silence_threshold(vex, 1.0) < silence_threshold(lydia, 1.0)
    obs = observe.parse(poll(real=1000.0))
    from livingworld.initiative.occasions import Occasion
    def quiet(who, secs):
        c = cand(obs, who, VEX if who == "Vex" else LYDIA, "silence")
        c.occasion.extra["quiet_for"] = secs
        return c
    assert Scheduler().decide(obs, [quiet("Vex", 900)], AlwaysRng())[0] is not None
    assert Scheduler().decide(obs, [quiet("Lydia", 900)], AlwaysRng())[0] is None


def test_rate_zero_silences_everyone(monkeypatch):
    monkeypatch.setenv(K.RATE_ENV, "0")
    obs = observe.parse(poll())
    assert Scheduler().decide(obs, [cand(obs, "Vex", VEX, "theft_seen")], AlwaysRng())[0] is None


# ---- the poll on a real database -----------------------------------------------------------------------------

def service(clock=None):
    t = [0.0]
    svc = InitiativeService(rng=AlwaysRng(), clock=clock or (lambda: t[0]))
    return svc, t


def test_theft_in_front_of_vex_makes_her_speak_and_is_logged(store, w):
    svc, _ = service()
    svc.handle(store, poll(real=100.0, stats={"Items Stolen": 4}))
    reply = svc.handle(store, poll(real=106.0, stats={"Items Stolen": 5}, watchers=1,
                                   companions=[actor("Vex", VEX, los=True), actor("Lydia", LYDIA, los=False)]))
    assert reply[K.KEY_SPEAK] and reply[K.KEY_SPEAKER] == VEX[1] and reply[K.KEY_KIND] == "remark"
    assert reply[K.KEY_EVENT] == "Vex speaks up to Zachary."
    assert not reply[K.KEY_APPROACH]
    p = svc.pending
    assert p.category == "theft_seen" and "You just saw Zachary" in p.brief and "Do not end with a question" in p.brief
    with store.reading() as db:
        row = db.execute("SELECT * FROM v_initiative_remark").fetchone()
    assert row["speaker_name"] == "Vex" and row["state"] == "offered" and row["npc_id"] == w["vex"]


def test_nothing_while_one_waits_and_a_dropped_offer_does_not_use_the_topic(store, w):
    svc, t = service()
    svc.handle(store, poll(real=100.0))
    assert svc.handle(store, poll(real=106.0, prev="The Ratway", loc_ago=10.0))[K.KEY_SPEAK]
    assert not svc.handle(store, poll(real=112.0, prev="The Ratway", loc_ago=16.0))[K.KEY_SPEAK]   # one waits
    t[0] = 100.0                                                     # the game never started it
    svc.handle(store, poll(real=118.0, prev="The Ratway", loc_ago=22.0))
    with store.reading() as db:
        assert db.execute("SELECT state FROM v_initiative_remark").fetchone()[0] == "dropped"
        assert not H.topic_used(db, "arrive:riften", 0.0)


def test_the_same_observation_is_not_raised_twice(store, w):
    svc, _ = service()
    svc.handle(store, poll(real=100.0))
    svc.handle(store, poll(real=106.0, prev="The Ratway", loc_ago=10.0))
    svc.claim([type("P", (), {"is_player_character": True, "ref_id": "000014"})(),
               type("C", (), {"is_player_character": False, "ref_id": svc.pending.mantella_id})()])
    svc.finish()
    for real in (400.0, 700.0):
        r = svc.handle(store, poll(real=real, prev="The Ratway", loc_ago=60.0))
        assert not r[K.KEY_SPEAK] or "arrive" not in (svc.pending.category if svc.pending else "")


def test_children_never_speak_up(store, w):
    with store.transaction() as db:
        db.execute("UPDATE npc SET is_child = 1 WHERE npc_id = ?", (w["lydia"],))
    svc, _ = service()
    svc.handle(store, poll(real=100.0, companions=[actor("Lydia", LYDIA)]))
    assert not svc.handle(store, poll(real=106.0, prev="x", loc_ago=10.0, companions=[actor("Lydia", LYDIA)]))[K.KEY_SPEAK]


def test_a_relaunch_starts_the_schedule_afresh(store, w):
    svc, _ = service()
    svc.handle(store, poll(real=5000.0, stats={"Chests Looted": 10}))
    svc.handle(store, poll(real=30.0, stats={"Chests Looted": 2}))     # new launch, older save: no false spree
    world = svc._worlds["W"]
    assert world.last_real == 30.0 and world.window == []


def test_claim_matches_only_the_one_on_one_talk_with_that_companion(store, w):
    svc, _ = service()
    svc.handle(store, poll(real=100.0))
    svc.handle(store, poll(real=106.0, prev="The Ratway", loc_ago=10.0))
    P = type("P", (), {"is_player_character": True, "ref_id": "000014"})
    C = lambda ref: type("C", (), {"is_player_character": False, "ref_id": ref})()   # noqa: E731
    assert svc.claim([P(), C("0a2c94"), C(svc.pending.mantella_id)]) is None          # a group: not it
    assert svc.claim([C(svc.pending.mantella_id), C("0a2c94")]) is None               # no player: not it
    assert svc.claim([P(), C(svc.pending.mantella_id)]) is not None


def test_brief_keeps_identities_apart():
    b = compose.brief("Vex", "Zachary", "recall_words", ["{player} said this to you: \"x\""], "question",
                      TraitBook().lookup("Vex"), ["Same old Riften."])
    assert "Zachary has not said anything to Vex" in b and "Speak as Vex only" in b
    assert "Do not credit them to anyone else" in b and "Same old Riften." in b and "Ask Zachary" in b
    assert compose.stand_in("Vex", "Zachary").startswith("(Vex speaks up on their own")


def test_off_by_default(monkeypatch):
    monkeypatch.delenv(K.ENV, raising=False)
    assert not K.enabled()


# ---- end to end through Mantella -----------------------------------------------------------------------------

from livingworld.harness import actors as A                                    # noqa: E402
from livingworld.harness.scripted_llm import ScriptedLLM                       # noqa: E402
from livingworld.harness.session import HeadlessSession                        # noqa: E402
from livingworld.integration import ENV_VAR, LivingWorld                       # noqa: E402
from livingworld.dialogue import party                                         # noqa: E402
from src.http.communication_constants import communication_constants as comm_consts   # noqa: E402


class SpeakerLLM(ScriptedLLM):
    def _choose_reply(self, openai_messages):
        system = str(openai_messages[0].get("content", "")) if openai_messages else ""
        for name in ("Vex", "Lydia", "Brand-Shei"):
            if f"You are {name}" in system:
                self.counts = getattr(self, "counts", {})
                self.counts[name] = self.counts.get(name, 0) + 1
                return f"{name} line {self.counts[name]}."
        return super()._choose_reply(openai_messages)


def vex_actor(follower=True):
    a = A.actor("Vex", VEX[0], VEX[1], 1, "Imperial", "FemaleCommander")
    a[comm_consts.KEY_ACTOR_CUSTOMVALUES] = {party.FOLLOWER_KEY: follower}
    return a


def game_poll(real, **kw):
    p = poll(real=real, companions=[actor("Vex", VEX)], **kw)
    p[comm_consts.KEY_REQUESTTYPE] = K.REQUEST
    p[K.KEY_WORLD_ID] = "HeadlessTest"
    return p


@pytest.fixture
def lw_inline(monkeypatch):
    monkeypatch.setenv(ENV_VAR, "1")
    monkeypatch.setattr(LivingWorld, "start_workers", False)


def first_meeting(s):
    s.start([A.player("Zachary"), vex_actor()], location="Riften", game_days=10.0)
    s.continue_until_player_turn()
    s.say("Let's get moving, Vex.")
    s.end(game_days=10.01)


def test_end_to_end_vex_speaks_first_on_arrival_and_the_answer_is_recorded(tmp_path, lw_inline):
    llm = SpeakerLLM()
    with HeadlessSession(str(tmp_path), llm) as s:
        first_meeting(s)
        lw = LivingWorld.latest
        lw._initiative_service().rng = AlwaysRng()
        s.post(game_poll(100.0, days=10.2, location="Riften", prev="", loc_ago=-1.0))
        reply = s.post(game_poll(106.0, days=10.2, location="Riften", prev="The Rift", loc_ago=10.0))
        assert reply[comm_consts.KEY_REPLYTYPE] == K.REPLY and reply[K.KEY_SPEAK]
        assert reply[K.KEY_SPEAKER] == VEX[1]
        # the game starts the one-on-one talk; Vex speaks first
        s.start([A.player("Zachary"), vex_actor()], location="Riften", game_days=10.21)
        lines = s.continue_until_player_turn()
        assert [l.speaker for l in lines][:1] == ["Vex"]
        call = [c for c in llm.dialogue_calls if "You are Vex" in c.system_prompt][-1]
        assert "# Vex speaks up" in call.system_prompt and "arrived in Riften" in call.system_prompt
        assert "call home" in call.system_prompt
        assert "Vex speaks up on their own" in call.last_user_text and "Hello" not in call.last_user_text
        s.say("Home sweet home, eh?")
        s.end(game_days=10.22)
    db = open_db(tmp_path)
    states = [r[0] for r in db.execute("SELECT state FROM initiative_remark_change ORDER BY change_id")]
    assert states == ["offered", "started", "spoken", "answered"]
    said = db.execute("SELECT text FROM initiative_remark_change WHERE state = 'spoken'").fetchone()[0]
    assert said.startswith("Vex line")
    # nobody put words in the player's mouth: the player's stored lines are only what the player said
    player_lines = [r[0] for r in db.execute("SELECT u.text FROM utterance u JOIN npc n ON n.npc_id = u.speaker_id"
                                             " WHERE n.is_player = 1 ORDER BY u.utt_id")]
    assert player_lines == ["Let's get moving, Vex.", "Home sweet home, eh?"]


def test_end_to_end_an_ordinary_talk_gets_no_brief(tmp_path, lw_inline):
    llm = SpeakerLLM()
    with HeadlessSession(str(tmp_path), llm) as s:
        first_meeting(s)
        s.start([A.player("Zachary"), vex_actor()], location="Riften", game_days=10.3)
        s.continue_until_player_turn()
        s.say("What now?")
        assert not any("speaks up" in c.system_prompt for c in llm.dialogue_calls)


def test_end_to_end_unanswered_remark_and_closing(tmp_path, lw_inline):
    llm = SpeakerLLM()
    with HeadlessSession(str(tmp_path), llm) as s:
        first_meeting(s)
        lw = LivingWorld.latest
        lw._initiative_service().rng = AlwaysRng()
        s.post(game_poll(100.0, days=10.2))
        assert s.post(game_poll(106.0, days=10.2, prev="The Rift", loc_ago=10.0))[K.KEY_SPEAK]
        s.start([A.player("Zachary"), vex_actor()], location="Riften", game_days=10.21)
        s.continue_until_player_turn()
        # the mic wait after her line: a remark waits a short while, and only once
        assert lw.initiative_silence(lw.context) == K.silence_wait()
        assert lw.initiative_silence(lw.context) == 0.0
        lw.initiative_unanswered(lw.context)
        s.end(game_days=10.22)
    db = open_db(tmp_path)
    states = [r[0] for r in db.execute("SELECT state FROM initiative_remark_change ORDER BY change_id")]
    assert states == ["offered", "started", "spoken", "unanswered"]


def test_poll_answers_quietly_when_the_feature_is_off(tmp_path, lw_inline, monkeypatch):
    monkeypatch.delenv(K.ENV, raising=False)
    with HeadlessSession(str(tmp_path), SpeakerLLM()) as s:
        first_meeting(s)
        reply = s.post(game_poll(106.0, prev="The Rift", loc_ago=10.0))
        assert reply[comm_consts.KEY_REPLYTYPE] == K.REPLY and not reply[K.KEY_SPEAK]
        assert reply[K.KEY_POLL_AFTER] >= 60


def open_db(work_dir):
    import sqlite3
    conn = sqlite3.connect(work_dir / "data" / "livingworld" / "HeadlessTest.sqlite")
    return conn


def brand_shei():
    a = A.actor("Brand-Shei", 0x0001336E, 0x0001336F, 0, "DarkElf", "MaleDarkElf")
    a[comm_consts.KEY_ACTOR_CUSTOMVALUES] = {party.FOLLOWER_KEY: False}
    return a


def lydia_actor():
    a = A.actor("Lydia", LYDIA[0], LYDIA[1], 1, "Nord", "FemaleEvenToned")
    a[comm_consts.KEY_ACTOR_CUSTOMVALUES] = {party.FOLLOWER_KEY: True}
    return a


def test_cut_ins_follow_personality_the_outspoken_companion_cuts_in(tmp_path, lw_inline, monkeypatch):
    monkeypatch.setenv(party.INTERJECT_ENV, "2")
    llm = SpeakerLLM()
    with HeadlessSession(str(tmp_path), llm) as s:
        s.start([A.player("Zachary"), brand_shei(), lydia_actor(), vex_actor()], location="Riften", game_days=10.0)
        s.continue_until_player_turn()
        spoke = []
        for line in ("What are you selling today?", "Any news from the docks?", "How much for the amulet?",
                     "Is that a fair price?", "Where did you get it?", "Fine, I'll think about it."):
            spoke += [l.speaker for l in s.say(line)]
        assert spoke.count("Vex") > spoke.count("Lydia")
        notes = [c.system_prompt for c in llm.dialogue_calls if "You are Vex" in c.system_prompt
                 and "# A remark, if you have one" in c.system_prompt]
        assert notes and "Keep straight who said what" in notes[0] and "Brand-Shei" in notes[0]
        assert "you may correct it, naming Brand-Shei" in notes[0]        # Vex will challenge


def test_cut_ins_unchanged_when_the_feature_is_off(tmp_path, lw_inline, monkeypatch):
    monkeypatch.delenv(K.ENV, raising=False)
    monkeypatch.setenv(party.INTERJECT_ENV, "2")
    llm = SpeakerLLM()
    with HeadlessSession(str(tmp_path), llm) as s:
        s.start([A.player("Zachary"), brand_shei(), lydia_actor(), vex_actor()], location="Riften", game_days=10.0)
        s.continue_until_player_turn()
        for line in ("What are you selling today?", "Any news from the docks?", "How much for the amulet?"):
            s.say(line)
        notes = [c.system_prompt for c in llm.dialogue_calls if "# A remark, if you have one" in c.system_prompt]
        assert notes and all("Keep straight who said what" not in n for n in notes)


def test_the_start_reply_tells_the_game_whether_to_poll(tmp_path, lw_inline, monkeypatch):
    with HeadlessSession(str(tmp_path), SpeakerLLM()) as s:
        reply = s.start([A.player("Zachary"), vex_actor()], location="Riften", game_days=10.0)
        assert reply.get("mantella_lw_initiative_on") is True
    monkeypatch.delenv(K.ENV, raising=False)
    with HeadlessSession(str(tmp_path / "b"), SpeakerLLM()) as s:
        assert s.start([A.player("Zachary"), vex_actor()], location="Riften", game_days=10.0).get(
            "mantella_lw_initiative_on") is False
