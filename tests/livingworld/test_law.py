"""Legal system J1: the legal code, offices and legal knowledge by role (livingworld/law).

Rule tests on a real in-memory database built from the migrations. They do not show how an NPC phrases the law in
game; that needs a conversation in VR (see the README's Law section).
"""
import pytest

from livingworld.law import code as LC
from livingworld.law import law_enabled
from livingworld.law import literacy as LIT
from livingworld.law import offices as OF
from livingworld.store.world_store import WorldStore

RIFT, WHITERUN = "The Rift", "Whiterun"
USER_CATEGORIES = {"assault_and_murder", "theft_and_burglary", "fraud_and_extortion", "bribery_and_corruption",
                   "abuse_of_authority", "unlawful_detention", "intimidation_and_coercion", "conspiracy",
                   "obstruction_of_justice", "organized_crime", "treason_and_military"}
EVIDENCE_E1 = ("bribery", "intimidation", "abuse_of_authority", "murder", "theft", "complicity")


@pytest.fixture
def db():
    store = WorldStore(":memory:")
    with store.transaction() as conn:
        yield conn


def npc(db, name, base_id, plugin="Skyrim.esm", player=False):
    return db.execute("INSERT INTO npc (plugin, base_form_id, ref_form_id, display_name, is_player, created_gt)"
                      " VALUES (?,?,?,?,?,0)", (plugin, base_id, None, name, int(player))).lastrowid


def load_older_save(db, at):
    db.execute("UPDATE timeline SET is_active = 0")
    db.execute("INSERT INTO timeline (parent_id, branch_game_time, is_active) VALUES (1, ?, 1)", (at,))


# ---- data ----

def test_shipped_law_data_is_sound():
    assert LC.validate() == []
    assert OF.validate() == []
    assert LIT.validate() == []


def test_every_requested_category_has_offenses_with_elements_and_one_who_did_it():
    offs = LC.offenses()
    assert {o.category for o in offs.values()} >= USER_CATEGORIES
    for o in offs.values():
        assert o.required, o.key
        assert any(e.facet == "identity" for e in o.elements), o.key
        assert {e.facet for e in o.elements} <= set(LC.FACETS)
        assert o.public


def test_the_evidence_layers_offenses_exist_with_its_facets():
    for key in EVIDENCE_E1:
        o = LC.offense(key)
        assert o is not None, key
    b = LC.offense("bribery")
    assert [(e.key, e.facet) for e in b.elements] == [
        ("payment", "event"), ("payer_and_official", "identity"), ("improper_purpose", "intent"),
        ("official_act", "responsibility")]
    assert [e.key for e in b.required] == ["payment", "payer_and_official", "improper_purpose", "official_act"]
    from livingworld.evidence import standards as ST      # the evidence layer reads the same file
    for key in EVIDENCE_E1:
        assert [(e.key, e.facet) for e in ST.offense(key).elements] == [
            (e.key, e.facet) for e in LC.offense(key).elements]
        assert {e.facet for e in LC.offense(key).elements} == set(LC.FACETS)
    assert set(ST.offense_keys()) == set(LC.offenses())


def test_severity_sets_the_forum_and_military_offenses_go_to_a_tribunal():
    assert LC.offense("brawling").forum == "magistrate"
    assert LC.offense("theft").forum == "magistrate"
    assert LC.offense("bribery").forum == "hold_court"
    assert LC.offense("murder").forum == "hold_court"
    assert LC.offense("desertion").forum == "military_tribunal"
    assert LC.offense("misconduct_in_office").requires_office
    abuse = LC.offense("abuse_of_authority")
    assert abuse.element("official").facet == "identity" and abuse.element("direction").facet == "responsibility"


def test_no_offense_carries_death():
    for o in LC.offenses().values():
        assert "death" not in o.penalties and "execution" not in o.penalties


def test_brawling_theft_and_assault_keys_match_the_guard_arrest_charges():
    for charge in ("theft", "brawling", "assault"):    # guard/arrest.py Config.sentences
        assert LC.offense(charge) is not None


# ---- codes and holds ----

