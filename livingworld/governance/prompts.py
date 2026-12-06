"""What a court official (or a petitioner) knows of the court's business: prompt lines, from the tables only.

At most 8 lines per NPC. Money is given in rounded words here (the exact figures are in the Court Ledger and in
the notes the player's questions bring), so the model repeats the engine's numbers instead of inventing its own.
A weekly report owed to the player is handed over the first time its author speaks to them (``reports.deliver``).
"""
from __future__ import annotations

import json

from livingworld.governance import core
from livingworld.governance import data as D
from livingworld.governance import decisions as DC
from livingworld.governance import petitions as P
from livingworld.governance import post as POST
from livingworld.governance import reports as RP
from livingworld.governance import review as RV
from livingworld.governance import treasury as T

MAX_LINES = 8
POSITION_WORDS = {"champion": "thinks the clerk is doing excellent work", "support": "is satisfied with the clerk's work",
                  "wary": "has doubts about the clerk's work", "oppose": "is unhappy with the clerk's work",
                  "hostile": "thinks the clerk is a disaster"}
RULE = ("Never invent petitions, amounts, decisions, troops or agreements that are not listed here. Nothing is decided "
        "in conversation: a decision counts only when the game confirms it and you are told so.")


def _news(db, now: float, days: float = 7.0, limit: int = 3) -> list[str]:
    rows = db.execute("SELECT payload_json FROM v_visible_event WHERE type = 'gov.news' AND game_time > ? AND game_time <= ?"
                      " ORDER BY game_time DESC, event_id DESC LIMIT ?", (now - days, now + 1e-9, limit)).fetchall()
    return [json.loads(r[0]).get("text", "") for r in rows if json.loads(r[0]).get("text")]


def _stance(db, npc_id: int) -> str | None:
    r = db.execute("SELECT position FROM v_official_stance_now WHERE npc_id = ? AND subject = ?", (npc_id, RV.SUBJECT)).fetchone()
    return POSITION_WORDS.get(r[0]) if r else None


def lines(db, npc_id: int, name: str, player_id: int | None, player_name: str, now: float,
          deliver_reports: bool = True) -> list[str]:
    if player_id is None:
        return []
    role = core.role_of(db, npc_id)
    post = POST.post(db, player_id)
    out: list[str] = []
    if role == "steward":
        out += _steward(db, name, player_id, player_name, post, now)
    elif role == "jarl":
        out += _jarl(db, name, player_id, player_name, post, now)
    elif role == "commander":
        out += _commander(db, npc_id, name, now)
    else:
        out += _petitioner(db, npc_id, name, player_name, post, now)
        return out[:MAX_LINES]
    if role in ("steward", "commander") and deliver_reports:
        owed = RP.deliver(db, npc_id, player_id, now) if post.status != "none" else []
        if owed:
            out.append(f"{name} has a written weekly report for {player_name}; give its substance when it fits: "
                       + " / ".join(owed[-2:]))
    news = _news(db, now)
    if news and role in ("steward", "jarl"):
        out.append("News at court this week (from the record): " + "; ".join(news) + ".")
    if out:
        out.append(RULE)
    return out[:MAX_LINES]


def _steward(db, name: str, player: int, pname: str, post: POST.Post, now: float) -> list[str]:
    out = [f"The treasury holds {core.gold_words(T.balance(db, now))}, about {T.reserve_weeks(db, now):.0f} weeks of the court's "
           f"costs. {name} keeps the ledger and guards every coin."]
    if post.status == "none":
        if POST.eligible_for_offer(db, player):
            out.append(f"{name} needs a Clerk of the Court and the Jarl thinks well of {pname}: {name} may offer {pname} the "
                       f"post (deciding small petitions, up to {D.authority()['base_limit']} gold, and putting larger ones "
                       f"to the Jarl). If {pname} accepts, the game asks them to confirm.")
        return out
    state = "suspended by the Jarl; the steward decides petitions alone" if post.status == "suspended" else \
        f"may decide petitions up to {post.limit} gold; anything larger goes to the Jarl"
    out.append(f"{pname} serves under {name} as Clerk of the Court ({state}).")
    waiting = P.waiting(db)
    if waiting:
        listed = "; ".join(f"no. {p.petition_id} from {p.petitioner_name}: {p.subject}" +
                           (" (with the Jarl)" if p.state == "referred" else "") for p in waiting[:3])
        out.append(f"Petitions waiting ({len(waiting)}): {listed}. If asked, {name} explains them and their options.")
    else:
        out.append("No petitions are waiting at the moment.")
    view = _stance(db, core.official_id(db, "steward"))
    if view:
        out.append(f"{name} {view}, and argues from the treasury and precedent, in his own manner.")
    return out


def _jarl(db, name: str, player: int, pname: str, post: POST.Post, now: float) -> list[str]:
    if post.status == "none":
        return []
    out = [f"{pname} is Clerk of the Court under Proventus" + (" but {name} has suspended them" .format(name=name)
                                                                if post.status == "suspended" else "") + "."]
    referred = P.waiting(db, ("referred",))
    if referred:
        out.append(f"{name} has {len(referred)} petition(s) the clerk put to him: "
                   + "; ".join(f"no. {p.petition_id}, {p.subject}" for p in referred[:2])
                   + ". He rules on them by the end of the day by his own judgment.")
    view = _stance(db, core.official_id(db, "jarl"))
    if view:
        out.append(f"{name} {view}.")
    return out


def _commander(db, npc_id: int, name: str, now: float) -> list[str]:
    mine = [a for a in DC.open_assignments(db) if a["npc_id"] == npc_id]
    if not mine:
        return []
    return [f"The court has asked {name} to: " + "; ".join(a["summary"] for a in mine[:3]) +
            ". He sees to it with his own judgment and reports back."]


def _petitioner(db, npc_id: int, name: str, pname: str, post: POST.Post, now: float) -> list[str]:
    rows = db.execute("SELECT * FROM v_petition WHERE petitioner_id = ? ORDER BY created_gt DESC LIMIT 1", (npc_id,)).fetchall()
    out = []
    for r in rows:
        p = P.get(db, r["petition_id"])
        if p.state in P.WAITING:
            out.append(f"{name} has a petition before the court: {p.subject}. It has not been decided yet.")
        else:
            d = DC.decision_of(db, p.petition_id)
            if d is not None and now - d["game_time"] <= 14:
                who = "the clerk" if d["role"] == "player" else d["role"]
                out.append(f"{name}'s petition to the court was settled by {who}: {d['summary']}." +
                           (f" ({pname} is the clerk.)" if d["role"] == "player" else ""))
    for a in DC.open_assignments(db):
        if a["npc_id"] == npc_id:
            out.append(f"The court asked {name} to {a['summary']}; it is not done yet.")
    return out
