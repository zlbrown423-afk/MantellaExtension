"""Captives: civilians, companions, envoys, soldiers, commanders. Always the original person, never a copy.

The guarantee (Whiterun Crisis doc, section 5): while someone is held, at least one way to get them back is open,
and the code refuses to write a captivity row that has none. A failed rescue moves the prisoner (down the captor's
transfer chain) and tightens the guard; it never closes the way. A captured companion is released by the captor
on their own after ``companion_release_days`` if nothing else frees them first, sooner after a failed rescue, so
the player can never lose a companion to this system for good. Where a prisoner is, is a fact somebody holds:
``leads`` lists who knows, and the director makes sure a believable source learns it (``director.ensure_leads``).
"""
from __future__ import annotations

import json
from dataclasses import dataclass

from livingworld.crisis import FREE, HELD, ROUTES, companion_capture_enabled, config
from livingworld.crisis import store as S
from livingworld.store.minors import is_child

KIN_STATUSES = ("spouse", "partner", "courting")


class NoRoute(RuntimeError):
    """A captivity row with no way back was about to be written."""


@dataclass(frozen=True)
class Detainee:
    detainee_id: int
    npc_id: int
    kind: str
    captor: str
    status: str
    location_key: str | None
    guards: int
    routes: tuple[str, ...]
    failed_rescues: int
    release_by_gt: float | None
    taken_gt: float
    home: str | None
    occupation: str | None
    follower: dict


def _row(r) -> Detainee:
    return Detainee(r["detainee_id"], r["npc_id"], r["kind"], r["captor"], r["status"], r["location_key"], r["guards"],
                    tuple(json.loads(r["recovery_json"] or "[]")), r["failed_rescues"], r["release_by_gt"],
                    r["taken_gt"], r["home"], r["occupation"], json.loads(r["follower_json"] or "{}"))


def get(db, detainee_id: int) -> Detainee | None:
    r = db.execute("SELECT * FROM v_detainee WHERE detainee_id = ?", (detainee_id,)).fetchone()
    return _row(r) if r else None


def of_npc(db, npc_id: int, held_only: bool = True) -> Detainee | None:
    sql = "SELECT * FROM v_detainee WHERE npc_id = ?"
    if held_only:
        sql += " AND status IN ('missing','in_transit','held')"
    r = db.execute(sql + " ORDER BY taken_gt DESC, detainee_id DESC LIMIT 1", (npc_id,)).fetchone()
    return _row(r) if r else None


def all_(db, held_only: bool = False, captor: str | None = None) -> list[Detainee]:
    sql = "SELECT * FROM v_detainee WHERE crisis_key = ?"
    args: list = [config.key()]
    if held_only:
        sql += " AND status IN ('missing','in_transit','held')"
    if captor:
        sql += " AND captor = ?"
        args.append(captor)
    return [_row(r) for r in db.execute(sql + " ORDER BY taken_gt, detainee_id", args)]


def routes_for(db, kind: str, captor: str, status: str, location_key: str | None) -> list[str]:
    """Every way the person can still be brought back, in the order worth trying."""
    if status not in HELD:
        return []
    out: list[str] = []
    out.append("rescue" if location_key else "investigate")
    phase = S.state(db).phase
    out.append("negotiate" if phase != "ended" else "ransom")
    other = "whiterun" if captor == "thalmor" else "thalmor"
    if any(d.captor == other for d in all_(db, held_only=True)):
        out.append("exchange")
    if kind == "companion":
        out.append("wait_release")
    return [r for r in dict.fromkeys(out) if r in ROUTES]


