"""Starting communities, memberships, personalities and relationships from ``data/*.json``.

People are matched by plugin and base form ID, so a seed entry takes effect once that NPC has been
seen in play (has an ``npc`` row). ``apply`` runs at each refresh but writes each seed entry ONCE per
world: the ``seed_applied`` table records what was written, so a restart never re-writes it and live
changes (romance status, relationship history, edited memberships or traits) are never overwritten.
A seeded relationship only replaces a row that is still the untouched default. Seeded values are the
base of each relationship row; play adds ``relationship_change`` rows on top.
Children are never seeded (see ``store/minors.py``).
"""
from __future__ import annotations

import functools
import json
from importlib import resources
from typing import Any

from livingworld.store.minors import looks_like_child

SEED_FILES = ("riverwood.json", "riften.json")
COMMON_KNOWLEDGE_ENV = "MANTELLA_LW_COMMON_KNOWLEDGE"


@functools.lru_cache(maxsize=1)
def seeds() -> tuple[dict[str, Any], ...]:
    data = resources.files("livingworld.social").joinpath("data")
    return tuple(json.loads(data.joinpath(name).read_text(encoding="utf-8")) for name in SEED_FILES)


def _local_id(base_id: str) -> str:
    return "0x" + base_id.upper().rjust(8, "0")


def gossipiness() -> dict[tuple[str, str], float]:
    """(plugin, base_form_id) -> gossipy 0..1 for the seeded people whose file sets one (none is invented)."""
    out = {}
    for seed in seeds():
        for p in seed["people"]:
            if "gossipy" in p:
                out[(p["plugin"], _local_id(p["base_id"]))] = float(p["gossipy"])
    return out


def romance_traits() -> dict[tuple[str, str], dict[str, Any]]:
    """(plugin, base_form_id) -> the seed's romance traits for that person (see "_romance_about")."""
    out = {}
    for seed in seeds():
        romance = seed.get("romance") or {}
        for p in seed["people"]:
            if p["key"] in romance:
                out[(p["plugin"], _local_id(p["base_id"]))] = dict(romance[p["key"]])
    return out


def _person_ids(db, seed: dict[str, Any]) -> dict[str, int]:
    found = {}
    for p in seed["people"]:
        local = _local_id(p["base_id"])
        if looks_like_child(local):
            continue
        row = db.execute("SELECT npc_id FROM npc WHERE plugin = ? AND base_form_id = ? AND is_child = 0"
                         " ORDER BY npc_id LIMIT 1", (p["plugin"], local)).fetchone()
        if row:
            found[p["key"]] = row[0]
    return found


class Seeder:
    def __init__(self) -> None:
        self._applied: dict[str, frozenset[int]] = {}   # seed name -> npc ids it was last applied with

    def apply(self, db, game_time: float) -> int:
        """Apply every seed to the NPCs that exist now. Returns how many people were seeded."""
        total = 0
        for seed in seeds():
            ids = _person_ids(db, seed)
            signature = frozenset(ids.values())
            name = seed["communities"][0]["key"]
            if self._applied.get(name) == signature:
                continue
            self._apply(db, seed, ids, game_time)
            self._applied[name] = signature
            total += len(ids)
        return total

    @staticmethod
    def _apply(db, seed: dict[str, Any], ids: dict[str, int], gt: float) -> None:
        community_ids: dict[str, int] = {}
        for c in seed["communities"]:
            parent = community_ids.get(c.get("parent", ""))
            db.execute("INSERT INTO community (key, name, kind, location, parent_id) VALUES (?,?,?,?,?)"
                       " ON CONFLICT(key) DO UPDATE SET name = excluded.name, kind = excluded.kind,"
                       " location = excluded.location, parent_id = excluded.parent_id",
                       (c["key"], c["name"], c["kind"], c.get("location"), parent))
            community_ids[c["key"]] = db.execute("SELECT community_id FROM community WHERE key = ?",
                                                 (c["key"],)).fetchone()[0]
        for p in seed["people"]:
            npc_id = ids.get(p["key"])
            if npc_id is None:
                continue
            for key, m in (p.get("member_of") or {}).items():
                if _written(db, "membership", f"{npc_id}:{key}", gt):
                    db.execute("INSERT OR IGNORE INTO membership (npc_id, community_id, role, influence) VALUES (?,?,?,?)",
                               (npc_id, community_ids[key], m.get("role"), float(m.get("influence", 0.3))))
            # a trait the file does not set is not invented here: it comes from the NPC's own bio, or the default
            seeded_traits = {**({"gossipy": float(p["gossipy"])} if "gossipy" in p else {}), **(p.get("traits") or {})}
            if seeded_traits and _written(db, "person", str(npc_id), gt):
                if not db.execute("SELECT 1 FROM persona_version WHERE npc_id = ?", (npc_id,)).fetchone():
                    db.execute("INSERT INTO persona_version (npc_id, version, bio, traits_json, source, created_gt)"
                               " VALUES (?, 1, '', ?, 'author', ?)", (npc_id, json.dumps(seeded_traits), gt))
                else:
                    # traits the bio gave first stay: the seed only fills in what is missing
                    for trait, value in seeded_traits.items():
                        db.execute("UPDATE persona_version SET traits_json = json_set(traits_json, ?, ?)"
                                   " WHERE npc_id = ? AND json_extract(traits_json, ?) IS NULL",
                                   (f"$.{trait}", float(value), npc_id, f"$.{trait}"))
        for r in seed["relationships"]:
            a, b = ids.get(r["a"]), ids.get(r["b"])
            if a is None or b is None:
                continue
            back = r.get("back") or {}
            values = (float(r.get("trust", 0)), float(r.get("affinity", 0)), float(r.get("respect", 0)),
                      float(r.get("familiarity", 0)), float(r.get("attraction", 0)))
            if _written(db, "relationship", f"{a}:{b}", gt):
                _write_relationship(db, a, b, r.get("kinship"), r.get("status", "acquaintance"), values, gt)
            if not r.get("one_way") and _written(db, "relationship", f"{b}:{a}", gt):
                _write_relationship(db, b, a, back.get("kinship", r.get("kinship")),
                                    back.get("status", r.get("status", "acquaintance")), values, gt)
        if seed.get("knowledge") and common_knowledge_enabled():
            _knowledge(db, seed, ids, gt)
        for place in seed.get("places") or []:
            residents = [ids[k] for k in place.get("residents", []) if k in ids]
            staff = community_ids.get(place.get("staff", ""))
            db.execute("INSERT INTO place (place_key, name, location, kind, residents_json, staff_household_id, privacy,"
                       " child_in_home, bed_ref) VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(place_key) DO UPDATE SET"
                       " name = excluded.name, location = excluded.location, kind = excluded.kind,"
                       " residents_json = excluded.residents_json, staff_household_id = excluded.staff_household_id,"
                       " privacy = excluded.privacy, child_in_home = excluded.child_in_home, bed_ref = excluded.bed_ref",
                       (place["key"], place["name"], place.get("location"), place["kind"], json.dumps(residents), staff,
                        float(place["privacy"]), int(bool(place.get("child_in_home"))), place.get("bed_ref")))