def test_the_rift_keeps_the_stormcloak_code_and_whiterun_the_imperial(db):
    rift = LC.in_force(db, RIFT, 10)
    wr = LC.in_force(db, WHITERUN, 10)
    assert rift.allegiance == "stormcloak" and wr.allegiance == "imperial"
    assert not rift.applies("talos_worship") and wr.applies("talos_worship")
    assert rift.applies("smuggling") and not wr.applies("smuggling")      # a Rift edict only
    assert "Ulfric" in rift.get("treason").element("allegiance").text
    assert "Ulfric" not in wr.get("treason").element("allegiance").text
    assert rift.version != wr.version


def test_hold_names_match_case_insensitively_and_unknown_holds_are_refused(db):
    assert LC.in_force(db, "the rift", 1).hold == RIFT
    with pytest.raises(ValueError):
        LC.in_force(db, "Atlantis", 1)
    assert LC.hold_of("Riften, Mistveil Keep") == RIFT
    assert LC.hold_of("Nowhere in particular") is None


def test_a_change_of_allegiance_applies_from_that_day_only(db):
    LC.set_allegiance(db, RIFT, "imperial", 100.0, reason="the Legion took Riften")
    assert LC.in_force(db, RIFT, 99.0).allegiance == "stormcloak"
    after = LC.in_force(db, RIFT, 101.0)
    assert after.allegiance == "imperial" and after.applies("talos_worship")
    assert after.applies("smuggling")      # the hold's own edicts survive a change of side
    with pytest.raises(ValueError):
        LC.set_allegiance(db, RIFT, "thalmor", 102.0)


def test_amendments_never_apply_backwards(db):
    before = LC.in_force(db, RIFT, 50.0)
    LC.amend(db, RIFT, "theft", {"penalties": {"fine": [100, 1000]}, "severity": "S3"}, 60.0, reason="Laila's edict")
    old = LC.in_force(db, RIFT, 55.0)
    new = LC.in_force(db, RIFT, 61.0)
    assert old.get("theft").penalties["fine"] == [20, 500] and old.get("theft").severity == "S2"
    assert old.version == before.version
    assert new.get("theft").penalties["fine"] == [100, 1000] and new.get("theft").severity == "S3"
    assert new.get("theft").penalties["restitution"] is True       # amendments merge, they do not replace
    assert new.version != old.version and new.changes
    assert LC.in_force(db, WHITERUN, 61.0).get("theft").severity == "S2"   # only that hold


def test_an_amendment_written_now_can_take_effect_later_but_never_earlier(db):
    LC.amend(db, RIFT, "theft", {"severity": "S3"}, 60.0, effective_gt=70.0)
    assert LC.in_force(db, RIFT, 65.0).get("theft").severity == "S2"
    assert LC.in_force(db, RIFT, 71.0).get("theft").severity == "S3"
    LC.amend(db, RIFT, "fraud", {"severity": "S4"}, 80.0, effective_gt=10.0)    # back-dating is clamped
    assert LC.in_force(db, RIFT, 79.0).get("fraud").severity == "S3"


def test_repeal_and_enact(db):
    LC.repeal(db, RIFT, "smuggling", 40.0, reason="the docks are free")
    assert LC.in_force(db, RIFT, 39.0).applies("smuggling")
    assert not LC.in_force(db, RIFT, 41.0).applies("smuggling")
    LC.enact(db, WHITERUN, "smuggling", 42.0)
    assert LC.in_force(db, WHITERUN, 43.0).applies("smuggling")
    new = {"name": "Skooma dealing", "category": "fraud_and_extortion", "severity": "S3", "public": "selling skooma",
           "elements": [{"key": "sale", "facet": "event", "text": "skooma was sold"},
                        {"key": "dealer", "facet": "identity", "text": "the accused sold it"}],
           "penalties": {"fine": [100, 500]}}
    LC.enact(db, WHITERUN, "skooma_dealing", 44.0, offense_def=new)
    assert LC.in_force(db, WHITERUN, 45.0).get("skooma_dealing").name == "Skooma dealing"
    with pytest.raises(ValueError):
        LC.enact(db, WHITERUN, "bad", 46.0, offense_def=dict(new, elements=[{"key": "x", "facet": "mood", "text": "t"}]))
    with pytest.raises(ValueError):
        LC.enact(db, WHITERUN, "no_such_offense", 46.0)
    with pytest.raises(ValueError):
        LC.amend(db, WHITERUN, "theft", {"elements": []}, 47.0)


