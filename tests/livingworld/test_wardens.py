"""Plains Wardens detachments, phase 1 (livingworld/wardens): posts, people, shifts, cover identities, prompts.

Rule tests on a real in-memory database. They cannot show the game side (LWRiftenWatch.esp actors, outfits,
patrol packages, faction behaviour): those need the in-game test listed in the design doc."""
import pytest

from livingworld.store.world_store import WorldStore
from livingworld.territory import prompts as TP, store as G
from livingworld.wardens import config, debug as WD, deploy as D, dev, prompts as P, store as S
from livingworld.wardens import wardens_debug_enabled, wardens_enabled


@pytest.fixture
def store():
    return WorldStore(":memory:")


@pytest.fixture
def db(store):
    with store.transaction() as conn:
        yield conn


def npc(db, name, base, plugin="Skyrim.esm", ref=None, player=0):
    return db.execute("INSERT INTO npc (plugin, base_form_id, ref_form_id, display_name, is_player, created_gt)"
                      " VALUES (?,?,?,?,?,0)", (plugin, base, ref or f"{plugin}|{base}", name, player)).lastrowid


@pytest.fixture
def world(db):
    player = npc(db, "Zachary Lex", "0x00000007", player=1)
    grelka = npc(db, "Grelka", "0x000136C5", ref="Skyrim.esm|0x0004E0B3")   # Mantella already knows her
    mjoll = npc(db, "Mjoll the Lioness", "0x0001336B")
    return {"player": player, "grelka": grelka, "mjoll": mjoll}


def riften():
    return config.by_key("riften")


# ---- data and flags ----

def test_flags(monkeypatch):
    monkeypatch.delenv("MANTELLA_LW_WARDENS", raising=False)
    assert not wardens_enabled() and not wardens_debug_enabled()
    monkeypatch.setenv("MANTELLA_LW_WARDENS", "1")
    assert wardens_enabled() and wardens_debug_enabled()
    monkeypatch.setenv("MANTELLA_LW_WARDENS_DEBUG", "0")
    assert not wardens_debug_enabled()


def test_riften_data_matches_the_brief():
    cfg = riften()
    assert cfg.undercover and cfg.public_org == "riften_guard"
    assert cfg.commander.name == "Grelka" and cfg.commander.base_id == "0x000136C5"
    assert {p.key: p.staff for p in cfg.posts} == {"marketplace": 2, "canal_docks": 2, "mistveil_keep": 1,
                                                    "bee_and_barb": 1, "ratway_entrance": 1, "city_gate": 1}
    assert cfg.default_count == 8 and len(cfg.wardens) == 12 and sum(w.enabled for w in cfg.wardens) == 8


def test_authority_table_matches_the_brief():
    r = config.rules()
    assert {k for k, v in r.items() if v.level == "independent"} == {
        "change_patrol", "assign_soldier", "investigate", "interview_witness", "protect_civilian",
        "request_reinforcements"}
    assert r["security_meeting"].level == "conditional" and r["security_meeting"].min_available == 4
    assert {k for k, v in r.items() if v.level == "player"} == {"dangerous_raid", "major_operation",
                                                                "change_alliance", "declare_war"}


def test_plan_default_is_the_brief_deployment():
    slots = D.plan(riften())
    assert len(slots) == 8
    per_post = {}
    for s in slots:
        per_post[s.post.key] = per_post.get(s.post.key, 0) + 1
    assert per_post == {p.key: p.staff for p in riften().posts}
    market = [s for s in slots if s.post.key == "marketplace"]
    assert {(s.start, s.end) for s in market} == {(6, 20), (20, 6)}   # two shifts, day and night


def test_plan_counts_are_configurable():
    assert [s.post.key for s in D.plan(riften(), 3)] == ["marketplace", "canal_docks", "mistveil_keep"]
    assert len(D.plan(riften(), 12)) == 12           # spares double the posts
    assert len(D.plan(riften(), 40)) == 12           # never more people than the plugin provides
    assert D.plan(riften(), 0) == []
    assert len({s.person.ref_id for s in D.plan(riften(), 12)}) == 12


def test_dev_plan_prints(capsys):
    lines = []
    assert dev.run(["plan", "--count", "2"], out=lines.append) == 0
    assert len(lines) == 2 and "Marketplace" in lines[0]


# ---- deployment ----

