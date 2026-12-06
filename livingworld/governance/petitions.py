"""Petitions: raised from facts the world recorded, each with its options; their life as petition_change rows.

Every petition comes from something that happened (a camp held against the farms, guard incidents, thefts, the
treasury running short, a Plains Wardens month) or from the season's repairs. A dedupe key per cause means the same
fact never raises the same petition twice on one save timeline; the check reads the visible rows, so a petition a
loaded save no longer shows can be raised again on the new branch. Random choices are seeded by the day and the
cause (never by the timeline), so redoing a day after a save load raises the same petitions.
"""
from __future__ import annotations

import json
import random
from dataclasses import dataclass
from typing import Any

from livingworld.governance import core
from livingworld.governance import data as D
from livingworld.governance import treasury as T

STATES = ("open", "referred", "decided", "expired", "withdrawn")
WAITING = ("open", "referred")
THREAT_OWNERS = ("bandit", "thalmor")


@dataclass(frozen=True)
class Petition:
    petition_id: int
    kind: str
    petitioner_id: int | None
    petitioner_name: str
    subject: str
    options: list[dict[str, Any]]
    facts: dict[str, Any]
    created_gt: float
    expires_gt: float
    state: str
    state_option: str | None
    parent_id: int | None
    state_gt: float | None = None

    def option(self, key: str | None) -> dict[str, Any] | None:
        return next((o for o in self.options if o["key"] == key), None)

    @property
    def default(self) -> str:
        return str((D.kind(self.kind) or {}).get("default") or self.options[-1]["key"])


def _row(r) -> Petition:
    return Petition(r["petition_id"], r["kind"], r["petitioner_id"], r["petitioner_name"], r["subject"],
                    json.loads(r["options_json"]), json.loads(r["facts_json"]), r["created_gt"], r["expires_gt"],
                    r["state"], r["state_option"], r["parent_petition_id"], r["state_gt"])


def get(db, petition_id: int) -> Petition | None:
    r = db.execute("SELECT * FROM v_petition WHERE petition_id = ?", (petition_id,)).fetchone()
    return _row(r) if r else None


def waiting(db, states: tuple[str, ...] = WAITING) -> list[Petition]:
    marks = ",".join("?" * len(states))
    return [_row(r) for r in db.execute(f"SELECT * FROM v_petition WHERE hold = ? AND state IN ({marks})"
                                        " ORDER BY created_gt, petition_id", (D.hold(), *states)).fetchall()]


def recent(db, since_gt: float) -> list[Petition]:
    return [_row(r) for r in db.execute("SELECT * FROM v_petition WHERE hold = ? AND created_gt > ?"
                                        " ORDER BY created_gt, petition_id", (D.hold(), since_gt)).fetchall()]


def change(db, petition_id: int, state: str, gt: float, by_id: int | None = None, reason: str = "",
           option_key: str | None = None) -> None:
    if state not in STATES:
        raise ValueError(f"unknown petition state {state!r}")
    db.execute("INSERT INTO petition_change (timeline_id, petition_id, state, by_id, option_key, reason, game_time)"
               " VALUES (?,?,?,?,?,?,?)", (core.timeline(db), petition_id, state, by_id, option_key, reason, gt))


def _fill(text: str, facts: dict[str, Any]) -> str:
    try:
        return text.format(**facts)
    except (KeyError, IndexError, ValueError):
        return text


def _seen(db, key: str) -> bool:
    return db.execute("SELECT 1 FROM v_petition WHERE hold = ? AND dedupe_key = ? LIMIT 1", (D.hold(), key)).fetchone() is not None


def raise_petition(db, kind: str, gt: float, facts: dict[str, Any], dedupe_key: str, *,
                   petitioner_id: int | None = None, cause_event_id: int | None = None,
                   parent_id: int | None = None) -> Petition | None:
    """Open a petition of this kind (None when this cause already raised one on this save)."""
    k = D.kind(kind)
    if k is None:
        raise ValueError(f"unknown petition kind {kind!r}")
    if _seen(db, dedupe_key):
        return None
    facts = {key: v for key, v in facts.items()}
    name = _fill(k["petitioner"], facts)
    if petitioner_id:
        name = core.name_of(db, petitioner_id, name)
        facts.setdefault("owner", name)
    options = [{"key": o["key"], "label": _fill(o["label"], facts), "cost": int(o.get("cost", 0)),
                "words": list(o.get("words", [])), **({"to_purse": o["to_purse"]} if o.get("to_purse") else {})}
               for o in k["options"]]
    cur = db.execute("INSERT INTO petition (timeline_id, hold, kind, petitioner_id, petitioner_name, subject, options_json,"
                     " facts_json, cause_event_id, parent_petition_id, dedupe_key, created_gt, expires_gt)"
                     " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (core.timeline(db), D.hold(), kind, petitioner_id, name, _fill(k["subject"], facts),
                      json.dumps(options), json.dumps(facts), cause_event_id, parent_id, dedupe_key, gt,
                      gt + float(k["wait_days"])))
    change(db, cur.lastrowid, "open", gt, reason="reached the steward's desk")
    p = get(db, cur.lastrowid)
    core.notice(db, f"A petition has reached the steward's desk: {p.subject}.", gt)
    return p