def _change(db, detainee_id: int, status: str, gt: float, *, location_key: str | None, guards: int, failed: int,
            release_by: float | None, reason: str, event_id: int | None) -> None:
    d = db.execute("SELECT kind, captor FROM detainee WHERE detainee_id = ?", (detainee_id,)).fetchone()
    routes = routes_for(db, d["kind"], d["captor"], status, location_key)
    if status in HELD and not routes:
        raise NoRoute(f"detainee {detainee_id}: no way back while {status}")
    db.execute("INSERT INTO detainee_change (timeline_id, detainee_id, status, location_key, guards, recovery_json,"
               " failed_rescues, release_by_gt, reason, event_id, game_time) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
               (S.timeline(db), detainee_id, status, location_key, guards, json.dumps(routes), failed, release_by,
                reason, event_id, gt))


def kin_of(db, npc_id: int) -> list[int]:
    """Family and partners who would notice the person gone (their own relationship rows say so)."""
    rows = db.execute("SELECT from_id FROM v_relationship WHERE to_id = ? AND (kinship IS NOT NULL OR status IN (%s))"
                      % ",".join("?" * len(KIN_STATUSES)), (npc_id, *KIN_STATUSES)).fetchall()
    return [r[0] for r in rows if not is_child(db, r[0]) and not S.is_player(db, r[0])]


def topic(detainee_id: int) -> str:
    return f"detainee:{detainee_id}"


def capture(db, npc_id: int, kind: str, captor: str, gt: float, *, location_key: str | None = None,
            taken_at: str | None = None, occupation: str | None = None, home: str | None = None,
            follower: dict | None = None, seen_by: list[int] = (), guards: int = 3, source: str = "game",
            game_key: str | None = None) -> int | None:
    """Someone is taken. ``location_key`` None = gone and nobody knows where (status 'missing'). Returns the
    detainee id, or None when refused (a child, the player, someone already held, companion capture off)."""
    if is_child(db, npc_id) or S.is_player(db, npc_id) or of_npc(db, npc_id) is not None:
        return None
    if game_key and db.execute("SELECT 1 FROM v_detainee WHERE game_key = ?", (game_key,)).fetchone():
        return None
    det = config.cfg()["detention"]
    if kind == "companion" and not (companion_capture_enabled() and det["companion_capture"]["enabled"]):
        return None
    who = S.name(db, npc_id)
    status = "held" if location_key else "missing"
    payload = {"npc": who, "kind": kind, "captor": captor, "location_key": location_key, "taken_at": taken_at}
    ev = S.event(db, "captured", payload, gt, location=taken_at, actors=[npc_id], witnesses=list(seen_by),
                 source=source, game_key=game_key)
    detainee_id = db.execute(
        "INSERT INTO detainee (timeline_id, crisis_key, npc_id, kind, captor, occupation, home, follower_json, taken_gt,"
        " taken_at, event_id, game_key) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (S.timeline(db), config.key(), npc_id, kind, captor, occupation, home, json.dumps(follower or {}), gt, taken_at,
         ev, game_key)).lastrowid
    release_by = gt + det["companion_release_days"] if kind == "companion" else None
    _change(db, detainee_id, status, gt, location_key=location_key, guards=guards, failed=0, release_by=release_by,
            reason=f"taken by {config.party_name(captor)}", event_id=ev)
    captor_name = config.party_name(captor)
    S.remember(db, npc_id, f"{config.up(captor_name)} took me" + (f" at {taken_at}" if taken_at else "")
               + (f" and held me at {config.site_name(location_key)}." if location_key else ". I did not know where they were taking me."),
               gt, ev, about=[], location=taken_at, importance=0.95, valence=-0.8, intensity=0.9)
    if location_key:
        S.knows(db, npc_id, topic(detainee_id), "held_at", config.site_name(location_key), gt, event_id=ev)
    for w in seen_by:
        if w != npc_id:
            S.remember(db, w, f"I saw {captor_name} take {who}" + (f" at {taken_at}" if taken_at else "") + ".",
                       gt, ev, about=[npc_id], location=taken_at, importance=0.8, valence=-0.6, intensity=0.7,
                       how="witnessed")
    if seen_by:
        S.claim(db, npc_id, f"was taken by {captor_name}" + (f" at {taken_at}" if taken_at else ""), gt, ev,
                location=taken_at, valence=0.0, magnitude=0.85)
    for kin in kin_of(db, npc_id):
        if kin not in seen_by:
            S.knows(db, kin, topic(detainee_id), "whereabouts", f"{who} has gone missing", gt, event_id=ev)
    if captor == "thalmor" and kind in ("civilian", "companion"):
        from livingworld.crisis import director
        director.apply_effect(db, "civilian_taken", gt, ev, source="event")
    return detainee_id