def test_law_changes_roll_back_with_an_older_save(db):
    LC.repeal(db, RIFT, "smuggling", 40.0)
    LC.set_allegiance(db, RIFT, "imperial", 50.0)
    assert not LC.in_force(db, RIFT, 60.0).applies("smuggling")
    load_older_save(db, 45.0)
    law = LC.in_force(db, RIFT, 60.0)
    assert not law.applies("smuggling") and law.allegiance == "stormcloak"
    load_older_save(db, 30.0)
    law = LC.in_force(db, RIFT, 60.0)
    assert law.applies("smuggling") and law.allegiance == "stormcloak"


# ---- offices ----

def test_the_rift_bench_starts_with_lore_holders_and_off_screen_officials(db):
    bench = {h.office.key: h for h in OF.bench(db, RIFT)}
    assert set(bench) == set(OF.offices())
    assert bench["jarl"].name == "Laila Law-Giver" and bench["jarl"].npc_id is None and not bench["jarl"].offscreen
    assert bench["magistrate"].offscreen and bench["magistrate"].exercising
    laila = npc(db, "Laila Law-Giver", "0x00013366")
    assert OF.holder(db, RIFT, "jarl").npc_id == laila
    assert [h.office.key for h in OF.offices_of(db, laila)] == ["jarl"]
    assert OF.holder(db, RIFT, "jarl").can("pardon") and not OF.holder(db, RIFT, "magistrate").can("pardon")


def test_maven_appointed_jarl_replaces_laila_and_rolls_back(db):
    laila = npc(db, "Laila Law-Giver", "0x00013366")
    maven = npc(db, "Maven Black-Briar", "0x0001336A")
    h = OF.appoint(db, RIFT, "jarl", 200.0, holder_id=maven, reason="the Legion installed her")
    assert h.name == "Maven Black-Briar"
    assert OF.holder(db, RIFT, "jarl").npc_id == maven
    assert OF.offices_of(db, laila) == []
    old = db.execute("SELECT status FROM v_office_term WHERE holder_id = ?", (laila,)).fetchone()[0]
    assert old == "replaced"
    load_older_save(db, 150.0)
    assert OF.holder(db, RIFT, "jarl").name == "Laila Law-Giver"
    assert OF.holder(db, RIFT, "jarl").term_id is None


def test_a_suspended_magistrate_stops_exercising_until_restored_or_replaced(db):
    h = OF.set_status(db, RIFT, "magistrate", "suspended", 10.0, reason="took Black-Briar money")
    assert h.status == "suspended" and not h.exercising and not h.can("warrant")
    assert OF.holder(db, RIFT, "magistrate").status == "suspended"
    OF.set_status(db, RIFT, "magistrate", "active", 12.0, reason="cleared on review")
    assert OF.holder(db, RIFT, "magistrate").can("warrant")
    OF.set_status(db, RIFT, "magistrate", "removed", 14.0, reason="convicted of bribery")
    with pytest.raises(ValueError):
        OF.set_status(db, RIFT, "magistrate", "suspended", 15.0, reason="again")
    new = OF.appoint(db, RIFT, "magistrate", 16.0, holder_name="Magistrate Runa Clear-Eye", reason="replacement")
    assert new.offscreen and OF.holder(db, RIFT, "magistrate").name == "Magistrate Runa Clear-Eye"
    with pytest.raises(ValueError):
        OF.set_status(db, RIFT, "magistrate", "suspended", 17.0, reason="")
    with pytest.raises(ValueError):
        OF.appoint(db, RIFT, "magistrate", 18.0)


def test_appointing_founds_the_hold_court_as_an_institution(db):
    OF.appoint(db, RIFT, "prosecutor", 5.0, holder_name="Reeve Someone")
    from livingworld.civic import institutions
    court = institutions.get(db, "rift_court")
    assert court is not None and court.kind == "court" and court.hold == RIFT