# ---- what raises a petition ----

def _week_of(gt: float) -> int:
    return int(gt // D.week_days())


def _created_this_week(db, gt: float) -> int:
    return db.execute("SELECT COUNT(*) FROM v_petition WHERE hold = ? AND created_gt > ? AND created_gt <= ?",
                      (D.hold(), gt - D.week_days(), gt)).fetchone()[0]


def _site_names() -> dict[str, str]:
    try:
        from livingworld.territory import sites
        return {s.key: s.name for s in sites.all_sites()}
    except Exception:
        return {}


def candidates(db, day_start: float, day_end: float) -> list[tuple[str, dict, str, dict]]:
    """(kind, facts, dedupe_key, extra) for every petition the facts of this day could raise, most urgent first."""
    out: list[tuple[str, dict, str, dict]] = []
    week = _week_of(day_end)
    names = _site_names()
    # a camp near the farms held against the hold
    for site_key, owner, held_since, eid in db.execute(
            "SELECT site_key, owner_after, held_since, event_id FROM v_territory_site WHERE game_time <= ?", (day_end,)).fetchall():
        if owner in THREAT_OWNERS:
            place = names.get(site_key, site_key.replace("_", " ").title())
            holder = "bandits" if owner == "bandit" else "the Thalmor"
            out.append(("farm_relief", {"place": place, "holder": holder, "site": site_key},
                        f"farm_relief:{site_key}:{round(float(held_since), 3)}", {"cause_event_id": eid}))
    # the treasury too short for two weeks of wages
    bal = T.balance(db, day_end)
    if bal < 2 * D.weekly_expense():
        out.append(("wage_dispute", {"balance": bal}, f"wage_dispute:week{week}", {}))
    # guard incidents this week
    incidents = db.execute("SELECT COUNT(*) FROM v_visible_event WHERE type = 'guard.incident' AND game_time > ?"
                           " AND game_time <= ?", (day_end - D.week_days(), day_end)).fetchone()[0]
    if incidents >= 2:
        out.append(("more_guards", {"count": incidents}, f"more_guards:week{week}", {}))
    # thefts this week (the newest one names the merchant when the game knew the owner)
    thefts = db.execute("SELECT event_id, payload_json FROM v_visible_event WHERE type = 'theft' AND game_time > ?"
                        " AND game_time <= ? ORDER BY game_time DESC, event_id DESC", (day_end - D.week_days(), day_end)).fetchall()
    if thefts:
        owner = next((json.loads(p).get("owner") for _, p in thefts if json.loads(p).get("owner")), None)
        out.append(("merchant_complaint", {"owner": owner or "a Whiterun merchant", "count": len(thefts)},
                    f"merchant_complaint:week{week}", {"cause_event_id": thefts[0][0]}))
    # a Plains Wardens month reckoned under a live charter
    try:
        from livingworld.lordship import charter as LC, reckoning as LR
        ch = LC.current(db)
        if ch is not None:
            period = LR.periods_done(db, ch)
            if period > 0:
                out.append(("wardens_expense", {"period": period}, f"wardens_expense:{ch.charter_id}:{period}", {}))
    except Exception:
        pass
    # the season's repairs, one every two weeks
    fortnight = int(day_end // 14)
    rng = random.Random(f"works:{fortnight}")
    jobs = D.works()
    if jobs:
        out.append(("works", {"work": rng.choice(jobs)}, f"works:{fortnight}", {}))
    return out


def raise_due(db, day_start: float, day_end: float) -> list[Petition]:
    """Raise this day's petitions, at most the weekly cap (counting those already raised this week)."""
    cap = int(D.authority().get("petitions_per_week", 4))
    raised = []
    for kind, facts, key, extra in candidates(db, day_start, day_end):
        if _created_this_week(db, day_end) >= cap:
            break
        p = raise_petition(db, kind, day_end, facts, key, cause_event_id=extra.get("cause_event_id"))
        if p is not None:
            raised.append(p)
    return raised


def text(p: Petition, number: int | None = None) -> str:
    head = f"Petition {number if number is not None else p.petition_id}" + f" from {p.petitioner_name}: {p.subject}."
    opts = "; ".join(f"({i}) {o['label']}" + (f", costing {o['cost']} gold" if o["cost"] > 0 else
                                               f", bringing in {-o['cost']} gold" if o["cost"] < 0 else "")
                     for i, o in enumerate(p.options, 1))
    return f"{head} Options: {opts}."
