"""The Thalmor's side of the crisis: how hard they push, which phase it is in, and what they decide to do next.

Rules, not a model, and the same input always gives the same result:

* every recorded decision or happening moves **pressure** and the **faction stances** by the amounts in
  ``data/crisis.json`` (``apply_effect``);
* the daily **tick** (``catch_up``, at most 14 days at a time) cools pressure towards a floor, adds heat while
  Whiterun holds a Thalmor envoy or Elenwen, and moves the phase only when every condition holds: enough pressure,
  a minimum stay in the phase before, and a cause the player made since (refusing, threatening, detaining,
  killing). Time alone never makes the Thalmor hostile;
* low pressure for a few days steps the crisis back down, and a recorded agreement settles it, from any phase;
* in each phase the Thalmor plan at most one **move** a day (envoy, demand, talks, camp, patrol, capture,
  exchange offer, rescue of their own, assault); every active phase keeps offering talks, so diplomacy is always
  open. An assault is only planned if the field commander, looking at the odds with their own doctrine
  (``livingworld/tactics``), would attack: otherwise they scout and press demands instead;
* the guarantees for captives run here too: an overdue companion is let go, and a prisoner whose whereabouts
  nobody outside the camp knows gets a believable lead (``ensure_leads``).
"""
from __future__ import annotations

import json
import logging
import math
from dataclasses import replace

from livingworld.crisis import config
from livingworld.crisis import detention as D
from livingworld.crisis import store as S
from livingworld.tactics import assess as A
from livingworld.tactics import decide as T
from livingworld.tactics import doctrine as Doc

logger = logging.getLogger("livingworld.crisis")

MAX_CATCH_UP_DAYS = 14
LAPSE_AFTER_DAYS = 5
LASTING = ("encampment", "withdraw", "release_prisoner")   # stand until the game says they happened
LEAD_AFTER_DAYS = 2
ACTIVE = ("diplomatic", "presence", "hostilities")


# ---- effects of decisions and happenings ----

def apply_effect(db, kind: str, gt: float, event_id: int | None, *, source: str = "event") -> S.State:
    """Pressure and stance moves for one decision or happening. Never changes the phase except: a settling effect
    (agreement) settles it, and real fighting (``fighting``) means hostilities have begun, whatever the rules
    would have waited for."""
    eff = config.effect(kind)
    reason = eff.get("say", kind)
    by_pair: dict[tuple[str, str], dict[str, float]] = {}
    for key, dv in eff.get("stance", {}).items():
        pair, dim = key.split(".")
        a, b = pair.split(">")
        by_pair.setdefault((a, b), {})[dim] = dv
    for (a, b), deltas in by_pair.items():
        S.move_stance(db, a, b, deltas, "seed" if source == "seed" else ("decision" if source == "decision" else "event"),
                      reason, gt, event_id)
    st = S.state(db)
    phase = st.phase
    if kind == "embassy_ceasefire" and phase == "dormant":
        phase = "diplomatic"
    if eff.get("settles") and phase in ACTIVE:
        phase = "settled"
    if eff.get("fighting") and phase in ("diplomatic", "presence"):
        phase = "hostilities"
    if phase == "dormant":
        return st
    src = source if source in ("seed", "event", "decision", "tick", "admin") else "event"
    return S.set_state(db, phase, st.pressure + float(eff.get("pressure", 0.0)), src, reason, gt, event_id)


