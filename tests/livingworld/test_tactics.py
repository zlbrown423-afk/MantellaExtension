"""Situational awareness and tactical choice (livingworld/tactics): perception, assessment, doctrine, decision.

Pure rules: no database, no model. Each test names the brief's requirement it checks."""
import pytest

from livingworld.tactics import ACTIONS
from livingworld.tactics import assess as A
from livingworld.tactics import decide as T
from livingworld.tactics import doctrine as Doc


def odds(own, theirs, ground=None, **kw):
    return A.assess(A.Observation("x", own, theirs, ground or A.Ground(), **kw))


# ---- perception: only what the observer can see ----

def test_unseen_people_do_not_count():
    seen = A.group("thalmor", 3)
    hidden = (A.Seen("thalmor", visible=False),) * 5
    a = odds(A.group("x", 3), seen + hidden)
    assert a.their_count == 3
    assert a.confidence < 1.0          # the observer saw people slip out of view and knows it is unsure


def test_night_shortens_sight():
    far = A.group("thalmor", 4, distance_m=80)
    assert odds(A.group("x", 2), far).their_count == 4
    assert odds(A.group("x", 2), far, A.Ground(night=True)).their_count == 0


def test_armour_weapons_wounds_and_mounts_change_strength():
    base = A.side_strength([A.Seen("y")])
    assert A.side_strength([A.Seen("y", armor="heavy")]) > base
    assert A.side_strength([A.Seen("y", armed=False, armor="clothes")]) < base / 2
    assert A.side_strength([A.Seen("y", health=0.2)]) < base
    assert A.side_strength([A.Seen("y", mounted=True)]) > base


def test_formation_and_recognised_leaders():
    loose = A.side_strength(list(A.group("y", 4)))
    ordered = A.side_strength(list(A.group("y", 4, in_formation=True)))
    led = A.side_strength(list(A.group("y", 3)) + [A.Seen("y", leader=True, name="Elenwen")])
    assert ordered > loose and led > loose
    a = odds(A.group("x", 2), A.group("y", 2) + (A.Seen("y", leader=True, name="Ulfric Stormcloak"),))
    assert a.their_leaders == ("Ulfric Stormcloak",)


def test_ground_counts():
    even = odds(A.group("x", 4), A.group("y", 4))
    walls = odds(A.group("x", 4), A.group("y", 4), A.Ground(defending_walls=True, high_ground=True))
    assert walls.ratio > even.ratio and "defending walls" in walls.notes


def test_apparent_side_not_true_allegiance():
    a = odds(A.group("x", 2), A.group("whiterun", 2) + A.group("thalmor", 3))
    assert a.their_sides == ("thalmor", "whiterun")


# ---- decisions: personality matters, perception and decision are separate ----

def test_three_temperaments_same_odds_three_choices():
    """Brief: a cautious commander, an ambitious officer and a desperate bandit do not behave identically."""
    a = odds(A.group("x", 4), A.group("y", 4))
    picks = {p: T.decide(a, Doc.preset(p), "patrol", at_war=True).action
             for p in ("cautious_commander", "ambitious_officer", "desperate_bandit")}
    assert picks["ambitious_officer"] == "engage"
    assert picks["cautious_commander"] != "engage"
    a2 = odds(A.group("x", 3), A.group("y", 8, armor="heavy"))
    assert T.decide(a2, Doc.preset("desperate_bandit"), "patrol", at_war=True).action == "engage"
    assert T.decide(a2, Doc.preset("cautious_commander"), "patrol", at_war=True).action in ("retreat", "negotiate")


def test_strength_leads_to_intimidation_or_detention_not_slaughter():
    a = odds(A.group("x", 8), A.group("whiterun", 3))
    assert T.decide(a, Doc.preset("cautious_commander"), "patrol").action == "intimidate"
    assert T.decide(a, Doc.preset("thalmor_justiciar"), "patrol", at_war=True).action == "detain"


def test_thalmor_take_unarmed_civilians_alive():
    a = odds(A.group("thalmor", 4), A.group("civilian", 2, armed=False, armor="clothes"))
    assert T.decide(a, Doc.preset("thalmor_justiciar"), "capture").action == "detain"


def test_ambush_only_when_unseen_and_reinforcements_only_when_help_exists():
    a = odds(A.group("x", 4), A.group("y", 3, distance_m=30), A.Ground(night=True, unseen=True))
    assert T.decide(a, Doc.preset("ambitious_officer"), "hunt", at_war=True).action == "ambush"
    seen = odds(A.group("x", 4), A.group("y", 3))
    assert T.decide(seen, Doc.preset("ambitious_officer"), "hunt", at_war=True).scores["ambush"] == -1.0
    hurt = odds(A.group("x", 4, health=0.3), A.group("y", 4), A.Ground(help_own_m=200))
    assert T.decide(hurt, Doc.preset("town_guard"), "patrol", at_war=True).action == "call_reinforcements"
    nohelp = odds(A.group("x", 4, health=0.3), A.group("y", 4))
    assert T.decide(nohelp, Doc.preset("town_guard"), "patrol").scores["call_reinforcements"] == -1.0


def test_not_at_war_makes_starting_a_fight_costly():
    a = odds(A.group("x", 4), A.group("y", 4))
    peace = T.decide(a, Doc.preset("ambitious_officer"), "patrol", at_war=False)
    war = T.decide(a, Doc.preset("ambitious_officer"), "patrol", at_war=True)
    assert peace.scores["engage"] < war.scores["engage"] and peace.action != "engage"


def test_parley_mission_talks():
    a = odds(A.group("thalmor", 3), A.group("whiterun", 4))
    assert T.decide(a, Doc.preset("thalmor_justiciar"), "parley").action == "negotiate"


def test_decision_is_deterministic_and_explained():
    a = odds(A.group("x", 3), A.group("y", 5), A.Ground(night=True))
    d1 = T.decide(a, Doc.preset("bandit"), "patrol")
    d2 = T.decide(a, Doc.preset("bandit"), "patrol")
    assert d1 == d2 and d1.action in ACTIONS and d1.reasons
    assert "3 against" in d1.line()


# ---- doctrine ----

def test_doctrine_from_traits_blends_temperament_with_role():
    hothead = Doc.from_traits({"temper": 0.95, "dominance": 0.9, "bold": 0.9, "anxiety": 0.1})
    timid = Doc.from_traits({"temper": 0.1, "bold": 0.1, "anxiety": 0.95, "reserve": 0.8})
    assert hothead.aggression > timid.aggression and timid.caution > hothead.caution
    soldier = Doc.from_traits({"anxiety": 0.95, "bold": 0.05}, base=Doc.preset("thalmor_soldier"))
    assert Doc.preset("thalmor_soldier").caution < soldier.caution < timid.caution
    assert soldier.prefers_detention


def test_doctrine_wire_and_presets():
    assert Doc.wire(Doc.preset("thalmor_justiciar")) == "55|50|60|85|5|1"
    with pytest.raises(KeyError):
        Doc.preset("nobody")
    c = Doc.from_dict({"preset": "cautious_commander", "ambition": 0.9}, name="Elenwen")
    assert c.ambition == 0.9 and c.caution == 0.8 and c.name == "Elenwen"
