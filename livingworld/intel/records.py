"""Intelligence items, each person's copy, provenance levels and verification status.

An item is one assertion the network tracks (``intel_item``); each holder's copy is their own ``knowledge`` row
(``intel_id``), with the usual chain of custody (``told_by_id``, ``parent_know_id``). Status is derived from the
append-only ``intel_change`` rows:

* ``verified`` / ``refuted`` / ``misleading`` / ``closed``: the latest such ruling;
* ``corroborated``: at least two independent roots, at least one of them known (someone who saw it, or a record);
* ``supported``: one known root, or a second unknown one;
* ``unverified``: anything else.

Independence is the evidence layer's root rule (``evidence/roots.py``): ten people repeating one rumour share one
root, so repetition never moves the status. ``verified`` needs an accepted basis (a game record, a firsthand report
in a real conversation, a substantiated evidence matter) and is never written by offscreen simulation.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from livingworld.intel import config as C
from livingworld.intel.seats import name, timeline
from livingworld.store.minors import is_child

KINDS = ("observation", "statement", "rumor", "suspicion", "finding")
RULINGS = ("verified", "refuted", "misleading", "closed")
LEVELS = ("firsthand", "testimony", "secondhand", "rumour", "suspicion")
LEVEL_CAP = {"firsthand": 0.9, "testimony": 0.7, "secondhand": 0.45, "rumour": 0.2, "suspicion": 0.35}
VERIFY_BASES = ("game_record", "firsthand_report", "matter")


@dataclass(frozen=True)
class Item:
    intel_id: int
    net_key: str
    kind: str
    topic: str
    summary: str
    about_id: int | None
    place: str | None
    location: str | None
    occurred_gt: float | None
    truth_event_id: int | None
    claim_id: int | None
    root_key: str
    root_known: bool
    simulated: bool
    classification: str
    compartment: str | None
    priority: float
    created_by: int | None
    created_gt: float


def _item(r) -> Item:
    return Item(r["intel_id"], r["net_key"], r["kind"], r["topic"], r["summary"], r["about_id"], r["place"],
                r["location"], r["occurred_gt"], r["truth_event_id"], r["claim_id"], r["root_key"], bool(r["root_known"]),
                bool(r["simulated"]), r["classification"], r["compartment"], r["priority"], r["created_by"],
                r["created_gt"])


def item(db, intel_id: int) -> Item | None:
    r = db.execute("SELECT * FROM v_intel_item WHERE intel_id = ?", (intel_id,)).fetchone()
    return _item(r) if r else None


def items(db, net_key: str, *, since: float | None = None, limit: int = 200) -> list[Item]:
    q = "SELECT * FROM v_intel_item WHERE net_key = ?"
    args: list = [net_key]
    if since is not None:
        q += " AND created_gt > ?"
        args.append(since)
    q += " ORDER BY created_gt DESC, intel_id DESC LIMIT ?"
    args.append(limit)
    return [_item(r) for r in db.execute(q, args)]


def dedupe_key(*parts) -> str:
    raw = "|".join("" if p is None else str(p).strip().lower() for p in parts)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


def classify(net: C.Network, topic: str, *, about: str | None = None, place: str | None = None,
             sensitivity: str | None = None) -> tuple[str, str | None]:
    """(classification, compartment) for a new item. Covert business is secret and compartmented; anything touching
    a politically protected person or place, or private to begin with, is restricted; the rest is internal."""
    if topic == "covert" or sensitivity == "secret":
        return ("secret", "covert") if topic == "covert" else ("secret", None)
    if topic == "politics" or net.is_political(person=about, place=place) or sensitivity == "private":
        return "restricted", None
    return "internal", None


def log_item(db, net: C.Network, *, kind: str, topic: str, summary: str, root_key: str, root_known: bool,
             gt: float, created_by: int | None, about_id: int | None = None, place: str | None = None,
             location: str | None = None, occurred_gt: float | None = None, truth_event_id: int | None = None,
             claim_id: int | None = None, simulated: bool = False, priority: float = 0.5,
             classification: str | None = None, compartment: str | None = None,
             key: str | None = None, sensitivity: str | None = None) -> tuple[int, bool]:
    """The network's item for this assertion: (intel_id, created). The same assertion again (same dedupe key) is
    the same item; when it comes from a new root that is one 'supported' row, from the same root nothing."""
    if kind not in KINDS:
        raise ValueError(f"unknown item kind {kind!r}")
    if topic not in C.TOPICS:
        raise ValueError(f"unknown topic {topic!r}")
    k = key or (f"claim:{claim_id}" if claim_id is not None else
                f"event:{truth_event_id}" if truth_event_id is not None else dedupe_key(topic, about_id, place, summary))
    found = db.execute("SELECT intel_id, root_key FROM v_intel_item WHERE net_key = ? AND dedupe_key = ?",
                       (net.key, k)).fetchone()
    if found is not None:
        add_root(db, found[0], root_key, root_known, gt, by_id=created_by, simulated=simulated)
        return found[0], False
    if classification is None:
        classification, compartment = classify(net, topic, about=name(db, about_id) if about_id else None,
                                               place=place or location, sensitivity=sensitivity)
    intel_id = db.execute(
        "INSERT INTO intel_item (timeline_id, net_key, kind, topic, summary, about_id, place, location, occurred_gt,"
        " truth_event_id, claim_id, root_key, root_known, simulated, classification, compartment, priority, dedupe_key,"
        " created_by, created_gt) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (timeline(db), net.key, kind, topic, summary.strip(), about_id, place, location, occurred_gt, truth_event_id,
         claim_id, root_key, int(root_known), int(simulated), classification, compartment,
         max(0.0, min(1.0, priority)), k, created_by, gt)).lastrowid
    return intel_id, True


def change(db, intel_id: int, kind: str, gt: float, *, by_id: int | None = None, root_key: str | None = None,
           basis: dict | None = None, reason: str = "", simulated: bool = False) -> int:
    return db.execute("INSERT INTO intel_change (timeline_id, intel_id, kind, root_key, simulated, by_id, basis_json,"
                      " reason, game_time) VALUES (?,?,?,?,?,?,?,?,?)",
                      (timeline(db), intel_id, kind, root_key, int(simulated), by_id,
                       json.dumps(basis or {}, sort_keys=True), reason, gt)).lastrowid


def roots(db, intel_id: int) -> dict[str, bool]:
    """Every independent root behind the item: {root_key: known}."""
    it = db.execute("SELECT root_key, root_known FROM v_intel_item WHERE intel_id = ?", (intel_id,)).fetchone()
    out: dict[str, bool] = {it[0]: bool(it[1])} if it else {}
    for key, basis in db.execute("SELECT root_key, basis_json FROM v_intel_change WHERE intel_id = ? AND kind = 'supported'",
                                 (intel_id,)):
        out[key] = out.get(key, False) or bool(json.loads(basis).get("known"))
    return out


def add_root(db, intel_id: int, root_key: str, known: bool, gt: float, *, by_id: int | None = None,
             simulated: bool = False, reason: str = "") -> bool:
    """A source backs the item. Only a root not already behind it counts (repetition is not corroboration)."""
    have = roots(db, intel_id)
    if root_key in have and (have[root_key] or not known):
        return False
    change(db, intel_id, "supported", gt, by_id=by_id, root_key=root_key, basis={"known": bool(known)},
           reason=reason or "another source", simulated=simulated)
    return True


def status(db, intel_id: int) -> str:
    r = db.execute("SELECT kind FROM v_intel_change WHERE intel_id = ? AND kind IN ('verified','refuted','misleading',"
                   "'closed') ORDER BY game_time DESC, change_id DESC LIMIT 1", (intel_id,)).fetchone()
    if r is not None:
        return r[0]
    rs = roots(db, intel_id)
    disputed = {k for (k,) in db.execute("SELECT root_key FROM v_intel_change WHERE intel_id = ? AND kind = 'disputed'"
                                         " AND root_key IS NOT NULL", (intel_id,))}
    known = sum(1 for k, v in rs.items() if v and k not in disputed)
    total = sum(1 for k in rs if k not in disputed)
    if total >= 2 and known >= 1:
        return "corroborated"
    if known >= 1 or total >= 2:
        return "supported"
    return "unverified"


def at_least(db, intel_id: int, needed: str) -> bool:
    s = status(db, intel_id)
    if s not in C.STATUSES:
        return False          # refuted, misleading or closed meets no condition
    return C.STATUSES.index(s) >= C.STATUSES.index(needed)


def verify(db, intel_id: int, gt: float, *, basis: str, by_id: int | None, reason: str, simulated: bool = False,
           detail: dict | None = None) -> int:
    """Mark the item verified. Needs an accepted basis; offscreen simulation can never verify."""
    if simulated:
        raise ValueError("offscreen work never verifies: it is capped at corroborated")
    if basis not in VERIFY_BASES:
        raise ValueError(f"verification needs one of {VERIFY_BASES}, not {basis!r}")
    return change(db, intel_id, "verified", gt, by_id=by_id, basis={"basis": basis, **(detail or {})}, reason=reason)


def rule(db, intel_id: int, kind: str, gt: float, *, by_id: int | None, reason: str) -> int:
    if kind not in ("refuted", "misleading", "closed", "disputed"):
        raise ValueError(f"unknown ruling {kind!r}")
    return change(db, intel_id, kind, gt, by_id=by_id, reason=reason)


# ---- each person's copy ----

def copy_of(db, holder_id: int, intel_id: int) -> int | None:
    r = db.execute("SELECT k.know_id FROM knowledge k JOIN v_timeline_scope s ON s.timeline_id = k.timeline_id"
                   " AND k.learned_gt <= s.cutoff_gt WHERE k.holder_id = ? AND k.intel_id = ?"
                   " ORDER BY k.know_id LIMIT 1", (holder_id, intel_id)).fetchone()
    return r[0] if r else None


def _privacy(classification: str) -> str:
    return {"public": "shareable", "internal": "private", "restricted": "private", "secret": "secret"}[classification]


def give_copy(db, it: Item, holder_id: int, gt: float, *, origin: str, told_by: int | None = None,
              parent_know_id: int | None = None, confidence: float | None = None,
              event_id: int | None = None) -> int | None:
    """The holder's own copy (one per item). None for a child or when they already hold it."""
    if is_child(db, holder_id):
        return None
    have = copy_of(db, holder_id, it.intel_id)
    if have is not None:
        return None
    if origin not in ("witnessed", "told", "inferred", "read", "rumor", "overheard"):
        raise ValueError(f"bad origin {origin!r}")
    if origin in ("told", "read", "rumor", "overheard") and told_by is None:
        raise ValueError("a told copy names its teller")
    conf = confidence if confidence is not None else 0.6
    return db.execute(
        "INSERT INTO knowledge (timeline_id, holder_id, subject_id, topic, predicate, value, origin, told_by_id,"
        " parent_know_id, source_event_id, confidence, privacy, importance, learned_gt, will_share, intel_id)"
        " VALUES (?,?,?,?, 'intel', ?,?,?,?,?,?,?,?,?, 'trusted_only', ?)",
        (timeline(db), holder_id, it.about_id, None if it.about_id else it.topic, it.summary, origin, told_by,
         parent_know_id, event_id, max(0.0, min(1.0, conf)), _privacy(it.classification), it.priority, gt,
         it.intel_id)).lastrowid