def record(db, kind: str, gt: float, *, by_player: bool = True, location: str | None = None,
           witnesses: list[int] = (), source: str = "game", game_key: str | None = None,
           note: str | None = None) -> int | None:
    """A decision (the player's: negotiate, concede, refuse, threaten, detain, release, agree) or a happening (Thalmor
    killed, an attack repelled) as one world event, then its effect. Returns the event id (None if seen before)."""
    config.effect(kind)                     # unknown kinds fail loudly
    if game_key and S.seen_key(db, game_key):
        return None
    pid = S.player_id(db)
    etype = "decision" if by_player else "happening"
    payload = {"effect": kind, "by_player": by_player}
    if note:
        payload["note"] = note
    ev = S.event(db, etype, payload, gt, location=location, actors=[pid] if by_player and pid else [],
                 witnesses=list(witnesses), source=source, game_key=game_key)
    if witnesses and by_player and pid:
        S.claim(db, pid, config.effect(kind).get("say", kind), gt, ev, location=location, magnitude=0.7)
    apply_effect(db, kind, gt, ev, source="decision" if by_player else "event")
    return ev


def causes_since(db, since_gt: float) -> list[str]:
    out = []
    for r in db.execute("SELECT payload_json FROM v_visible_event WHERE type IN ('crisis.decision','crisis.happening')"
                        " AND game_time >= ? ORDER BY game_time, event_id", (since_gt,)):
        kind = json.loads(r[0]).get("effect")
        if kind and config.cfg()["effects"].get(kind, {}).get("cause"):
            out.append(kind)
    return out


# ---- the field commander's view of an assault ----

def commander(key: str = "field") -> Doc.Doctrine:
    entry = config.cfg()["commanders"][key]
    return Doc.from_dict(entry, name=entry.get("name"))


def assault_choice(db) -> T.Decision:
    """What the field commander makes of attacking Whiterun with what they have, against what they can see."""
    f = config.cfg()["forces"]
    garrison = f["whiterun_city_guards"]
    try:   # Plains Wardens on the territory roster count as defenders (migration 031; absent on old worlds)
        garrison += db.execute("SELECT COUNT(*) FROM v_garrison WHERE faction = 'wardens'").fetchone()[0]
    except Exception:
        pass
    obs = A.Observation("thalmor", A.group("thalmor", f["thalmor_camp"], armor="light", in_formation=True,
                                           leader=False) + (A.Seen("thalmor", leader=True, name="commander"),),
                        A.group("whiterun", garrison, armor="heavy", distance_m=60),
                        A.Ground(defending_walls=False))
    a = A.assess(obs)
    # Whiterun's walls are theirs, not ours: the attacker sees the defenders behind them
    walled = a.ratio / 1.5
    a = replace(a, ratio=round(walled, 3), advantage=round(max(-1.0, min(1.0, math.log2(max(walled, 1e-3)) / 2)), 3),
                notes=a.notes + ("the city has walls",))
    return T.decide(a, commander("field"), "hunt", at_war=S.state(db).phase == "hostilities")


# ---- daily tick ----

def _days_in(st: S.State, t: float) -> float:
    return t - st.since_gt


def _plan_once(db, kind: str, t: float, reason: str, every: float | None = None, target: str | None = None,
               doctrine: str | None = None) -> int | None:
    last = S.last_move_gt(db, kind)
    if last is not None and (every is None or t - last < every - 1e-9):
        return None
    return S.plan(db, "thalmor", kind, reason, t, target=target, doctrine=doctrine)


def _held_heat(db) -> float:
    heat = config.cfg()["phases"]["held_heat"]
    total = 0.0
    for d in D.all_(db, held_only=True, captor="whiterun"):
        fig = _figure_key(db, d.npc_id)
        if fig == "elenwen":
            total += heat["elenwen"]
        elif d.kind == "commander":
            total += heat["commander"]
        else:
            total += heat["envoy"]
    return total


def _figure_key(db, npc_id: int) -> str | None:
    from livingworld.diplomacy import figures
    f = figures.figure_of(db, npc_id)
    return f.key if f else None


