"""Who sits in each seat of a network, and the Riften seed.

A seat's holder comes from, in order:

1. a seat appointment made in play: an ``office_term`` row with office key ``net.<network>.<seat>`` (law layer,
   migration 034), so a seat can change hands on one save branch and not on another;
2. the network file: the player, a law office of the hold (whoever holds it now, e.g. the Rift's guard captain),
   one named person (placed reference ID first, then display name), a pool of people by display name, or the
   members of a Wardens detachment.

A named person the world has not met yet leaves the seat vacant: no ``npc`` row is ever made from a guess.
"""
from __future__ import annotations

import json

from livingworld.intel import EVENT_PREFIX
from livingworld.intel.config import Network, Seat
from livingworld.store.minors import is_child


def timeline(db) -> int:
    return db.execute("SELECT timeline_id FROM timeline WHERE is_active = 1").fetchone()[0]


def office_key(net: Network, seat: str) -> str:
    return f"net.{net.key}.{seat}"


def player_id(db) -> int | None:
    r = db.execute("SELECT npc_id FROM npc WHERE is_player = 1").fetchone()
    return r[0] if r else None


def name(db, npc_id: int | None) -> str:
    if npc_id is None:
        return "nobody"
    r = db.execute("SELECT display_name FROM npc WHERE npc_id = ?", (npc_id,)).fetchone()
    return r[0] if r else f"#{npc_id}"


def find(db, *, ref_id: str | None = None, name_: str | None = None) -> int | None:
    """An existing NPC by placed reference ID (any spelling, any plugin prefix), else by exact display name."""
    if ref_id:
        from livingworld.lordship.data import norm_form
        want = norm_form(ref_id)
        tail = want.lstrip("0")[-6:] or want
        for npc_id, ref in db.execute("SELECT npc_id, ref_form_id FROM npc WHERE is_player = 0 AND upper(ref_form_id)"
                                      " LIKE ? ORDER BY npc_id", ("%" + tail.upper() + "%",)).fetchall():
            local = (ref or "").split("|")[-1]
            if norm_form(local) == want and not is_child(db, npc_id):
                return npc_id
    if name_:
        r = db.execute("SELECT npc_id FROM npc WHERE is_player = 0 AND display_name = ? COLLATE NOCASE"
                       " ORDER BY is_generic, npc_id LIMIT 1", (name_,)).fetchone()
        if r and not is_child(db, r[0]):
            return r[0]
    return None


def appointed(db, net: Network, seat: str) -> tuple[bool, int | None]:
    """(an appointment exists, its holder if it is active)."""
    r = db.execute("SELECT holder_id, status FROM v_office_now WHERE hold = ? AND office_key = ?",
                   (net.hold, office_key(net, seat))).fetchone()
    if r is None:
        return False, None
    return True, (r[0] if r[1] == "active" else None)


def holders(db, net: Network, seat: Seat | str) -> list[int]:
    seat = net.seat(seat) if isinstance(seat, str) else seat
    if seat is None:
        return []
    found, who = appointed(db, net, seat.key)
    if found:
        return [who] if who is not None else []
    h = seat.holder
    if h == "player":
        p = player_id(db)
        return [p] if p is not None else []
    if not isinstance(h, dict):
        return []
    if "office" in h:
        from livingworld.law import offices
        try:
            held = offices.holder(db, net.hold, h["office"])
        except ValueError:
            return []
        return [held.npc_id] if held is not None and held.exercising and held.npc_id is not None else []
    if "pool" in h:
        return [r[0] for r in db.execute("SELECT npc_id FROM npc WHERE is_player = 0 AND display_name = ?"
                                         " ORDER BY npc_id", (h["pool"],)) if not is_child(db, r[0])]
    if "detachment" in h:
        try:
            from livingworld.wardens import store as WS
            det = WS.detachment(db, h["detachment"])
            return [p.npc_id for p in WS.wardens(db, det)] if det is not None else []
        except Exception:      # noqa: BLE001 - the Wardens tables may be absent on an old schema
            return []
    one = find(db, ref_id=h.get("ref_id"), name_=h.get("name"))
    return [one] if one is not None else []


def chart(db, net: Network) -> dict[str, list[int]]:
    """Every seat with its holders, resolved once (a tick resolves the chart once and reuses it)."""
    return {s.key: holders(db, net, s) for s in net.seats}