def test_deploy_posts_people_and_appoints_grelka(db, world):
    r = D.deploy(db, "riften", 10.0)
    assert len(r.posted) == 8 and r.commander == "Grelka"
    det = S.detachment(db, "riften")
    assert det.commander_id == world["grelka"]            # the existing row, not a new Grelka
    assert db.execute("SELECT COUNT(*) FROM npc WHERE display_name = 'Grelka'").fetchone()[0] == 1
    people = S.wardens(db, det)
    assert len(people) == 8 and all(p.faction == "wardens" and p.site_key == "det:riften" for p in people)
    assert G.commander(db, "det:riften").npc_id == world["grelka"]
    haldor = S.find_person(db, riften().wardens[0])
    assert db.execute("SELECT ref_form_id FROM npc WHERE npc_id = ?", (haldor,)).fetchone()[0] == \
        "LWRiftenWatch.esp|0x00000830"                     # the key the game will send for him
    assert S.shift_of(db, haldor).post_key == "marketplace"
    assert S.cover_of(db, haldor).public_role == "a Riften city guard"
    assert S.state_of(db, haldor) == "available"


def test_deploy_is_idempotent(db, world):
    D.deploy(db, "riften", 10.0)
    counts = {t: db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
              for t in ("garrison_assignment", "patrol_shift", "cover_identity", "cover_knowledge", "detachment_change",
                        "world_event", "personnel_state")}
    r = D.deploy(db, "riften", 11.0)
    assert (r.posted, r.moved, r.recalled, r.commander) == ([], [], [], None)
    assert counts == {t: db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in counts}


def test_the_circle_of_trust(db, world):
    D.deploy(db, "riften", 10.0)
    det = S.detachment(db, "riften")
    ids = [p.npc_id for p in S.wardens(db, det)]
    for w in ids:
        holders = {r["holder_id"] for r in S.cover_holders(db, w)}
        assert holders == (set(ids) - {w}) | {world["grelka"], world["player"]}
        assert world["mjoll"] not in holders


def test_reducing_the_detachment_recalls_and_ends_covers(db, world):
    D.deploy(db, "riften", 10.0)
    r = D.deploy(db, "riften", 12.0, 5)
    assert len(r.recalled) == 3
    det = S.detachment(db, "riften")
    assert len(S.wardens(db, det)) == 5
    gone = S.find_person(db, riften().wardens[7])
    assert S.cover_of(db, gone) is None and S.shift_of(db, gone).post_key is None and S.state_of(db, gone) == "off_duty"
    assert S.posting(db, gone) is None


def test_children_never_serve(db, world):
    kid = S.ensure_person(db, riften().wardens[0], 1.0)
    db.execute("UPDATE npc SET is_child = 1 WHERE npc_id = ?", (kid,))
    D.deploy(db, "riften", 10.0)
    assert S.posting(db, kid) is None


def test_appointing_a_new_commander_keeps_one(db, world):
    D.deploy(db, "riften", 10.0)
    det = S.detachment(db, "riften")
    assert D.appoint(db, det, world["mjoll"], 11.0)
    assert S.detachment(db, "riften").commander_id == world["mjoll"]
    assert G.commander(db, "det:riften").npc_id == world["mjoll"]
    assert not D.appoint(db, S.detachment(db, "riften"), world["mjoll"], 12.0)


def test_rows_are_append_only(db, world):
    D.deploy(db, "riften", 10.0)
    for t in ("detachment", "detachment_change", "patrol_shift", "cover_identity", "cover_knowledge", "personnel_state"):
        with pytest.raises(Exception):
            db.execute(f"UPDATE {t} SET timeline_id = timeline_id")


# ---- save timelines ----

def test_loading_an_older_save_hides_the_deployment(db, world):
    D.deploy(db, "riften", 10.0)
    db.execute("UPDATE timeline SET is_active = 0")
    db.execute("INSERT INTO timeline (parent_id, branch_game_time, is_active) VALUES (1, 5.0, 1)")
    assert S.detachment(db, "riften") is None
    assert S.posting(db, S.find_person(db, riften().wardens[0])) is None
    # deploying in this branch writes on this branch only
    D.deploy(db, "riften", 6.0, 3)
    assert len(S.wardens(db, S.detachment(db, "riften"))) == 3
    db.execute("UPDATE timeline SET is_active = 0")
    db.execute("UPDATE timeline SET is_active = 1 WHERE timeline_id = 1")
    assert len(S.wardens(db, S.detachment(db, "riften"))) == 8


