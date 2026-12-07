"""The First Ten, the Whiterun Company (livingworld/company): records, memories, feelings, measures, prompts.

Rule tests on a real in-memory database, fed the records PlainsWardensCompany.esp sends. They cannot show the game
side (the soldiers, the armour and rings in the world, the menus, the bout): those need the in-game checklist."""
import csv
import json
from pathlib import Path

import pytest

from livingworld.company import KEY_DO, company_debug_enabled, company_enabled, config
from livingworld.company import debug as CD, ingest as I, measures as M, prompts as P, records as R, store as S
from livingworld.company import words as Wd
from livingworld.perception.records import BadRecord
from livingworld.store.identity import IdentityRegistry
from livingworld.store.world_store import WorldStore
from livingworld.territory import store as G
from livingworld.wardens import prompts as WP

PLUGIN = "PlainsWardensCompany.esp"
LOAD = 0x2A000000          # the plugin's load-order index in a runtime form ID
PLAYER = "20^7^Skyrim.esm^Skyrim.esm^1^Zachary Lex"
ADRIANNE = "108156^80825^Skyrim.esm^Skyrim.esm^0^Adrianne Avenicci"     # 01A67C / 013BB9
IDOLAF = "108169^80818^Skyrim.esm^Skyrim.esm^0^Idolaf Battle-Born"      # 01A689 / 013BB2
YSOLDA = "500^501^Skyrim.esm^Skyrim.esm^0^Ysolda"


@pytest.fixture
def store():
    s = WorldStore(":memory:")
    IdentityRegistry(s).ensure_npc(R._actor(PLAYER).identity(), 1.0)
    return s


@pytest.fixture
def ids(store):
    return IdentityRegistry(store)


def soldier_actor(s: config.Soldier) -> str:
    base = LOAD | int(s.base_id, 16)
    return f"{0xFF000100 + int(s.base_id, 16) - 0x810}^{base}^^{PLUGIN}^0^{s.name}"


def wit(actor: str, dist=6.0, los=1) -> str:
    return f"w={dist}^{los}^0^0^{actor}"


_n = [0]


def rec(via, gt=10.0, key=None, w=(), **kw):
    _n[0] += 1
    parts = ["v=1", f"key={key or f'k-{_n[0]}'}", "type=company", f"gt={gt}", "loc=Whiterun", f"via={via}"]
    parts += [f"{k}={v}" for k, v in kw.items()]
    parts += list(w)
    return "|".join(parts)


def soldiers():
    return config.company().soldiers


def all_witnesses(dist=6.0):
    return [wit(soldier_actor(s), dist) for s in soldiers()]


def run(store, ids, *texts):
    return I.ingest(store, ids, list(texts))


def npc_of(store, name):
    with store.reading() as db:
        return db.execute("SELECT npc_id FROM npc WHERE display_name = ?", (name,)).fetchone()[0]


def memories(store, name):
    with store.reading() as db:
        return [r[0] for r in db.execute("SELECT content FROM memory WHERE owner_id = ? ORDER BY mem_id",
                                         (npc_of(store, name),))]


def mustered(store, ids):
    run(store, ids, rec("muster", w=all_witnesses()))


# ---- data and flags ----

def test_flags(monkeypatch):
    monkeypatch.delenv("MANTELLA_LW_COMPANY", raising=False)
    assert not company_enabled() and not company_debug_enabled()
    monkeypatch.setenv("MANTELLA_LW_COMPANY", "1")
    assert company_enabled() and company_debug_enabled()
    monkeypatch.setenv("MANTELLA_LW_COMPANY_DEBUG", "0")
    assert not company_debug_enabled()


def test_roster_matches_the_brief():
    c = config.company()
    assert c.key == "whiterun" and c.plugin == PLUGIN and len(c.soldiers) == 10
    legion = [s for s in c.soldiers if s.origin == "legion"]
    storm = [s for s in c.soldiers if s.origin == "stormcloak"]
    assert len(legion) == 5 and len(storm) == 5
    assert {s.ring for s in legion} == {"silver"} and {s.ring for s in storm} == {"gold"}
    assert [s.base_id for s in c.soldiers] == [f"0x{0x810 + i:08X}" for i in range(10)]
    assert all(s.voice and s.archetype for s in c.soldiers)


