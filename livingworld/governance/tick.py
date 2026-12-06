"""The daily tick: each game day worked once, in order, caught up lazily (conversation start, ledger reads).

A day is the span (d-1, d] for whole game days d; it is worked once its end has passed. In order: the treasury opens
(first day only); a week's taxes and costs on the week's last day; consequences that fell due; the Jarl rules on
referred petitions; petitions nobody decided lapse to the steward; new petitions from the day's facts; and on the
week's last day the clerk's review and the weekly reports. Every day is a ``gov_tick`` row (unique per timeline), so a
crash mid-catch-up resumes after the last day written and loading an older save redoes the later days.
"""
from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass, field

from livingworld.governance import core
from livingworld.governance import data as D
from livingworld.governance import decisions as DC
from livingworld.governance import petitions as P
from livingworld.governance import post as POST
from livingworld.governance import reports as RP
from livingworld.governance import review as RV
from livingworld.governance import treasury as T

MAX_DAYS = 30            # days worked per call; the rest on the next call
SKIP_AFTER_DAYS = 60     # a longer absence: the older days are skipped (one row says so), the last 30 are worked


@dataclass
class Result:
    days: list[float] = field(default_factory=list)
    petitions: int = 0
    decisions: int = 0
    consequences: int = 0
    reviews: list[str] = field(default_factory=list)
    skipped: int = 0
    took_ms: float = 0.0


def last_day(db) -> float | None:
    r = db.execute("SELECT MAX(period_gt) FROM v_gov_tick WHERE hold = ?", (D.hold(),)).fetchone()
    return r[0]


def _mark(db, day: float, took_ms: float, counts: dict) -> None:
    db.execute("INSERT OR IGNORE INTO gov_tick (timeline_id, hold, period_gt, took_ms, counts_json) VALUES (?,?,?,?,?)",
               (core.timeline(db), D.hold(), day, round(took_ms, 2), json.dumps(counts)))


def days_due(db, now: float) -> tuple[list[float], int]:
    """The day ends to work now, oldest first (at most MAX_DAYS), and how many older days to skip."""
    newest = math.floor(now + 1e-9)
    last = last_day(db)
    if last is None:
        return ([float(newest)] if newest >= 1 else []), 0
    first = int(round(last)) + 1
    if newest < first:
        return [], 0
    skip = 0
    if newest - first + 1 > SKIP_AFTER_DAYS:
        skip = newest - MAX_DAYS + 1 - first
        first = newest - MAX_DAYS + 1
    return [float(d) for d in range(first, min(newest, first + MAX_DAYS - 1) + 1)], skip


def work_day(db, day: float, result: Result) -> None:
    started = time.perf_counter()
    gt = day
    counts = {}
    if T.ensure_open(db, gt - 1.0 if last_day(db) is None else gt):
        counts["opened"] = 1
    week_days = D.week_days()
    week = int(day // week_days)
    if int(day) % week_days == 0:
        got, spent = T.week_lines(db, gt, week)
        counts["week_in"], counts["week_out"] = got, spent
    n = DC.apply_due(db, gt)
    result.consequences += n
    counts["consequences"] = n
    for p in P.waiting(db, ("referred",)):
        if p.state_option is not None and (p.state_gt or 0) <= gt and DC.jarl_rules(db, p, gt) is not None:
            result.decisions += 1
    for p in P.waiting(db, ("open",)):
        if p.expires_gt <= gt and DC.lapse(db, p, gt) is not None:
            result.decisions += 1
            counts["lapsed"] = counts.get("lapsed", 0) + 1
    raised = P.raise_due(db, gt - 1.0, gt)
    result.petitions += len(raised)
    counts["raised"] = len(raised)
    result.consequences += DC.apply_due(db, gt)
    if int(day) % week_days == 0:
        player = core.player_id(db)
        if player is not None:
            r = RV.weekly(db, player, week, gt)
            if r is not None:
                RP.write_weekly(db, player, week, gt - week_days, gt)
                result.reviews.append(f"week {week}: {r.band} ({r.score:+.2f})" + (f", {', '.join(r.actions)}" if r.actions else ""))
                counts["band"] = r.band
    took = (time.perf_counter() - started) * 1000.0
    _mark(db, day, took, counts)
    result.days.append(day)
    result.took_ms += took


def catch_up(db, now: float, limit: int = MAX_DAYS) -> Result:
    """Work every whole day that has ended since the last one worked (at most ``limit`` per call)."""
    result = Result()
    days, skip = days_due(db, now)
    if skip:
        _mark(db, days[0] - 1.0, 0.0, {"skipped_days": skip})
        result.skipped = skip
    for day in days[:limit]:
        work_day(db, day, result)
    return result


def status(db, now: float) -> str:
    player = core.player_id(db)
    post = POST.post(db, player)
    waiting = P.waiting(db)
    r = RV.latest(db, player) if player else None
    return (f"treasury {T.balance(db)} gold ({T.reserve_weeks(db)} weeks of costs); post {post.status}, limit {post.limit};"
            f" {len(waiting)} petition(s) waiting" + (f"; last review week {r['week']}: {r['band']} {r['score']:+.2f}" if r else "")
            + f"; last day worked {last_day(db)}")
