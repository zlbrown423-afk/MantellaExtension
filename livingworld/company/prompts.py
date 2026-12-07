"""What one person knows about the Whiterun Company, as a few lines for their prompt.

Who sees what (design doc, "Memory isolation safeguards"):

* a soldier: his own profile, origin and ring, his kit, the chain of command, his own spirits and skill, and his own
  feelings about the comrades in the conversation. Never another soldier's views, morale or record;
* Idolaf: his bargain to train the company and his own judgement of the player's last bout;
* Adrianne (and Ulfberth): the commission as it stands;
* Balgruuf, Tullius, Ulfric: the arrangement they agreed to, nothing about individual men;
* everyone else: nothing from here (to townsfolk the ten are Whiterun guards; a ceremony they watched is in their
  own memories).

At most ``MAX_LINES`` lines and about ``MAX_CHARS`` characters per person.
"""
from __future__ import annotations

from livingworld.company import COMPANY, config
from livingworld.company import measures as M
from livingworld.company import store as S

MAX_LINES = 6
MAX_CHARS = 1000
SIDE_SHORT = {"legion": "ex-Legion", "stormcloak": "ex-Stormcloak"}


def _cap(lines: list[str]) -> list[str]:
    out, total = [], 0
    for line in lines[:MAX_LINES]:
        if total + len(line) > MAX_CHARS and out:
            break
        out.append(line)
        total += len(line)
    return out


def person_key(db, npc_id: int) -> str | None:
    r = db.execute("SELECT plugin, base_form_id, display_name FROM npc WHERE npc_id = ?", (npc_id,)).fetchone()
    if r is None:
        return None
    return config.company().person_key(r["plugin"], r["base_form_id"], r["display_name"])


def _view(f: dict[str, float]) -> str:
    """One man's feelings about another, in words."""
    if not f:
        return "barely knows him yet"
    good = (f.get("trust", 0) + f.get("respect", 0) + f.get("affinity", 0)) / 3
    if f.get("suspicion", 0) >= 0.1 and good < 0.1:
        return "is wary of him"
    if good >= 0.25:
        return "trusts and respects him"
    if good >= 0.1:
        return "has come to respect him"
    if good <= -0.1:
        return "dislikes him"
    if f.get("familiarity", 0) < 0.1:
        return "barely knows him yet"
    return "is getting used to him"


def _has(db, kind: str, npc_id: int) -> bool:
    return db.execute("SELECT 1 FROM v_company_result WHERE company = ? AND kind = ? AND npc_id = ?",
                      (COMPANY, kind, npc_id)).fetchone() is not None


def soldier_lines(db, npc_id: int, name: str, present: list[int], player_name: str) -> list[str]:
    p = S.profile(db, npc_id)
    if p is None or p.soldier is None:
        return []
    s = p.soldier
    out = [f"{name} serves in the Whiterun Company, the Plains Wardens' first joint Imperial and Stormcloak "
           f"detachment in Whiterun. He came from {s.side}; his {s.ring} ring marks where he came from, not where his "
           f"loyalty lies now.",
           f"His nature: {s.archetype}.",
           f"{player_name} commands the company's training and discipline, Jarl Balgruuf directs its duties inside "
           f"Whiterun, Idolaf Battle-Born teaches weapons; {name} obeys Whiterun's lawful authority."]
    comrades = []
    for other in present:
        if other == npc_id:
            continue
        q = S.profile(db, other)
        if q is None:
            continue
        comrades.append(f"{S.name(db, other)} ({SIDE_SHORT[q.origin]}): {name} {_view(S.feelings(db, npc_id, other))}")
    if comrades:
        out.append("His own private view of the comrades here, which they do not know unless he says it: "
                   + "; ".join(comrades[:3]) + ".")
    out.append(f"His spirits are {M.word(M.soldier_value(db, npc_id, 'morale'))} and his skill at arms "
               f"{M.word(M.soldier_value(db, npc_id, 'training'))}. He speaks only for himself, never for what the "
               f"other men think.")
    kit = []
    if not _has(db, "armour", npc_id):
        kit.append(f"he still wears his old {'Legion' if s.origin == 'legion' else 'Stormcloak'} kit")
    if not _has(db, "ring", npc_id):
        kit.append("he has not been given his ring yet")
    if kit:
        out.append(f"For now {' and '.join(kit)}.")
    return _cap(out)


