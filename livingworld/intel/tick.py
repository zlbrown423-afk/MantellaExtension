"""The network's offscreen work, one 6-hour game period at a time.

``catch_up`` runs at conversation start (lazy, like the other Living World catch-ups): every completed period since
the last one worked is worked once (``intel_tick`` is unique per network and period on a timeline), oldest first,
at most the last 14 days of an absence. Each period, in order: arrivals are handed over, new knowledge is taken in,
offscreen orders are worked, new intelligence is weighed for orders, holders pass things on, and the daily reports
are written. All rules, no model calls; the work is stamped at the end of its period, never later than now.
"""
from __future__ import annotations

import json
import math
import time

from livingworld.intel import CATCH_UP_DAYS, PERIOD_DAYS, config as C, directives as D, records as R, reports as RP
from livingworld.intel import routing as RT, seats as S

MAX_PERIODS = int(CATCH_UP_DAYS / PERIOD_DAYS)


def last_period(db, net_key: str) -> float | None:
    return db.execute("SELECT MAX(period_gt) FROM v_intel_tick WHERE net_key = ?", (net_key,)).fetchone()[0]


def periods_due(db, net_key: str, gt: float) -> list[float]:
    newest = math.floor(gt / PERIOD_DAYS + 1e-9) * PERIOD_DAYS - PERIOD_DAYS   # the last period that has ended
    if newest < 0:
        return []
    last = last_period(db, net_key)
    if last is None:
        return [round(newest, 6)]
    start = max(last + PERIOD_DAYS, newest - (MAX_PERIODS - 1) * PERIOD_DAYS)
    n = int(round((newest - start) / PERIOD_DAYS)) + 1
    return [round(start + i * PERIOD_DAYS, 6) for i in range(max(0, n))]


def work_period(db, net: C.Network, period: float, first: bool) -> dict:
    wt = round(period + PERIOD_DAYS, 6)
    chart = S.chart(db, net)
    since = period - (RT.FIRST_INTAKE if first else RT.INTAKE_WINDOW)
    summary = {"delivered": RT.deliver(db, net, wt)}
    new = RT.intake(db, net, chart, since, wt)
    summary["new_items"] = len(new)
    summary.update(D.work(db, net, chart, wt, period))
    summary["rechecked"] = D.recheck(db, net, chart, wt)
    proposed = 0
    for it in R.items(db, net.key, since=wt - 7.0, limit=60):
        proposed += len(D.consider(db, net, chart, it, wt))
    summary["proposed"] = proposed
    summary["routed"] = RT.route(db, net, chart, wt, since)
    summary["reports"] = len(RP.write_due(db, net, chart, wt, period))
    db.execute("INSERT INTO intel_tick (timeline_id, net_key, period_gt, summary_json, game_time) VALUES (?,?,?,?,?)",
               (S.timeline(db), net.key, period, json.dumps(summary, sort_keys=True), wt))
    return summary


def catch_up(db, gt: float, *, budget_s: float = 2.0) -> dict[str, list[dict]]:
    """Work every due period of every network. Returns {network: [period summaries]}."""
    out: dict[str, list[dict]] = {}
    started = time.perf_counter()
    for net in C.networks():
        due = periods_due(db, net.key, gt)
        if not due:
            continue
        first = last_period(db, net.key) is None
        if first:
            S.seed(db, net, gt)
        done = []
        for p in due:
            done.append(work_period(db, net, p, first))
            first = False
            if time.perf_counter() - started > budget_s:
                break      # the rest waits for the next conversation; nothing is lost, periods stay due
        out[net.key] = done
    return out