def _plan_day(db, st: S.State, t: float) -> list[str]:
    m = config.cfg()["moves"]
    planned: list[str] = []
    stance = S.stance(db, "thalmor", "player")
    field = commander("field").name

    def add(kind, reason, every=None, target=None):
        # one move a day; an offer of talks never counts against it (diplomacy stays open in every phase)
        if kind != "offer_talks" and any(k != "offer_talks" for k in planned):
            return
        if _plan_once(db, kind, t, reason, every, target, field) is not None:
            planned.append(kind)

    held_by_us = D.all_(db, held_only=True, captor="whiterun")
    held_by_them = D.all_(db, held_only=True, captor="thalmor")
    if st.phase == "diplomatic":
        if _days_in(st, t) >= m["first_envoy_after_days"]:
            add("envoy", "to demand an answer for the embassy and learn what the Dragonborn wants")
        if held_by_us:
            add("demand", "the release of their people held in Whiterun", every=m["talks_every_days"])
        add("offer_talks", "the Dragonborn showed restraint at the embassy", every=m["talks_every_days"])
    elif st.phase == "presence":
        add("encampment", "to make their presence felt outside Whiterun")
        if held_by_us and held_by_them:
            add("exchange_offer", "prisoners on both sides", every=m["talks_every_days"])
        elif held_by_us and st.pressure >= 0.6:
            add("rescue_own", "their people are held in Whiterun", every=m["assault_cooldown_days"])
        add("patrol", "to watch the roads and farms", every=m["patrol_every_days"])
        add("offer_talks", "the door to talks stays open", every=m["talks_every_days"])
    elif st.phase == "hostilities":
        if held_by_us and held_by_them:
            add("exchange_offer", "prisoners on both sides", every=m["talks_every_days"])
        if st.pressure >= 0.85:
            choice = assault_choice(db)
            if choice.action in ("engage", "ambush", "detain"):
                add("assault", "; ".join(choice.reasons), every=m["assault_cooldown_days"], target="whiterun")
            else:
                add("reconnaissance", f"the commander will not attack: {choice.action} ({'; '.join(choice.reasons)})",
                    every=m["patrol_every_days"])
        held_civ = sum(1 for d in held_by_them if d.kind in ("civilian", "companion"))
        if commander("field").prefers_detention and st.pressure >= 0.55 and held_civ < m["max_held_civilians"]:
            add("capture", "to have something to bargain with", every=m["capture_every_days"], target="whiterun_outskirts")
        add("offer_talks", "even now, talks are offered", every=m["talks_every_days"])
        add("patrol", "to hold the roads", every=m["patrol_every_days"])
    elif st.phase == "settled":
        add("withdraw", "terms were reached")
        for d in held_by_them:
            if _plan_once(db, "release_prisoner", t, f"terms were reached; {S.name(db, d.npc_id)} goes home",
                          None, str(d.npc_id), field):
                planned.append("release_prisoner")
    if st.phase == "presence" and st.pressure >= 0.55 and not planned and stance["grievance"] >= 0.4:
        held_civ = sum(1 for d in held_by_them if d.kind in ("civilian", "companion"))
        if commander("field").prefers_detention and held_civ < m["max_held_civilians"]:
            add("capture", "to have something to bargain with", every=m["capture_every_days"], target="whiterun_outskirts")
    return planned


def _next_phase(db, st: S.State, t: float, low_since: float | None) -> str | None:
    ph = config.cfg()["phases"]
    if st.phase == "diplomatic":
        r = ph["presence"]
        if st.pressure >= r["min_pressure"] and _days_in(st, t) >= r["min_days_in_diplomatic"] \
                and (not r["needs_cause"] or causes_since(db, st.since_gt)):
            return "presence"
    elif st.phase == "presence":
        r = ph["hostilities"]
        if st.pressure >= r["min_pressure"] and _days_in(st, t) >= r["min_days_in_presence"] \
                and (not r["needs_cause"] or causes_since(db, st.since_gt)):
            return "hostilities"
    if st.phase in ("presence", "hostilities") and low_since is not None and t - low_since >= ph["step_back"]["days"]:
        return "diplomatic" if st.phase == "presence" else "presence"
    return None