# ---- legal knowledge by role ----

def test_topics_match_whole_words_or_marked_prefixes():
    assert LIT.topics_in("Is Maven bribing the guards?") == []          # 'bribing' is not a listed word
    assert LIT.topics_in("Did Maven bribe the guards?") == ["corruption"]
    assert "corruption" in LIT.topics_in("They intimidated the merchants")
    assert "trade" in LIT.topics_in("caught smuggling at the docks")
    assert LIT.topics_in("That is the finest mead") == []               # 'fine' must be a whole word
    assert LIT.topics_in("") == [] and LIT.topics_in(None) == []
    assert LIT.topics_in("You're under arrest")[0] == "arrest"


def test_tiers_follow_office_guard_trade_and_residence(db):
    laila = npc(db, "Laila Law-Giver", "0x00013366")
    unmid = npc(db, "Unmid Snow-Shod", "0x000371D7")
    guard = npc(db, "Riften Guard", "0x0001AB00")
    db.execute("INSERT INTO guard_profile (npc_id, org_key, given_name, first_seen_gt) VALUES (?, 'whiterun_guard', 'Ulf', 0)",
               (guard,))
    merchant = npc(db, "Brand-Shei", "0x00013345")
    db.execute("INSERT INTO community (key, name, kind) VALUES ('riften', 'Riften', 'settlement')")
    cid = db.execute("SELECT community_id FROM community WHERE key = 'riften'").fetchone()[0]
    db.execute("INSERT INTO membership (npc_id, community_id, role) VALUES (?, ?, 'merchant at the market')",
               (merchant, cid))
    farmer = npc(db, "Some Farmer", "0x00099999")
    assert LIT.tier_of(db, laila) == 3
    assert LIT.tier_of(db, unmid) == 2
    assert LIT.tier_of(db, guard) == 2
    assert LIT.tier_of(db, merchant) == 1
    assert LIT.tier_of(db, farmer) == 0
    assert LIT.tier_of(db, farmer, is_guard=True) == 2
    OF.set_status(db, RIFT, "jarl", "suspended", 5.0, reason="test")
    assert LIT.tier_of(db, laila) == 0          # a suspended office no longer counts


def test_lines_only_when_the_law_comes_up_and_at_most_two(db):
    farmer = npc(db, "Some Farmer", "0x00099999")
    assert LIT.lines(db, farmer, "Some Farmer", RIFT, "Nice weather today", 10) == []
    out = LIT.lines(db, farmer, "Some Farmer", RIFT, "Can a guard arrest me for nothing?", 10)
    assert len(out) == 2
    assert "Laila Law-Giver" in out[0] and "Stormcloak" in out[0]
    assert "does not know the finer rules" in out[1]
    assert LIT.lines(db, farmer, "Some Farmer", None, "arrest", 10) == []
    assert LIT.lines(db, farmer, "Some Farmer", "Atlantis", "arrest", 10) == []


def test_a_resident_gets_no_legal_technicalities_that_a_magistrate_gets(db):
    farmer = npc(db, "Some Farmer", "0x00099999")
    anuriel = npc(db, "Anuriel", "0x00013349")
    said = "What proof would the court need that Maven is guilty?"
    low = " ".join(LIT.lines(db, farmer, "Some Farmer", RIFT, said, 10))
    high = " ".join(LIT.lines(db, anuriel, "Anuriel", RIFT, said, 10))
    for word in ("independent source", "contradiction", "excluded", "each part"):
        assert word not in low
        assert word in high
    assert "rumour is not proof" in low


def test_lines_name_whoever_holds_office_now(db):
    farmer = npc(db, "Guard Woman", "0x00088888")
    maven = npc(db, "Maven Black-Briar", "0x0001336A")
    OF.appoint(db, RIFT, "jarl", 20.0, holder_id=maven)
    out = LIT.lines(db, farmer, "Guard Woman", RIFT, "is that a warrant?", 21.0, is_guard=True)
    assert "Jarl Maven Black-Briar" in out[0]
    OF.set_status(db, RIFT, "magistrate", "suspended", 22.0, reason="bribery inquiry")
    out = LIT.lines(db, farmer, "Guard Woman", RIFT, "is that a warrant?", 23.0, is_guard=True)
    assert "the hold's magistrate" in out[0] and "Hallvor" not in out[0]