def transfer(db, detainee_id: int, to_site: str, gt: float, *, reason: str = "moved", arrived: bool = False,
             source: str = "game") -> None:
    d = get(db, detainee_id)
    if d is None or d.status not in HELD:
        return
    ev = S.event(db, "transferred", {"npc": S.name(db, d.npc_id), "from": d.location_key, "to": to_site,
                                     "arrived": arrived}, gt, location=config.site_name(to_site), actors=[d.npc_id],
                 source=source)
    _change(db, detainee_id, "held" if arrived else "in_transit", gt, location_key=to_site, guards=d.guards,
            failed=d.failed_rescues, release_by=d.release_by_gt, reason=reason, event_id=ev)
    S.remember(db, d.npc_id, f"They moved me to {config.site_name(to_site)}.", gt, ev, about=[], location=None,
               importance=0.7, valence=-0.5, intensity=0.6)
    S.knows(db, d.npc_id, topic(detainee_id), "held_at", config.site_name(to_site), gt, event_id=ev)


def rescue_failed(db, detainee_id: int, gt: float, *, source: str = "game") -> str | None:
    """A rescue went wrong: the prisoner is moved one step down the captor's chain (or kept, better guarded, at
    the last stop), and a companion's release by the captor comes sooner. Returns where they are taken."""
    d = get(db, detainee_id)
    if d is None or d.status not in HELD:
        return None
    det = config.cfg()["detention"]
    chain = det["thalmor_transfer_chain"] if d.captor == "thalmor" else [d.location_key or "dragonsreach_dungeon"]
    here = d.location_key
    nxt = chain[min(chain.index(here) + 1, len(chain) - 1)] if here in chain else chain[0]
    guards = min(det["max_guards"], d.guards + 1)
    release_by = d.release_by_gt
    if d.kind == "companion":
        soon = gt + det["companion_release_days_after_failed_rescue"]
        release_by = min(release_by, soon) if release_by is not None else soon
    ev = S.event(db, "rescue_failed", {"npc": S.name(db, d.npc_id), "from": here, "to": nxt}, gt,
                 location=config.site_name(here), actors=[d.npc_id], source=source)
    _change(db, detainee_id, "in_transit" if nxt != here else "held", gt, location_key=nxt, guards=guards,
            failed=d.failed_rescues + 1, release_by=release_by, reason="moved after a failed rescue", event_id=ev)
    S.remember(db, d.npc_id, "Someone tried to get me out and it went wrong. "
               + (f"They are moving me to {config.site_name(nxt)}." if nxt != here else "They have doubled the guard."),
               gt, ev, about=[], location=None, importance=0.8, valence=-0.4, intensity=0.7)
    return nxt