def seats_of(db, net: Network, npc_id: int, chart_: dict[str, list[int]] | None = None) -> list[Seat]:
    c = chart_ if chart_ is not None else chart(db, net)
    return [s for s in net.seats if npc_id in c.get(s.key, [])]


def member_networks(db, npc_id: int) -> list[tuple[Network, list[Seat]]]:
    from livingworld.intel.config import networks
    out = []
    for net in networks():
        mine = seats_of(db, net, npc_id)
        if mine:
            out.append((net, mine))
    return out


def appoint(db, net: Network, seat: str, holder_id: int | None, gt: float, *, reason: str,
            appointed_by: int | None = None) -> int:
    """Put someone in a seat (or None: leave it vacant) from now on, on this save branch."""
    if net.seat(seat) is None:
        raise ValueError(f"{net.key} has no seat {seat!r}")
    if holder_id is not None and is_child(db, holder_id):
        raise ValueError("children never hold a seat")
    key = office_key(net, seat)
    old = db.execute("SELECT term_id, status FROM v_office_now WHERE hold = ? AND office_key = ?",
                     (net.hold, key)).fetchone()
    if old is not None and old[1] == "active":
        db.execute("INSERT INTO office_term_change (timeline_id, term_id, status, reason, game_time)"
                   " VALUES (?,?, 'replaced', ?, ?)", (timeline(db), old[0], reason, gt))
    term = db.execute("INSERT INTO office_term (timeline_id, hold, office_key, holder_id, holder_name, appointed_by,"
                      " reason, start_gt) VALUES (?,?,?,?,?,?,?,?)",
                      (timeline(db), net.hold, key, holder_id, name(db, holder_id) if holder_id else "(vacant)",
                       appointed_by, reason, gt)).lastrowid
    if holder_id is None:
        db.execute("INSERT INTO office_term_change (timeline_id, term_id, status, reason, game_time)"
                   " VALUES (?,?, 'removed', ?, ?)", (timeline(db), term, "seat left vacant", gt))
    return term


def event(db, kind: str, payload: dict, gt: float, location: str | None = None, source: str = "sim") -> int:
    """An ``intel.<kind>`` world event with no actors (the network's business is not gossip material)."""
    return db.execute("INSERT INTO world_event (timeline_id, type, location, actors_json, payload_json, source,"
                      " game_time) VALUES (?,?,?, '[]', ?, ?, ?)",
                      (timeline(db), EVENT_PREFIX + kind, location, json.dumps(payload, sort_keys=True), source,
                       gt)).lastrowid


# ---- the confirmed Riften seed ----

MAUL_REF = "0x0003BE26"


def seed(db, net: Network, gt: float) -> list[str]:
    """Idempotent. For Riften: Maul pardoned (user, 2026-12-03) and appointed Captain of the Guard of the Rift, so
    the captain seat follows the law office. Returns what was done (empty when nothing was needed)."""
    done: list[str] = []
    if net.key != "riften":
        return done
    maul = find(db, ref_id=MAUL_REF, name_="Maul")
    if maul is None:
        return ["Maul is not in this world yet: the captain seat stays with the current Captain until he is met"]
    from livingworld.law import offices
    cap = offices.holder(db, net.hold, "guard_captain")
    if cap is not None and cap.npc_id == maul and cap.exercising:
        return done
    pardon = db.execute("SELECT e.event_id FROM world_event e JOIN v_timeline_scope s ON s.timeline_id = e.timeline_id"
                        " AND e.game_time <= s.cutoff_gt WHERE e.type = ? AND json_extract(e.payload_json, '$.npc_id') = ?"
                        " LIMIT 1", (EVENT_PREFIX + "pardon", maul)).fetchone()
    if pardon is None:
        pid = event(db, "pardon", {"npc_id": maul, "by": "player", "note": "pardoned by the player's authority"},
                    gt, location=net.area, source="admin")
        done.append("Maul's pardon recorded")
    else:
        pid = pardon[0]
    offices.appoint(db, net.hold, "guard_captain", gt, holder_id=maul, appointed_by=player_id(db),
                    reason="pardoned and appointed Captain of the Guard by Zachary Lex", cause_event_id=pid)
    done.append("Maul appointed Captain of the Guard of the Rift")
    return done