def test_names_are_their_own():
    """No soldier shares a full name, a first name or a surname with anyone in Mantella's Skyrim character list."""
    csv_path = Path(__file__).resolve().parents[2] / "data" / "Skyrim" / "skyrim_characters.csv"
    names = set()
    with open(csv_path, encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            for part in (row.get("name") or "").replace(",", " ").split():
                names.add(part.lower())
    for s in soldiers():
        for part in s.name.split():
            assert part.lower() not in names, f"{s.name}: '{part}' is already a Skyrim name"
    firsts = [s.name.split()[0] for s in soldiers()]
    assert len(set(firsts)) == 10


# ---- records ----

def test_parse_and_reject():
    r = R.parse(rec("ring", npc=soldier_actor(soldiers()[0]), ring="silver", w=[wit(IDOLAF)]))
    assert r.via == "ring" and r.ring == "silver" and len(r.witnesses) == 1
    assert R.is_company_record(rec("muster")) and not R.is_company_record("v=1|key=a|type=territory|gt=1")
    with pytest.raises(BadRecord):
        R.parse(rec("ring", npc=soldier_actor(soldiers()[0]), ring="bronze"))
    with pytest.raises(BadRecord):
        R.parse(rec("armour"))                 # who got it?
    with pytest.raises(BadRecord):
        R.parse(rec("dance"))
    with pytest.raises(BadRecord):
        R.parse(rec("accept", npc=ADRIANNE, price=-5))


def test_bad_record_is_skipped_not_fatal(store, ids):
    out = run(store, ids, "v=1|key=x|type=company|gt=1|via=nonsense", rec("quote", npc=ADRIANNE, price=1500, days=7))
    assert out.applied == 1 and out.skipped == 1


# ---- chapter I: the commission ----

def test_commission_flow(store, ids):
    run(store, ids,
        rec("quote", gt=10.0, npc=ADRIANNE, price=2400, days=7),
        rec("haggle", gt=10.01, npc=ADRIANNE, price=2160, ok=1),
        rec("accept", gt=10.02, npc=ADRIANNE, price=2160, paid=1080, due=17.02, days=7))
    with store.reading() as db:
        steps = S.commission(db)
        assert [s.status for s in steps] == ["quoted", "haggled", "accepted"]
        assert steps[-1].price == 2160 and steps[-1].paid == 1080
        lines = P.lines(db, npc_of(store, "Adrianne Avenicci"), "Adrianne Avenicci", [], "Zachary Lex", 12.0)
    assert "2160 gold agreed, 1080 paid down" in lines[0] and "5 more day" in lines[0]
    mem = memories(store, "Adrianne Avenicci")
    assert "quoted 2400 gold" in mem[0] and "talked me down to 2160" in mem[1] and "paid 1080 gold down" in mem[2]
    run(store, ids, rec("ready", gt=17.1), rec("inspect", gt=17.5, npc=ADRIANNE),
        rec("deliver", gt=17.6, npc=ADRIANNE, price=2160, paid=1080))
    with store.reading() as db:
        assert S.commission(db)[-1].status == "delivered"
        assert "paid in full" in P.lines(db, npc_of(store, "Adrianne Avenicci"), "Adrianne Avenicci", [], "Zachary Lex", 18)[0]
        rel = S.feelings(db, npc_of(store, "Adrianne Avenicci"), npc_of(store, "Zachary Lex"))
    assert rel["trust"] > 0


def test_failed_haggle_costs_a_little_goodwill(store, ids):
    run(store, ids, rec("quote", npc=ADRIANNE, price=2400, days=7), rec("haggle", npc=ADRIANNE, price=2400, ok=0))
    with store.reading() as db:
        assert S.feelings(db, npc_of(store, "Adrianne Avenicci"), npc_of(store, "Zachary Lex"))["affinity"] < 0
    assert "I held to 2400 gold" in memories(store, "Adrianne Avenicci")[1]


def test_repeated_record_is_stored_once(store, ids):
    text = rec("quote", key="same-key", npc=ADRIANNE, price=2400, days=7)
    assert run(store, ids, text).applied == 1
    assert run(store, ids, text).duplicate == 1
    with store.reading() as db:
        assert len(S.commission(db)) == 1


# ---- chapter II: the muster ----

def test_muster_enrols_ten_in_the_detachment(store, ids):
    mustered(store, ids)
    with store.reading() as db:
        people = S.soldiers(db)
        assert len(people) == 10 and {p.origin for p in people} == {"legion", "stormcloak"}
        det = S.ensure_detachment(db, 10.0)
        assert det.key == "whiterun" and det.site_key == "det:whiterun" and det.commander_id == npc_of(store, "Zachary Lex")
        assert len(G.roster(db, "det:whiterun", "wardens")) == 10
    mem = memories(store, "Marius Avitus")
    assert len(mem) == 1 and "first muster of the Whiterun Company" in mem[0] and "the Imperial Legion" in mem[0]


def test_muster_twice_enrols_once(store, ids):
    mustered(store, ids)
    mustered(store, ids)
    with store.reading() as db:
        assert len(S.soldiers(db)) == 10
        assert len(G.roster(db, "det:whiterun", "wardens")) == 10


def test_only_the_wary_start_wary(store, ids):
    mustered(store, ids)
    with store.reading() as db:
        oskar, bjarke = npc_of(store, "Oskar Hrafnsson"), npc_of(store, "Bjarke Coldwater")
        marius, eskil = npc_of(store, "Marius Avitus"), npc_of(store, "Eskil Rime-Hand")
        assert S.feelings(db, oskar, bjarke)["suspicion"] > 0.1       # across the line
        assert S.feelings(db, oskar, marius).get("suspicion", 0) == 0  # not toward his own side
        assert S.feelings(db, marius, eskil).get("suspicion", 0) == 0  # Marius starts open
        assert S.feelings(db, marius, eskil)["familiarity"] > 0


def test_far_or_unseeing_people_are_not_witnesses(store, ids):
    s = soldiers()
    run(store, ids, rec("muster", w=[wit(soldier_actor(s[0]), 6.0), wit(soldier_actor(s[1]), 25.0, los=0),
                                     wit(soldier_actor(s[2]), 80.0)]))
    with store.reading() as db:
        assert [S.name(db, p.npc_id) for p in S.soldiers(db)] == [s[0].name]


def test_presentations_and_a_wrong_ring(store, ids):
    mustered(store, ids)
    marius, bjarke = soldiers()[0], soldiers()[9]
    run(store, ids,
        rec("armour", npc=soldier_actor(marius), w=all_witnesses()),
        rec("ring", npc=soldier_actor(marius), ring="silver", w=all_witnesses()),
        rec("ring", npc=soldier_actor(bjarke), ring="silver"))
    assert "presented me with my Whiterun guard armour" in memories(store, marius.name)[1]
    assert "silver ring" in memories(store, marius.name)[2] and "says nothing about where my loyalty" in memories(store, marius.name)[2]
    assert "A careless start" in memories(store, bjarke.name)[1]
    with store.reading() as db:
        assert M.soldier_value(db, npc_of(store, marius.name), "morale") > marius.start["morale"]
        assert M.soldier_value(db, npc_of(store, bjarke.name), "morale") < bjarke.start["morale"]
        assert len(memories(store, "Tavian Corvo")) == 1    # watching another man's presentation is no memory


def test_address_reaches_soldiers_and_townsfolk(store, ids):
    mustered(store, ids)
    with store.reading() as db:
        before = M.status(db)
    run(store, ids, rec("address", w=all_witnesses() + [wit(YSOLDA, 12.0)]))
    assert "we are one company now" in memories(store, "Arnvid Ulfarsson")[-1]
    assert "Legion and from the Stormcloaks standing in the same ranks" in memories(store, "Ysolda")[0]
    with store.reading() as db:
        after = M.status(db)
    assert after.morale > before.morale and after.civilian_trust > before.civilian_trust
    assert after.cohesion is not None


# ---- chapter III: the instructor ----

def test_session_and_bout(store, ids):
    mustered(store, ids)
    run(store, ids, rec("session", gt=20.0, npc=IDOLAF, at=21.33),
        rec("bout", gt=21.4, npc=IDOLAF, win=0, php=0.05, ohp=0.7, w=all_witnesses(8.0)))
    idolaf = npc_of(store, "Idolaf Battle-Born")
    assert "Stormcloaks or not" in memories(store, "Idolaf Battle-Born")[0]
    assert "lost it badly" in memories(store, "Idolaf Battle-Born")[1]
    assert "spar with Idolaf Battle-Born, fists only, and lost" in memories(store, "Sigvald Elk-Runner")[-1]
    with store.reading() as db:
        lines = P.lines(db, idolaf, "Idolaf Battle-Born", [], "Zachary Lex", 21.5)
        assert any("lost it badly" in l for l in lines)
        assert any("not Zachary Lex's subordinate" in l for l in lines)
        assert S.feelings(db, idolaf, npc_of(store, "Zachary Lex"))["respect"] < 0
        hrolfgar = S.feelings(db, npc_of(store, "Hrolfgar Ice-Brow"), npc_of(store, "Zachary Lex"))
        assert hrolfgar["respect"] < 0


def test_verdicts_follow_the_bout():
    assert I.verdict(True, 0.8, 0.1)[0] > I.verdict(True, 0.2, 0.1)[0] > I.verdict(False, 0.1, 0.2)[0] \
        > I.verdict(False, 0.1, 0.9)[0]


def test_winning_earns_respect(store, ids):
    mustered(store, ids)
    run(store, ids, rec("bout", npc=IDOLAF, win=1, php=0.7, ohp=0.1, w=all_witnesses()))
    with store.reading() as db:
        p = npc_of(store, "Zachary Lex")
        assert S.feelings(db, npc_of(store, "Idolaf Battle-Born"), p)["respect"] > 0
        assert S.feelings(db, npc_of(store, "Hrolfgar Ice-Brow"), p)["respect"] > \
            S.feelings(db, npc_of(store, "Marius Avitus"), p)["respect"] > 0


# ---- prompts and isolation ----

def test_soldier_lines_hold_only_his_own_views(store, ids):
    mustered(store, ids)
    with store.reading() as db:
        oskar, bjarke, marius = (npc_of(store, n) for n in ("Oskar Hrafnsson", "Bjarke Coldwater", "Marius Avitus"))
        o_lines = P.lines(db, oskar, "Oskar Hrafnsson", [oskar, bjarke, marius], "Zachary Lex", 10.0)
        m_lines = P.lines(db, marius, "Marius Avitus", [oskar, bjarke, marius], "Zachary Lex", 10.0)
    text = "\n".join(o_lines)
    assert "Bjarke Coldwater (ex-Stormcloak): Oskar Hrafnsson is wary of him" in text
    assert "old Legion kit" in text and "ring yet" in text
    assert len(o_lines) <= P.MAX_LINES and sum(len(l) for l in o_lines) <= P.MAX_CHARS
    m_text = "\n".join(m_lines)
    assert "wary" not in m_text                                     # Oskar's suspicion is Oskar's alone
    for s in soldiers():                                            # nobody else's nature in his block
        if s.key != "marius":
            assert s.archetype not in m_text


def test_every_prompt_names_only_its_owner(store, ids):
    mustered(store, ids)
    run(store, ids, rec("address", w=all_witnesses()))
    with store.reading() as db:
        everyone = [npc_of(store, s.name) for s in soldiers()]
        for s in soldiers():
            me = npc_of(store, s.name)
            text = "\n".join(P.lines(db, me, s.name, everyone, "Zachary Lex", 11.0))
            others = [t for t in soldiers() if t.key != s.key]
            assert all(t.archetype not in text for t in others)
            assert "the other men think" in text


def test_townsfolk_and_leaders(store, ids):
    mustered(store, ids)
    with store.reading() as db:
        ys = IdentityRegistry(store)
    ysolda = IdentityRegistry(store).ensure_npc(R._actor(YSOLDA).identity(), 1.0)
    balgruuf = IdentityRegistry(store).ensure_npc(
        R._actor("108151^80829^Skyrim.esm^Skyrim.esm^0^Balgruuf the Greater").identity(), 1.0)
    with store.reading() as db:
        assert P.lines(db, ysolda, "Ysolda", [], "Zachary Lex") == []
        assert "authorised the Plains Wardens' ten-man Whiterun Company" in P.lines(db, balgruuf, "Balgruuf the Greater", [], "Zachary Lex")[0]


def test_wardens_lines_leave_the_company_alone(store, ids):
    mustered(store, ids)
    with store.reading() as db:
        marius = npc_of(store, "Marius Avitus")
        assert WP.warden_lines(db, marius, "Marius Avitus", [], 10.0, "Zachary Lex") == []


def test_status_and_debug(store, ids):
    mustered(store, ids)
    with store.reading() as db:
        st = M.status(db)
        assert st.soldiers == 10 and st.readiness is not None and len(st.lines()) == 6
        out = CD.run(db, "debug company status", None, 10.0)
        assert out.startswith("company: 10 enrolled") and "Cohesion:" in out
        assert CD.run(db, "debug court status", None, 10.0) is None


def test_append_only(store, ids):
    mustered(store, ids)
    with store.reading() as db:
        with pytest.raises(Exception):
            db.execute("UPDATE company_soldier SET origin = 'legion'")


# ---- the player's words ----

def test_words():
    assert Wd.actions("I need ten sets of Whiterun guard armour made, what would it cost?", {"adrianne"}, 0) == ["quote"]
    assert Wd.actions("I need ten sets of Whiterun guard armour made", {"idolaf"}, 0) == []
    assert Wd.actions("When can you start training my men?", {"idolaf"}, 0) == ["session"]
    assert Wd.actions("Fall in, all of you!", set(), 0) == ["muster"]
    speech = "From today you serve together as one company, Legion and Stormcloak alike, and you will guard Whiterun side by side."
    assert "address" in Wd.actions(speech, set(), 5)
    assert "address" not in Wd.actions(speech, set(), 1)
    assert KEY_DO == "mantella_lw_company_do"


def test_mantella_overrides(tmp_path):
    from livingworld.company import overrides as O
    lines = O.write(tmp_path)
    assert len(lines) == 10 and all(l.startswith("wrote") for l in lines)
    data = json.loads((tmp_path / "WhiterunCompany_MariusAvitus.json").read_text())
    assert data["name"] == "Marius Avitus" and data["voice_model"] == "MaleSoldier" and data["base_id"] == "000810"
    assert "silver identification ring" in data["bio"]
    assert O.write(tmp_path)[0].startswith("kept")      # never overwrites without --force


# ---- the game side as written (Mantella-Spell Tools/PlainsWardensCompany) ----

def test_papyrus_formatted_values(store, ids):
    """Papyrus writes floats as 7.000000 and ints plainly; the flags as 0/1."""
    out = run(store, ids,
              rec("quote", gt=10.0, npc=ADRIANNE, price=3025, days="7.000000", mats=0),
              rec("quote", gt=10.0, npc=ADRIANNE, price=2268, days="5.000000", mats=1),
              rec("accept", gt=10.01, npc=ADRIANNE, price=2268, paid=1134, due="15.010000", days="5.000000", mats=1),
              rec("session", gt=20.0, npc=IDOLAF, at="21.333334"),
              rec("bout", gt=21.4, npc=IDOLAF, win=1, php="0.612000", ohp="0.083000"))
    assert out.skipped == 0 and out.applied == 5
    with store.reading() as db:
        assert S.commission(db)[-1].price == 2268


def test_plugin_sends_only_what_the_server_reads():
    psc = Path(__file__).resolve().parents[3] / "mantella-spell" / "Tools" / "PlainsWardensCompany" / "Source" / "Scripts" / "LWFT_Quest.psc"
    if not psc.exists():
        pytest.skip("Mantella-Spell checkout not next to this one")
    text = psc.read_text(encoding="utf-8")
    sends = [m for m in __import__("re").findall(r'Send\([^,]+,\s*"(via=[^"]*)', text)]
    assert sends, "no Send(...) calls found"
    known = {"via", "price", "paid", "days", "due", "mats", "ok", "ring", "win", "php", "ohp", "at"}
    vias = set()
    for s in sends:
        fields = __import__("re").findall(r"(?:^|\|)(\w+)=", s)
        assert set(fields) <= known, s
        vias.add(s.split("|")[0].split("=")[1])
    assert vias <= set(R.VIAS)
    assert vias == set(R.VIAS), f"the server reads steps the plugin never sends: {set(R.VIAS) - vias}"