def test_shifts_persist_and_cover_the_night(db, world):
    D.deploy(db, "riften", 10.0)
    eirik = S.find_person(db, riften().wardens[4])
    sh = S.shift_of(db, eirik)
    assert (sh.post_key, sh.start_hour, sh.end_hour) == ("ratway_entrance", 18, 6)
    assert sh.covers(23) and sh.covers(2) and not sh.covers(12)


# ---- prompts ----

def test_warden_prompt_keeps_cover_in_front_of_outsiders(db, world):
    D.deploy(db, "riften", 10.0)
    haldor = S.find_person(db, riften().wardens[0])
    text = "\n".join(P.lines(db, haldor, "Haldor", [haldor, world["mjoll"], world["player"]], 9.0, "Zachary"))
    assert "secretly a sworn Plains Warden of the Riften Detachment" in text and "Grelka" in text
    assert "a Riften city guard" in text and "(on duty now)" in text
    assert "Mjoll the Lioness must believe Haldor is just a Riften city guard" in text
    assert "Zachary Lex must believe" not in text            # the player knows


def test_warden_prompt_among_insiders(db, world):
    D.deploy(db, "riften", 10.0)
    haldor = S.find_person(db, riften().wardens[0])
    text = "\n".join(P.lines(db, haldor, "Haldor", [haldor, world["grelka"], world["player"]], 23.0, "Zachary"))
    assert "Everyone here knows the truth" in text and "(off duty now)" in text


def test_outsider_prompt_says_nothing(db, world):
    D.deploy(db, "riften", 10.0)
    haldor = S.find_person(db, riften().wardens[0])
    assert P.lines(db, world["mjoll"], "Mjoll the Lioness", [world["mjoll"], haldor], 9.0, "Zachary") == []


def test_commander_prompt_lists_the_roster(db, world):
    D.deploy(db, "riften", 10.0)
    text = "\n".join(P.lines(db, world["grelka"], "Grelka", [world["grelka"]], 9.0, "Zachary"))
    assert "secretly commands the Riften Detachment" in text and "8 Wardens" in text
    assert "Haldor: the Marketplace, from 6 am to 8 pm" in text
    assert "never claims a Warden did something no report says" in text


def test_a_told_secret_shows_only_when_the_warden_is_here(db, world):
    D.deploy(db, "riften", 10.0)
    haldor = S.find_person(db, riften().wardens[0])
    assert S.learn_cover(db, world["mjoll"], haldor, "told", 11.0, told_by=world["player"])
    assert not S.learn_cover(db, world["mjoll"], haldor, "told", 12.0, told_by=world["player"])
    assert P.lines(db, world["mjoll"], "Mjoll the Lioness", [world["mjoll"]], 9.0, "Zachary") == []
    text = "\n".join(P.lines(db, world["mjoll"], "Mjoll the Lioness", [world["mjoll"], haldor], 9.0, "Zachary"))
    assert "Haldor, who passes as a Riften city guard, is secretly a Plains Warden (someone told them)" in text
    # and Haldor no longer has to hide it from her
    text = "\n".join(P.lines(db, haldor, "Haldor", [haldor, world["mjoll"]], 9.0, "Zachary"))
    assert "must believe" not in text


def test_territory_prompt_leaves_detachment_postings_alone(db, world):
    D.deploy(db, "riften", 10.0)
    haldor = S.find_person(db, riften().wardens[0])
    assert TP.lines(db, haldor, "Haldor", 10.0) == []


# ---- test commands ----

def test_debug_commands(db, world):
    assert WD.run(db, "debug wardens status", None, 1.0) == "no detachment deployed"
    assert WD.run(db, "debug wardens appoint", world["mjoll"], 1.0).startswith("Riften is not deployed")
    assert "8 posted" in WD.run(db, "debug wardens deploy", None, 10.0)
    assert "Haldor@the Marketplace" in WD.run(db, "debug wardens status", None, 10.5)
    out = WD.run(db, "debug wardens shift Haldor city gate 8 16", None, 11.0)
    assert "Haldor now keeps the city gate from 8:00 to 16:00" == out
    haldor = S.find_person(db, riften().wardens[0])
    assert S.shift_of(db, haldor).post_key == "city_gate"
    assert "now knows" in WD.run(db, "debug wardens tell Haldor", world["mjoll"], 12.0)
    assert "now commands" in WD.run(db, "debug wardens appoint", world["mjoll"], 13.0)
    assert "9 recalled" in WD.run(db, "debug wardens recall", None, 14.0)   # Grelka stayed on as a Warden
    assert S.detachment(db, "riften").status == "suspended"
    assert WD.run(db, "debug guard status", None, 1.0) is None
    assert WD.run(db, "hello there", None, 1.0) is None