def catch_up(db, now: float) -> list[str]:
    """Work every whole game day since the crisis last changed (at most 14). Returns what happened, for the log."""
    st = S.state(db)
    if st.phase in ("dormant", "ended"):
        return []
    out: list[str] = []
    out += _guarantees(db, now)
    st = S.state(db)
    start = st.changed_gt
    days = min(MAX_CATCH_UP_DAYS, int(math.floor(now - start + 1e-9)))
    if days <= 0:
        return out
    ph = config.cfg()["phases"]
    p = st.pressure
    phase_now = st.phase
    since = st.since_gt
    low_since = None
    for i in range(1, days + 1):
        t = start + i
        p = max(ph["pressure_floor"], p - ph["daily_cooling"]) if phase_now in ACTIVE else p
        p = min(1.0, p + (_held_heat(db) if phase_now in ACTIVE else 0.0))
        if p <= ph["step_back"]["max_pressure"]:
            low_since = t if low_since is None else low_since
        else:
            low_since = None
        cur = S.State(phase_now, round(p, 4), since, t)
        nxt = _next_phase(db, cur, t, low_since)
        if nxt is not None:
            S.set_state(db, nxt, p, "tick", f"day {t:.0f}: {phase_now} -> {nxt}", t)
            out.append(f"day {t:.1f}: {phase_now} -> {nxt} (pressure {p:.2f})")
            phase_now, since, low_since = nxt, t, None
            cur = S.State(phase_now, round(p, 4), since, t)
        planned = _plan_day(db, cur, t)
        out += [f"day {t:.1f}: Thalmor plan {k}" for k in planned]
    if S.state(db).changed_gt < start + days - 1e-9:      # the cursor: these days are worked
        S.set_state(db, phase_now, p, "tick", f"{days} day(s) passed", start + days)
    _lapse(db, now)
    return out


def _lapse(db, now: float) -> None:
    for mv in S.moves(db, status=("planned",)):
        if mv["kind"] not in LASTING and now - mv["due_gt"] > LAPSE_AFTER_DAYS:
            S.move_status(db, mv["move_id"], "lapsed", "never carried out", now)


def _guarantees(db, now: float) -> list[str]:
    out = []
    for d in D.overdue_companions(db, now):
        D.free(db, d.detainee_id, "released", now, by_player=False, source="sim")
        out.append(f"{S.name(db, d.npc_id)} released by {config.party_name(d.captor)} (no companion is kept for good)")
    out += ensure_leads(db, now)
    return out


def ensure_leads(db, now: float) -> list[str]:
    """A prisoner nobody outside the camp can place gets a true lead after a couple of days, through someone who
    would plausibly hear it: Irileth (who commands the city guard), else the Jarl, else their family."""
    from livingworld.diplomacy import figures
    out = []
    for d in D.all_(db, held_only=True, captor="thalmor"):
        if not d.location_key or D.leads(db, d.detainee_id):
            continue
        since = db.execute("SELECT MAX(game_time) FROM detainee_change WHERE detainee_id = ?", (d.detainee_id,)).fetchone()[0]
        if since is None or now - since < LEAD_AFTER_DAYS:
            continue
        holder = None
        for key in ("irileth", "balgruuf"):
            fig = figures.figure(key)
            holder = figures.npc_for(db, fig) if fig else None
            if holder:
                break
        holder = holder or next(iter(D.kin_of(db, d.npc_id)), None)
        if holder is None:
            continue
        ev = S.event(db, "lead", {"npc": S.name(db, d.npc_id), "site": d.location_key, "holder": S.name(db, holder)},
                     now, location=None, actors=[], witnesses=[holder])
        S.knows(db, holder, D.topic(d.detainee_id), "held_at",
                f"{S.name(db, d.npc_id)} is held at {config.site_name(d.location_key)} (a patrol report)", now, event_id=ev)
        out.append(f"{S.name(db, holder)} learns where {S.name(db, d.npc_id)} is held")
    return out
