"""Test commands said or typed in a conversation: "debug territory <verb> [site]".

    debug territory status          every site's owner, strength and cooldown (logged)
    debug territory occupy [site]   the Thalmor take the site (the person you are talking to sees it)
    debug territory reinforce [s]   the holder's garrison grows by two
    debug territory clear [site]    the player drives the holder out (starts the reclamation cooldown)
    debug territory establish [s]   the Plains Wardens raise their standard there
    debug territory tell [site]     the person you are talking to hears of it as a rumour
    debug territory reset           every camp back to the bandits (in the game and in the mirror)

The GAME carries out status, occupy, clear and reset (user 2026-12-07: Skyrim VR's console has no
``cqf``, so this is the way in). :func:`game_order` turns the line into an order like ``occupy|0`` that goes to the
game with the next NPC line (key ``mantella_lw_territory_do``; LWTerritory.esp 0.4.0+ listens for the mod event
``LivingWorld_TerritoryDo``). The game then reports the change back like any other, so occupy and clear write
nothing to the mirror here. Establish stays mirror-only (the power "Raise the Standard" does it in game). No site
named = the camp the player stands in, else Halted Stream Camp for occupy (the game picks).

Off with ``MANTELLA_LW_TERRITORY_DEBUG_GAME=0``: the old mirror-only test (written with ``source = 'admin'`` on
the save timeline, no soldier spawned), to test what people know and say without the plugin.
"""
from __future__ import annotations

import os
import re

from livingworld.territory import store as S
from livingworld.territory.sites import all_sites, by_key

COMMANDS = ("status", "occupy", "reinforce", "clear", "establish", "tell", "reset")
GAME_VERBS = ("status", "occupy", "clear", "reset")   # carried out by LWTerritory.esp (establish: use the power)
GAME_ENV = "MANTELLA_LW_TERRITORY_DEBUG_GAME"
KEY_DO = "mantella_lw_territory_do"     # sent with an NPC line: ["occupy|0", ...] (verb|site index, -1 = here)
_LINE = re.compile(r"^\W*debug\s+territor(?:y|ies)\b\s*(\w+)?\s*(.*)$", re.I)
_ALIASES = {"occupied": "occupy", "occupies": "occupy", "take": "occupy", "status": "status", "statuses": "status",
            "stats": "status", "resets": "reset", "reset": "reset", "cleared": "clear", "clears": "clear"}
COOLDOWN_DAYS = 14.0


def game_enabled() -> bool:
    return os.environ.get(GAME_ENV, "").strip().lower() not in {"0", "false", "no", "off"}


# How speech recognition writes the camp names (log 2026-12-07: "Houghton Stream" for Halted Stream). Each is
# replaced by the real name before matching; only inside a "debug territory" line.
_SOUNDS = (
    (r"\b(houghton|haughton|halton|holton|holted|hulted|halted|halt it|halt ed|haltered|salted|faulted|vaulted|"
     r"alted|hold it|holding|hauled it)\s+(stream|streams|scream|steam|dream)\b", "halted stream"),
    (r"\b(silent|silence|sigh lent)\s+(moons|moon|moans)\b", "silent moons"),
    (r"\b(white|wight|wide)\s+(river|rivers)\b", "white river"),
    (r"\b(redorans|redoran|red orans|red oran|redorns|red rans|ready rans|red horns)\b", "redorans"),
    (r"\b(valtheim|val theim|val time|valtime|vault time|vault heim|vaultheim|val tame|valheim|veltheim|val haim)\b",
     "valtheim"),
    (r"\b(swindlers|swindler|swindle|swindles)\b", "swindlers"),
    (r"\b(rannveigs|rannveig|ran veig|ran vigs|ranveig|ranveigs|ran vague|ran veg|rain vegs|ran vegs)\b", "rannveigs"),
    (r"\b(graywinter|greywinter|gray winter|grey winter|gray winters|grey winters)\b", "graywinter"),
)


def _heard_as(rest: str) -> str:
    for pattern, name in _SOUNDS:
        rest = re.sub(pattern, name, rest)
    return rest


def _site_in(rest: str):
    """The site named in ``rest``: its key ("halted stream camp") or the first word of its name ("halted",
    "graywinter", also written "gray winter"), so speech that drops "camp" or "keep" still finds it."""
    if not rest:
        return None
    rest = _heard_as(rest)
    squashed = rest.replace(" ", "")
    for s in all_sites():
        if s.key.replace("_", " ") in rest or s.name.lower().replace("'", "") in rest:
            return s
    for s in all_sites():
        first = re.sub(r"[^a-z]", "", s.name.lower().split()[0])
        if first and first in squashed:
            return s
    return None


def _plain(text: str | None) -> str:
    """Lower case, apostrophes dropped, every other mark a space: speech recognition writes "Debug. Territory.
    Occupy. Halted. Stream." (log 2026-12-08), which the line pattern must still read."""
    return " ".join(re.sub(r"[^a-z0-9]+", " ", (text or "").lower().replace("'", "").replace("\u2019", "")).split())