def test_debug_line_is_recognised():
    from livingworld.dialogue import debug_lines
    assert debug_lines.is_debug("debug wardens deploy 8")
    assert debug_lines.command_text("the bug wardens status") == "debug wardens status"


# ---- game sync ----

def test_sync_sends_nothing_before_deployment(db, world):
    from livingworld.wardens import sync
    assert sync.keys(db) == {}


def test_sync_lists_every_plugin_actor(db, world):
    from livingworld.wardens import sync
    D.deploy(db, "riften", 10.0, 6)
    k = sync.keys(db)
    rows = k[sync.KEY_SHIFTS]
    assert len(rows) == 12 and k[sync.KEY_POSTS][0] == "marketplace"
    assert rows[0] == "LWRiftenWatch.esp|0x00000830|marketplace|6|20"
    assert rows[7] == "LWRiftenWatch.esp|0x00000837||0|0"     # not posted: the plugin disables him
    S.set_state(db, S.find_person(db, riften().wardens[0]), S.detachment(db, "riften").det_id, "missing", 11.0, "admin")
    assert sync.shifts(db)[0] == "LWRiftenWatch.esp|0x00000830||0|0"


# ---- phase 2: the commander's command ----

from livingworld.wardens import command as C, orders as O, words as W


def deployed(db):
    D.deploy(db, "riften", 10.0)
    return S.detachment(db, "riften")


def wid(db, i):
    return S.find_person(db, riften().wardens[i])


def test_words_read_plain_orders_only():
    assert W.orders("Grelka, take command of the Riften detachment.")[0].verb == "appoint"
    assert W.orders("Would you take command of the detachment?") == []
    assert W.orders("If you take command of the detachment, I will pay you.") == []
    o = W.orders("Send Sigrun over to the docks, that is an order")[0]
    assert (o.verb, o.who, o.where, o.insist) == ("assign", "Sigrun", "the docks", True)
    assert W.orders("put him on the gate") == [] and W.orders("attack them now") == []
    assert W.orders("Storm the Ragged Flagon!")[0].where == "Ragged Flagon"
    assert W.orders("You have my permission.")[0].verb == "approve"


def test_authority_levels(db, world):
    det = deployed(db)
    assert C.judge(db, det, "change_patrol").outcome == "done"
    assert C.judge(db, det, "security_meeting").outcome == "done"          # 8 available >= 4
    assert C.judge(db, det, "dangerous_raid").outcome == "pending_player"
    assert C.judge(db, det, "declare_war").outcome == "pending_player"
    assert C.judge(db, det, "summon_dragons").outcome == "clarify"
    for i in range(5):
        S.set_state(db, wid(db, i), det.det_id, "injured", 11.0, "admin")
    assert C.judge(db, det, "security_meeting").outcome == "declined"      # only 3 left


def test_player_assignment_is_carried_out(db, world):
    det = deployed(db)
    v = C.assign(db, det, wid(db, 6), "city_gate", 11.0)                    # Ylva, the market's second
    assert v.outcome == "done" and S.shift_of(db, wid(db, 6)).post_key == "city_gate"
    row = S.decisions(db, det.det_id)[0]
    assert (row["kind"], row["outcome"], row["decided_by"]) == ("assign_soldier", "done", "player")
    assert S.shift_of(db, wid(db, 6)).set_by == "player"


def test_commander_pushes_back_on_leaving_a_post_unguarded(db, world):
    det = deployed(db)
    v = C.assign(db, det, wid(db, 2), "marketplace", 11.0)                  # Ottar holds Mistveil Keep alone
    assert v.outcome == "declined" and "leave outside Mistveil Keep unguarded" in v.reason
    assert "instead" in v.alternative and "insist" in v.alternative
    assert S.shift_of(db, wid(db, 2)).post_key == "mistveil_keep"           # nothing moved
    v = C.assign(db, det, wid(db, 2), "marketplace", 12.0, insist=True)
    assert v.outcome == "done" and S.shift_of(db, wid(db, 2)).post_key == "marketplace"