def free(db, detainee_id: int, how: str, gt: float, *, by_player: bool = True, location: str | None = None,
         source: str = "game", game_key: str | None = None) -> bool:
    """The person is out: rescued, released, exchanged or escaped. They remember it, and who did it."""
    if how not in FREE or how == "home":
        raise ValueError(f"not a way out: {how!r}")
    d = get(db, detainee_id)
    if d is None or d.status not in HELD:
        return False
    who = S.name(db, d.npc_id)
    pid = S.player_id(db)
    player = S.name(db, pid) if pid else "the Dragonborn"
    ev = S.event(db, how, {"npc": who, "from": d.location_key, "by_player": by_player, "captor": d.captor}, gt,
                 location=location or config.site_name(d.location_key), actors=[d.npc_id] + ([pid] if by_player and pid else []),
                 source=source, game_key=game_key)
    _change(db, detainee_id, how, gt, location_key=d.location_key, guards=0, failed=d.failed_rescues,
            release_by=None, reason=how, event_id=ev)
    captor = config.party_name(d.captor)
    if by_player and pid:
        ours = d.captor in ("whiterun", "wardens")
        verb = {"rescued": f"{player} got me out of {config.site_name(d.location_key)}",
                "released": f"{player} had me let go" if ours else f"{player} talked {captor} into letting me go",
                "exchanged": f"{player} arranged an exchange that set me free",
                "escaped": f"I got away from {captor}, with {player}'s help"}[how]
        mem = S.remember(db, d.npc_id, verb + ". I owe them.", gt, ev, about=[pid], location=location,
                         importance=0.95, valence=0.8, intensity=0.85)
        S.feel(db, d.npc_id, pid, {"trust": 0.15, "affinity": 0.12, "respect": 0.12, "familiarity": 0.3},
               f"freed from {captor}", gt, ev, mem)
        S.claim(db, pid, f"freed {who} from {captor}", gt, ev, location=location, valence=0.6, magnitude=0.8)
    else:
        S.remember(db, d.npc_id, {"rescued": "I was freed.", "released": f"{config.up(captor)} let me go.",
                                   "exchanged": "I was traded back.", "escaped": f"I got away from {captor}."}[how],
                   gt, ev, about=[], location=location, importance=0.9, valence=0.6, intensity=0.8)
    for kin in kin_of(db, d.npc_id):
        S.knows(db, kin, topic(detainee_id), "whereabouts", f"{who} is free again", gt, event_id=ev)
    if d.captor == "thalmor" and by_player:
        from livingworld.crisis import director
        director.apply_effect(db, "prisoner_rescued" if how in ("rescued", "escaped") else "prisoner_negotiated",
                              gt, ev, source="event")
    return True


def home(db, detainee_id: int, gt: float, *, source: str = "game") -> bool:
    """Back in their own life (the game put them home, or the player saw them there)."""
    d = get(db, detainee_id)
    if d is None or d.status not in FREE or d.status == "home":
        return False
    ev = S.event(db, "home", {"npc": S.name(db, d.npc_id), "home": d.home}, gt, location=d.home, actors=[d.npc_id],
                 source=source)
    _change(db, detainee_id, "home", gt, location_key=None, guards=0, failed=d.failed_rescues, release_by=None,
            reason="back home", event_id=ev)
    return True


def leads(db, detainee_id: int) -> list[int]:
    """Who, other than the captive, knows where they are held now (and learned it after the latest move)."""
    d = get(db, detainee_id)
    if d is None:
        return []
    since = db.execute("SELECT MAX(game_time) FROM detainee_change WHERE detainee_id = ? AND location_key IS NOT NULL"
                       " AND timeline_id IN (SELECT timeline_id FROM v_timeline_scope)", (detainee_id,)).fetchone()[0]
    rows = db.execute(
        "SELECT DISTINCT k.holder_id FROM knowledge k JOIN v_timeline_scope s ON s.timeline_id = k.timeline_id"
        " AND k.learned_gt <= s.cutoff_gt WHERE k.topic = ? AND k.predicate = 'held_at' AND k.superseded_by IS NULL"
        " AND k.learned_gt >= ?", (topic(detainee_id), since if since is not None else -1e9)).fetchall()
    return [r[0] for r in rows if r[0] != d.npc_id]


def overdue_companions(db, gt: float) -> list[Detainee]:
    return [d for d in all_(db, held_only=True) if d.kind == "companion" and d.release_by_gt is not None
            and d.release_by_gt <= gt]