def parse(text: str | None) -> tuple[str, str | None] | None:
    plain = _plain(text)
    # the LAST "debug territory" counts: "Debug. Fucking hell. Debug. Territory. Occupy..." (a false start first)
    starts = [m.start() for m in re.finditer(r"\bdebug territor(?:y|ies)\b", plain)]
    if not starts:
        return None
    m = _LINE.match(plain[starts[-1]:])
    if not m:
        return None
    verb = (m.group(1) or "status").lower()
    verb = _ALIASES.get(verb, verb)
    if verb not in COMMANDS:
        return None
    rest = re.sub(r"[^a-z ]", "", (m.group(2) or "").lower().replace("'", "")).strip()
    site = _site_in(rest)
    return verb, site.key if site else None


def game_order(text: str | None) -> str | None:
    """The order for the game plugin ("occupy|0"), or None when the line is not one the game carries out."""
    parsed = parse(text)
    if parsed is None or not game_enabled():
        return None
    verb, key = parsed
    if verb not in GAME_VERBS:
        return None
    keys = [s.key for s in all_sites()]
    return f"{verb}|{keys.index(key) if key in keys else -1}"


def _reset_mirror(db, now: float) -> str:
    """Every site the mirror has as held or cleared goes back to the bandits (the game's reset reports nothing)."""
    from livingworld.territory import ingest as I, records as R
    st = S.states(db)
    n = 0
    for s in all_sites():
        cur = st.get(s.key)
        if cur is None or cur.owner == "bandit":
            continue
        rec = R.TerritoryRecord(key=f"debug-reset-{s.key}-{now:.3f}", via="withdrawn", game_time=now, site=s.key)
        rec.owner, rec.prev, rec.strength = "bandit", cur.owner, 0
        I._site(db, [], rec, source="admin")
        n += 1
    return f"{n} site(s) back to the bandits in the mirror"


def _default_site(db, verb: str) -> str:
    st = S.states(db)
    for s in all_sites():
        owner = st[s.key].owner if s.key in st else "unoccupied"
        if verb in ("occupy", "establish") and owner == "unoccupied":
            return s.key
        if verb in ("reinforce", "clear", "tell") and owner not in ("unoccupied", "bandit"):
            return s.key
    return all_sites()[0].key


def run(db, text: str | None, npc_id: int | None, now: float) -> str | None:
    parsed = parse(text)
    if parsed is None:
        return None
    verb, key = parsed
    if verb == "status":
        st = S.states(db)
        parts = []
        for s in all_sites():
            x = st.get(s.key)
            parts.append(f"{s.name}: {x.owner if x else 'unoccupied'}" + (f" ({x.strength})" if x and x.strength else "")
                         + (f", cooldown to {x.cooldown_gt:.1f}" if x and x.cooldown_gt and x.cooldown_gt > now else ""))
        return "; ".join(parts) + ("; the game shows its own list" if game_enabled() else "")
    if verb == "reset":
        return ("asked the game to reset every camp; " if game_enabled() else "") + _reset_mirror(db, now)
    if verb in GAME_VERBS and game_enabled():
        where = by_key(key).name if key else "the camp the player is at (else Halted Stream Camp)"
        return f"asked the game to {verb} {where}; the game reports the change back"
    key = key or _default_site(db, verb)
    site, cur = by_key(key), S.state_of(db, key)
    from livingworld.territory import ingest as I, records as R
    base = f"debug-{verb}-{key}-{now:.3f}"
    if verb == "tell":
        if npc_id is None or cur.owner == "unoccupied":
            return f"nothing to tell about {site.name}"
        S.learn(db, npc_id, key, cur.owner, cur.strength, cur.contested, "rumor", 0.4, cur.changed_gt or now, now, None)
        return f"{site.name}: the person you are talking to now has heard talk that {cur.owner} hold it"
    rec = R.TerritoryRecord(key=base, via={"occupy": "occupied", "reinforce": "reinforced", "clear": "cleared",
                                           "establish": "established"}[verb], game_time=now, site=key)
    if verb == "occupy":
        rec.owner, rec.prev, rec.strength = "thalmor", cur.owner, 4
    elif verb == "establish":
        rec.owner, rec.prev, rec.strength = "wardens", cur.owner, 3
    elif verb == "reinforce":
        if cur.owner not in ("thalmor", "wardens"):
            return f"{site.name} is not held by anyone to reinforce"
        rec.owner, rec.prev, rec.strength = cur.owner, cur.owner, cur.strength + 2
    else:
        if cur.owner not in ("thalmor", "wardens", "bandit"):
            return f"{site.name} is not held by anyone to clear"
        rec.owner, rec.prev, rec.strength, rec.cooldown = "unoccupied", cur.owner, 0, now + COOLDOWN_DAYS
    I._site(db, [], rec, source="admin")
    if npc_id is not None and rec.owner:
        S.learn(db, npc_id, key, rec.owner, rec.strength, False, "witnessed", 1.0, now, now,
                db.execute("SELECT MAX(change_id) FROM territory_change").fetchone()[0])
    return f"{site.name}: {rec.via}, now {rec.owner} ({rec.strength})"
