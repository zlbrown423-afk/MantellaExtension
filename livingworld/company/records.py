"""The game's company records (PlainsWardensCompany.esp, through Mantella's event queue).

    v=1|key=812345-9|type=company|gt=12.5|loc=Whiterun|via=ring|ring=silver|npc=<actor>|w=<witness>...

``via`` and its fields:

* commission (``npc`` = the smith): ``quote`` (price, days, mats), ``haggle`` (ok=1/0, price), ``decline``,
  ``accept`` (price, paid, due), ``ready``, ``inspect``, ``deliver`` (price, paid);
* ceremony: ``muster`` (the soldiers are the witnesses), ``armour`` and ``ring`` (``npc`` = the soldier,
  ``ring`` = silver/gold), ``address`` (the player spoke to the company; witnesses = who heard);
* training: ``session`` (``npc`` = Idolaf agreed a time, ``at`` = game time), ``bout`` (``npc`` = the opponent,
  ``win`` = 1 if the player won, ``php`` / ``ohp`` = the lowest share of health the player / opponent fell to).

Witnesses (``w=``) are the people near enough to see, as the game's other records give them.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from livingworld.perception.records import BadRecord, GameActor, Witness, _actor, _witness

VIAS = ("quote", "haggle", "decline", "accept", "ready", "inspect", "deliver",
        "muster", "armour", "ring", "address", "session", "bout")
NEEDS_NPC = ("quote", "haggle", "accept", "armour", "ring", "session", "bout")


@dataclass
class CompanyRecord:
    key: str
    via: str
    game_time: float
    location: str | None = None
    npc: GameActor | None = None
    price: int | None = None
    paid: int | None = None
    days: float | None = None
    due: float | None = None
    mats: bool = False
    ok: bool = False
    ring: str | None = None
    win: bool = False
    php: float | None = None
    ohp: float | None = None
    at: float | None = None
    witnesses: list[Witness] = field(default_factory=list)
    raw: str = ""


def is_company_record(raw: str) -> bool:
    low = (raw or "").lower()
    return "|type=company|" in low or low.endswith("|type=company")


def _int(v: str | None) -> int | None:
    return int(round(float(v))) if v not in (None, "") else None


def _float(v: str | None) -> float | None:
    return float(v) if v not in (None, "") else None


def _share(v: str | None) -> float | None:
    f = _float(v)
    return None if f is None else max(0.0, min(1.0, f))


def parse(text: str) -> CompanyRecord:
    fields: dict[str, str] = {}
    witnesses: list[Witness] = []
    for part in text.split("|"):
        if "=" not in part:
            continue
        name, value = part.split("=", 1)
        name = name.strip().lower()
        if name == "w":
            witnesses.append(_witness(value))
        else:
            fields[name] = value
    if fields.get("v") != "1":
        raise BadRecord(f"unknown record version {fields.get('v')!r}")
    for need in ("key", "via", "gt"):
        if not fields.get(need):
            raise BadRecord(f"company record has no {need}")
    via = fields["via"].strip().lower()
    if via not in VIAS:
        raise BadRecord(f"unknown company via {via!r}")
    npc = _actor(fields["npc"]) if fields.get("npc") else None
    if via in NEEDS_NPC and npc is None:
        raise BadRecord(f"a company {via} record needs npc=")
    ring = (fields.get("ring") or "").strip().lower() or None
    if via == "ring" and ring not in ("silver", "gold"):
        raise BadRecord("a ring record needs ring=silver or ring=gold")
    price = _int(fields.get("price"))
    paid = _int(fields.get("paid"))
    if (price is not None and price < 0) or (paid is not None and paid < 0):
        raise BadRecord("price and paid cannot be negative")
    return CompanyRecord(key=fields["key"], via=via, game_time=float(fields["gt"]), location=fields.get("loc") or None,
                         npc=npc, price=price, paid=paid, days=_float(fields.get("days")), due=_float(fields.get("due")),
                         mats=fields.get("mats") == "1", ok=fields.get("ok") == "1", ring=ring,
                         win=fields.get("win") == "1", php=_share(fields.get("php")), ohp=_share(fields.get("ohp")),
                         at=_float(fields.get("at")), witnesses=witnesses, raw=text)
