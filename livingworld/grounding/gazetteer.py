"""The places that really exist in this game: one lookup table built from the game's own data.

Sources, merged (a name is real when any of them has it):

1. ``data/places_vanilla.json``: hand-checked vanilla holds, towns and the named buildings in them (inns, shops,
   guild halls, palaces), with the town each one is in. Map markers do not name buildings inside a town, so
   without this "The Bee and Barb" would be unknown.
2. ``livingworld/fog/data/map_markers.json``: every vanilla map marker (caves, forts, farms, ruins...).
3. ``places_installed.json`` (made on the player's PC by ``extract_places.py`` from the active load order): every
   named location, interior cell and map marker in the installed plugins, mods included. Looked for next to the
   world databases (``<Mantella>/data/livingworld/``) and in ``data/``.
4. The world database: places the Living World itself knows (the romance ``place`` table, territory camps and
   lordship districts when those tables exist), read per conversation (cheap, small tables).

``realms`` (Cyrodiil, Sovngarde...) are real world names too, just not places in Skyrim. ``not_places`` are
capitalised words that are not places (the Thieves Guild, Talos, Nords, month names) so the checker does not take
them for one. ``people`` are the names of every character Mantella knows (``data/Skyrim/skyrim_characters.csv``,
about 2,900 names, met or not): "Laila Law-Giver" and "Maul" are people, never places, even before the player has
met them (2026-12-03: summaries had read "Jarl a place Anuriel called 'Laila Law-Giver'").

Built once per process (a few ms, cached); ``reset()`` drops the cache (tests, a fresh scan).
"""
from __future__ import annotations

import functools
import json
import os
import re
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path

DATA_PACKAGE = "livingworld.grounding.data"
VANILLA_FILE = "places_vanilla.json"
INSTALLED_FILE = "places_installed.json"
INSTALLED_ENV = "MANTELLA_LW_PLACES_FILE"   # explicit path to places_installed.json (optional)

CHARACTERS_FILE = Path(__file__).resolve().parents[2] / "data" / "Skyrim" / "skyrim_characters.csv"
# words in front of a name that make it a person ("Jarl Laila Law-Giver"); detect.TITLES is the same list
PERSON_TITLES = {"king", "queen", "general", "commander", "legate", "jarl", "captain", "sergeant", "lord", "lady",
                 "thane", "housecarl", "steward", "master", "brother", "sister", "ser", "sir", "elder", "emperor",
                 "empress", "count", "countess", "prince", "princess", "guardsman", "father", "mother", "uncle", "aunt",
                 "mistress", "madam", "madame", "dame", "arch-mage", "archmage", "high", "old", "young", "little", "big"}

SETTLEMENT_KINDS = {"city", "town", "village"}
VENUE_KINDS = ("inn", "tavern", "shop", "smithy", "guild", "temple", "castle", "jail", "landmark", "district")


@dataclass(frozen=True)
class Place:
    name: str
    kind: str
    settlement: str | None = None
    hold: str | None = None
    source: str = "vanilla"       # vanilla | marker | installed | world