def test_unavailable_or_unknown_is_refused_or_questioned(db, world):
    det = deployed(db)
    S.set_state(db, wid(db, 0), det.det_id, "injured", 11.0, "game")
    v = C.assign(db, det, wid(db, 0), "city_gate", 12.0)
    assert v.outcome == "declined" and "injured" in v.reason and v.alternative.startswith("send ")
    assert C.assign(db, det, world["mjoll"], "city_gate", 12.0).outcome == "clarify"
    assert C.assign(db, det, wid(db, 1), "the moon", 12.0).outcome == "clarify"


def test_raid_orders_meet_doctrine(db, world):
    det = deployed(db)
    v = C.judge(db, det, "dangerous_raid", by_player=True)
    assert v.outcome == "declined" and "insist" in v.alternative            # Grelka: caution 0.6 vs aggression 0.3
    assert C.judge(db, det, "dangerous_raid", by_player=True, insist=True).outcome == "done"
    for i in range(6):
        S.set_state(db, wid(db, i), det.det_id, "injured", 11.0, "admin")
    v = C.judge(db, det, "dangerous_raid", by_player=True, insist=True)
    assert v.outcome == "declined" and "only 2 Wardens" in v.reason        # insisting cannot make people


def test_initiative_covers_an_empty_post(db, world):
    det = deployed(db)
    S.set_state(db, wid(db, 2), det.det_id, "missing", 11.0, "game")        # Mistveil Keep left empty
    moved = C.rebalance(db, det, 12.0)
    assert len(moved) == 1 and moved[0].outcome == "done"
    assert C.coverage(db, det)["mistveil_keep"]
    row = S.decisions(db, det.det_id)[0]
    assert row["decided_by"] == "rules" and row["authority"] == "independent"
    assert C.rebalance(db, det, 13.0) == []                                  # nothing more to do


def test_authorisation_requests_and_answers(db, world):
    det = deployed(db)
    v = C.request(db, det, "dangerous_raid", 11.0, {"target": "Ratway"})
    assert v.outcome == "pending_player" and len(C.pending(db, det)) == 1
    assert C.answer(db, det, v.decision_id, True, 12.0) is not None
    assert C.pending(db, det) == []
    assert C.answer(db, det, v.decision_id, False, 13.0) is None            # answered once


def test_spoken_orders_end_to_end(db, world):
    people = {world["grelka"]: "Grelka"}
    notes = O.apply(db, W.orders("Grelka, take command of the Riften detachment."), people, 10.0)
    assert "has just been given command of the Riften Detachment" in notes[0] and "8 Wardens" in notes[0]
    det = S.detachment(db, "riften")
    assert det.commander_id == world["grelka"]
    notes = O.apply(db, W.orders("Put Ottar on the market."), people, 11.0)
    assert "Grelka refused" in notes[0] and "unguarded" in notes[0]
    notes = O.apply(db, W.orders("Put Ottar on the market. I insist."), people, 12.0)
    assert "Grelka agreed" in notes[0]
    notes = O.apply(db, W.orders("Raid the Ratway."), people, 13.0)
    assert "Grelka refused" in notes[0]
    notes = O.apply(db, W.orders("Raid the Ratway, that is an order."), people, 14.0)
    assert "planned, not carried out" in notes[0]
    # without the commander present nothing is ordered
    assert O.apply(db, W.orders("Put Ylva on the gate."), {world["mjoll"]: "Mjoll"}, 15.0) == []


def test_commander_prompt_shows_authority_and_recent_decisions(db, world):
    det = deployed(db)
    C.assign(db, det, wid(db, 2), "marketplace", 11.0)
    C.request(db, det, "dangerous_raid", 11.0)
    text = "\n".join(P.lines(db, world["grelka"], "Grelka", [world["grelka"]], 9.0, "Zachary", now=11.2))
    assert "may change patrol routes" in text and "needs Zachary's word to conduct dangerous raids" in text
    assert "Just now Grelka refused a matter (assign soldier): moving Ottar would leave" in text
    assert "has asked Zachary to authorise: dangerous raid" in text
    later = "\n".join(P.lines(db, world["grelka"], "Grelka", [world["grelka"]], 9.0, "Zachary", now=13.0))
    assert "Just now" not in later