def test_talos_line_follows_the_code_in_force(db):
    farmer = npc(db, "Some Farmer", "0x00099999")
    rift = " ".join(LIT.lines(db, farmer, "Some Farmer", RIFT, "Can I pray to Talos here?", 10))
    wr = " ".join(LIT.lines(db, farmer, "Some Farmer", WHITERUN, "Can I pray to Talos here?", 10))
    assert "allowed" in rift and "forbidden" in wr


def test_children_get_no_law_lines(db, monkeypatch):
    kid = npc(db, "Lucia", "0x00012345")
    from livingworld.store import minors
    monkeypatch.setattr(minors, "is_child", lambda _db, nid: nid == kid)
    assert LIT.lines(db, kid, "Lucia", WHITERUN, "can the guards arrest me?", 1) == []


def test_off_unless_switched_on(monkeypatch):
    monkeypatch.delenv("MANTELLA_LW_LAW", raising=False)
    assert not law_enabled()
    monkeypatch.setenv("MANTELLA_LW_LAW", "1")
    assert law_enabled()


def test_migration_034_is_applied(db):
    assert db.execute("SELECT 1 FROM schema_version WHERE version = 34").fetchone()
    with pytest.raises(Exception):
        db.execute("INSERT INTO law_change (hold, kind, offense_key, effective_gt, game_time)"
                   " VALUES ('The Rift', 'allegiance', 'theft', 1, 1)")


def test_dev_tool_runs(capsys):
    from livingworld.law import dev
    assert dev.main(["validate"]) == 0
    assert dev.main(["code", "--hold", "The Rift"]) == 0
    assert dev.main(["offense", "bribery"]) == 0
    assert dev.main(["bench", "--hold", "Whiterun"]) == 0
    assert dev.main(["lines", "--hold", "The Rift", "--say", "bribe", "--tier", "3"]) == 0
    out = capsys.readouterr().out
    assert "law data OK" in out and "Commander Caius" in out


# ---- in a conversation (headless Mantella) ----

def _talk_about_the_law(tmp_path, monkeypatch, law_on: bool) -> str:
    from livingworld.harness import actors
    from livingworld.harness.scripted_llm import ScriptedLLM
    from livingworld.harness.session import HeadlessSession
    from livingworld.integration import ENV_VAR, LivingWorld
    from livingworld.memory import jobs
    monkeypatch.setenv(ENV_VAR, "1")
    monkeypatch.setattr(LivingWorld, "start_workers", False)
    monkeypatch.setattr(jobs, "BACKOFF_SECONDS", (0, 0, 0, 0, 0))
    if law_on:
        monkeypatch.setenv("MANTELLA_LW_LAW", "1")
    else:
        monkeypatch.delenv("MANTELLA_LW_LAW", raising=False)
    mjoll = actors.actor("Mjoll the Lioness", 0x0001336B, 0x00019DF7, 1, "Nord", "FemaleNord")
    with HeadlessSession(str(tmp_path), ScriptedLLM(replies=["Hm.", "Aye."])) as s:
        s.start([actors.player("Zachary Lex"), mjoll], game_days=2.0, location="Riften")
        s.continue_until_player_turn()
        lw = LivingWorld.latest
        chars = list(lw.context.npcs_in_conversation.get_all_characters())
        before = lw.recall_text(chars, "HeadlessTest")
        s.say("Could the guards arrest Maven for bribery?")
        after = lw.recall_text(chars, "HeadlessTest")
        s.end(game_days=2.01)
    assert "The law, as" not in before
    return after


def test_conversation_gets_law_lines_only_when_switched_on(tmp_path, monkeypatch):
    on = _talk_about_the_law(tmp_path / "on", monkeypatch, True)
    assert "The law, as Mjoll the Lioness knows it:" in on
    assert "Laila Law-Giver" in on
    off = _talk_about_the_law(tmp_path / "off", monkeypatch, False)
    assert "The law, as" not in off