def norm(name: str) -> str:
    """Lowercase, no leading 'the', '&' as 'and', straight apostrophes, single spaces."""
    s = (name or "").strip().lower().replace("’", "'").replace("&", " and ")
    s = re.sub(r"[^a-z0-9' \-]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    if s.startswith("the "):
        s = s[4:]
    return s


@dataclass
class Gazetteer:
    places: dict[str, list[Place]] = field(default_factory=dict)   # norm(name) -> places of that name
    realms: set[str] = field(default_factory=set)
    not_places: set[str] = field(default_factory=set)
    people: set[str] = field(default_factory=set)                  # norm(name) of known characters (and first names)
    settlement_of: dict[str, str] = field(default_factory=dict)    # norm(settlement) -> its own spelling
    hold_of: dict[str, str] = field(default_factory=dict)          # norm(settlement) -> hold
    sources: dict[str, int] = field(default_factory=dict)

    def add(self, name: str, kind: str, settlement: str | None = None, hold: str | None = None,
            source: str = "vanilla", aliases: list[str] | tuple = ()) -> None:
        if not name or len(norm(name)) < 3:
            return
        place = Place(name.strip(), kind, settlement, hold, source)
        for spelling in (name, *aliases):
            key = norm(spelling)
            if not key:
                continue
            bucket = self.places.setdefault(key, [])
            if place not in bucket:
                bucket.append(place)
        if kind in SETTLEMENT_KINDS:
            self.settlement_of[norm(name)] = name.strip()
            if hold:
                self.hold_of[norm(name)] = hold
        self.sources[source] = self.sources.get(source, 0) + 1

    # ---- questions ----
    def find(self, name: str) -> list[Place]:
        key = norm(name)
        if key in self.places:
            return self.places[key]
        if key.endswith("'s") and key[:-2] in self.places:     # "Belethor's" for "Belethor's General Goods" is
            return self.places[key[:-2]]                        # handled by aliases; "Warmaiden's" stays exact
        return []

    def is_world_name(self, name: str) -> bool:
        """A real place, realm or region of the world (not necessarily in this town)."""
        key = norm(name)
        return bool(self.find(name)) or key in self.realms

    def is_not_place(self, name: str) -> bool:
        return norm(name) in self.not_places

    def is_person(self, name: str) -> bool:
        """A character's name, with or without a title in front ("Jarl Laila Law-Giver", "Maul")."""
        key = norm(name)
        if not key:
            return False
        if key in self.people:
            return True
        first, _, rest = key.partition(" ")
        return bool(rest) and first in PERSON_TITLES and (rest in self.people or self.is_person(rest))

    def settlement_for(self, location: str) -> str | None:
        """The town a game location name belongs to: 'The Ragged Flagon' -> 'Riften', 'Riften' -> 'Riften'."""
        key = norm(location)
        if key in self.settlement_of:
            return self.settlement_of[key]
        for place in self.places.get(key, []):
            if place.settlement:
                return place.settlement
        # "Riften Jail", "Whiterun Stables", "Riften - Bee and Barb": a settlement name inside the location name
        for skey, spelling in sorted(self.settlement_of.items(), key=lambda kv: -len(kv[0])):
            if re.search(rf"(?<![a-z']){re.escape(skey)}(?![a-z'])", key):
                return spelling
        return None

    def venues(self, settlement: str, kinds: tuple[str, ...] = VENUE_KINDS, limit: int = 14) -> list[Place]:
        """Named buildings and spots in a town, inns and taverns first. One entry per name."""
        want = norm(settlement)
        seen, out = set(), []
        for bucket in self.places.values():
            for p in bucket:
                if p.settlement and norm(p.settlement) == want and p.kind in kinds and p.name not in seen:
                    seen.add(p.name)
                    out.append(p)
        order = {k: i for i, k in enumerate(kinds)}
        out.sort(key=lambda p: (order.get(p.kind, 99), p.name.lower().removeprefix("the ")))
        return out[:limit]

    def other_settlements(self, settlement: str | None, limit: int = 8) -> list[str]:
        """Other towns in the same hold (where to send someone next)."""
        if not settlement:
            return []
        hold = self.hold_of.get(norm(settlement))
        return [s for k, s in self.settlement_of.items() if k != norm(settlement) and self.hold_of.get(k) == hold][:limit]


def _vanilla(g: Gazetteer) -> None:
    raw = json.loads(resources.files(DATA_PACKAGE).joinpath(VANILLA_FILE).read_text(encoding="utf-8"))
    for name, aliases in raw.get("holds", []):
        g.add(name, "hold", None, name, "vanilla", aliases)
        g.realms.add(norm(name))
    for name, kind, hold in raw.get("settlements", []):
        g.add(name, kind, name, hold, "vanilla")
    for name, kind, settlement, aliases in raw.get("places", []):
        hold = g.hold_of.get(norm(settlement)) if settlement else None
        g.add(name, kind, settlement, hold, "vanilla", aliases)
    g.realms |= {norm(r) for r in raw.get("realms", [])}
    g.not_places |= {norm(n) for n in raw.get("not_places", [])}


def _markers(g: Gazetteer) -> None:
    try:
        raw = json.loads(resources.files("livingworld.fog.data").joinpath("map_markers.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, ValueError, ModuleNotFoundError):
        return
    for m in raw:
        if not g.find(m["name"]):
            g.add(m["name"], "marker", None, None, "marker")
    try:
        trips = json.loads((Path(__file__).resolve().parents[1] / "dialogue" / "travel_places.json").read_text(encoding="utf-8"))
        for name, _form in trips:
            if not g.find(name):
                g.add(name, "marker", None, None, "marker")
    except (OSError, ValueError):
        pass


def _living_world_data(g: Gazetteer) -> None:
    """Places in the Living World's own data files (territory camps and their game locations)."""
    try:
        raw = json.loads((Path(__file__).resolve().parents[1] / "territory" / "data" / "sites.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    for site in raw.get("sites", raw if isinstance(raw, list) else []):
        for name in {site.get("name"), site.get("location")} - {None, ""}:
            if not g.find(name):
                g.add(name, "camp", None, None, "world")


_installed_path: Path | None = None


def set_installed_path(path: Path | str | None) -> None:
    """Where this install's scan lives (``<Mantella>/data/livingworld/places_installed.json``); set at server start."""
    global _installed_path
    _installed_path = Path(path) if path else None
    reset()


def installed_paths() -> list[Path]:
    paths = []
    explicit = os.environ.get(INSTALLED_ENV, "").strip()
    if explicit:
        return [Path(explicit)]
    if _installed_path is not None:
        paths.append(_installed_path)
    try:
        from livingworld.integration import LivingWorld   # where the world databases live
        store = getattr(LivingWorld.latest, "store", None) if LivingWorld.latest is not None else None
        if store is not None and getattr(store, "path", ":memory:") != ":memory:":
            paths.append(Path(store.path).parent / INSTALLED_FILE)
    except Exception:
        pass
    paths.append(Path(__file__).resolve().parent / "data" / INSTALLED_FILE)
    return paths


def _installed(g: Gazetteer, paths: list[Path] | None = None) -> None:
    for path in paths if paths is not None else installed_paths():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for e in raw.get("places", raw if isinstance(raw, list) else []):
            g.add(e.get("name", ""), e.get("kind") or "place", e.get("settlement"), e.get("hold"), "installed")
        return   # the first file found is the whole installed game


def _characters(g: Gazetteer, path: Path | None = None) -> None:
    """Every character name Mantella ships, as people: full names always; a first name too ("Maul", "Laila") when
    it is not a place and starts at most two names (so "Bandit Chief" / "Imperial Soldier" add no "Bandit")."""
    import csv
    path = path or CHARACTERS_FILE
    try:
        with open(path, encoding="utf-8-sig", newline="") as f:
            names = [r.get("name") or "" for r in csv.DictReader(f)]
    except Exception:
        return
    keys = [norm(n) for n in names]
    starts: dict[str, set[str]] = {}
    for key in keys:
        if " " in key:
            starts.setdefault(key.split(" ")[0], set()).add(key)
    for key in keys:
        if len(key) < 3 or key in g.places or key in g.realms:
            continue
        g.people.add(key)
        first = key.split(" ")[0]
        if (first != key and len(first) >= 3 and len(starts.get(first, ())) <= 2 and first not in g.places
                and first not in g.realms and first not in PERSON_TITLES and first not in g.not_places):
            g.people.add(first)


@functools.lru_cache(maxsize=1)
def gazetteer() -> Gazetteer:
    g = Gazetteer()
    _vanilla(g)
    _markers(g)
    _living_world_data(g)
    _installed(g)
    _characters(g)
    return g


def reset() -> None:
    gazetteer.cache_clear()


def world_places(db) -> set[str]:
    """norm(name) of places the world database itself knows (the romance ``place`` table); empty if absent."""
    try:
        return {norm(r[0]) for r in db.execute("SELECT name FROM place").fetchall() if r[0]}
    except Exception:
        return set()