def instructor_lines(db, npc_id: int, name: str, player_name: str, now: float | None) -> list[str]:
    out = [f"{name} has agreed to train the Whiterun Company for {player_name}: five Legion men and five Stormcloaks. "
           f"He backs the Empire and has no love for Stormcloaks, but he gave his word, so he trains them all the "
           f"same: hard, fair and blunt.",
           f"He is the weapons instructor, not {player_name}'s subordinate: he says plainly when {player_name} does "
           f"badly, disagrees when he thinks a method is wrong, and recommends more training when it is needed."]
    bouts = S.results(db, "bout", limit=1)
    if bouts and bouts[0]["other_id"] == npc_id:
        import json
        judged = json.loads(bouts[0]["detail_json"]).get("judged", "")
        out.append(f"In their last bout, fists only, {player_name} {judged}. {name} remembers it and says so.")
    session = db.execute("SELECT payload_json, game_time FROM v_visible_event WHERE type = 'company.session'"
                         " ORDER BY game_time DESC LIMIT 1").fetchone()
    if session is not None and not bouts:
        out.append(f"He has set the company's first session at the yard and expects {player_name} there.")
    return _cap(out)


def smith_lines(db, npc_id: int, name: str, player_name: str, now: float | None, *, husband: bool = False) -> list[str]:
    steps = S.commission(db)
    if not steps:
        return []
    last = steps[-1]
    price = last.price
    who = "Adrianne" if husband else name
    if last.status in ("quoted", "haggled"):
        line = (f"{who} quoted {player_name} {price} gold for ten sets of Whiterun guard armour and ten company rings "
                f"for the Plains Wardens; {player_name} has not agreed yet.")
    elif last.status == "declined":
        line = f"{player_name} turned down {who}'s quote of {price} gold for ten sets of guard armour, for now; the offer stands."
    elif last.status == "accepted":
        left = ""
        if last.due_gt is not None and now is not None:
            d = last.due_gt - now
            left = " They should be done today." if d <= 0.5 else f" About {max(1, int(round(d)))} more day(s) of work."
        line = (f"{who} is making ten sets of Whiterun guard armour and ten rings for {player_name}'s company: {price} "
                f"gold agreed, {last.paid} paid down.{left}")
    elif last.status in ("ready", "inspected"):
        line = (f"The ten sets of guard armour {who} made for {player_name} are finished and waiting at Warmaiden's for "
                f"the balance to be paid and the crate collected.")
    else:
        line = f"{who} delivered the ten sets of Whiterun guard armour and rings to {player_name}, paid in full."
    return [line]


def leader_lines(db, key: str, name: str, player_name: str) -> list[str]:
    if key == "balgruuf":
        return [f"{name} authorised the Plains Wardens' ten-man Whiterun Company under {player_name}: five soldiers from "
                f"General Tullius and five from Jarl Ulfric, all in Whiterun guard armour. It answers to {name} for its "
                f"duties inside Whiterun; {player_name} commands its training and discipline."]
    if key in ("tullius", "ulfric"):
        return [f"{name} gave five of his own soldiers to the Plains Wardens' joint Whiterun Company under "
                f"{player_name}. He wants to know they are treated fairly and well used, and that the arrangement works."]
    return []


def lines(db, npc_id: int, name: str, present: list[int], player_name: str, now: float | None = None) -> list[str]:
    if S.profile(db, npc_id) is not None:
        return soldier_lines(db, npc_id, name, present, player_name)
    key = person_key(db, npc_id)
    if key == "idolaf":
        return instructor_lines(db, npc_id, name, player_name, now)
    if key == "adrianne":
        return smith_lines(db, npc_id, name, player_name, now)
    if key == "ulfberth":
        return smith_lines(db, npc_id, name, player_name, now, husband=True)
    if key in ("balgruuf", "tullius", "ulfric"):
        return leader_lines(db, key, name, player_name)
    return []