def holders_of(db, intel_id: int) -> list[int]:
    return [r[0] for r in db.execute("SELECT DISTINCT k.holder_id FROM knowledge k JOIN v_timeline_scope s"
                                     " ON s.timeline_id = k.timeline_id AND k.learned_gt <= s.cutoff_gt"
                                     " WHERE k.intel_id = ? ORDER BY k.holder_id", (intel_id,))]


def level_of(db, know_id: int) -> str:
    """How the holder came by it: firsthand, testimony (told by someone who saw it), secondhand, rumour, suspicion."""
    r = db.execute("SELECT origin, parent_know_id FROM knowledge WHERE know_id = ?", (know_id,)).fetchone()
    if r is None:
        return "rumour"
    origin, parent = r
    if origin in ("witnessed", "self"):
        return "firsthand"
    if origin == "inferred":
        return "suspicion"
    if origin in ("rumor", "overheard"):
        return "rumour"
    if parent is not None:
        p = db.execute("SELECT origin FROM knowledge WHERE know_id = ?", (parent,)).fetchone()
        if p and p[0] in ("witnessed", "self"):
            return "testimony"
    if origin == "read":
        return "testimony"
    return "secondhand"


def describe(db, it: Item) -> str:
    """The item as one line for logs and the dev CLI."""
    return (f"#{it.intel_id} [{it.topic}/{it.classification}{'/' + it.compartment if it.compartment else ''}]"
            f" {it.summary} ({status(db, it.intel_id)}, {len(roots(db, it.intel_id))} source(s))")