def common_knowledge_enabled() -> bool:
    import os
    return os.environ.get(COMMON_KNOWLEDGE_ENV, "").strip().lower() not in {"0", "false", "no", "off"}


def _knowledge(db, seed: dict[str, Any], ids: dict[str, int], gt: float) -> None:
    """Established local knowledge (``"knowledge"`` in a seed file): what a person has long known about a place or a
    group, not about another person's private life. Held as their own ``inferred`` row, once per world."""
    timeline = db.execute("SELECT timeline_id FROM timeline WHERE is_active = 1").fetchone()
    if timeline is None:
        return
    for k in seed["knowledge"]:
        for holder_key in k["holders"]:
            npc_id = ids.get(holder_key)
            if npc_id is None or not _written(db, "knowledge", f"{npc_id}:{k['key']}", gt):
                continue
            db.execute("INSERT INTO knowledge (timeline_id, holder_id, subject_id, topic, predicate, value, origin,"
                       " confidence, privacy, importance, learned_gt) VALUES (?,?,NULL,?,?,?,'inferred',?,'public',0.7,?)",
                       (timeline[0], npc_id, k["topic"], _predicate(k), k["value"], float(k.get("confidence", 0.8)), gt))


def _predicate(k: dict[str, Any]) -> str:
    """A conviction (``"kind": "conviction"``) is what the holder is sure of without proof: it reads "I am convinced"
    in the prompt (v_known_facts, migration 033) and never counts as evidence of anything."""
    return ("belief:" + k["predicate"]) if k.get("kind") == "conviction" else k["predicate"]


def _written(db, kind: str, key: str, gt: float) -> bool:
    """True the first time a seed entry is about to be written to this world, and records that it was.
    Every later start finds the mark and leaves the entry alone, so nothing in play is ever overwritten."""
    cur = db.execute("INSERT OR IGNORE INTO seed_applied (kind, key, applied_gt) VALUES (?,?,?)", (kind, key, gt))
    return cur.rowcount == 1


def _write_relationship(db, from_id: int, to_id: int, kinship: str | None, status: str, values: tuple, gt: float) -> None:
    """The seed's starting row. A row that is already there is replaced only when it is still the untouched
    default one (nothing had happened between the two people yet)."""
    trust, affinity, respect, familiarity, attraction = values
    db.execute("INSERT INTO relationship (from_id, to_id, kinship, status, trust, affinity, respect, familiarity,"
               " attraction, updated_gt) VALUES (?,?,?,?,?,?,?,?,?,?)"
               " ON CONFLICT(from_id, to_id) DO UPDATE SET kinship = excluded.kinship, status = excluded.status,"
               " trust = excluded.trust, affinity = excluded.affinity, respect = excluded.respect,"
               " familiarity = excluded.familiarity, attraction = excluded.attraction, updated_gt = excluded.updated_gt"
               " WHERE relationship.kinship IS NULL AND relationship.status IN ('stranger', 'acquaintance')"
               " AND relationship.trust = 0 AND relationship.affinity = 0 AND relationship.respect = 0"
               " AND relationship.familiarity = 0 AND relationship.attraction = 0 AND relationship.fear = 0"
               " AND NOT EXISTS (SELECT 1 FROM relationship_change c WHERE c.from_id = excluded.from_id"
               "                 AND c.to_id = excluded.to_id)"
               " AND NOT EXISTS (SELECT 1 FROM romance_bond_change b WHERE (b.a_id = excluded.from_id AND b.b_id = excluded.to_id)"
               "                 OR (b.a_id = excluded.to_id AND b.b_id = excluded.from_id))",
               (from_id, to_id, kinship, status, trust, affinity, respect, familiarity, attraction, gt))
